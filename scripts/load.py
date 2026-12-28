"""Reproduce the offline acceptance run inside a single Linux cgroup."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radar.horizon import BUILD, ROOT, PIN, verify_build


def main():
    parser = argparse.ArgumentParser(description="Сутки нагрузки Radar в Docker")
    parser.add_argument("--realtime", action="store_true", help="Выдерживать интервалы в реальном времени")
    args = parser.parse_args()
    verify_build()
    name = "radar-load-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / "upstream"
        source.mkdir()
        data = subprocess.check_output(["git", "-C", BUILD, "archive", PIN["commit"]])
        subprocess.run(["tar", "-xf", "-", "-C", source], input=data, check=True)
        shutil.copy(ROOT / "radar/horizon.json", root / "manifest.json")
        shutil.copy(ROOT / "scripts/Horizon.Dockerfile", root / "Dockerfile")
        files = subprocess.check_output(["git", "-C", ROOT, "ls-files", "-z", "--", "radar"])
        for path in files.decode().split("\0"):
            if not path or (ROOT / path).suffix not in (".py", ".sql", ".json"):
                continue
            target = root / "offline" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, target)
        try:
            subprocess.run(["docker", "build", "--build-arg", "SHA=" + PIN["commit"],
                            "-t", name, root], check=True)
            subprocess.run(["docker", "run", "--rm", "--name", name, "--cpus=2",
                            "--memory=4g", "--memory-swap=4g", "--network=none",
                            "--cap-drop=ALL", "--security-opt=no-new-privileges",
                            "--workdir=/offline", name, "python", "-m", "radar.load",
                            *(["--realtime"] if args.realtime else [])], check=True)
        finally:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            subprocess.run(["docker", "image", "rm", name], capture_output=True)


if __name__ == "__main__":
    main()
