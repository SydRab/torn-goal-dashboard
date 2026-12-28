"""Forum tracker: pure parsing, picking and formatting. No network or storage here, so it can be tested alone.

Torn's forum fields are read defensively: a renamed field gives an empty value, and a reply with no usable
threads raises an error that names the keys it did find, so a format change is visible instead of silent.
"""
import datetime
import html
import re

TG_MAX = 3900  # Telegram refuses messages over 4096 characters
DAY = 86400


def pick(d, *names):
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return None


def num(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def iso(t):
    t = num(t)
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat() if t else None


def clean(text):
    """HTML or BBCode to plain text, one space between words. Quoted replies are dropped."""
    t = str(text or "")
    t = re.sub(r"(?is)<blockquote.*?</blockquote>|\[quote.*?\[/quote\]|<(script|style).*?</\1>", " ", t)
    t = re.sub(r"<[^>]+>|\[/?[a-zA-Z*][^\]\n]{0,80}\]", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def short(text, n):
    if len(text) <= n:
        return text
    cut = text[:n]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > n * 0.5 else cut.rsplit(" ", 1)[0] + "..."


def link(forum_id, thread_id):
    return f"https://www.torn.com/forums.php#/p=threads&f={forum_id}&t={thread_id}"


def parse_threads(d, forum_id, ts):
    raw = pick(d, "threads", "forumThreads", "forum_threads")
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list):
        raise RuntimeError(f"Forum {forum_id}: no thread list in the reply, keys were {sorted(d)[:8]}")
    rows = []
    for t in raw:
        tid = num(pick(t, "id", "thread_id"))
        title = clean(pick(t, "title", "name"))
        if not tid or not title:
            continue
        author = pick(t, "author")
        rows.append({"ts": ts, "forum_id": num(pick(t, "forum_id")) or forum_id, "thread_id": tid, "title": title,
                     "author": pick(author, "username", "name") if isinstance(author, dict) else None,
                     "author_id": num(pick(author, "id")) if isinstance(author, dict) else None,
                     "posts": num(pick(t, "posts", "replies")) or 0, "views": num(pick(t, "views")),
                     "rating": num(pick(t, "rating")),
                     "created_at": iso(pick(t, "first_post_time", "created_time", "created_at")),
                     "last_post_at": iso(pick(t, "last_post_time", "updated_at"))})
    if raw and not rows:
        keys = sorted(raw[0])[:12] if isinstance(raw[0], dict) else type(raw[0]).__name__
        raise RuntimeError(f"Forum {forum_id}: can't read threads, fields were {keys}")
    return rows


def parse_posts(d, forum_id, thread_id, ts):
    raw = pick(d, "posts")
    if isinstance(raw, dict):
        raw = list(raw.values())
    rows = []
    for p in raw or []:
        pid, body = num(pick(p, "id", "post_id")), clean(pick(p, "content", "text", "body"))
        if not pid or not body:
            continue
        author = pick(p, "author")
        rows.append({"ts": ts, "forum_id": forum_id, "thread_id": thread_id, "post_id": pid,
                     "author": pick(author, "username", "name") if isinstance(author, dict) else None,
                     "author_id": num(pick(author, "id")) if isinstance(author, dict) else None,
                     "is_topic": bool(pick(p, "is_topic")), "likes": num(pick(p, "likes")) or 0,
                     "dislikes": num(pick(p, "dislikes")) or 0, "created_at": iso(pick(p, "created_time", "created_at")),
                     "content": body[:60000]})
    return rows


def opening_and_best(posts):
    """The opening post, and the reply with the most net likes (needs at least 1)."""
    if not posts:
        return None, None
    opening = next((p for p in posts if p["is_topic"]), None) or min(posts, key=lambda p: p["post_id"])
    replies = [p for p in posts if p is not opening and len(p["content"]) >= 20]
    best = max(replies, key=lambda p: p["likes"] - p["dislikes"], default=None)
    return opening, best if best and best["likes"] - best["dislikes"] > 0 else None


def matches(title, topics):
    t = title.lower()
    return any(re.search(r"\b" + re.escape(str(k).lower()) + r"(s|es)?\b", t) for k in topics if str(k).strip())


def choose(trending, topics, n):
    """Top n threads by new replies, then up to 5 more whose title matches your topics."""
    ranked = sorted((r for r in trending if (r["growth"] or 0) > 0), key=lambda r: -r["growth"])
    return ranked[:n], [r for r in ranked[n:] if matches(r["title"], topics)][:5]


def opportunities(rows):
    out = []
    for r in rows:
        exp = r.get("expires_at")
        out.append({"title": r["title"], "action": r["action"], "why": r["why"], "value": r.get("value"),
                    "caution": r.get("caution"), "source": r.get("source"), "ends": exp.timestamp() if exp else None,
                    "url": link(r["forum_id"], r["thread_id"]) if r.get("forum_id") and r.get("thread_id") else r.get("url")})
    return out


def digest_text(top, topical, new_guides, posts_by_thread, names, opps=()):
    """The daily message. It quotes posts instead of rewording them: the server has no language model."""
    out = ["Torn forum summary"]
    if opps:
        out += ["", "OPPORTUNITIES FOR YOU"]
        for o in opps[:5]:
            out += [f"{o['title']}" + (f" ({o['value']})" if o["value"] else ""), o["action"]] + ([o["url"]] if o["url"] else []) + [""]
        out.append("BUSIEST THREADS")
    if any(r.get("estimated") for r in top + topical):
        out.append("(First day: reply counts marked ~ are averages over the thread's life.)")
    def growth(r):
        return f"{'~' if r.get('estimated') else '+'}{r['growth']:,.0f} replies/day"
    for i, r in enumerate(top, 1):
        opening, best = opening_and_best(posts_by_thread.get(r["thread_id"]) or [])
        out += ["", f"{i}. {r['title']}",
                f"{names.get(str(r['forum_id']), 'Forum ' + str(r['forum_id']))}, {growth(r)}, {r['posts']:,} total"]
        if opening:
            out.append("Post: " + short(opening["content"], 260))
        if best:
            out.append(f"Top reply ({best['likes']} likes): " + short(best["content"], 180))
        out.append(link(r["forum_id"], r["thread_id"]))
    for head, rows in (("ON YOUR TOPICS", topical), ("NEW GUIDES", new_guides)):
        if rows:
            out += ["", head]
            for r in rows:
                out += [r["title"] + (f" ({growth(r)})" if head.startswith("ON") else ""), link(r["forum_id"], r["thread_id"])]
    return "\n".join(out)


def split_message(text, limit=TG_MAX):
    """Cut on blank lines, then lines, so every part fits in one Telegram message."""
    parts, cur = [], ""
    for block in text.split("\n\n"):
        for piece in ([block] if len(block) <= limit else [ln[:limit] for ln in block.split("\n")]):
            if cur and len(cur) + len(piece) + 2 > limit:
                parts.append(cur)
                cur = piece
            else:
                cur = f"{cur}\n\n{piece}" if cur else piece
    return parts + [cur] if cur else parts
