# Contract scoreboard

Reads the contracts of 17 pinned open source repositories and grades them
against 270 calls labelled by hand from their source: HTTP calls, topics and
tables. It says whether a change to `workspace/extractors/` finds more calls,
loses some, or reads one under a wrong path.

| File | What it holds |
|---|---|
| `grading.py` | Every grading rule |
| `score.py` | Fetches the repositories, reads their contracts, prints the tables |
| `labels.txt` | The hand labels, and what each column means |
| `repos.toml` | The repositories and the commit each is pinned to |
| `baseline.json` | What `main` scores, a verdict for each label |

## Run it

```bash
uv run python scripts/contract_accuracy/score.py                     # all of them
uv run python scripts/contract_accuracy/score.py flagsmith sockshop  # some of them
```

The whole run takes a few minutes, most of it in Kavita, and up to 1 GB a process
(`--jobs`, 2 by default). Naming the repositories a change can touch is faster.
The first run also fetches the repositories, into `--work-dir`.

It fails when any label reads worse than in `baseline.json`, and lists each label
that moved. When a change is intended, or finds more, run with
`--update-baseline` and commit `baseline.json` in the same pull request.

## Compare every row, not only the labels

The labels are a sample. To show that a refactor changes nothing, or to read all a
rule adds and removes, write every contract and link on both sides and compare:

```bash
uv run python scripts/contract_accuracy/score.py --dump ~/rows/before  # on main
uv run python scripts/contract_accuracy/score.py --dump ~/rows/after   # on your branch
diff -r ~/rows/before ~/rows/after
```

## Limits

- Symbols are parsed on the spot and there is no index, so a rule that reads stored
  graph edges does nothing here (`unmounted_routes.py` is one).
- Labels cover the calling side. Routes are not graded, only written by `--dump`.
- One person made the labels. A label shown to be wrong against the source is
  corrected in `labels.txt`, with the line that shows it in the pull request.
- Rules were built with some of these repositories in view. To show that a rule is
  general, label a repository nobody has run it on first, then run it.
