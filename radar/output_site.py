"""Static reader for the authorized edition. Treat every editorial field as plain text."""
from html import escape
import re
from urllib.parse import urlsplit


STYLE = """
*{box-sizing:border-box}
body{margin:auto;padding:0 5vw 4rem;max-width:56rem;color:#172823;background:#faf9f5;
 font:1.04rem/1.6 system-ui,sans-serif;overflow-wrap:anywhere}
a{color:#00634f;text-underline-offset:.2em;text-decoration-thickness:1px}
a:hover,a:focus-visible{color:#9e3b18}
header,footer,.row,.languages{display:flex;flex-wrap:wrap;gap:.45rem 1rem;align-items:center}
header,footer,.row{justify-content:space-between;border-bottom:1px solid #bec9c1;padding:1rem 0}
header{border-bottom:3px solid;margin-bottom:2rem}
header b{font:bold 1.65rem Georgia,serif;letter-spacing:-.05em}
header b:before{content:"";display:inline-block;width:.58em;height:.58em;margin-right:.35em;
 border:4px double #00634f;border-radius:50%;background:#00634f;background-clip:content-box;padding:2px}
.languages a{padding:.55rem .35rem;font-size:.95rem;font-weight:650}
[aria-current]{color:#172823;text-decoration:none}
h1,h2{font:600 clamp(2.15rem,6vw,3.8rem)/1.08 Georgia,serif;letter-spacing:-.035em;margin:.4rem 0 1.5rem}
h2{font-size:clamp(1.7rem,5vw,2.4rem);margin:.6rem 0 1rem}
time,small,.label{font-size:.87rem;font-weight:600;letter-spacing:.025em;color:#51645e}
.label{color:#00634f}
.row time{font-size:1.16rem;color:inherit}
ol{list-style:none;padding:0;margin:0 0 2.4rem;border-top:1px solid #bec9c1}
ol a{display:grid;grid-template-columns:2em minmax(0,1fr) minmax(0,1.3fr);gap:.6rem;
 padding:.85rem 0;align-items:baseline;text-decoration:none;border-bottom:1px solid #bec9c1}
ol a:hover strong,ol a:focus-visible strong{text-decoration:underline}
ol small{font-variant-numeric:tabular-nums}
article{border-top:2px solid;padding:1.6rem 0 2.2rem;scroll-margin-top:1rem}
article:target{border-top-color:#00634f}
article p{margin:.75rem 0;white-space:pre-line}
.lead{font-size:1.18rem;line-height:1.5}
aside{background:#f4ead4;padding:.6rem .9rem;margin:1rem 0}
footer{border:0;font-size:.92rem;padding-bottom:0}
@media(max-width:38rem){ol a{grid-template-columns:1.6em minmax(0,1fr);gap:.1rem .5rem}
 ol strong{grid-column:2}header{margin-bottom:1.4rem}article{padding:1.25rem 0 1.65rem}}
"""


def page(lang, title, navigation, content, *, style=""):
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<meta name="referrer" content="no-referrer">
<title>{title} · Radar</title><style>{STYLE}{style}</style></head>
<body><header><b>Radar</b>{navigation}</header><main>{content}</main></body></html>"""


def languages(stem, codes, current=None):
    links = []
    for code in codes:
        state = ' aria-current="page"' if code == current else ""
        links.append(f'<a href="{stem}-{code}.html" hreflang="{code}"{state}>{code.upper()}</a>')
    return '<nav class="languages">' + "".join(links) + '</nav>'


def index(entries):
    rows = []
    for stem, codes in entries.items():
        default = "ru" if "ru" in codes else codes[0]
        rows.append(f'<div class="row"><a href="{stem}-{default}.html"><time>{stem[:10]}</time></a>'
                    f'<small>№ {stem[11:19]}</small>'
                    f'{languages(stem, codes)}</div>')
    return page("ru", "Все выпуски", "", '<h1>Все выпуски</h1>' + ("".join(rows) or "Выпусков пока нет"))


def link(url, label):
    try:
        parts = urlsplit(url)
        parts.port  # Raises ValueError for malformed or out-of-range ports.
        if (parts.scheme in ("https", "http") and parts.hostname and parts.username is None
                and not re.search(r'[\s\x00-\x1f\x7f\\<>"]', url)):
            return f'<a href="{escape(url)}" rel="noreferrer">{escape(label)} ↗</a>'
    except ValueError:
        pass
    return escape(label)


def article(job, lang, anchor, profile, title):
    artifact = job["artifacts"][lang]
    blocks = []
    for block in artifact["blocks"]:
        label = escape(block["title"])
        content = escape(block["content"])
        if block["id"] == "tool-link" and job.get("tool_url"):
            content = link(job["tool_url"], job["tool_url"])
        if block["primary"]:
            blocks.append(f'<p class="lead">{content}</p>')
        elif block["id"] == "radar-warning":
            blocks.append(f'<aside><strong>{label}</strong> · {content}</aside>')
        else:
            blocks.append(f'<p><strong>{label}</strong> · {content}</p>')
    for ref in artifact["sources"]:
        blocks.append(f'<p>{link(ref["url"], ref["title"])}</p>')
    if job.get("tags"):
        blocks.append('<small>' + " · ".join("#" + escape(tag) for tag in job["tags"]) + '</small>')
    source = link(job["source_url"], "Первоисточник" if lang == "ru" else "Source")
    published = next(e["published_at"] for e in job["change"]["evidence"] if e["version_id"] == job["version_id"])
    date = f'<time>{escape(published[:10])}</time>' if published else ""
    return (f'<article id="{anchor}"><div class="label">{profile} · {job["score"]:g}/10</div>'
            f'<h2>{title}</h2>{"".join(blocks)}<footer>{source}{date}</footer></article>')


def edition(stem, codes, lang, jobs):
    contents, articles = [], []
    for number, job in enumerate(jobs, 1):
        display = job.get("presentation", {}).get(lang, {})
        anchor = display.get("anchor", "")
        if not re.fullmatch("item-[a-zA-Z0-9_-]+", anchor):
            anchor = f"entry-{number}"
        profile = escape(display.get("profile", job["profile"]))
        title = escape(job["artifacts"][lang]["title"])
        contents.append(f'<li><a href="#{anchor}"><small>{number:02}</small><span>{profile}</span>'
                        f'<strong>{title}</strong></a></li>')
        articles.append(article(job, lang, anchor, profile, title))
    back = '<a href="index.html">' + ("Все выпуски" if lang == "ru" else "All editions") + '</a>'
    heading = "Дайджест" if lang == "ru" else "Digest"
    return page(lang, f"{heading} · {stem[:10]}", back + languages(stem, codes, lang),
                f'<time>{stem[:10]}</time><h1>{heading}</h1><nav id="contents"><ol>{"".join(contents)}</ol></nav>'
                + "".join(articles) + back)
