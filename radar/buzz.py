"""How loud a story is: which public channels wrote about it and how their readers answered.

The first reading names the event of every publication with a short key. Two keys are compared by their words,
and a rare word weighs more, so the same event is found whatever language a post is in."""
from collections import Counter, defaultdict
from datetime import timedelta
from math import log
from pathlib import Path
import re
from statistics import median

from .archive import utc
from .events import moment

PERIOD = timedelta(days=30)
YOUNG = timedelta(hours=36)     # a younger post is still collecting its views
NORM = 5                        # posts a channel needs before its usual response is known
TOP = 10                        # a stronger response is an outside push, not the readers of the channel
SAME = .65                      # likeness of two keys that name one event
SPAN = timedelta(days=3)        # posts of one story lie this close to now
LOUD = 3                        # channels that make a story loud
LIVELY = 1.5                    # or two of them, when readers answered one this much stronger than usual


def times(value):
    return f"×{value:.1f}".replace(".", ",")


def norms(posts):
    """The usual response of one channel, unknown while it has few posts."""
    return {name: median(post[name] for post in posts) for name in ("views", "reactions")} if len(posts) >= NORM else None


def shares(post, norm):
    """The response of a post against the usual one of its channel: views and reactions weigh the same."""
    found = [min(TOP, post[name] / norm[name]) for name in norm if norm[name]] if norm else []
    return sum(found) / len(found) if found else None


def usual(db, project, at):
    """The usual response of every channel, without the text of its posts."""
    channels = defaultdict(list)
    for row in db.execute("""
            SELECT c.* FROM channel_posts c JOIN grants g ON g.source=c.source AND g.project=?
            WHERE c.published_at>=? AND c.published_at<=? AND julianday(c.seen_at)-julianday(c.published_at)>=?""",
            (project, utc((moment(at) - PERIOD).isoformat()), utc(at), YOUNG / timedelta(days=1))):
        channels[row["source"]].append(row)
    return {source: norms(posts) for source, posts in channels.items()}


def key(value):
    """The name of an event as the model gave it, or nothing."""
    words = re.findall(r"[a-z0-9]+", str(value or "").casefold())
    return "-".join(words)[:80] if len(words) > 1 else None


def loud(found):
    return len(found["channels"]) >= LOUD or len(found["channels"]) > 1 and found["times"] >= LIVELY


def count(number):
    few = number % 10 in (2, 3, 4) and number % 100 not in (12, 13, 14)
    return f"{number} канал" + ("" if number % 10 == 1 and number % 100 != 11 else "а" if few else "ов")


def told(found):
    """The numbers for a person. Nothing here comes from a model."""
    names, more = list(found["channels"].values())[:3], len(found["channels"]) - 3
    single = len(found["channels"]) % 10 == 1 and len(found["channels"]) % 100 != 11
    text = f'Об этом {"пишет" if single else "пишут"} {count(len(found["channels"]))}: {", ".join(names)}' + (f" и ещё {more}" if more > 0 else "")
    if found["times"] >= LIVELY:
        text += f'. Отклик у «{found["channels"][found["top"]]}» – {"от " if found["times"] >= TOP else ""}{times(found["times"])} к обычному'
    return text + "."


def began(job):
    """The first publication of a story that became a card. Where only the day is known, our first look at it."""
    return min([job["change"]["event_at"], *(e["published_at"] for e in job["change"]["evidence"] if not e.get("whole_day"))], key=moment)


def parts(jobs):
    """What of the noise belongs to each card, when some of them continue others: arguments for `View.about`."""
    before = {job["assessment_id"]: job["card"].get("before") for job in jobs}

    def first(key):
        seen = set()
        while before.get(key) and key not in seen:
            seen.add(key)
            key = before[key]
        return key
    chains = defaultdict(list)
    for job in jobs:
        key = job["assessment_id"]
        chains[first(key)].append((bool(before[key]), moment(began(job)), key))
    found = {}
    for root, chain in chains.items():
        chain.sort()
        for n, (later, start, key) in enumerate(chain):
            found[key] = dict(after=start.isoformat() if later else None,
                              until=chain[n+1][1].isoformat() if n + 1 < len(chain) else None,
                              others={root, *(part[2] for part in chain)} - {key})
    return found


def allowed(db, project, found):
    """A withdrawn channel is not named any more, also in a card that came with it."""
    names = {source: name for source, name in found["channels"].items()
             if db.execute("""SELECT 1 FROM desk_events JOIN grants USING(project,source)
                              WHERE project=? AND source=? AND assessment_id=?""",
                           (project, source, found["proof"][source])).fetchone()}
    return dict(found, channels=names, times=found["times"] if found["top"] in names else 0)


class Buzz:
    def __init__(self, db, project):
        self.db, self.project = db, project
        for name in ("pulse.sql", "buzz.sql"):
            db.executescript(Path(__file__).with_name(name).read_text())

    def note(self, job, post):
        """Inside the transaction that keeps the verdict."""
        if job.get("event"):
            self.db.execute("INSERT OR IGNORE INTO desk_events VALUES (?,?,?,?,?,?,?)", (
                job["assessment_id"], self.project, job["source"], utc(job["change"]["event_at"]), job["event"],
                job["item"].get("channel") if job["item"].get("post") else None, post))

    def look(self, at):
        return View(self, at)


class View:
    """The channels at one moment. Cheap to ask about many stories."""
    def __init__(self, buzz, at, span=SPAN):
        start = utc((moment(at) - PERIOD).isoformat())
        rows = buzz.db.execute("SELECT event FROM desk_events WHERE project=? AND at>=? AND at<=?",
                               (buzz.project, start, utc(at))).fetchall()
        self.total = len({row[0] for row in rows})
        self.often = Counter(word for event in {row[0] for row in rows} for word in set(event.split("-")))
        normal = usual(buzz.db, buzz.project, at)
        self.posts = []
        for row in buzz.db.execute("""
                SELECT e.*,c.views,c.reactions,json_extract(a.snapshot,'$.merged_into') AS story
                FROM desk_events e JOIN grants g ON g.source=e.source AND g.project=e.project
                JOIN assessments a USING(assessment_id)
                LEFT JOIN channel_posts c ON c.source=e.source AND c.post=e.post
                WHERE e.project=? AND e.channel IS NOT NULL AND e.at>=? AND e.at<=? ORDER BY e.at""",
                (buzz.project, utc((moment(at) - span).isoformat()), utc(at))):
            # A fresh post is still collecting its views, so its response can only be understated.
            answer = shares(row, normal.get(row["source"])) if row["views"] is not None else None
            self.posts.append(dict(row, times=answer or 0))

    def alike(self, one, other):
        if one == other:
            return True
        one, other = set(one.split("-")), set(other.split("-"))
        weight = lambda words: sum(log(1 + (self.total or 1) / self.often.get(word, 1)) for word in words)
        return 2 * weight(one & other) / (weight(one) + weight(other)) >= SAME

    def about(self, events, stories=(), after=None, until=None, others=()):
        """Channels that wrote about any of these events or were joined with these stories by the editor.

        A story and its continuation often have one key, so by the key a post belongs to the part it followed,
        unless the editor joined it with one of the other parts."""
        best, names, proof = defaultdict(float), {}, {}
        for post in self.posts:
            timely = (not after or moment(post["at"]) >= moment(after)) and (not until or moment(post["at"]) < moment(until))
            if (post["assessment_id"] in stories or post["story"] in stories
                    or timely and post["story"] not in others and any(self.alike(post["event"], event) for event in events if event)):
                names.setdefault(post["source"], post["channel"])
                source = post["source"]
                if source not in proof or post["times"] > best[source]:
                    best[source], proof[source] = post["times"], post["assessment_id"]
        top = max(best, key=best.get, default=None)
        return dict(channels=names, proof=proof, times=best[top] if top else 0, top=top)
