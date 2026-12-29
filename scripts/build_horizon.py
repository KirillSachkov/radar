"""One isolated installation per pinned source tree, with its own frozen lock."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radar.horizon import BUILD, PIN, PYTHON, verify_build
from radar.updates import inspect_source


def git(*args):
    return subprocess.check_output(["git", "-C", BUILD, *args], text=True).strip()


def build():
    if not BUILD.exists():
        BUILD.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", "--branch", PIN["tag"],
                        "--", PIN["url"], BUILD], check=True)
    if (git("rev-parse", "HEAD") != PIN["commit"] or
            git("rev-parse", f"refs/tags/{PIN['tag']}^{{commit}}") != PIN["commit"] or
            git("remote", "get-url", "origin") != PIN["url"] or
            git("status", "--short", "--untracked-files=no")):
        raise SystemExit("Исходники Horizon отличаются от закреплённой версии")
    inspect_source(BUILD, PIN)
    refs = dict(line.split()[::-1] for line in git(
        "ls-remote", "origin", f"refs/tags/{PIN['tag']}", f"refs/tags/{PIN['tag']}^{{}}").splitlines())
    tag = "refs/tags/" + PIN["tag"]
    if refs.get(tag + "^{}", refs.get(tag)) != PIN["commit"]:
        raise SystemExit("Тег Horizon перенесён или удалён")
    if (BUILD / ".venv/radar-build.json").is_file():
        return verify_build()
    subprocess.run(["uv", "sync", "--locked", "--no-editable", "--no-dev", "--python", "3.12.12"],
                   cwd=BUILD, check=True)
    version = subprocess.check_output([PYTHON, "-I", "-c", "import src; print(src.__version__)"],
                                      text=True).strip()
    if version != PIN["tag"].removeprefix("v"):
        raise SystemExit("Некорректная версия установленного Horizon")
    manifest = {
        "commit": PIN["commit"], "tag": PIN["tag"],
        "lock": hashlib.sha256((BUILD / "uv.lock").read_bytes()).hexdigest(),
        "uv": subprocess.check_output(["uv", "--version"], text=True).strip(),
        "python": subprocess.check_output([PYTHON, "--version"], text=True).strip(),
    }
    (BUILD / ".venv/radar-build.json").write_text(json.dumps(manifest, indent=2))
    return verify_build()


if __name__ == "__main__":
    print(json.dumps(build(), indent=2))
