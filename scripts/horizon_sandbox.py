"""Build only from a named git object, no project checkout, credentials or host mounts."""
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import uuid

from radar.horizon import ROOT
from radar.updates import inspect_source


def sandbox(checkout, revision):
    sha = revision["commit"]
    with TemporaryDirectory() as folder:
        root = Path(folder)
        source = root / "upstream"
        source.mkdir()
        # Reject symlinks, submodules and special files before exporting the archive.
        git = ["git", "-C", checkout]
        tree = subprocess.check_output(git + ["ls-tree", "-r", sha], text=True)
        if any(line[:6] not in ("100644", "100755") for line in tree.splitlines()):
            raise ValueError("Особый объект в исходниках Horizon")
        archive = subprocess.check_output(git + ["archive", sha])
        subprocess.run(["tar", "-xf", "-", "-C", source], input=archive, check=True)
        pin = inspect_source(source, revision)
        shutil.copy(ROOT / "scripts/Horizon.Dockerfile", root / "Dockerfile")
        files = subprocess.check_output(["git", "-C", ROOT, "ls-files", "-z", "--",
                                         "radar", "tests", "examples", "docs/horizon-evidence.md"])
        for name in files.decode().split("\0"):
            path = ROOT / name
            if path.suffix not in {".py", ".sql", ".json", ".xml", ".md"} or path.is_symlink():
                continue
            target = root / "offline" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        for target in ("manifest.json", "offline/radar/horizon.json"):
            (root / target).write_text(json.dumps(pin))
        name = "radar-horizon-" + uuid.uuid4().hex

        def run(*cmd, cwd="/offline"):
            return subprocess.run([
                "docker", "run", "--rm", "--name", name, "--network=none", "--read-only",
                "--tmpfs", "/tmp:rw,size=256m", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--memory=1g", "--pids-limit=128", "--workdir", cwd, name, *cmd,
            ], capture_output=True, text=True, timeout=600)

        try:
            subprocess.run(["docker", "build", "--build-arg", f"SHA={sha}", "-t", name, root],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600, check=True)
            upstream = run(".venv/bin/python", "-m", "pytest", "-p", "no:cacheprovider", cwd="/work/" + sha)
            proof = run("python", "-m", "radar.qualification")
            tests = run("python", "-m", "unittest", "tests.test_native", "tests.test_sources",
                        "tests.test_editor", "tests.test_models", "tests.test_outputs", "tests.test_horizon",
                        "tests.test_horizon_update.Updates.test_inventory_and_next_release_modes")
            result = json.loads(proof.stdout) if proof.returncode == 0 else {}
            result.update(upstream=upstream.returncode == 0, tests=tests.returncode == 0)
            for check in (upstream, proof, tests):
                if check.returncode:
                    print("Ошибка проверки", check.args[-1], check.returncode)
                    if check == tests:
                        import re
                        result["failures"] = re.findall(r"^(?:FAIL|ERROR): (test_[A-Za-z0-9_]+)",
                                                          tests.stderr, re.M)
            return pin, result
        finally:
            for args in (["rm", "-f"], ["image", "rm"]):
                subprocess.run(["docker", *args, name], capture_output=True)
