"""The pinned Horizon stages see copies and a synchronous channel, never API keys."""
from collections import defaultdict
from dataclasses import replace
import json
from pathlib import Path
import re
import socket
import unicodedata
from tempfile import TemporaryDirectory

from pydantic import ValidationError
from . import groups
from rich.console import Console
from src.ai.analyzer import ContentAnalyzer
from src.ai.enricher import ContentEnricher
from src.ai.utils import parse_json_response
from src.ai.summarizer import DailySummarizer
from src.ai.errors import AIProviderUnavailableError
from src.models import Config, ContentBlock, ContentItem
from src.processing import deduplication
from src.processing.filtering import score_of
from src.processing.profiles import LoadedProfile, ProfileDefinition, ProfileRegistry
from src.processing.selection import DigestSelector
from src.processing.tools import ToolRegistry, ToolResult


# Match proposal language in individual generated fields. Source URLs, internal
# names and adjacent JSON fields must never combine into a recommendation.
_MEDIUM = (r"(?:видео(?:ролик|обзор|урок|разбор|клип|инструкци|гид|гайд|выпуск|блог)\w*|видео|"
           r"ролик\w*|шортс\w*|рилс\w*|клип\w*|videos?|vlogs?|reels?|shorts|clips?)")
_PLATFORM = r"(?:youtube|юту[бп]\w*|тикток\w*|tiktok|tik tok)"
_DIRECT = (r"(?:сними(?:те)?|снимем|запиш(?:и(?:те)?|ем)|созда(?:й(?:те)?|дим)|"
           r"(?:сдела|смонтиру|опублику)(?:й(?:те)?|ем)|"
           r"(?:подготов|выпуст|запил|вылож|посвят)(?:и(?:те)?|им)|подготовьте|let s do)")
_EN_VERB = r"(?:shoot|film|record|make|create|produce|publish|upload|put together)"
_CREATE = (r"(?:снять|записать|сделать|создать|смонтировать|опубликовать|"
           rf"(?:подготов|выпуст|запил|вылож|посвят)ить|{_EN_VERB}|"
           r"(?:shoot|film|record|mak|creat|produc|publish|upload)ing)")
_IDEA = r"(?:иде[яюи]|тем[ау]|сценарий|замысел|ideas?|pitch|script|concept|topic)"
_GAP = r"(?: (?!пост[ауе]?\b|стать[юия]\b|post\b|article\b)\w+){0,6} "
_TARGET = rf"{_GAP}(?:видео\w*|{_MEDIUM}|{_PLATFORM})\b"
_INSTRUCTION = re.compile(
    rf"\b(?:{_DIRECT}|как насчет|how about|what about){_TARGET}"
    rf"|\b(?:покаж|расскаж)(?:и|ите|ем) (?:в|на){_TARGET}", re.IGNORECASE)
# A bare English verb can start a command after a comma. Keep coordinated
# verbs ("edit, record and upload") under the same capability.
_CLAUSE = re.compile(
    r"[:–—]|\s-\s|,(?=\s*(?:можно|давайте|предлагаю|мы|we|i|you|let|show|explain)\b)"
    rf"|,(?=\s*{_EN_VERB}\b(?!\s*(?:,|and\b|or\b)))", re.IGNORECASE)
_PITCH = re.compile(
    rf"\b(?:{_CREATE}|{_IDEA}){_TARGET}"
    rf"|\b(?:{_MEDIUM}|{_PLATFORM}) (?:{_IDEA}|стоит снять|стоит записать)\b"
    rf"|\b(?:обзор|разбор|сюжет|выпуск|гайд|review|tutorial|walkthrough) (?:для|for) {_PLATFORM}\b"
    rf"|\b(?:show|explain) (?:in|on){_TARGET}",
    re.IGNORECASE)
# "Можно" and "can now" alone can introduce a suggestion. Require a
# named subject or tool noun, preserving case only for candidate names.
_PRODUCT = r"(?:(?!(?:we|i|you|they|he|she)\b)(?-i:[A-ZА-ЯЁ])\w*|tool|app|приложении|редакторе|сервисе)"
_CAPABILITY = re.compile(
    r"\b(?:позволяет|умеет|научил\w*|функция|возможность|lets|allows?|enables?|users can|ability|"
    rf"в {_PRODUCT} (?:теперь )?можно|{_PRODUCT} can now)(?: \w+){{0,3}} $", re.IGNORECASE)


def video_pitch(value):
    if isinstance(value, dict):
        return any(video_pitch(v) for v in value.values())
    if isinstance(value, list):
        return any(video_pitch(v) for v in value)
    if not isinstance(value, str):
        return False
    text = unicodedata.normalize("NFKC", value).replace("ё", "е").replace("Ё", "Е")
    text = re.sub(r"[\u200b-\u200f\ufeff*_]", "", text)
    for sentence in re.split(r"[.!?;]", text):
        # Check commands independently even if an earlier verb takes the
        # same video as its object. A suggestion can also span punctuation.
        words = " ".join(re.findall(r"\w+", sentence))
        if _INSTRUCTION.search(words):
            return True
        parts = _CLAUSE.split(sentence)
        candidates = [words]
        if len(parts) > 1:
            candidates.extend(" ".join(re.findall(r"\w+", part)) for part in parts)
        for words in candidates:
            for match in _PITCH.finditer(words):
                if not _CAPABILITY.search(words[:match.start()]):
                    return True
    return False


class Client:
    def __init__(self, sock, stream):
        self.sock, self.stream = sock, stream

    def start(self, key, stage, members=None):
        self.key = key
        self.stage = stage
        self.members = members or [key]
        self.history = []

    def ask(self, **fields):
        message = dict(id=self.key, profile=self.profile, members=self.members, **fields)
        self.sock.sendall((json.dumps(message) + "\n").encode())
        return json.loads(self.stream.readline())

    async def complete(self, *, system, user, temperature=None):
        reply = self.ask(system=system, user=user, temperature=temperature, stage=self.stage,
                         history=self.history)
        if reply["status"] != "ok":
            raise AIProviderUnavailableError(reply["status"])
        self.last = reply["value"]
        return self.last


class Tools(ToolRegistry):
    """Horizon validates block IDs and arguments. Only the broker can reach the web."""

    def __init__(self, client):
        super().__init__()
        self.client = client

    async def execute(self, request_id, block_id, tool, arguments, current_item=None):
        status = "ok"
        if tool == "history_search":
            with TemporaryDirectory() as folder:
                files = {}
                for index, edition in enumerate(self.client.ask(stage=tool)):
                    for lang, body in edition["markdown"].items():
                        name = f"horizon-{edition['at'][:10]}-{index}-{lang}.md"
                        (Path(folder) / name).write_text(body)
                        files[name] = edition["edition_id"]
                result = await ToolRegistry(Path(folder)).execute(
                    request_id, block_id, tool, arguments, current_item)
                self.client.history.extend(key for name, key in files.items()
                                           if any(name in r["text"] for r in result.results))
        else:
            reply = self.client.ask(stage=tool, query=arguments["query"])
            result = ToolResult(request_id, block_id, tool, reply["value"])
            status = reply["status"]
        self.log.append(dict(block=block_id, tool=tool, count=len(result.results), status=status))
        return result


async def run(request):
    with socket.socket(fileno=request["channel"]) as sock, sock.makefile("rb") as stream:
        grouped = await groups.run(request)
        result = await process(request, Client(sock, stream))
        result["groups"] = [{k: v for k, v in g.items() if k != "item"} for g in grouped]
        return result


def load_profiles(options):
    builtins = ProfileRegistry.load(Path("profiles"), "tech-news")
    profiles, settings = {}, {}
    for name, rules in options["profiles"].items():
        if name in builtins.ids:
            profile = builtins.get(name)
        else:
            definition = ProfileDefinition(
                id=name, name=rules["name"], match="inline", analysis="inline",
                display_names=rules.get("display_names", {}), content=rules.get("content", {}),
                enrichment=dict(prompt="inline", blocks=rules["blocks"]))
            profile = LoadedProfile(definition, rules["match"], rules["analysis"], rules["enrichment"])
        if rules.get("interests"):
            prompt = profile.analysis_prompt + "\nInterests: " + ", ".join(rules["interests"])
            profile = replace(profile, analysis_prompt=prompt)
        profiles[name] = profile
        settings[name] = {k: rules[k] for k in ("topic_dedup", "threshold") if k in rules}
    default = options.get("default_profile", next(iter(profiles)))
    return ProfileRegistry(profiles, default), settings


async def process(request, client):
    options = request["config"]
    registry, settings = load_profiles(options)
    config = Config(ai={"provider": "openai", "model": "broker", "api_key_env": ""}, sources={},
                    digest=options.get("digest", {}), processing={"profile_settings": settings})
    registry.validate_config(config)
    languages = options.get("languages", ["ru"])
    summary = DailySummarizer(registry.names, registry.digest_order(config.digest))
    tools = Tools(client)
    enricher = ContentEnricher(client, registry, languages, tools=tools)
    analyzer = ContentAnalyzer(client, registry)
    selector = DigestSelector(config, Console(), {}, lambda: analyzer)
    decisions = {}
    selected = []
    for key, job in request["jobs"].items():
        row = job["row"]
        try:
            item = ContentItem(
                id=key, profile=job["allowed"] if job["profile"] == "auto" else job["profile"],
                source_type=row.get("source_type", "rss"),
                title=row["title"] or row["fact"], url=job["source_url"],
                content=row["text"], comments=row.get("comments", []), metadata=row.get("metadata", {}),
                author=row.get("author"), published_at=row["published_at"] or job["change"]["first_seen_at"],
                fetched_at=job["change"]["first_seen_at"])
        except ValidationError:
            decisions[key] = dict(status="rejected", stage="evidence", reason="invalid_source")
            continue
        client.start(key, "classification")
        client.profile = job["profile"]
        try:
            if job["profile"] == "auto":
                await analyzer.classifier.resolve(item)
            if item.processing:
                client.profile = item.processing.classification.profile
            client.stage = "analysis"
            await analyzer.analyze_batch([item])
        except AIProviderUnavailableError as exc:
            decisions[key] = dict(status="pending", stage=client.stage, reason=str(exc), score=None)
            continue
        classification = item.processing.classification
        result = dict(item.processing.analysis.model_dump(), profile=classification.profile,
                      classification=classification.model_dump())
        if video_pitch(result):
            decisions[key] = dict(status="rejected", stage="analysis", reason="outside_scope")
            continue
        if result["score"] is None:
            result.update(status="pending", stage="analysis", reason="invalid_analysis")
            decisions[key] = result
            continue
        passed = selector.passes_profile_filter(item)
        decisions[key] = dict(result, status="selected" if passed else "rejected",
                              stage="analysis" if passed else "threshold")
        if passed:
            selected.append(item)
    selected = await balance(selected, decisions, client, analyzer, selector)
    enriched = []
    for item in selected:
        decision = decisions[item.id]
        client.start(item.id, "enrichment", decision.get("members"))
        client.profile = decision["profile"]
        tools.log = decision["tools"] = []
        try:
            batch = await enricher.enrich_batch([item])
        except AIProviderUnavailableError as exc:
            decision.update(status="pending", stage=client.stage, reason=str(exc))
            continue
        if batch.failed_count:
            decision.update(status="pending", stage=client.stage, reason="invalid_artifact")
            continue
        if any(video_pitch(artifact.title) or any(
                video_pitch(block.title) or video_pitch(block.content) for block in artifact.blocks)
                for artifact in item.processing.artifacts.values()):
            decision.update(status="rejected", stage="enrichment", reason="outside_scope", summary="", tags=[])
            continue
        if not request["jobs"][item.id]["row"]["published_at"]:
            # Horizon requires a date during analysis, but the renderer accepts a missing one.
            item.published_at = None
            for lang, artifact in item.processing.artifacts.items():
                note = "Дата публикации неизвестна" if lang == "ru" else "Publication date unknown"
                artifact.blocks.append(ContentBlock(id="date", title="Дата" if lang == "ru" else "Date",
                                                    content=note))
        enriched.append(item)
        configured = registry.get(decision["profile"]).definition.enrichment.blocks
        decision["incomplete"] = {}
        for lang, artifact in item.processing.artifacts.items():
            present = {b.id for b in artifact.blocks}
            missing = [b.id for b in configured if b.id not in present]
            missing.extend(t["block"] for t in tools.log if t["status"] != "ok")
            purpose = options["profiles"][decision["profile"]].get("purpose", "news")
            decision["purpose"] = purpose
            job = request["jobs"][item.id]
            if purpose == "tools":
                links = [u for u in job["row"]["links"] if isinstance(u, str) and u.startswith("https://")]
                url = links[0] if len(links) == 1 else job["source_url"] if item.source_type == "github" else None
                decision["tool_url"] = url
                if url:
                    artifact.blocks.append(ContentBlock(id="tool-link", title="Ссылка" if lang == "ru" else "Link",
                                                        content=url))
                else:
                    missing.append("tool-link")
            if purpose == "telegram":
                primary = next(i for i in job["change"]["evidence"] if i["version_id"] == job["version_id"])
                decision["fact"] = primary["fact"]["summary"]
                artifact.blocks.append(ContentBlock(id="fact", title="Факт" if lang == "ru" else "Fact",
                                                    content=decision["fact"]))
                artifact.blocks.append(ContentBlock(id="audience", title="Отклик" if lang == "ru" else "Audience",
                    content="Отклик в этом выпуске не рассчитан" if lang == "ru"
                    else "Audience response was not calculated for this edition"))
            decision["incomplete"][lang] = list(dict.fromkeys(missing))
            if missing:
                label = "Неполно" if lang == "ru" else "Incomplete"
                artifact.blocks.append(ContentBlock(id="radar-warning", title=label,
                                                     content=", ".join(decision["incomplete"][lang])))
            if any(t["status"] != "ok" for t in tools.log):
                decision["urgent"] = False
        decision.update(artifacts=item.processing.model_dump(mode="json")["artifacts"], cards={})
    result = dict(decisions=decisions, assessment_ids=[], markdown={}, overview={})
    for language in languages:
        date = request["at"][:10]
        count = len(decisions)
        result["markdown"][language] = await summary.generate_summary(enriched, date, count, language)
        result["overview"][language] = summary.generate_webhook_overview(enriched, date, count, language)
        view = summary.build_view(enriched, language)
        result["assessment_ids"] = []
        for group in view.groups:
            for v in group.items:
                result["assessment_ids"].append(v.item.id)
                decision = decisions[v.item.id]
                decision.setdefault("presentation", {})[language] = dict(profile=group.name, anchor=v.anchor_id)
                decision["cards"][language] = summary.generate_webhook_item(
                    v.item, language, v.global_index, len(enriched))
    return result


async def balance(selected, decisions, client, analyzer, selector):
    groups = defaultdict(list)
    for item in sorted(selected, key=score_of, reverse=True):
        groups[item.processing.classification.profile].append(item)
    for profile, items in groups.items():
        settings = selector.config.processing.profile_settings[profile]
        if not settings.topic_dedup or len(items) < 2:
            continue
        client.start(items[0].id, "topic_dedup", [i.id for i in items])
        client.last = ""
        client.profile = profile
        try:
            await selector.merge_topic_duplicates(items, log=False)
            reply = parse_json_response(client.last)
            if not isinstance(reply, dict) or not isinstance(reply.get("duplicates"), list):
                raise AIProviderUnavailableError("invalid_groups")
        except AIProviderUnavailableError as exc:
            for item in items:
                decisions[item.id].update(status="pending", stage="topic_dedup", reason=str(exc))
            continue
        # Use the same transitive groups and stable score ordering as Horizon.
        for cluster in deduplication._topic_clusters(reply["duplicates"], len(items)):
            members = [items[i].id for i in cluster]
            primary = items[cluster[0]]
            for key in members[1:]:
                decisions[key].update(status="rejected", stage="topic_dedup", merged_into=primary.id)
            decision = decisions[primary.id]
            decision.update(members=members, initial_score=decision["score"], stage="reanalysis")
            client.start(primary.id, "reanalysis", members)
            try:
                await analyzer.analyze_batch([primary])
            except AIProviderUnavailableError as exc:
                decision.update(status="pending", score=None, reason=str(exc))
                continue
            analysis = primary.processing.analysis.model_dump()
            if video_pitch(analysis):
                decisions[primary.id] = dict(status="rejected", profile=profile, stage="reanalysis",
                                             reason="outside_scope")
                continue
            decision.update(analysis)
            if decision["score"] is None:
                decision.update(status="pending", reason="invalid_analysis")
            elif not selector.passes_profile_filter(primary):
                decision["status"] = "rejected"
    eligible = [i for i in selected if decisions[i.id]["status"] == "selected"]
    balanced = selector.balance(eligible, log=False)
    keep = {i.id for i in balanced.items}
    for item in eligible:
        if item.id not in keep:
            decisions[item.id].update(status="rejected", stage="quota", limits=balanced.group_limits)
    return balanced.items
