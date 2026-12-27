# Change review API

Use this Python API to get the whole review of one change as a single object
from `repowise.core`: for a bot commenting on a pull request, a CI job gating a
merge, an editor extension, or a service with no checkout.

Two properties make that practical:

- **No checkout required.** The engine reads revision content through a
  `RevisionSource`. There is a Git one and a byte-backed one, and the analysis
  cannot tell them apart.
- **No server.** Nothing here imports `repowise.server`, an MCP registry, a
  response budget, FastAPI or a database session. A test enforces it.

```python
from repowise.core.analysis.change_review import ChangeReviewRequest, ChangeReviewService
from repowise.core.analysis.change_health import GitRevisionSource

service = ChangeReviewService(GitRevisionSource("."), repo_path=".")
bundle = service.review(ChangeReviewRequest(revspec="HEAD"))

print(bundle.directive.status)    # review_required | review_recommended | ...
print(bundle.directive.headline)  # a plain sentence, no Markdown
for entry in bundle.manifest:
    print(entry.status, entry.path, entry.added_line_count)
```

---

## Reviewing a change you have no checkout of

When the change arrives over an API with no repository on disk, build a
`RevisionPair` describing it and hand over both sides' content. The analyzers
and verdict are the same.

```python
from repowise.core.analysis.change_health import (
    FileChange,
    MappingRevisionSource,
    RevisionPair,
)
from repowise.core.analysis.changed_lines import parse_unified_diff
from repowise.core.analysis.change_review import ChangeReviewRequest, ChangeReviewService

# Whatever your source calls them. A deletion has no head_path; a rename has
# both, and they differ.
diffs = parse_unified_diff(unified_diff_text)
pair = RevisionPair(
    base_ref="main",
    head_ref="pull/42/head",
    base_sha=base_sha,
    head_sha=head_sha,
    working_tree=False,
    changes=[
        FileChange(
            head_path="app/service.py",
            base_path="app/service.py",
            status="modified",
            diff=diffs.get("app/service.py"),
        )
    ],
)

source = MappingRevisionSource(
    pair,
    base={"app/service.py": base_bytes},
    head={"app/service.py": head_bytes},
)

# No repo_path: there is no checkout, so the shape score is reported as unsupported,
# not wrong. Every lane that works from content still answers.
bundle = ChangeReviewService(source).review(ChangeReviewRequest())
```

Set `FileChange.diff_status` to `truncated` for a size-capped API patch and
`binary` for a blob, so "no lines changed" and "we never saw the lines" stay
distinct.

---

## Reusing work across comparisons

The health comparison caches each file's parse by content, so a file seen in
an earlier comparison is not parsed again. With a `.repowise` directory the
cache lives in `.repowise/change_health/`. Elsewhere there is none unless you
name a writable directory. Results are the same either way:

```python
from repowise.core.analysis.change_health import ChangeHealthDeltaService

delta_service = ChangeHealthDeltaService(source, cache_dir="/tmp/repowise-cache")
bundle = ChangeReviewService(source, delta_service=delta_service).review(ChangeReviewRequest())
```

---

## Evidence status: the part to read first

A lane that was never consulted and a lane that found nothing are different
claims. Every lane in `bundle.lanes` carries one of five states:

| State | Meaning | Reading it as "fine" would be |
|---|---|---|
| `available` | Computed. An empty population is a real answer. | correct |
| `partial` | Some of the requested scope was analysed. | wrong: the change is not cleared |
| `unavailable` | The data was required and could not be read. | **wrong: this is a failure** |
| `degraded` | Computation failed or fell back to something weaker. | wrong |
| `unsupported` | Nobody asked, or this provider cannot answer at all. | wrong: nothing was checked |

```python
for name in bundle.degraded_lanes:
    state = bundle.lane(name)
    print(f"{name}: {state.state}: {state.reason}")
```

**`unavailable` is not `available` with an empty list.** A bug-fix record
that could not be read must never render as "these files have never broken".

---

## What a bundle carries

| Lane | Field | Notes |
|---|---|---|
| `manifest` | `bundle.manifest` | Every counted path, its status, diff reliability and added line spans. The one counted universe: the request's extension and exclude filters are applied here, once. |
| `risk` | `bundle.risk` | Diff shape ranked against the repository's recent commits. Needs a checkout or a pre-scored result. |
| `health` | `bundle.health` | What the change newly made worse, each finding naming its attribution basis. |
| `contracts` | `bundle.contracts` | Changed symbols whose callers sit outside the change, split into test and production callers. A signature change carries `signature_effect` (`compatible`, `breaking`, `unknown`) and a `signature_reason` naming the parameter. `outside_production_guessed_total` counts the production callers matched by name only; they are listed last. |
| `tests` | `bundle.tests` | Impacted tests, measured coverage kept distinct from graph-inferred candidates. |
| `prior_fixes` | via `bundle.risk` | The bug-fix history the risk walk already read. |
| `independent_changes` | `bundle.independent_changes` | When the diff is several changes the index does not connect. |
| `branch_overlap` | `bundle.branch_overlap` | Other open branches editing the same files. |

Populations are **uncapped**: how many rows to show is the caller's choice.

`bundle.directive` is the verdict as data: a status, a plain headline, and
`ReviewAction`s with stable fingerprints so a caller can tell a repeated action
from a new one. It carries no Markdown, URLs or tool-call syntax.

---

## Supplying evidence the service will not fetch

The service is synchronous and fetches nothing that needs a database session,
a network call or a snapshot artifact. A caller collects those and hands them
over. A caller that collects nothing still gets a bundle, with those lanes
marked `unsupported`.

```python
from repowise.core.analysis.change_review import ChangeReviewEvidence, ContractInputs

bundle = service.review(
    ChangeReviewRequest(revspec="HEAD"),
    evidence=ChangeReviewEvidence(
        # Run the comparison alongside your other work and pass the result in,
        # so a synchronous lane does not cost you that concurrency.
        health=precomputed_delta,
        tests=await analyze_test_impact(session, repo_id, changed_paths),
        contracts=ContractInputs(
            graph=graph, base_parsed=base_parsed, head_parsed=head_parsed,
            # True when the base side came from the last indexed snapshot,
            # not this change's real base.
            base_is_snapshot=True,
        ),
    ),
)
```

`ChangeReviewEvidence(skip=frozenset({"risk"}))` drops a lane you do not want the cost of. It is reported as
`unsupported`, never as empty.

---

## Serializing it

`bundle.as_dict()` is a stable, JSON-safe projection that always emits every
lane name as a key and leads with `contract_version`:

```python
payload = bundle.as_dict()
assert payload["contract_version"] == 1
```

`CHANGE_REVIEW_CONTRACT_VERSION` is bumped when a serialized bundle stops
being readable by the previous reader. Adding a field does not bump it;
removing or renaming one, or changing what an existing field means, does.

---

## Related

- The same evidence rendered for an agent: [MCP_TOOLS.md](../agent/MCP_TOOLS.md)
- `repowise risk` for the terminal, which reports the change-shape score and
  the independent-change split.
