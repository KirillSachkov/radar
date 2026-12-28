# Project settings

Use `pipeline` for the order of work. These settings take priority in Radar.

| Question | Here |
| --- | --- |
| Merge | Waits for the owner's «вливай» |
| After the merge | Nothing yet: [no application is deployed](#release) |
| Delivery | PR into `main`. See [merge checks](pipeline.json) |
| Workplace | A worktree `~/Worktrees/radar/<task>` from fresh `origin/main`, for the implementers of a spec `~/Worktrees/radar/<ticket>`. Preserve other writers' work |
| Checks | Prepare [Horizon](verify.md) once, then `python3 scripts/check.py` (offline) and `git diff --check origin/main...HEAD` after the task commit |
| CI | [project-check](../../.github/workflows/check.yml) on push and pull_request. Require green on the latest PR revision and verify main after merge |
| Verification | `verify-app` with [the local procedure](verify.md) |
| Tests | [Testing strategy](testing.md). Product acceptance cases live in [the plan](../verification.md) |

## Routes

Use the full route for changing event identity, freshness, delivery policy, source credentials, data visibility or the Horizon adapter. Project commands and installed skills must be exercised as tools. A change to the human-readable draft alone is a document change.

## The owner decides also

A request to discuss, plan or prepare a spec does not start implementation. Keep the agreed requirements in [SPEC](../../SPEC.md) and reference the exact revision in the implementation Issue when assigned.

## Release

No application is deployed. The checked main branch is the current documentation and development setup. There is no release command. Before first deployment, document start, version check, rollback and data recovery here. Do not switch the existing news bot or enable live delivery as part of setup.

## Clean up

After merge, verify main, fast-forward the project checkout when it is on a clean main, and remove only the worktree and branch of this task and its own temporary evidence. Keep another session's branch, files and processes intact.
