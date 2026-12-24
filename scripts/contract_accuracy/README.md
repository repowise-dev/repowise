# Contract scoreboard

Reads the contracts of pinned open source repositories and grades them twice:

- **Calls**: 270 calls of 17 repositories, labelled by hand from their source
  (HTTP calls, topics and tables). It says whether a change to
  `workspace/extractors/` finds more calls, loses some, or reads one under a wrong path.
- **Connections**: of the 113 real connections between the services of 17 systems,
  how many are shown, and how many shown ones are not real.

| File | What it holds |
|---|---|
| `grading.py` | Every grading rule of the calls |
| `connections.py` | Every grading rule of the connections |
| `score.py` | Fetches the repositories, reads their contracts, prints the tables |
| `labels.txt` | The labelled calls, and what each column means |
| `connections.txt` | The labelled services and connections, and what each column means |
| `workspaces.toml` | Which repositories make a workspace, by setup, and which systems are held out |
| `repos.toml` | The repositories and the commit each is pinned to |
| `baseline.json`, `connections_baseline.json` | What `main` scores, a verdict for each label |

## Run it

```bash
uv run python scripts/contract_accuracy/score.py                     # all of them
uv run python scripts/contract_accuracy/score.py flagsmith sockshop  # some of them
```

A name is a repository, a system or a workspace. A workspace is graded when all its
repositories are read. The whole run takes about ten minutes and up to 1 GB a process
(`--jobs`, 2 by default). Naming the repositories a change can touch is faster.
The first run also fetches the repositories, into `--work-dir`.

It fails when a label or a connection reads worse than in the baselines, and lists each
that moved. When a change is intended, or finds more, run with
`--update-baseline` and commit both files in the same pull request.

### With a real index

By default symbols are parsed on the spot and nothing is stored. That is quick, but it
leaves out every rule that reads the stored graph (`unmounted_routes.py` and
`extractors/library_calls/` are two). To grade what a workspace shows, index each
repository first, which takes minutes for a large one:

```bash
uv run python scripts/contract_accuracy/score.py --index bank-of-anthos
```

The first line of the output names the mode. The baselines hold the default reading, so
with `--index` a row that moved shows what the index changes, and `--update-baseline` is
refused.

## Connections

One connection is a pair of services and a kind: `http`, `grpc`, `topic` or `table`.
One call shown is enough for the pair.

- **Recall** counts the pairs whose two ends are both in the checkouts and whose
  target the source, deploy files or docs settle.
- **Precision** counts the pairs shown that are real.
- **Cannot be read**: the target is only known at run time. Not in the recall.
- **Outside named**: a call to a service outside, and whether its host is read. Not in the
  recall, printed only: the rows are a sample and no baseline holds them.
- **Unplaced links**: links with an end in no labelled service, such as a setup script, or
  known only as a repository that holds several.
- Each miss says which end was not read, near the line its label cites.

`workspaces.toml` holds the setups people have: one service, a monorepo, many small
repositories, a monorepo beside others, unrelated systems together, repositories
checked out inside another one, and services that share packages and never call each
other. Only workspaces with a `set` count in the recall. The others check that a system
shows the same links alone and beside others, and that nothing joins two unrelated systems.

**Held out** systems were picked by a seeded draw from a written rule and labelled
before anything was run on them. Do not build a rule from one: take its cause, find it
in another repository, and build it there. Once a rule was built on a system, move it to
`built on` and label a new one.

The labels were read from source, deploy files and docs by one reader, and 54 of the 113
again by a second who did not see the first list. Both had the same 54 pairs. They
differed only in pairs marked `either`, which are never counted. Two corrections came
after the first run: six `either` rows in bank-of-anthos (services that use one table a
third creates), and the call of clinical-trials in gsrs, which goes to the gateway.

## Compare every row, not only the labels

The labels are a sample. To show that a refactor changes nothing, or to read all a
rule adds and removes, write every contract and link on both sides and compare:

```bash
uv run python scripts/contract_accuracy/score.py --dump ~/rows/before  # on main
uv run python scripts/contract_accuracy/score.py --dump ~/rows/after   # on your branch
diff -r ~/rows/before ~/rows/after
```

## Limits

- Call labels cover the calling side. Routes are not graded, only written by `--dump`.
- One person made the call labels. A label shown to be wrong against the source is
  corrected in `labels.txt`, with the line that shows it in the pull request.
- Rules were built with some of these repositories in view. To show that a rule is
  general, look at the held out systems, or label a repository nobody has run it on.
- A connection is placed by the labelled service folders, not by the services Repowise
  finds, so a service split in two or merged is not graded (a miss says "as one service").
- Repositories are read one at a time, so a message type declared in another repository
  is not known when a consumer is read.
