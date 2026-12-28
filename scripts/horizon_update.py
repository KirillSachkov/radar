"""Public release checks. Only the dedicated publish step has a repository token."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radar.horizon import PIN, ROOT
from radar.updates import UPSTREAM, compare, discover, propose
from scripts.horizon_sandbox import sandbox

PREVIEW = "e33e6e48d65d14c0c9f7b4eceef12cc3df350d7d"
BRANCH = r"horizon/(v[0-9]+\.[0-9]+\.[0-9]+)-([a-f0-9]{40})"


def refs():
    lines = subprocess.check_output(["git", "ls-remote", UPSTREAM, "refs/tags/v*", "refs/heads/main"],
                                    timeout=60, text=True)
    names = {name: sha for sha, name in (line.split() for line in lines.splitlines())}
    return ({ref[10:]: names.get(ref + "^{}", sha) for ref, sha in names.items()
             if ref.startswith("refs/tags/") and not ref.endswith("^{}")}, names["refs/heads/main"])


def check(pin):
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(["git", "init", "-q", "--bare", folder], check=True)
        subprocess.run(["git", "-C", folder, "fetch", "-q", "--depth", "1", "--no-tags",
                        UPSTREAM, pin["commit"]], check=True, timeout=120)
        return sandbox(folder, pin)


def scan(folder, history, preview):
    tags, main = refs()
    if preview:
        candidate = dict(PIN, commit=PREVIEW)
    else:
        with urlopen("https://api.github.com/repos/Thysrael/Horizon/releases/latest", timeout=30) as reply:
            tag = json.load(reply)["tag_name"]
        known = [json.loads(p.read_text())["candidate"] for p in folder.glob("*.json")]
        if history:
            for name in history.read_text().splitlines():
                if match := re.fullmatch(BRANCH, name):
                    known.append(dict(tag=match[1], commit=match[2]))
        candidate = discover(PIN, tag, tags, known)
        if candidate is None:
            print("Предложение уже есть или релиз совпадает с текущей сборкой.")
            return
    base, before = check(PIN)
    pin, after = check(candidate)
    report = compare(base, pin, before, after)
    report["main_observed"] = main
    if preview:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "main-preview.txt").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        # Check again after building. Never propose a tag that moved during a run.
        discover(PIN, pin["tag"], refs()[0], [pin])
        propose(folder, report)
    print(json.dumps(dict(commit=pin["commit"], blocked=report["blocked"], next_modes=report["next_modes"])))


def publish(path):
    report = json.loads(path.read_text())
    pin = report["candidate"]
    branch = f"horizon/{pin['tag']}-{pin['commit']}"
    if not re.fullmatch(BRANCH, branch) or pin["url"] != UPSTREAM:
        raise ValueError("Недопустимая версия")
    repo = os.environ["GITHUB_REPOSITORY"]

    def api(endpoint, **payload):
        command = ["gh", "api", f"repos/{repo}/{endpoint}"]
        if payload:
            command += ["--input", "-"]
        raw = subprocess.check_output(command, input=json.dumps(payload) if payload else None, text=True)
        return json.loads(raw)

    if api(f"pulls?state=all&head={repo.split('/')[0]}:{branch}"):
        return
    # The PR contains evidence only. Its branch cannot select or execute the candidate.
    existing = api(f"git/matching-refs/heads/{branch}")
    if not existing:
        head = api("git/ref/heads/main")["object"]["sha"]
        api("git/refs", ref="refs/heads/" + branch, sha=head)
    filename = "horizon-proposals/" + pin["commit"] + ".json"
    if not existing or not api(f"compare/main...{branch}")["ahead_by"]:
        body = base64.b64encode(path.read_bytes() + b"\n").decode()
        subprocess.run(["gh", "api", "-X", "PUT", f"repos/{repo}/contents/{filename}", "--input", "-"],
                       input=json.dumps(dict(message="Сопоставить Horizon " + pin["tag"],
                                             content=body, branch=branch)), text=True, check=True,
                       stdout=subprocess.DEVNULL)
    verdict = "Переход заблокирован." if report["blocked"] else "Нужна приёмка владельца."
    result = api("pulls", head=branch, base="main", draft=True, title="Проверить Horizon " + pin["tag"],
                 body=f"{verdict} [Изменения Horizon]({UPSTREAM}/compare/{PIN['commit']}...{pin['commit']}). "
                      f"В `{filename}` есть фиксация версии, результаты прогонов и разница. "
                      f"Рабочая сборка не меняется. [Порядок приёмки](https://github.com/{repo}/blob/main/docs/horizon-update.md).")
    print(result["html_url"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", type=Path, default=ROOT / ".local/proposals")
    parser.add_argument("--history", type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--preview", action="store_true")
    actions.add_argument("--publish", type=Path)
    options = parser.parse_args()
    if options.publish:
        publish(options.publish)
    else:
        scan(options.folder, options.history, options.preview)
