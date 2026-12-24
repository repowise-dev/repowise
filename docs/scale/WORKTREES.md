# Git Worktrees

A git worktree needs no setup. A new one (`git worktree add`) reads your main checkout's index straight away, whether you made it or a coding agent did.

For a worktree you work in for days, give it an index of its own. Run either of these inside it:

```bash
repowise init        # copies the main checkout's index, then catches it up
repowise update      # the same, when the worktree has no index yet
```

## Without an index of its own

repowise finds the main checkout from git's own metadata. That checkout has to be indexed. The answers then describe its indexed commit, not your branch, so features that depend on your branch's exact lines stay off:

| Surface | In a worktree |
|---|---|
| MCP server (`repowise mcp`) | Works. Responses flag a served file that differs in the worktree |
| Edit notices, search triage, flood digest | Work, for the files you edit or your search matched |
| Session start context | Works. It names the main checkout's index and how many files your branch changed |
| Wrong-path rescue | Works when the suggested file exists in the worktree |
| Re-read and stale-read notices | Work. They track this session's own reads |
| Recording decisions | Works. The decision goes into the main checkout's index |
| Command distilling | Follows the main checkout's setting, with default filters |
| Read skeletons | Off. Your branch may have moved the lines |
| Rescues for empty searches, missing files and timed-out globs | Off. Your branch may have moved or removed what the index points at |
| "Index is stale" after a commit | Off. Your commit does not age the main checkout's index |
| Coverage re-ingest | Off. The worktree's coverage is not the main checkout's |
| Edit capture for attribution | Off. Worktree edits are recovered from transcripts instead |
| Health gate on commit and push | Off. It needs an index of the checkout itself |

Decisions are the only thing a worktree writes to the main checkout's index. The hooks' session log, which `repowise hook stats` reads, is also kept there. No `.repowise/` is created in the worktree, and its commits start no update.

To turn this off, set `REPOWISE_WORKTREE_FALLBACK=0` where your agent or editor runs. The worktree is then treated as an unindexed checkout.

## With an index of its own

Seeding copies the main checkout's `.repowise/` and re-processes only the files that differ on your branch. Every surface above then answers for your branch, and the post-commit hook keeps the index current.

The copy is as large as the original, so it pays off for a worktree you keep, not one an agent uses for a single task. Deleting the worktree deletes its index. Seeding changes nothing in the main checkout.

**Decisions go to both indexes.** `repowise decision add`, `confirm`, `dismiss`, `deprecate`, `reaffirm`, `pin`, `unpin` and `merge` write to the main checkout's index first, then to the worktree's, so a decision outlives the worktree. A decision an agent records comes into force in the main checkout once its commit lands and `repowise update` runs there.

- If one index cannot be written, for example because an update holds it, the other still is, and the output says which. Run the command again to write the missing one.
- An id only one index holds is applied there, and the output says so.
- If the main checkout refuses a change, for example to a pinned decision, the worktree's index does not change either. Confirming a decision already in force there still confirms the worktree's copy.
- Two branches that record a decision with the same title share one record, and the later text wins.
- Dismissed findings stay in the worktree's index, because they judge the branch's code.

## When seeding is skipped

repowise seeds only when all of these hold. Otherwise it runs a normal full init and says why in one line:

- The directory is a linked worktree with no `.repowise/state.json` yet.
- The main checkout has a healthy index (`state.json` and `wiki.db`).
- Both share the same initial commit, and the main checkout's last indexed commit is an ancestor of the worktree's `HEAD`.
- `--force` was not passed.

## Options

| Flag | Effect |
|------|--------|
| `--no-seed` | Run a full init inside the worktree, with no copy. |
| `--seed-from <path>` | Copy from a checkout you name. It also works outside worktrees, between any two checkouts of the same repository, with the same checks. |
| `--force` | Re-index this checkout from scratch, in the mode you invoked. `--force --no-prose` stays free. `repowise update --full` is the only path that regenerates with a model. |

**Workspaces.** Automatic seeding covers single-repo worktrees. To seed a whole workspace from another, pass `--seed-from` with its root. Each member repo is matched by relative path.

## Troubleshooting

- **"does not share the same initial commit"**: the source is an unrelated repository, or a shallow clone. Run a full `repowise init` instead.
- **"is not an ancestor of worktree HEAD"**: the main checkout was indexed on a branch that has diverged from yours. Run `repowise update` there, or let the full init run.
- **"missing .repowise state/db"**: the main checkout has no usable index. Index it first.
