import re
from pathlib import Path

from app import __version__

ROOT = Path(__file__).resolve().parent.parent
VERSION = (ROOT / "VERSION").read_text().strip()
SEMVER = re.compile(r"(?<![\d.])\d+\.\d+\.\d+(?![\d.])")


def test_package_version_reads_file():
    assert __version__ == VERSION and SEMVER.fullmatch(VERSION)


def test_no_hardcoded_versions_in_sources():
    offenders = []
    files = list((ROOT / "static").rglob("*.html")) + list((ROOT / "static").rglob("*.js")) + list((ROOT / "static").rglob("*.css"))
    # the built front end (hashed file names) is not a source; web/ is
    files = [f for f in files if f.relative_to(ROOT / "static").parts[0] != "app"]
    files += [ROOT / "app" / "main.py", ROOT / "app" / "__init__.py"]
    for f in files:
        txt = f.read_text(encoding="utf-8")
        for m in re.finditer(r"(\?v=|app-version\" content=\"|\bv|version=|\"version\": |VERSION = )\"?(\d+\.\d+\.\d+)", txt):
            offenders.append(f"{f.relative_to(ROOT)}: {m.group(0)}")
    assert not offenders, offenders


def test_health_serves_file_version(client):
    assert client.get("/health").json()["version"] == VERSION
    # The old chat page is gone: / leads to the second brain.
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/brain"