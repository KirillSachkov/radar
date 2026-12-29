# Project settings

Use `pipeline` for the order of work. These settings take priority in Radar.

| Question | Here |
| --- | --- |
| Stage | Draft, with one reader on a server, the owner. It becomes In use when the owner reads it in place of ai-news-bot, or when its archive cannot be collected again |
| Merge | Live: merge by itself |
| Goal and principles | [compass.md](compass.md) |
| After the merge | [Release](#release) at once when `radar/`, `config/` or `deploy/` changed |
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

Two services on the owner's server beside ai-news-bot: `radar-collect` (feeds, models, the stream) and `radar-bot` (the chat). The server is the one of "AI News Bot" in Home `wiki/places.md`. Code is in `/opt/radar/releases/<sha>`, `current` points at the running one, data in `/var/lib/radar`, keys in `/etc/radar/collect.env` (`AITUNNEL_API_KEY`, `RADAR_OWNER`) and `/etc/radar/bot.env` (`RADAR_BOT_TOKEN`, `RADAR_OWNER`). The values are in the owner's vault: `services/ai-news-aitunnel`, `services/radar-telegram-bot`.

- **Start:** `scripts/deploy.sh root@<server> <commit>`. It makes a backup, applies the rights and limits of `config/`, switches and restarts. A round interrupted halfway goes on by itself.
- **Version:** `readlink /opt/radar/current`. Then `systemctl is-active radar-collect radar-bot` and `journalctl -u radar-collect -n 30`: no `desk_error`.
- **Way back:** `scripts/deploy.sh root@<server> rollback`. The database stays: tables are only added.
- **Data:** a daily copy in `/var/lib/radar/backup`, the last five are kept, and one more before each release. [Restore](../operations.md) into a new file.
- One process per token: never run `radar.bot --serve` with the bot's token elsewhere.

The running ai-news-bot, its data and settings stay untouched until [the step that turns it off](https://github.com/KirillSachkov/radar/issues/26): the owner decided 29.12.2026 to stop it on the day the stream goes live and to keep its database and code as an archive.

## Clean up

After the merge fast-forward the project checkout when it is on a clean main, and remove only the worktree and branch of this task. `~/Work/Content/radar/.local` holds the shared Horizon build and the material of the comparison: leave it.
