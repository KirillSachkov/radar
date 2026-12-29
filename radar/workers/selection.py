"""Merge a day and measure the analysis prompts Horizon would send. Calls no model."""
from pathlib import Path

from rich.console import Console
from src.ai.analyzer import ContentAnalyzer
from src.models import ContentItem
from src.processing.profiles import ProfileRegistry

from . import groups

PROFILE = "tech-news"


class Meter:
    def __init__(self):
        self.requests = self.ascii = self.other = 0

    async def complete(self, *, system, user, temperature=None):
        prompt = system + user
        plain = sum(char.isascii() for char in prompt)
        self.requests += 1
        self.ascii += plain
        self.other += len(prompt) - plain
        return '{"score": 0, "reason": "", "summary": "", "tags": []}'


async def run(request):
    grouped = await groups.run(request)
    meter = Meter()
    analyzer = ContentAnalyzer(meter, ProfileRegistry.load(Path("profiles"), PROFILE), Console(quiet=True))
    items = [ContentItem.model_validate(dict(g["item"], profile=PROFILE)) for g in grouped if "item" in g]
    if items:
        await analyzer.analyze_batch(items)
    return dict(groups=grouped, requests=meter.requests, ascii=meter.ascii, other=meter.other)
