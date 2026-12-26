"""Check stable 1.x releases without sending local project data."""
import json
import re
from urllib.request import Request, urlopen

REPO = "Henry0222/Mannul-dedup"
API = f"https://api.github.com/repos/{REPO}/releases?per_page=100"


def newest(releases, current):
    if not isinstance(releases, list):
        raise ValueError("Invalid GitHub response")
    best = tuple(map(int, current.split(".")))
    result = None
    for item in releases:
        tag = item.get("tag_name", "")
        if item.get("draft") or item.get("prerelease") or not re.fullmatch(r"v?1\.[0-9]+\.[0-9]+", tag):
            continue
        version = tuple(map(int, tag.lstrip("v").split(".")))
        if version > best:
            best = version
            result = tag.lstrip("v"), f"https://github.com/{REPO}/releases/tag/{tag}"
    return result


def check(current):
    req = Request(API, headers={"User-Agent": "Mannul-dedup/" + current})
    with urlopen(req, timeout=8) as response:
        return newest(json.loads(response.read(4_000_000)), current)
