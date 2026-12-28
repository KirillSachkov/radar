"""Read only public synthetic inputs inside a throwaway installation."""
import json

from . import Archive
from .archive import digest
from .editor import Editor
from .editor_demo import prepare
from .horizon import ROOT, call
from .sources import collect


AT = "2026-12-28T10:00:00Z"


def replay(name, config, fixtures):
    return collect(source=name, run="fixture", start="2026-12-27T00:00:00Z",
                   end="2026-12-28T00:00:00Z", config=config, fixtures=fixtures)


def next_modes(inventory):
    modes = {}
    if "mastodon" in inventory["sources"]:
        post = dict(id="42", url="https://social.example/@test/42", content="<p>Atlas</p>",
                    account={"acct": "test"}, created_at="2026-12-27T09:00:00Z")
        for mode, target in [("accounts", {"acct": "test"}), ("hashtags", {"tag": "atlas"})]:
            config = dict(kind="mastodon", allow_collect=True, allow_store=True,
                          settings={"enabled": True, "default_instance": "social.example", mode: [target]})
            fixtures = [{"json": {"id": "1"}}] if mode == "accounts" else []
            packet = replay(mode, config, [*fixtures, {"json": [post]}])
            items = packet["items"]
            modes[mode] = (len(items) == 1 and items[0]["source_url"] == post["url"]
                           and items[0]["metadata"].get("hashtag") == target.get("tag")
                           and replay(mode, config, [{"status_code": 403}])["status"] == "blocked")
    if "science-news" in inventory["profiles"]:
        with Archive(":memory:") as archive:
            models = prepare(archive, "news", AT)
            cfg = {"profiles": {"science-news": {"threshold": 9}}}
            result, = Editor(archive, models, cfg).run("news", at=AT)["assessments"]
            modes["science-news"] = result["score"] == 8 and result["stage"] == "threshold"
    return modes


def snapshot(targets=None):
    from .outputs import Outputs

    inventory = call("inventory")
    sources = json.loads((ROOT / "examples/sources.json").read_text())
    config = json.loads((ROOT / "examples/editor.json").read_text())
    config["digest"]["max_items"] = 2
    sources["denied"] = dict(sources["releases"], fixtures=[{"status_code": 403}])
    if targets:
        sources = {key: sources[key] for key in targets}
    records = {}
    for name, options in sources.items():
        packet = replay(name, **options)
        fields = ["external_id", "published_at", "time_kind", "links", "source_url"]
        items = [{k: row[k] for k in fields} for row in packet["items"]]
        records[name] = dict(status=packet["status"], items=items)
    with Archive(":memory:") as archive:
        models = prepare(archive, "news", AT)
        jobs = Editor(archive, models, config).run("news", at=AT)["assessments"]
        decisions = [{k: job.get(k) for k in ("profile", "status", "stage", "score", "cost")} for job in jobs]
        deliveries = len(Outputs(archive, "news").journal())
    return dict(schema=1, inventory=inventory, sources=records, inputs=digest([sources, config, AT]),
                editor=decisions, delivery=deliveries, next_modes=next_modes(inventory))


if __name__ == "__main__":
    print(json.dumps(snapshot(), ensure_ascii=False))
