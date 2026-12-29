"""Reconstruct Horizon copies from authorized archived observations."""
from collections import defaultdict

from pydantic import ValidationError
from src.models import ContentItem, profile_route_key
from src.processing.deduplication import deduplication_url_key, merge_cross_source_duplicates
from src.scrapers.base import URL_IS_FALLBACK_KEY


async def run(request):
    items, skipped = [], []
    members = defaultdict(list)
    for row in request["observations"]:
        try:
            item = ContentItem(
                id=row.get("horizon_id", row["external_id"]), source_type=row.get("source_type", "rss"),
                title=row["title"], url=row["source_url"], content=row["text"], author=row.get("author"),
                published_at=row["published_at"] or row["observed_at"], fetched_at=row["observed_at"],
                comments=row.get("comments", []), metadata=row.get("metadata", {}), profile=row.get("profile"))
        except ValidationError:
            skipped.append(dict(observation_ids=[row["observation_id"]], reason="invalid_source"))
            continue
        items.append(item)
        key = (deduplication_url_key(str(item.url)), profile_route_key(item.profile))
        if item.metadata.get(URL_IS_FALLBACK_KEY):
            key = ("fallback", row["observation_id"])
        members[key].append(row["observation_id"])
    merged = merge_cross_source_duplicates(items)
    return [dict(observation_ids=ids, item=item.model_dump(mode="json"))
            for ids, item in zip(members.values(), merged, strict=True)] + skipped
