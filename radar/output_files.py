"""Rebuildable local copies. Only a sibling of the archive can be managed."""
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .archive import digest
from . import output_site


def directory(db, project):
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        raise ValueError("Для копий выпусков нужна файловая база")
    root = Path(path + ".outputs")
    folder = root / digest(project)
    for sub in (root, folder, folder / "archive", folder / "site", folder / "site/_posts"):
        if sub.is_symlink():
            raise PermissionError("Недопустимая ссылка в каталоге выпусков")
    return folder


def write(path, text):
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as out:
        out.write(text)
    Path(out.name).replace(path)


def index(site):
    entries = {}
    for path in sorted(site.glob("*.html"), reverse=True):
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-f0-9]{64}-[a-z]{2}", path.stem):
            entries.setdefault(path.stem[:-3], []).append(path.stem[-2:])
    write(site / "index.html", output_site.index(entries))


def save(folder, edition, files, jobs):
    key, date = edition["edition_id"], edition["at"][:10]
    if (not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date) or not re.fullmatch("[a-f0-9]{64}", key)
            or any(not re.fullmatch("[a-z]{2}", lang) for lang in files)):
        raise ValueError("Неверный ID или язык выпуска")
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    target = folder / "archive" / key
    if target.is_symlink():
        raise PermissionError("Недопустимая ссылка")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    pages = folder / "site"
    for lang, article in files.items():
        markdown = article["markdown"]
        write(target / f"horizon-{date}-{lang}.md", markdown)
        if jobs is not None:
            (pages / "_posts").mkdir(parents=True, exist_ok=True)
            name = f"{date}-{key}-{lang}"
            write(pages / "_posts" / f"{name}.md", article["post"])
            write(pages / f"{name}.html", output_site.edition(f"{date}-{key}", files, lang, jobs))
    if jobs is not None:
        write(pages / "_config.yml", "theme: jekyll-theme-cayman\nfuture: true\n")
        index(pages)


def register_cleanup(db):
    def expire(project, key):
        if not re.fullmatch("[a-f0-9]{64}", key):
            return
        folder = directory(db, project)
        target = folder / "archive" / key
        if target.is_dir() and not target.is_symlink():
            for path in target.glob("horizon-*.md"):
                path.unlink()
        site = folder / "site"
        if site.is_dir():
            for path in [*site.glob(f"*-{key}-*.html"), *(site / "_posts").glob(f"*-{key}-*.md")]:
                path.unlink()
            index(site)
    db.create_function("expire_output", 2, expire if db.execute("PRAGMA database_list").fetchone()[2]
                       else lambda project, key: None)
