"""Offline behavior probe. Run in an isolated checkout of Horizon, see the audit."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from pydantic import HttpUrl
from src.mcp.service import HorizonPipelineService
from src.models import TelegramConfig, TelegramChannelConfig
from src.processing.deduplication import merge_cross_source_duplicates as merge
from src.scrapers.telegram import TelegramScraper


async def probe():
    channel = TelegramChannelConfig(channel="sample")
    config = TelegramConfig(channels=[channel])
    html = "".join(
        f'<div class="tgme_widget_message" data-post="sample/{i}">'
        '<time datetime="2026-12-26T14:00:00Z"></time>'
        f'<div class="tgme_widget_message_text js-message_text">{title}'
        '<a href="https://example.org/author">Footer</a></div></div>'
        for i, title in enumerate(["Release A", "Outage B", "Weekly roundup"], 1)
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, text=html)
    )) as client:
        scraper = TelegramScraper(config, client)
        items = (await scraper.fetch(datetime(2026, 12, 25, tzinfo=timezone.utc))).items
        expired = (await scraper.fetch(datetime(2026, 12, 27, tzinfo=timezone.utc))).items
    assert len(items) == len({x.id for x in items}) == 3 and not expired
    with TemporaryDirectory() as root:
        service = HorizonPipelineService(runs_root=Path(root))
        runs = []
        for i in range(2):
            run_id = service.run_store.create_run(f"smoke-{i}")
            service.run_store.save_items(run_id, "raw", [x.model_dump(mode="json") for x in merge(items)])
            runs.append(service.get_run_stage(run_id, "raw")["count"])
    distinct = [x.model_copy(update={"url": HttpUrl("https://example.org/" + str(i))})
                for i, x in enumerate(items)]
    result = dict(before=len(items), repeated_batches=runs, distinct=len(merge(distinct)),
                  same_batch_twice=len(merge(items + items)), expired=len(expired))
    print(json.dumps(result))
    assert result == dict(before=3, repeated_batches=[1, 1], distinct=3,
                          same_batch_twice=1, expired=0), "Review upstream behavior and update the audit"


if __name__ == "__main__":
    asyncio.run(probe())
