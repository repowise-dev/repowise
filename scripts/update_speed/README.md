# Update speed check

Runs one `repowise update` with two source trees and compares them: CPU seconds
per stage, and every row in the store. Use it on a change that touches indexing or
the update, and before a release, so a slow stage does not ship unnoticed.

```bash
git worktree add ../repowise-base origin/main
uv run python scripts/update_speed/run.py --base ../repowise-base
```

It clones a pinned repository, indexes it once with the base tree and commits a
one-line edit. Then both trees run the update from a copy of that same index, in
turns, three times each. The table shows each tree's cheapest run.

**It fails** when the update uses over 10% more CPU in total, or when any stored
row differs.

- CPU seconds, not wall time, so other work on the machine matters less. Still, a
  stage that moves a few tenths of a second is noise. `--runs 5` narrows it.
- Only the update's own process is counted, not worker processes.
- Clock times and random ids are left out of the comparison (`CLOCK` and
  `RANDOM_ID` in `store_diff.py`), and JSON is compared by value.
- A change that is meant to alter stored rows fails here too. Say in the pull
  request which tables moved and why. The rows are in `base.db` and `head.db` in
  `~/.cache/repowise-update-speed`, or in a folder of that name under
  `--work-dir`. The folder is safe to delete: the next run makes it again.
- No `REPOWISE_*` variable of yours reaches the runs, so a configured database
  is never written to.
- A tree that raises an analyser or schema version makes its first update redo
  work, and the table shows that cost.

The `Update speed` workflow does the same on GitHub: start it by hand on a branch
and give it the ref to compare with.
