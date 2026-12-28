"""One real stdio client session with the native server."""
import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl


async def exercise(session):
    await session.initialize()
    tools = {t.name for t in (await session.list_tools()).tools}
    resources = {str(r.uri) for r in (await session.list_resources()).resources}
    resources.update(t.uriTemplate for t in (await session.list_resource_templates()).resourceTemplates)
    expected = {"server/info", "metrics", "runs", "runs/{run_id}/meta", "runs/{run_id}/items/{stage}",
                "runs/{run_id}/summary/{language}", "config/effective"}
    if resources != {"horizon://" + path for path in expected}:
        raise ValueError("resources")
    used = set()

    async def call(name, **args):
        tool = "hz_" + name
        used.add(tool)
        reply = await session.call_tool(tool, args)
        if reply.isError or not reply.structuredContent["ok"]:
            raise ValueError(reply.content)
        return reply.structuredContent["data"]

    if (await call("validate_config"))["missing_env"]:
        raise ValueError("config")
    run = (await call("fetch_items", hours=3))["run_id"]
    for stage in ("score_items", "filter_items", "enrich_items", "generate_summary"):
        await call(stage, run_id=run)
    pipeline = await call("run_pipeline", hours=3)
    if not pipeline["summaries"] or pipeline["run_id"] == run:
        raise ValueError("pipeline")
    runs = (await call("list_runs"))["count"]
    metadata = await call("get_run_meta", run_id=run)
    stages = {}
    for stage in ("raw", "scored", "filtered", "enriched"):
        batch = await call("get_run_stage", run_id=run, stage=stage, max_items=10)
        if batch["truncated"] or batch["count"] != len(batch["items"]):
            raise ValueError(stage)
        stages[stage] = batch["count"]
    limit = await call("get_run_stage", run_id=run, stage="raw", max_items=1)
    summary = (await call("get_run_summary", run_id=run))["summary"]
    if not (await call("send_webhook", date="2026-12-28", summary=summary))["sent"]:
        raise ValueError("webhook")
    metrics = await call("get_metrics")
    if tools != used or metrics["tool_calls_failed"] or metadata["meta"]["hours"] != 3:
        raise ValueError("tools")

    for template in sorted(resources):
        uri = template.format(run_id=run, stage="enriched", language="en")
        reply = await session.read_resource(AnyUrl(uri))
        result = json.loads(reply.contents[0].text)
        if template.endswith("/info"):
            if result["name"] != "horizon-mcp":
                raise ValueError(uri)
        elif not result["ok"] or not result["data"]:
            raise ValueError(uri)
    return dict(tools=sorted(used), resources=sorted(resources), runs=runs, stages=stages,
                limited=dict(count=limit["count"], returned=len(limit["items"]), truncated=limit["truncated"]),
                summary=summary)


async def main():
    params = StdioServerParameters(command=sys.executable, args=sys.argv[1:], env=dict(os.environ))
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        print(json.dumps(await exercise(session)))


if __name__ == "__main__":
    asyncio.run(main())
