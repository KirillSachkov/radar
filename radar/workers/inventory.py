"""Read the installed model schema and profile registry, never credentials."""
import hashlib
import json
from pathlib import Path

from src.models import AIProvider, Config, SOURCE_REGISTRY, WebhookConfig
from src.processing.profiles import ProfileRegistry


async def run(request):
    profiles = ProfileRegistry.load(Path("profiles"), "tech-news")
    schema = Config.model_json_schema()
    schema_hash = hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()
    outputs = WebhookConfig.model_json_schema()["properties"]["platform"]["enum"]
    return dict(sources=sorted(SOURCE_REGISTRY), profiles=sorted(profiles.ids),
                config=sorted(Config.model_fields), config_digest=schema_hash,
                outputs=outputs, providers=sorted(p.value for p in AIProvider))
