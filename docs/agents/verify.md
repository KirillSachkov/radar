# Verify Radar

## Start

From the checkout on the requested commit, run `git rev-parse HEAD` and compare the full SHA. Use Git, Python 3.10+ and uv. Run `python3 scripts/build_horizon.py` once with network access or set `RADAR_HORIZON_ROOT` to an existing builds directory. Match the printed SHA to [the pin](../research/upstream.json). Run `python3 scripts/check.py` offline. It exits on its own. There is no server or account to start or stop.

## Drive

| The item needs | How to get it |
| --- | --- |
| Repository check | Expect exit 0 and totals for documents, project skills, scenarios and public channels, followed by passing product tests |
| Archive | In a clean checkout run `python3 -m radar demo` twice, then `python3 -m radar report`. Each result has two reports, four observations and three publication IDs. The second report has one accepted and one unchanged item. Use the same new `--db` path on each command if the default demo archive exists |
| Isolation and grouping | Against that file, `python3 -m radar report --project unknown` returns two empty lists. `python3 -m radar groups` shows all four observation IDs in one group. Remove only the test database you created. Commands exit on their own |
| A refusal | In a disposable export of the same revision, remove the pipeline entry from the lock file and run the same check. Expect a nonzero exit and a skill inventory error. Discard the export |
| Pipeline setup | Inspect the route from AGENTS.md to project settings. Before the merge compare each `.agents/skills/<name>` with `~/skill-library/skills/<name>` by `diff -r`, afterwards run `skl status radar --check` with the project checkout on main. For the PR compare the job with the checks named in pipeline.json and inspect any missing records before merge |
| Planning only | Trace «обсудим архитектуру» to domain documents and the approved specification. There must be no build, ingest or release |

## Cannot be shown here

The RSS and Atom suite uses synthetic HTTP responses. It provides no evidence of live source access, paid extraction, private archive access, delivery or deployment.
