"""Conservative bilingual patterns for offline extraction, independent of source URLs."""
import re

ACTIONS = {
    "correction": r"исправление|уточнение|поправка|correction|опровержение|retraction",
    "denial": r"не откр\w* доступ|доступ не открыт|not available|не выш\w*|not released",
    "promise": r"обеща\w*|планиру\w*|откро\w* доступ|will (?:open|release)|planned",
    "recovery": r"снова работает|устран[её]н\w*|восстанов\w*|работа возобновлена|recovered|restored|back online",
    "outage": r"сбой|недоступ\w*|не работает|outage|down",
    "access": r"откр\w* доступ|доступ открыт\w*|доступ(?:ен|на|но|ны)|available|opened access",
    "release": r"выш\w*|выпуст\w*|релиз\w*|released?",
}
VERSION = re.compile(r"\b(?:v|(?=\d+\.))(\d+(?:\.\d+)*(?:-[\w.-]+)?)\b", re.I)
SCOPE = re.compile(r"\b(?:в|для|in|for) ([\w-]+)\b", re.I)
NAME = re.compile(r"\b[A-ZА-ЯЁ][\w-]*(?:/[\w-]+)?\b")


def facts(row):
    subject = version = ""
    title = row["title"]
    if row.get("time_kind") == "chart":
        subject = title or row["external_id"]
        yield dict(subject=subject.casefold(), version="", action="discovery", scope="", summary=subject)
        return
    metadata = row.get("metadata") or {}
    if row.get("source_type") == "github" and metadata.get("repo") and metadata.get("tag"):
        subject = metadata["repo"].casefold()
        version = metadata["tag"].removeprefix("v")
        yield dict(subject=subject, version=version, scope="", action="release",
                   summary=title or subject, github=True)
        title = None
    for line in (title, row["text"]):
        if not isinstance(line, str):
            continue
        for clause in re.split(r"(?:[,!?;\n]+|\.(?=\s|$)|\s+(?:и|and)\s+)", line.strip()):
            for action, pattern in ACTIONS.items():
                match = re.search(rf"\b(?:{pattern})\b", clause, re.I)
                if match:
                    break
            else:
                continue
            remaining = clause[:match.start()] + " " + clause[match.end():]
            scope = SCOPE.search(remaining)
            name = next((token for token in NAME.finditer(SCOPE.sub("", remaining))
                         if len(token[0]) > 1 and token[0].lower() not in ("версия", "релиз", "сбой")), None)
            if name and name[0].casefold() != subject:
                subject, version = name[0].casefold(), ""
            tag = VERSION.search(remaining)
            if tag:
                version = tag[1]
            yield dict(subject=subject, version=version, scope=scope[1].casefold() if scope else "",
                       action=action, summary=clause.strip())


def extract(row):
    parsed, seen = [], set()
    for fact in facts(row):
        key = fact["subject"], fact["version"], fact["action"], fact["scope"]
        if key not in seen or fact["action"] == "correction":
            parsed.append(fact)
            seen.add(key)
    if parsed:
        return parsed
    text = " ".join(dict.fromkeys(value.strip() for value in (row["title"], row["text"])
                                   if isinstance(value, str) and value.strip()))
    if text:
        return [dict(subject="", version="", scope="", action="report", summary=text)]
    return []
