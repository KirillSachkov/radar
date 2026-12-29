# Verify Radar

## Start

From the checkout on the requested commit, run `git rev-parse HEAD` and compare the full SHA. Use Git, Python 3.10+ and uv. Run `python3 scripts/build_horizon.py` once with network access or set `RADAR_HORIZON_ROOT` to an existing builds directory. Match the printed SHA to [the pin](../research/upstream.json). Run `python3 scripts/check.py` offline. It exits on its own. The offline suite manages its own processes. Use a disposable directory for manual checks.

## Drive

| The item needs | How to get it |
| --- | --- |
| Repository check | Expect exit 0 and totals for documents, project skills, scenarios and public channels, followed by passing product tests |
| Service and two projects | Follow [clean start](../operations.md) with a fresh file. Expect one source, three news assessments in one pending delivery and one tools assessment without delivery. Repeat once at the same time for zero new editions. On the next UTC day compare all four orders. For the continuous process use the same fixture config with run, observe editor events, then stop that process with SIGTERM |
| A day of real news | Follow [the day](../day.md) with `--dir` in a disposable folder, about a minute with network. Run it twice: the second run reports only news published in between as first seen. Open the page at 390 and 1280 px and follow several links. `python3 -m unittest tests.test_day` covers refusals and the estimate offline |
| The stream in Telegram | Follow [the stream](../desk.md). `python3 -m unittest tests.test_desk tests.test_buzz` offline. The second file shows «Почему шумят» appearing in a sent card, a quiet story weighed again when channels pick it up, and «Для поста» or «Для видео». Real cards and commands: read the running service on the server by [Release](project-settings.md#release). A copy of its database made with `backup` may be read anywhere, never served. Paid calls stay within the daily limit |
| Backup and recovery | Follow [recovery](../operations.md) into a new path. Expect integrity ok and paused delivery. Run `python3 -m unittest tests.test_operations` for later erasure, revocation, spent keys, foreign journals and overwrite refusal |
| Load and comparison | See [evidence](../acceptance.md). Run `python3 -m radar.quality` for 90 pairs and 30 events. For a requested Linux load check use `(umask 077 && python3 scripts/load.py)` with Docker, keeping the operator’s private file modes. Expect 200,000 archived items, 1,000 live deliveries and zero pending at the end. Report wall time and simulated hours separately. Use --realtime only for an assigned 24-hour observation |
| Editorial scope | Run `python3 -m unittest tests.test_editor tests.test_bot.BotTests.test_menu_authorizes_every_action_and_hides_revoked_items tests.test_api.ClientTests.test_stdio_mcp_uses_http_credentials_for_every_call`. Expect the screen recording feature in the digest, a tool link and a Telegram post angle. Check the allowed purposes, bot menu, card actions, API ideas and MCP schemas. Inspect the system messages in `tests.test_editor.Provider.calls` for each [profile goal](../editor.md#как-проверить-отбор). For `urgent`, use a fresh primary report of access opening in a new region. A video platform can be a source. An occasion for a post or a video is a line of a card in the stream, not a purpose of its own |
| Local reader (H18) | Repeat [the offline example](../outputs.md) with a disposable database and a copy of the demo config with `languages` set to `["ru","en"]`. Open the returned index locally. At 360, 390 and 1280 px follow a date, an item anchor, the other language and the return link. Check that the source and tool URLs are actual links without visiting them. Expect no horizontal overflow, visible Markdown syntax or executable source markup. Run `python3 -m unittest tests.test_outputs` for hostile input, permissions and removal on revocation |
| Archive | In a clean checkout run `python3 -m radar demo` twice, then `python3 -m radar report`. Each result has two reports, four observations and three publication IDs. The second report has one accepted and one unchanged item. Use the same new `--db` path on each command if the default demo archive exists |
| Isolation and grouping | Against that file, `python3 -m radar report --project unknown` returns two empty lists. `python3 -m radar groups` shows all four observation IDs in one group. Remove only the test database you created. Commands exit on their own |
| A refusal | In a disposable export of the same revision, remove the pipeline entry from the lock file and run the same check. Expect a nonzero exit and a skill inventory error. Discard the export |
| Pipeline setup | Inspect the route from AGENTS.md to project settings. After the merge run `skl status radar --check` with the project checkout on main |
| Planning only | Trace «обсудим архитектуру» to domain documents and the approved specification. There must be no build, ingest or release |

## Cannot be shown here

Offline checks use synthetic source responses, API fixtures and local receivers. Open sources may be read live into a local file, by [the settings](project-settings.md#the-owner-decides-also). Real delivery and models work only on [the server](project-settings.md#release). Paid extraction, private archives and a seven-day comparison need separate evidence and owner authorization.
