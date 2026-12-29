# Project settings

Use `pipeline` for the order of work. These settings take priority in Radar.

| Question | Here |
| --- | --- |
| Stage | Draft: nobody reads Radar yet. It becomes In use when the owner reads it in place of ai-news-bot, or when its archive cannot be collected again |
| Merge | Live: merge by itself |
| Goal and principles | [compass.md](compass.md) |
| After the merge | Nothing: [no application is deployed](#release) |
| Delivery | Main: a task branch, fresh `origin/main` brought in, then `git push origin HEAD:main`. No PR |
| Workplace | A worktree `~/Worktrees/radar/<task>` from fresh `origin/main` with `RADAR_HORIZON_ROOT=~/Work/Content/radar/.local/horizon`, the build all copies share and only read: `radar.updates` and a new build get a root of their own. Preserve other writers' work |
| Checks | Once before the merge: `python3 scripts/check.py`, offline, and `git diff --check origin/main...HEAD`. While working only the touched files: `python3 -m unittest tests.test_<name>` |
| CI | None at this stage. [Horizon](../horizon-update.md) is compared by hand |
| Verification | `verify-app` with [the local procedure](verify.md) |
| Tests | [Testing strategy](testing.md) |

## Routes

Full here even in a draft: source credentials, access of one project to the data of another, migrations and deletion in the archive, delivery keys and policy, the spending limit, the identity of events, the Horizon adapter.

## The owner decides also

- The daily limit of money for models: 100 ₽ since 29.12.2026, within it paid calls need no question. A good selection matters more than a low bill: needing more → ask with numbers, what gets better and what it costs.
- Open sources without an account may be read into a local file at any time.
- New paid subscriptions, private channels, a login to Telegram as the owner, any recipient other than the owner.
- Messages of the new bot to the owner and running it on the server beside ai-news-bot are decided already, 29.12.2026.
- A request to discuss, plan or prepare a spec does not start implementation.

## Release

No application is deployed. Before the first deployment write here: start, version, way back, recovery of data. The running ai-news-bot, its data and settings are never changed from here.

## Clean up

After the merge fast-forward the project checkout when it is on a clean main, and remove only the worktree and branch of this task. `~/Work/Content/radar/.local` holds the shared Horizon build and the material of the comparison: leave it.
