"""Offline repository checks. Run with standard Python 3.10+."""
import ast
import json
import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
errors = []


def check(ok, message):
    if not ok:
        errors.append(message)


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


docs = [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]
for doc in docs:
    body = doc.read_text(encoding="utf-8")
    check(body.startswith("# "), f"Missing title in {doc}")
    for href in re.findall(r"\]\(([^)]+)\)", body):
        if href.startswith(("https://", "http://", "#")):
            continue
        target = (doc.parent / unquote(href.split("#")[0])).resolve()
        check(target.is_relative_to(ROOT) and target.exists(), f"{doc.name}: broken link {href}")
    for example in re.findall(r"```json\n(.*?)\n```", body, re.S):
        json.loads(example)

for file in (ROOT / "scripts").glob("*.py"):
    ast.parse(file.read_text(), filename=str(file))

pins = json.loads(read("docs/research/upstream.json"))
for name in ("skills", "horizon"):
    check(re.fullmatch("[a-f0-9]{40}", pins[name]["commit"]), f"Invalid {name} revision")
for key in ("tag", "commit"):
    check(pins["horizon"][key] in read("docs/research/horizon.md"), f"Audit {key} mismatch")
locked = set(json.loads(read(".agents/skills.lock.json"))["skills"])
files = {p.parent.name for p in (ROOT / ".agents/skills").glob("*/SKILL.md")}
check(locked == files, f"Skill inventory mismatch: {sorted(locked ^ files)}")
check((ROOT / ".claude/skills").resolve() == (ROOT / ".agents/skills").resolve(), "Broken skills link")
# Snapshot of the required pack. CI has no access to the private skill library.
dev = {
    "code-review", "codebase-design", "diagnosing-bugs", "domain-modeling",
    "grill-with-docs", "grilling", "implement", "implement-spec",
    "improve-codebase-architecture", "owner-gate", "pipeline", "pr",
    "prototype", "research", "retro", "setup-project",
    "tdd", "to-spec", "to-tickets", "verify-app",
    "wayfinder",
}
check(dev <= files, f"Missing dev skills: {sorted(dev - files)}")
# Previously installed Matt Pocock skills outside dev.
additional = {
    "ask-matt", "claude-handoff", "ea", "git-guardrails-claude-code",
    "grill-me", "handoff", "loop-me", "migrate-to-shoehorn",
    "perfect-docs", "scaffold-exercises", "setup-matt-pocock-skills", "setup-ts-deep-modules",
    "software-factory", "teach", "to-questionnaire", "triage",
    "wait-what", "wizard", "writing-beats", "writing-fragments",
    "writing-shape",
}
check(additional <= files, f"Missing existing skills: {sorted(additional - files)}")
gate = json.loads(read("docs/agents/pipeline.json"))
check(gate.get("checks") == ["project-check"] and gate.get("base") == "main",
      "Expected project-check on main")
check("  project-check:" in read(".github/workflows/check.yml"), "Missing project-check job")
check((ROOT / ".agents/skills/pipeline/land.py").is_file(), "Missing merge gate")

requirements = re.findall(r"^\| (R\d+) \|", read("SPEC.md"), re.M)
plan = read("docs/verification.md").split("## Как измерить")[0]
covered = set(re.findall(r"R\d+", plan))
for start, stop in re.findall(r"R(\d+)–R(\d+)", plan):
    covered.update(f"R{i:02}" for i in range(int(start), int(stop)+1))
check(len(requirements) == len(set(requirements)) and requirements and set(requirements) == covered,
      f"Requirements and acceptance plan differ: {set(requirements) ^ covered}")

channels = read("docs/research/channels.md")
handles = []
for row in channels.splitlines():
    if not row.startswith("| ["):
        continue
    parts = re.findall(r"https://t.me/([a-zA-Z0-9_]+)(/\d+)?\)", row)
    check(len(parts) == 2 and parts[0][0].lower() == parts[1][0].lower()
          and not parts[0][1] and parts[1][1], f"Channel and evidence differ: {row}")
    handles.append(parts[0][0].lower())
check(len(handles) == len(set(handles)) and len(handles) >= 45, "Duplicate or missing public channels")
if errors:
    raise SystemExit("\n".join(errors))
print(f"OK: {len(docs)} documents, {len(files)} local skills, {len(requirements)} scenarios, "
      f"{len(handles)} public channels")
