"""Release metadata and offline comparison. Never import an upstream package here."""
from hashlib import sha256
import re
from pathlib import Path

UPSTREAM = "https://github.com/Thysrael/Horizon"
MIT = "65cf34e685cb1dd4e18e44502d476240a028d42e295b48ffdc601968ca3ce033"


def discover(base, tag, tags, history):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("Недопустимый тег релиза")
    for old in [base, *history]:
        if (old["tag"] in (base["tag"], tag) and tags.get(old["tag"]) != old["commit"]):
            raise ValueError("Перенос или удаление тега Horizon")
    sha = tags.get(tag, "")
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Нет полной ревизии для тега")
    if sha in {p["commit"] for p in (base, *history)}:
        return None
    return dict(url=UPSTREAM, tag=tag, commit=sha)


def inspect_source(source, pin):
    if (pin["url"] != UPSTREAM or not re.fullmatch(r"v\d+\.\d+\.\d+", pin["tag"])
            or not re.fullmatch("[a-f0-9]{40}", pin["commit"])):
        raise ValueError("Недопустимый источник, тег или SHA")
    project = (source / "pyproject.toml").read_text()
    lock = (source / "uv.lock").read_bytes()
    if (not re.search(r'^version = "' + re.escape(pin["tag"][1:]) + '"$', project, re.M)
            or not lock.startswith(b"version = 1\n") or b"[[package]]" not in lock):
        raise ValueError("Версия или формат зависимостей изменились")
    if (sha256((source / "LICENSE").read_bytes()).hexdigest() != MIT
            or not re.search(r'^license = "MIT"$', project, re.M)):
        raise ValueError("Изменились условия или уведомление о лицензии Horizon")
    digest = sha256(lock).hexdigest()
    if pin.get("lock", digest) != digest:
        raise ValueError("Изменился закреплённый uv.lock")
    return dict(pin, lock=digest)


def compare(base, candidate, before, after):
    """Fail closed on changed evidence, including missing targets, IDs or stages."""
    diff = {k: {"before": before.get(k), "after": after.get(k)}
            for k in sorted(before.keys() | after.keys()) if before.get(k) != after.get(k)}
    blocked = set(diff) - {"next_modes"}
    for record in (before, after):
        for key in ("inventory", "sources", "editor", "inputs"):
            if not record.get(key):
                blocked.add(key)
        for key, expected in (("schema", 1), ("tests", True), ("upstream", True), ("delivery", 0)):
            if record.get(key) != expected:
                blocked.add(key)
        if not all(record.get("next_modes", {}).values()):
            blocked.add("next_modes")
    return dict(base=base, candidate=candidate, blocked=sorted(blocked), diff=diff,
                baseline=before, candidate_result=after, next_modes=after.get("next_modes", {}),
                changes=f"{UPSTREAM}/compare/{base['commit']}...{candidate['commit']}")


def propose(folder, report):
    """Local idempotent outbox. The remote equivalent is one branch per full SHA."""
    import fcntl
    import json
    from tempfile import NamedTemporaryFile

    candidate = report["candidate"]
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        for old in [report["base"], *(json.loads(path.read_text())["candidate"]
                                      for path in folder.glob("*.json"))]:
            if old["tag"] == candidate["tag"] and old["commit"] != candidate["commit"]:
                raise ValueError("Тег Horizon перенесён")
        path = folder / (candidate["commit"] + ".json")
        if path.exists() or candidate["commit"] == report["base"]["commit"]:
            return False
        with NamedTemporaryFile(dir=folder, mode="w", delete=False) as out:
            json.dump(report, out, ensure_ascii=False, indent=2)
        Path(out.name).replace(path)
        return True


def _change(transition):
    import fcntl
    import json
    from tempfile import NamedTemporaryFile
    from .horizon import BUILDS, PIN, verify_build

    path = BUILDS / "active.json"
    with (BUILDS / ".switch.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        state = json.loads(path.read_text()) if path.exists() else {"active": PIN}
        target = transition(state)
        verify_build(target["active"])
        with NamedTemporaryFile(mode="w", dir=BUILDS, delete=False) as out:
            json.dump(target, out)
        Path(out.name).replace(path)
        return target


def initialize():
    return _change(lambda state: state)


def activate(report):
    """Only the pin accepted into this checkout, with a matching clean comparison."""
    from .horizon import PIN

    def change(state):
        before, after = report.get("baseline"), report.get("candidate_result")
        if not isinstance(before, dict) or not isinstance(after, dict):
            raise ValueError("Нужны результаты обеих сборок")
        expected = compare(state["active"], PIN, before, after)
        if expected["blocked"] or expected["diff"] or any(report.get(k) != v for k, v in expected.items()):
            raise ValueError("Нет успешного сравнения для этой пары сборок")
        return {"active": PIN, "previous": state["active"]}

    return _change(change)


def rollback():
    return _change(lambda state: {"active": state["previous"]})


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("initialize")
    actions.add_parser("activate").add_argument("report", type=Path)
    actions.add_parser("rollback")
    args = parser.parse_args()
    if args.action == "activate":
        result = activate(json.loads(args.report.read_text()))
    elif args.action == "rollback":
        result = rollback()
    else:
        result = initialize()
    print(json.dumps(result, indent=2))
