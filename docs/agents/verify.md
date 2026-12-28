# Verify Radar

## Start

From the checkout on the requested commit, run `git rev-parse HEAD` and compare the full SHA. Use Git, Python 3.10+ and uv. Run `python3 scripts/build_horizon.py` once with network access or set `RADAR_HORIZON_ROOT` to an existing builds directory. Match the printed SHA to [the pin](../research/upstream.json). Run `python3 scripts/check.py` offline. It exits on its own. The offline suite manages its own processes. Use a disposable directory for manual checks.

## Drive

| The item needs | How to get it |
| --- | --- |
| Repository check | Expect exit 0 and totals for documents, project skills, scenarios and public channels, followed by passing product tests |
| Service and two projects | Follow [clean start](../operations.md) with a fresh file. Expect one source, three news assessments in one pending delivery and one tools assessment without delivery. Repeat once at the same time for zero new editions. On the next UTC day compare all four orders. For the continuous process use the same fixture config with run, observe editor events, then stop that process with SIGTERM |
| Backup and recovery | Follow [recovery](../operations.md) into a new path. Expect integrity ok and paused delivery. Run `python3 -m unittest tests.test_operations` for later erasure, revocation, spent keys, foreign journals and overwrite refusal |
| Load and comparison | See [evidence](../acceptance.md). Run `python3 -m radar.quality` for 90 pairs and 30 events. For a requested Linux load check use `(umask 077 && python3 scripts/load.py)` with Docker, keeping the operator’s private file modes. Expect 200,000 archived items, 1,000 live deliveries and zero pending at the end. Report wall time and simulated hours separately. Use --realtime only for an assigned 24-hour observation |
| Editorial scope | Run `python3 -m unittest tests.test_editor tests.test_api.ClientTests.test_video_angle_is_excluded_before_bot_api_and_mcp`. Check Russian and English proposals in analysis, merged reanalysis, a Telegram angle and a translated title. Expect `outside_scope`, no rejected text in the overview or other language, no bot delivery or API/MCP idea for those items. News from a video and tools for recording stay eligible |
| Local reader (H18) | Repeat [the offline example](../outputs.md) with a disposable database and a copy of the demo config with `languages` set to `["ru","en"]`. Open the returned index locally. At 360, 390 and 1280 px follow a date, an item anchor, the other language and the return link. Check that the source and tool URLs are actual links without visiting them. Expect no horizontal overflow, visible Markdown syntax or executable source markup. Run `python3 -m unittest tests.test_outputs` for hostile input, permissions and removal on revocation |
| Archive | In a clean checkout run `python3 -m radar demo` twice, then `python3 -m radar report`. Each result has two reports, four observations and three publication IDs. The second report has one accepted and one unchanged item. Use the same new `--db` path on each command if the default demo archive exists |
| Isolation and grouping | Against that file, `python3 -m radar report --project unknown` returns two empty lists. `python3 -m radar groups` shows all four observation IDs in one group. Remove only the test database you created. Commands exit on their own |
| A refusal | In a disposable export of the same revision, remove the pipeline entry from the lock file and run the same check. Expect a nonzero exit and a skill inventory error. Discard the export |
| Pipeline setup | Inspect the route from AGENTS.md to project settings. Before the merge compare each `.agents/skills/<name>` with `~/skill-library/skills/<name>` by `diff -r`, afterwards run `skl status radar --check` with the project checkout on main. For the PR compare the job with the checks named in pipeline.json and inspect any missing records before merge |
| Planning only | Trace «обсудим архитектуру» to domain documents and the approved specification. There must be no build, ingest or release |

## Cannot be shown here

Offline checks use synthetic source responses, API fixtures and local receivers. Live source access, paid extraction, private archives, real delivery, deployment and a seven-day comparison need separate evidence and owner authorization.
