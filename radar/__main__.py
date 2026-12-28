"""Local administrator commands. No account or network is needed for replay."""
import argparse
import json
from pathlib import Path

from . import Archive
from .horizon import ROOT, groups, rss_packet


def demo(archive):
    source = "rss:demo"
    archive.grant("news", source)
    for n, (start, end) in enumerate([("09:00", "09:10"), ("09:05", "09:20")], 1):
        packet = rss_packet(
            source=source, run=f"demo-{n}", url="https://demo.invalid/rss",
            start=f"2026-12-28T{start}:00Z", end=f"2026-12-28T{end}:00Z",
            body=(ROOT / f"examples/feed-{n}.xml").read_text(encoding="utf-8"))
        archive.ingest(packet)


def main():
    parser = argparse.ArgumentParser(description="Архив Radar")
    parser.add_argument("command", choices=["demo", "report", "groups"])
    parser.add_argument("--db", type=Path, default=Path(".local/demo.sqlite"))
    parser.add_argument("--project", default="news")
    args = parser.parse_args()
    args.db.parent.mkdir(exist_ok=True, parents=True)
    with Archive(args.db) as archive:
        if args.command == "demo":
            demo(archive)
        observations = archive.observations(args.project)
        if args.command == "groups":
            result = groups(observations)
        else:
            result = {"reports": archive.reports(args.project), "observations": observations}
        print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
