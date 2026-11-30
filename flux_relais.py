#!/usr/bin/env python3
"""
flux_relais.py — fetches the RSS/Atom feeds that Claude's scheduled tasks
cannot read directly and writes them to flux-relais.json at the repo root.
Run every hour by GitHub Actions (.github/workflows/relais.yml).
Python standard library only.
"""

import json
import os
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# --- Settings -----------------------------------------------------------------

# Output folder: repo root when run by GitHub Actions
OUTPUT_DIR = os.environ.get("OUTPUT_DIR", ".")
OUTPUT_FILE = "flux-relais.json"

# Keep the last 72 h (a missed run or a weekend never loses anything)
WINDOW_HOURS = 72

FEEDS = {
    # Mentions watch — Discourse search (JSON API: search.rss does not exist)
    "pixls — search mariengb":
        "https://discuss.pixls.us/search.json?q=mariengb%20order%3Alatest",
    "pixls — search \"Marien Photography\"":
        "https://discuss.pixls.us/search.json?q=%22Marien%20Photography%22%20order%3Alatest",
    # darktable digest
    "pixls — darktable category":
        "https://discuss.pixls.us/c/software/darktable/19.rss",
    # Reddit: removed, Reddit refuses GitHub's servers (HTTP 429)
}

# Reddit refuses requests without an explicit User-Agent
USER_AGENT = "flux-relais/1.0 (personal RSS relay; contact: mariengb.com)"

# ------------------------------------------------------------------------------

ATOM = "{http://www.w3.org/2005/Atom}"


def parse_date(text):
    if not text:
        return None
    text = text.strip()
    try:
        dt = parsedate_to_datetime(text)          # RSS: RFC 822
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))  # Atom
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def strip_html(text, limit=600):
    """Rough plain-text summary, enough for Claude to judge the post."""
    import html
    import re
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:limit]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def parse_discourse_search(raw, base):
    data = json.loads(raw)
    topics = {t["id"]: t for t in data.get("topics", [])}
    items = []
    for p in data.get("posts", []):
        t = topics.get(p.get("topic_id"), {})
        items.append({
            "title": t.get("title", ""),
            "url": f"{base}/t/{t.get('slug', '-')}/{p.get('topic_id')}/{p.get('post_number', 1)}",
            "author": p.get("username", ""),
            "published": parse_date(p.get("created_at")),
            "summary": strip_html(p.get("blurb")),
        })
    return items


def parse_feed(raw):
    root = ET.fromstring(raw)
    items = []
    if root.tag == ATOM + "feed":                      # Atom (Reddit)
        for e in root.findall(ATOM + "entry"):
            link = e.find(ATOM + "link")
            author = e.find(f"{ATOM}author/{ATOM}name")
            items.append({
                "title": (e.findtext(ATOM + "title") or "").strip(),
                "url": link.get("href") if link is not None else "",
                "author": author.text.strip() if author is not None and author.text else "",
                "published": parse_date(e.findtext(ATOM + "published")
                                        or e.findtext(ATOM + "updated")),
                "summary": strip_html(e.findtext(ATOM + "content")
                                      or e.findtext(ATOM + "summary")),
            })
    else:                                              # RSS 2.0 (Discourse)
        for it in root.iter("item"):
            items.append({
                "title": (it.findtext("title") or "").strip(),
                "url": (it.findtext("link") or "").strip(),
                "author": (it.findtext("{http://purl.org/dc/elements/1.1/}creator")
                           or it.findtext("author") or "").strip(),
                "published": parse_date(it.findtext("pubDate")),
                "summary": strip_html(it.findtext("description")),
            })
    return items


def main():
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=WINDOW_HOURS)
    out = {"generated_at": now.isoformat(), "window_hours": WINDOW_HOURS,
           "feeds": {}, "errors": {}}

    for name, url in FEEDS.items():
        try:
            raw = fetch(url)
            if "/search.json" in url:
                base = url.split("/search.json")[0]
                items = parse_discourse_search(raw, base)
            else:
                items = parse_feed(raw)
        except Exception as exc:                       # keep going, log it
            out["errors"][name] = f"{type(exc).__name__}: {exc}"
            print(f"ERROR {name}: {out['errors'][name]}")
            continue
        kept = []
        for it in items:
            pub = it["published"]
            if pub is not None and pub < cutoff:
                continue
            it["published"] = pub.isoformat() if pub else None
            kept.append(it)
        out["feeds"][name] = {"url": url, "items": kept}

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    # Atomic write: Cloud Sync never uploads a half-written file
    fd, tmp = tempfile.mkstemp(dir=OUTPUT_DIR, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(OUTPUT_DIR, OUTPUT_FILE))

    n = sum(len(f["items"]) for f in out["feeds"].values())
    print(f"{n} items written, {len(out['errors'])} feed(s) in error")
    # Always exit 0 so the file (and its error list) still gets committed
    return 0


if __name__ == "__main__":
    sys.exit(main())
