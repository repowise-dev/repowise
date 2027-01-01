# Graph accuracy gate

Builds the call graph of 22 pinned open source repositories in 11 languages and
grades every `calls` edge against a compiler's or analyser's answer key. A change
to parsing or call resolution that loses correct edges, or draws wrong ones,
fails here and not in a user's graph.

| File | What it holds |
|---|---|
| `scoring.py` | Every grading rule, and the pass or fail rule |
| `run.py` | Fetches the repositories, builds their graphs, prints the tables |
| `repos.toml` | The repositories and the commit each is pinned to |
| `baseline.json` | What `main` scores: correct, wrong and expected edges, and build CPU |

## Run it

```bash
export GRAPH_ACCURACY_KEYS=path/or/https-url/of/keys.zip
uv run python scripts/graph_accuracy/run.py            # all of them, about a minute
uv run python scripts/graph_accuracy/run.py gson hono  # some of them
```

The answer keys are not in this repository. The maintainers hold them, and the CI
job reads their location from the `GRAPH_ACCURACY_KEYS` repository secret. Without
it the job says so and skips, which is also what a pull request from a fork sees.

**The rule.** A repository fails when it loses 3 correct edges or gains 3 wrong
ones, or when either is 0.3% of its edges. Graph build CPU is printed beside the
baseline's and never fails the run, since it depends on the machine.

**When it fails.** Write the edges on both sides and compare them. The files hold
answers from the keys, so they go outside the repository:

```bash
uv run python scripts/graph_accuracy/run.py gson --edges ~/edges/after    # on your branch
uv run python scripts/graph_accuracy/run.py gson --edges ~/edges/before   # on main
diff -r ~/edges/before ~/edges/after
```

**When the change is intended,** run with `--update-baseline`, commit
`baseline.json` in the same pull request, and say in the description which edges
moved and why. Do this for a gain too: until the baseline has it, a later loss of
the same edges goes unseen.

## What is graded

`scoring.py` states the rules. The ones that surprise:

- An edge is wrong only if the compiler read its caller. Edges from other callers
  are counted as "not judged".
- A call through an interface is expected to name the declared method. Its
  implementations are `dispatches_to` edges, which are not graded.
- A call to a class or to its constructor is the same call, and so is a call to any
  line of an overload set. Compilers and the graph differ on which line they name.
- Reflection, calls by a string name and framework wiring are in no key.

## The key bundle

A zip with one `<name>.json` per repository. Paths are relative to the repository
and use `/`. Lines start at 1 and are where a function is declared.

| Field | Meaning |
|---|---|
| `oracle` | The tool that made the key |
| `analysed_files` | Files it read. Edges elsewhere are not graded |
| `edges` | `[caller file, caller line, callee file, callee line]` |
| `judged_callers` | `[file, line]` of each function whose calls it read |
| `unjudged` | Edges it could not decide |
| `call_sites` | `{file: [[line, called name]]}` it read, or `null` when it read all of them |
| `callee_aliases` | `{file: [[line, line to read it as]]}`: the constructor of a class, the later lines of an overload set |
| `caller_aliases` | The same for callers, when the key files a constructor's calls under its class |

`baseline.json` stores the bundle's SHA-256, so a new bundle needs a new baseline.

### Go call comparison

With Go 1.26+ installed, run `uv run python scripts/benchmark_go_calls.py`
for a four-edge fixture or append a trusted Go package directory. The helper
uses a pinned x/tools module and the active platform with workspaces disabled.
It loads one package without tests. Its first build may download dependencies.

`hits` and `missing` compare distinct local direct calls against go/types.
`unmapped` keeps ambiguous or missing declaration lines out of the denominator.
`extra` needs review because the graph can contain valid indirect calls or
closure bodies outside this oracle. `direct_overlap` is the share of graph
edges also found by the oracle. `skipped_calls` counts out-of-scope call
expressions outside nested function literals. Compare timings on the same
machine with allocation tracing enabled in both runs.

The separate `precision` field uses only callers with no closure, skipped call
or unmapped target. Check `scored_edges` before interpreting it. This subset
is usually smaller than the set used to compute recall.
