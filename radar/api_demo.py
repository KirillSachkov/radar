"""One fixed input, two independent projects. No external API or delivery."""
import argparse
import json
from pathlib import Path

from .archive import Archive
from .editor import Editor
from .editor_demo import prepare


def main():
    parser = argparse.ArgumentParser(description="Два проекта на одном примере Radar")
    parser.add_argument("db", type=Path)
    args = parser.parse_args()
    if args.db.exists():
        parser.error("Нужен новый файл")
    at = "2026-03-01T01:00:00Z"
    profiles = json.loads((Path(__file__).resolve().parents[1] / "examples/editor.json").read_text())["profiles"]
    with Archive(args.db) as archive:
        models = prepare(archive, "news", at)
        archive.grant("desk", "demo:video")
        models.allow("desk", "demo:video", providers=[models.text[0].url])
        models.budgets(400000, {"news": 200000, "desk": 200000})
        for project, profile in (("news", "tech-news"), ("desk", "tools")):
            config = {"profiles": {profile: profiles[profile]}}
            result = Editor(archive, models, config).run(project, at=at)
            if not result["editions"]:
                parser.error(f"Нет выпуска для проекта {project}")


if __name__ == "__main__":
    main()
