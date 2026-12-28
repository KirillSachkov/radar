# Verify Radar

## Start

From the checkout on the requested commit, run `git rev-parse HEAD` and compare the full SHA. Run `python3 scripts/check.py` with Python 3.10 or later. It exits on its own. There is no server or account to start or stop.

## Drive

| The item needs | How to get it |
| --- | --- |
| Repository check | Expect exit 0 and totals for documents, project skills, scenarios and public channels |
| A refusal | In a disposable export of the same revision, remove the pipeline entry from the lock file and run the same check. Expect a nonzero exit and a skill inventory error. Discard the export |
| Pipeline setup | Inspect the route from AGENTS.md to project settings. Before the merge compare each `.agents/skills/<name>` with `~/skill-library/skills/<name>` by `diff -r`, afterwards run `skl status radar --check` with the project checkout on main. For the PR compare the job with the checks named in pipeline.json and inspect any missing records before merge |
| Planning only | Trace «обсудим архитектуру» to domain documents and the draft. There must be no build, ingest or release |

## Cannot be shown here

No Radar executable, private archive, live account, delivery or deployment exists. Do not simulate a running service with passing repository checks. The [Horizon experiment](../research/horizon.md) is a separate dependency check. Extend this procedure with the first runnable feature.
