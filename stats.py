#!/usr/bin/env python3
"""Write Atomastra's Facebook and Instagram follower counts, the Page's views by day, week, month and all time, and how the newest posts are doing, to stats.json.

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
KEEP_POSTS = 10
KEEP_DAYS = 120   # the widget takes a small file


def facebook(token: str) -> dict:
    page = graph("GET", "me", token, fields="name,followers_count,link")
    if ACCOUNT.lower() not in page.get("name", "").lower():
        raise RuntimeError("the token's Page is not Atomastra")
    return {"followers": page["followers_count"], "link": page.get("link")}


def absolute(link: str | None) -> str | None:
    return "https://www.facebook.com" + link if link and link.startswith("/") else link


def facebook_posts(token: str) -> list[dict]:
    """The newest Reels that are out, newest first. Booked ones are in the same list with published false."""
    # published_posts needs pages_read_user_content, which the token doesn't have (tested 17 Dec 2026)
    reels = graph("GET", "me/video_reels", token, limit=25,
                  fields="created_time,published,permalink_url,views,likes.limit(0).summary(total_count),"
                         "comments.limit(0).summary(total_count)").get("data", [])
    return [{"posted": r.get("created_time"), "views": r.get("views"), "likes": total(r, "likes"),
             "comments": total(r, "comments"), "link": absolute(r.get("permalink_url"))}
            for r in sorted(reels, key=lambda r: r.get("created_time") or "", reverse=True) if r.get("published")][:KEEP_POSTS]


def facebook_views(token: str) -> dict:
    """The Page's views (every post, old ones too) by day, as far back as Facebook keeps them (about 2 years):
    the newest day, the last 7 and 30 days, and all of them. "of" is "page"; with no Page count, the 7 days are
    the views so far of the Reels that went out in them ("of": "reels")."""
    now = dt.datetime.now(dt.timezone.utc)
    for metric in ("page_media_view", "page_video_views"):
        days: dict[str, int] = {}
        try:
            for back in range(8):   # windows of 90 days, newest first; Facebook takes at most 93 at once
                until = now - dt.timedelta(days=90 * back)
                data = graph("GET", "me/insights", token, metric=metric, period="day",
                             since=int((until - dt.timedelta(days=90)).timestamp()), until=int(until.timestamp())).get("data", [])
                got = {v["end_time"]: v["value"] for v in (data[0]["values"] if data else []) if isinstance(v.get("value"), int) and v.get("end_time")}
                if back and not any(got.values()):
                    break   # before the Page had views, or past what Facebook keeps
                days.update(got)
        except Exception as e:  # no right to read it, the metric is gone, or an older window is refused
            log(f"facebook: {metric} stopped: {scrub(e)}")
        order = sorted(days)
        if len(order) >= 7 and sum(days[d] for d in order[-7:]):
            last = lambda n: sum(days[d] for d in order[-n:])
            log(f"facebook: {metric} over {len(order)} days: {last(1)} newest, {last(7)} in 7, {last(30)} in 30, {sum(days.values())} in all")
            return {"day": last(1), "dayEnd": order[-1], "views": last(7), "month": last(30), "all": sum(days.values()),
                    "since": next(d for d in order if days[d]), "of": "page"}
        log(f"facebook: {metric} has {len(order)} days")
    reels = graph("GET", "me/video_reels", token, limit=60, fields="created_time,published,views").get("data", [])
    since = (now - dt.timedelta(days=7)).isoformat()[:19]   # both in UTC
    out = [r["views"] for r in reels if r.get("published") and (r.get("created_time") or "") >= since and isinstance(r.get("views"), int)]
    log(f"facebook: {sum(out)} views of the {len(out)} Reels of the last 7 days")
    return {"views": sum(out), "of": "reels"}


def total(item: dict, edge: str) -> int | None:
    return item.get(edge, {}).get("summary", {}).get("total_count")


def instagram(user: str, token: str) -> dict:
    return {"followers": graph("GET", user, token, fields="followers_count")["followers_count"]}


def instagram_posts(user: str, token: str) -> list[dict]:
    media = graph("GET", f"{user}/media", token, limit=KEEP_POSTS,
                  fields="like_count,comments_count,permalink,timestamp,insights.metric(views)").get("data", [])
    out = []
    for m in media:
        views = next((v["values"][0]["value"] for v in m.get("insights", {}).get("data", []) if v.get("name") == "views"), None)
        out.append({"posted": m.get("timestamp"), "views": views, "likes": m.get("like_count"),
                    "comments": m.get("comments_count"), "link": m.get("permalink")})
    return out


def collect(old: dict, token: str, user: str) -> tuple[dict, list[str]]:
    """The new file, and the names of the follower counts that could not be read."""
    new, missing = {**old, "at": stamp()}, []
    for name, counts, posts in (("facebook", lambda: facebook(token), lambda: facebook_posts(token)),
                                 ("instagram", lambda: instagram(user, token), lambda: instagram_posts(user, token))):
        part = dict(old.get(name, {}))
        try:
            part.update(counts(), at=stamp())
            log(f"{name}: {part['followers']} followers")
        except Exception as e:  # keep the last value
            missing.append(name)
            print(f"::warning::{name} followers: {scrub(e)}", flush=True)
        try:
            part["posts"] = posts()
            part.pop("latest", None)
            log(f"{name}: {len(part['posts'])} posts read")
        except Exception as e:
            print(f"::warning::{name} posts: {scrub(e)}", flush=True)
        if name == "facebook":
            try:
                part["week"] = {**facebook_views(token), "at": stamp()}
            except Exception as e:
                print(f"::warning::{name} views: {scrub(e)}", flush=True)
        if part:
            new[name] = part
    # One row a day (New York time), the day's last reading: [date, facebook, instagram]
    today = dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    row = [today] + [new.get(n, {}).get("followers") for n in ("facebook", "instagram")]
    if len(missing) < 2:
        new["days"] = ([d for d in old.get("days", []) if d[0] != today] + [row])[-KEEP_DAYS:]
    return new, missing


def push() -> None:
    """Save stats.json on main. If main moved meanwhile (the poster, or a re-run of an old run), start from
    the new main and put this reading on top: the newest reading wins, so there is nothing to merge."""
    reading = FILE.read_bytes()
    for _ in range(5):
        git("add", FILE.name)
        if git("diff", "--cached", "--quiet", check=False).returncode == 0:
            return
        git("commit", "-q", "-m", "Update stats")
        if git("push", "-q", "origin", "HEAD:main", check=False).returncode == 0:
            return
        git("fetch", "-q", "origin", "main")
        git("reset", "-q", "--hard", "FETCH_HEAD")
        FILE.write_bytes(reading)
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
