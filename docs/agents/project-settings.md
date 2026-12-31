# Project settings

Use `pipeline` for the order of work.

| Question | Here |
| --- | --- |
| Stage | In use since 29.12.2026: the owner's only news bot, with marks and a memory of sent stories that cannot be collected again. One reader and a way back that takes minutes, so delivery stays without a PR and CI |
| Merge | **Show by default.** After required review and checks, «делай», «сделай» or «реализуй» ends with a working demonstration, evidence and [`waiting`](issue-tracker.md#radar-workflow) before merging. «Сделай и влей» or «вливай» authorizes merging the agreed change after the same checks and review without asking again. |
| Goal and principles | [compass.md](compass.md) |
| After the merge | Pushing updates the shared `main`. Updating the primary checkout makes its instructions available to new sessions. Neither step deploys the bot. Manual installation or [release](#release) requires explicit «выпусти» or «задеплой» for the agreed changes to `radar/`, `config/` or `deploy/`. |
| Delivery | Main: a task branch, fresh `origin/main` brought in, then `git push origin HEAD:main`. No PR |
| Workplace | A worktree `~/Worktrees/radar/<task>` from fresh `origin/main` with `RADAR_HORIZON_ROOT=~/Work/Content/radar/.local/horizon`, the build all copies share and only read: `radar.updates` and a new build get a root of their own. Preserve other writers' work |
| Checks | Run `python3 scripts/check.py` offline and `git diff --check origin/main...HEAD` on the final revision before Show or merge. Reuse that evidence for the same revision, base and inputs. Recheck if they change. During development target affected files with `python3 -m unittest tests.test_<name>`. |
| CI | None: one agent at a time writes here, and the full check runs before every merge. [Horizon](../horizon-update.md) is compared by hand |
| Verification | `verify-app` with [the local procedure](verify.md) |
| Tests | [Testing strategy](testing.md) |

## Routes

Full here: source credentials, access of one project to the data of another, migrations and deletion in the archive, delivery keys and policy, the spending limit, the identity of events, the Horizon adapter.

## The owner decides also

- The daily limit of money for models: 100 ₽ since 29.12.2026, within it paid calls need no question. A good selection matters more than a low bill: needing more → ask with numbers, what gets better and what it costs.
- Open sources without an account may be read into a local file at any time.
- New paid subscriptions, private channels, a login to Telegram as the owner, any recipient other than the owner.
- Messages of the bot to the owner are decided already, 29.12.2026.
- A request to discuss, plan or prepare a spec does not start implementation.

## Release

«Влей без выпуска» leaves deployment pending. If a change would make release inseparable from merging, stop before the push and explain the effect. For an authorized release compare the full target against the running revision first. Stop for unrelated or deferred changes outside that authorization.

Two services on the owner's server: `radar-collect` (feeds, models, the stream) and `radar-bot` (the chat). The server is the one of Radar in Home `wiki/places.md`. Code is in `/opt/radar/releases/<sha>`, `current` points at the running one, data in `/var/lib/radar`, keys in `/etc/radar/collect.env` (`AITUNNEL_API_KEY`, `RADAR_OWNER`) and `/etc/radar/bot.env` (`RADAR_BOT_TOKEN`, `RADAR_OWNER`). The values are in the owner's vault: `services/ai-news-aitunnel`, `services/radar-telegram-bot`.

- **Start:** `scripts/deploy.sh root@<server> <commit>`. It makes a backup, applies the rights and limits of `config/`, switches and restarts. A round interrupted halfway goes on by itself.
- **Version:** `readlink /opt/radar/current`. Then `systemctl is-active radar-collect radar-bot` and `journalctl -u radar-collect -n 30`: no `desk_error`.
- **Way back:** `scripts/deploy.sh root@<server> rollback`. The database stays: tables are only added.
- **Data:** a daily copy in `/var/lib/radar/backup`, the last five are kept, and one more before each release. [Restore](../operations.md) into a new file.
- One process per token: never run `radar.bot --serve` with the bot's token elsewhere.

ai-news-bot is stopped, its database and code are [an archive](../previous-bot.md): keep them, its repository and its token.

## Clean up

After the merge fast-forward the project checkout only on a clean main with no other writer. Remove only the worktree and branch of this task after all users have left them. `~/Work/Content/radar/.local` holds the shared Horizon build and the material of the comparison: leave it.
