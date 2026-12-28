"""Forum tracker against made-up Torn replies (field names from the published v2 API models). Run: python -m pytest tests"""
import datetime
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import forum
import main

NOW = int(time.time())


def thread(i, fid=2, title=None, posts=30, age_h=48):
    return {"id": i, "title": title or f"Thread {i}", "forum_id": fid, "posts": posts, "rating": 5, "views": 100,
            "author": {"id": 7, "username": "Ann"}, "last_poster": {"id": 8, "username": "Bo"},
            "first_post_time": NOW - age_h * 3600, "last_post_time": NOW - 60 * i, "has_poll": False}


def post(i, likes=0, topic=False, author=8, text="A reply that is long enough."):
    return {"id": i, "thread_id": 5, "author": {"id": author, "username": "Bo"}, "is_topic": topic,
            "created_time": NOW, "content": text, "likes": likes, "dislikes": 0}


@pytest.fixture
def world(monkeypatch):
    """Fake Torn, storage, BigQuery and Telegram."""
    w = {"files": {}, "loads": [], "sent": [], "urls": [], "ann": [thread(1, 1, "Old news")], "trending": [], "guides": []}

    def torn(url):
        w["urls"].append(url)
        if "categories" in url:
            return {"categories": [{"id": 2, "title": "General Discussion"}]}
        if "/posts" in url:
            return {"posts": [post(10, topic=True, author=7, text="<b>Opening</b> text &amp; more"), post(11, likes=4), post(12, author=7)]}
        fid = int(url.split("/forum/")[1].split("/")[0])
        if fid == 1:
            return {"threads": w["ann"]}
        return {"threads": [] if "&to=" in url else [thread(100 * fid + i, fid) for i in range(3)]}

    monkeypatch.setattr(main, "torn", torn)
    monkeypatch.setattr(main, "gcs_get", lambda n, d: w["files"].get(n, d))
    monkeypatch.setattr(main, "gcs_put", lambda n, d: w["files"].__setitem__(n, d))
    monkeypatch.setattr(main, "bq_load", lambda t, r: w["loads"].append((t, r)))
    monkeypatch.setattr(main, "bq_query", lambda sql, p=(): w["trending"] if "forum_trending" in sql else w["guides"])
    monkeypatch.setattr(main, "telegram", w["sent"].append)
    monkeypatch.setattr(main.time, "sleep", lambda s: None)
    return w


def trend(i, growth, title="Big debate", fid=2, est=False):
    return {"thread_id": i, "forum_id": fid, "title": title, "posts": 90, "growth": growth, "estimated": est,
            "created_at": datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=5)}


def test_clean_strips_markup_and_quotes():
    assert forum.clean("<blockquote>old</blockquote><p>Hi&nbsp;<b>you</b></p>[url=x]link[/url] [quote=A]q[/quote]end") == "Hi you link end"


def test_changed_format_is_reported():
    with pytest.raises(RuntimeError, match="keys were"):
        forum.parse_threads({"stuff": 1}, 2, "t")
    with pytest.raises(RuntimeError, match="fields were"):
        forum.parse_threads({"threads": [{"foo": 1}]}, 2, "t")


def test_topics_match_whole_words():
    assert forum.matches("Best plushies to fly", ["plushie"])
    assert forum.matches("My OC failed", ["OC"])
    assert not forum.matches("Local shocking news", ["OC"])


def test_split_message_keeps_everything_under_the_limit():
    text = "\n\n".join(f"{i} " + "x" * 900 for i in range(12))
    parts = forum.split_message(text)
    assert len(parts) > 1 and max(map(len, parts)) <= forum.TG_MAX and "\n\n".join(parts) == text


def test_first_run_sends_digest_and_quiet_baseline(world):
    world["trending"] = [trend(5, 40.0, est=True), trend(6, 3.0, "Xanax prices"), trend(7, 0)]
    assert main.sync_forum(main.DEFAULT_CFG)
    assert len(world["sent"]) == 1  # no announcement alert on the first run
    msg = world["sent"][0]
    assert "General Discussion, ~40 replies/day, 90 total" in msg
    assert "Post: Opening text & more" in msg and "Top reply (4 likes)" in msg and "&t=5" in msg
    assert "&t=7" not in msg
    assert len([r for t, rows in world["loads"] if t == "forum_threads" for r in rows]) == 10
    assert main.sync_forum(main.DEFAULT_CFG) is None  # nothing due 5 minutes later


def test_new_announcement_alerts_once(world):
    today = datetime.datetime.now(main.IST).date().isoformat()
    world["files"]["forum.json"] = {"digest_day": today, "ann_id": 1, "names": {"1": "A"}}
    world["ann"] = [thread(1, 1), thread(9, 1, "Big update")]
    main.sync_forum(main.DEFAULT_CFG)
    assert [s for s in world["sent"] if "Big update" in s] == world["sent"] and len(world["sent"]) == 1
    world["files"]["forum.json"]["last_scan"] = 0
    main.sync_forum(main.DEFAULT_CFG)
    assert len(world["sent"]) == 1


def test_guides_are_listed_then_read(world):
    today = datetime.datetime.now(main.IST).date().isoformat()
    world["files"]["forum.json"] = {"digest_day": today, "ann_id": 1, "names": {"1": "A"}}
    world["guides"] = [{"forum_id": 61, "thread_id": 6100, "title": "Gym guide", "author_id": 7, "rating": 9, "views": 1}]
    main.sync_forum(main.DEFAULT_CFG)
    fs = world["files"]["forum.json"]
    saved = [r for t, rows in world["loads"] if t == "forum_posts" for r in rows]
    assert [p["post_id"] for p in saved] == [10, 12]  # the author's posts only
    assert fs["guide_to"] and fs["guide_tried"] == [6100]
    fs["last_scan"] = 0
    main.sync_forum(main.DEFAULT_CFG)
    assert world["files"]["forum.json"]["guides_listed"] is True


def test_failure_is_told_once_a_day(world, monkeypatch):
    def boom(url):
        raise RuntimeError("Torn API error 16: access level")
    monkeypatch.setattr(main, "torn", boom)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            main.sync_forum(main.DEFAULT_CFG)
        world["files"]["forum.json"]["last_scan"] = 0
    assert len(world["sent"]) == 1 and "access level" in world["sent"][0]



def test_forum_page_shows_saved_text_and_guide_progress(monkeypatch):
    def query(sql, params=()):
        if "forum_trending" in sql:
            return [trend(5, 40), trend(6, 30)]
        if "COUNTIF" in sql:
            return [{"known": 100, "n_read": 1}]
        if "JOIN" in sql:
            return [{"forum_id": 61, "thread_id": 9, "title": "Guide", "author": "Ann", "rating": 50, "content": "Step one."}]
        if "WHERE forum_id = 1" in sql:
            return [{"forum_id": 1, "thread_id": 3, "title": "Patch", "created_at": None}]
        return [{"thread_id": 5, "post_id": 1, "author_id": 7, "is_topic": True, "likes": 3, "dislikes": 0, "content": "Opening text"},
                {"thread_id": 5, "post_id": 2, "author_id": 8, "is_topic": False, "likes": 9, "dislikes": 0, "content": "A reply that is long enough."}]
    monkeypatch.setattr(main, "bq_query", query)
    monkeypatch.setattr(main, "gcs_get", lambda n, d: {"names": {"2": "General Discussion"}, "last_scan": 1})
    page = main.forum_page(main.DEFAULT_CFG)
    first, second = page["top"]
    assert (first["text"], first["reply_likes"], first["forum"]) == ("Opening text", 9, "General Discussion")
    assert second["text"] is None  # not saved yet, so only the title shows
    assert page["guides_read"] == 1 and page["guides"][0]["url"].endswith("f=61&t=9") and page["announcements"][0]["at"] is None


def test_opportunities_lead_the_digest_and_survive_a_missing_table(monkeypatch):
    end = datetime.datetime(2026, 12, 31, 16, tzinfo=datetime.timezone.utc)
    rows = [{"title": "Play Christmas Town", "action": "Play 5 games.", "why": "Ends soon", "value": "$400k", "caution": None,
             "source": "Guide", "forum_id": 61, "thread_id": 9, "url": None, "expires_at": end}]
    monkeypatch.setattr(main, "bq_query", lambda sql, params=(): rows)
    opps = main.forum_opportunities()
    assert opps[0]["url"].endswith("f=61&t=9") and opps[0]["ends"] == end.timestamp()
    text = forum.digest_text([trend(5, 40)], [], [], {}, {}, opps)
    assert text.index("Play 5 games.") < text.index("BUSIEST THREADS")

    def missing(sql, params=()):
        raise RuntimeError("Not found: Table")
    monkeypatch.setattr(main, "bq_query", missing)
    assert main.forum_opportunities() == []
