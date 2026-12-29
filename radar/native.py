"""Offline administrator probes of the unmodified Horizon console scripts."""
import json
from pathlib import Path
import subprocess
import tempfile

from .horizon import BUILDS, job, selected, verify_build


def command(name, *args):
    wrapper = Path(__file__).with_name("workers") / "native.py"
    python = BUILDS / selected()["commit"] / ".venv/bin/python"
    return [python, "-I", "-B", wrapper, python.with_name(name), *args]


def environment(root):
    return dict(HOME=str(root), HORIZON_PATH=str(root), HORIZON_OFFLINE="1",
                PYTHON_DOTENV_DISABLED="1", FIXTURE_KEY="demo", HOOK="https://hook.invalid/send")


def configure(root, *, notify=False):
    data = root / "data"
    data.mkdir(exist_ok=True)
    config = dict(ai=dict(provider="openai", model="demo", base_url="https://model.invalid/v1",
                          api_key_env="FIXTURE_KEY", languages=["en"], throttle_sec=0),
                  processing=dict(default_profile="tech-news",
                                  profile_settings={"tech-news": dict(topic_dedup=False, threshold=7)}),
                  collection=dict(time_window_hours=4),
                  sources=dict(hackernews=dict(enabled=False),
                               rss=[dict(name="Atlas", url="https://feed.invalid/rss", profile="tech-news")]),
                  webhook=dict(enabled=notify, url_env="HOOK"), wechat=dict(enabled=notify))
    path = data / "config.json"
    path.write_text(json.dumps(config))
    return path


@job()
def probe_cli():
    build = verify_build(selected())
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)

        def execute(name, *args, answers=""):
            result = subprocess.run(command(name, *args), cwd=root, env=environment(root),
                                    input=answers, capture_output=True, text=True, timeout=60)
            if result.returncode:
                raise RuntimeError(result.stderr + result.stdout)
            return result.stderr + result.stdout

        execute("horizon-wizard", "-d", "wizard", answers="openai\ndemo\n\nNO_KEY\nen\nAtlas\n\n")
        profile = json.loads((root / "wizard/config.json").read_text())["processing"]["default_profile"]
        config = configure(root)
        log = execute("horizon", "-d", "output", "--config", config, "--hours", "3", "--log-level", "INFO")
        markdown = next((root / "output").rglob("*.md")).read_text()
        configure(root, notify=True)
        (root / "data/wechat_session.json").write_text('{"bot_token":"fixture"}')
        execute("horizon-webhook")
        execute("horizon-wechat", "test")
        return dict(build=build, profile=profile, markdown=markdown, log=log,
                    recipients=(root / "recipients").read_text().splitlines())


@job()
def probe_mcp():
    build = verify_build(selected())
    client = Path(__file__).with_name("workers") / "mcp_probe.py"
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        configure(root, notify=True)
        server = command("horizon-mcp")
        args = [*server[:3], client, *server[1:]]
        result = subprocess.run(args, cwd=root, env=environment(root), capture_output=True,
                                text=True, timeout=90)
        if result.returncode:
            raise RuntimeError(result.stderr)
        return dict(json.loads(result.stdout), build=build,
                    recipients=(root / "recipients").read_text().splitlines())


if __name__ == "__main__":
    with job():
        print(json.dumps(dict(cli=probe_cli(), mcp=probe_mcp()), ensure_ascii=False, indent=2))
