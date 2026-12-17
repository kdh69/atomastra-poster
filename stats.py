#!/usr/bin/env python3
"""Write Atomastra's Facebook and Instagram follower counts, and the likes on the latest post, to stats.json.

Runs on GitHub Actions (.github/workflows/stats.yml), as often as GitHub starts it. The Atomastra Home Screen widget reads the file.
Read-only: every call to Meta is a GET. Only public numbers and public links are written; the token never is.

A part that can't be read keeps its last value and its own "at", so the widget can tell how old it is.

    python stats.py            # what the workflow runs
    python stats.py --strict   # also fail when a follower count can't be read (manual runs)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

from post import ROOT, git, graph, load_tokens, log, scrub, stamp

ACCOUNT = "Atomastra"
FILE = ROOT / "stats.json"
KEEP_DAYS = 120   # the widget takes a small file


def facebook(token: str) -> dict:
    page = graph("GET", "me", token, fields="name,followers_count,link")
    if ACCOUNT.lower() not in page.get("name", "").lower():
        raise RuntimeError("the token's Page is not Atomastra")
    return {"followers": page["followers_count"], "link": page.get("link")}


def absolute(link: str | None) -> str | None:
    return "https://www.facebook.com" + link if link and link.startswith("/") else link


def facebook_latest(token: str) -> dict | None:
    # published_posts needs pages_read_user_content, which the token doesn't have (tested 17 Dec 2026)
    posts = graph("GET", "me/video_reels", token, limit=1,
                  fields="created_time,permalink_url,likes.limit(0).summary(total_count)").get("data", [])
    if not posts:
        return None
    p = posts[0]
    return {"likes": p["likes"]["summary"]["total_count"], "link": absolute(p.get("permalink_url")), "posted": p.get("created_time")}


def instagram(user: str, token: str) -> dict:
    return {"followers": graph("GET", user, token, fields="followers_count")["followers_count"]}


def instagram_latest(user: str, token: str) -> dict | None:
    media = graph("GET", f"{user}/media", token, fields="like_count,permalink,timestamp", limit=1).get("data", [])
    if not media:
        return None
    m = media[0]
    return {"likes": m.get("like_count"), "link": m.get("permalink"), "posted": m.get("timestamp")}


def collect(old: dict, token: str, user: str) -> tuple[dict, list[str]]:
    """The new file, and the names of the follower counts that could not be read."""
    new, missing = {**old, "at": stamp()}, []
    for name, counts, latest in (("facebook", lambda: facebook(token), lambda: facebook_latest(token)),
                                 ("instagram", lambda: instagram(user, token), lambda: instagram_latest(user, token))):
        part = dict(old.get(name, {}))
        try:
            part.update(counts(), at=stamp())
            log(f"{name}: {part['followers']} followers")
        except Exception as e:  # keep the last value
            missing.append(name)
            print(f"::warning::{name} followers: {scrub(e)}", flush=True)
        try:
            part["latest"] = latest()
            log(f"{name}: latest post read")
        except Exception as e:
            print(f"::warning::{name} latest post: {scrub(e)}", flush=True)
        if part:
            new[name] = part
    # One row a day (New York time), the day's last reading: [date, facebook, instagram]
    today = dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    row = [today] + [new.get(n, {}).get("followers") for n in ("facebook", "instagram")]
    if len(missing) < 2:
        new["days"] = ([d for d in old.get("days", []) if d[0] != today] + [row])[-KEEP_DAYS:]
    return new, missing


def push() -> None:
    git("add", FILE.name)
    git("commit", "-q", "-m", "Update stats")
    for _ in range(5):
        if git("push", "-q", check=False).returncode == 0:
            return
        git("pull", "-q", "--rebase", check=False)
    raise RuntimeError("could not push stats.json")


def main(strict: bool) -> int:
    account = json.loads((ROOT / "accounts.json").read_text(encoding="utf-8"))[ACCOUNT]
    token = load_tokens().get(account["token_secret"])
    if not token:
        print(f"::error::secret {account['token_secret']} is not set in this repo")
        return 1
    old = json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    new, missing = collect(old, token, account["ig_user_id"])
    if len(missing) < 2:
        FILE.write_text(json.dumps(new, indent=1) + "\n", encoding="utf-8")
        if os.environ.get("GITHUB_ACTIONS"):
            push()
    # Scheduled runs only warn, so an expired token doesn't send emails all day; the widget shows the numbers' age
    return 1 if strict and missing else 0


if __name__ == "__main__":
    sys.exit(main("--strict" in sys.argv[1:]))
