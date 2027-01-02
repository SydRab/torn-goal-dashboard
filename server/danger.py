"""Who is abroad and who got mugged there, read from the public statuses of players in big factions. No network except the `torn` function passed in.

Torn has no list of the people in a country, so every number here is a sample: it only covers the players checked."""
import re
import time

FACTIONS = 144       # the biggest by respect, each checked about every 20 minutes
PER_RUN = 36         # faction checks per 5-minute run
LOOKUPS = 12         # known attackers looked up one by one per run
GAP_S = 0.3
FRESH_S = 30 * 60    # where someone is counts for this long
KEEP_S = 7 * 86400
MUG_S, LEAVE_S = 37 * 60, 21 * 60  # usual hospital time after a mugging and after being attacked and left, from our own log

PLACES = [("mex", r"mexic"), ("cay", r"cayman"), ("can", r"canad"), ("haw", r"hawai"), ("uni", r"british|united kingdom|\buk\b"),
          ("arg", r"argentin"), ("swi", r"swiss|switz"), ("jap", r"japan"), ("chi", r"chin(?:a|ese)"),
          ("uae", r"emirat|\buae\b|dubai"), ("sou", r"south africa")]
HIT = re.compile(r"\b(mugged|attacked|hospitali[sz]ed)\s+by\s+(.+)", re.I | re.S)


def read_status(st):
    """(country code or None, 'in' | 'out' | 'back' | None, hit or None, understood)."""
    text, state = str(st.get("description") or ""), str(st.get("state") or "")
    low = text.lower()
    code = next((c for c, p in PLACES if re.search(p, low)), None)
    if state == "Traveling":
        place = "back" if re.search(r"\bto torn\b", low) else "out"
        return (code, place, None, True) if code else (None, None, None, False)
    if state == "Abroad":
        return (code, "in", None, True) if code else (None, None, None, False)
    if state != "Hospital":
        return None, None, None, True
    if not code:  # "In hospital for 12 mins" is Torn's own hospital
        return None, None, None, low.startswith("in hospital")
    details = str(st.get("details") or "")
    m = HIT.search(details)
    if not m:  # an overdose, a lost fight they started, and so on
        return code, "in", None, True
    who = re.search(r"XID=(\d+)", details)
    name = re.sub(r"<[^>]+>", "", m.group(2)).strip(" .")
    return code, "in", {"kind": "mugged" if m.group(1).lower() == "mugged" else "hurt",
                        "left": m.group(1).lower() == "attacked", "by": int(who.group(1)) if who else None, "name": name[:40]}, True


def note(d, pid, name, level, st, now, last):
    """Stores one player's status. Returns a row for the log when it's a new hit or a text we couldn't read."""
    code, place, hit, ok = read_status(st)
    pid = str(pid)
    raw = {"description": str(st.get("description") or "")[:200], "details": re.sub(r"<[^>]+>", "", str(st.get("details") or ""))[:200]}
    if pid in d["muggers"]:
        d["muggers"][pid].update(name=name, level=level, code=code, place=place, seen=int(now))
    if code:
        d["people"][pid] = [code, place, int(now)]
    else:
        d["people"].pop(pid, None)
    if not ok:
        if len(d["unread"]) < 20 and raw["description"] not in d["unread"]:
            d["unread"].append(raw["description"])
            return {"kind": "unread", "country": None, "hit_at": int(now), "attacker_id": None, **raw}
        return None
    if not hit:
        return None
    until = int(st.get("until") or 0)
    if any(h["victim"] == pid and h["kind"] == hit["kind"] and h["by"] == hit["by"] and until <= h["until"] + 300 for h in d["hits"]):
        return None  # still the same hospital stay
    if not until:
        at = now
    elif hit["kind"] == "mugged" or hit["left"]:
        at = min(now, until - (MUG_S if hit["kind"] == "mugged" else LEAVE_S))
    else:  # hospital time varies too much to work back from: some time since the last check
        at = now if last else now - 3 * 3600
    at = int(max(at, last or 0))
    d["hits"].append({"at": at, "code": code, "victim": pid, "kind": hit["kind"], "by": hit["by"], "name": hit["name"], "until": until})
    if hit["by"]:
        d["muggers"].setdefault(str(hit["by"]), {"name": hit["name"], "level": None, "code": None, "place": None, "seen": 0})
    return {"kind": hit["kind"], "country": code, "hit_at": at, "attacker_id": hit["by"], **raw}


def scan(d, torn, now=None, budget_s=25, own=(), sleep=time.sleep):
    """One run: the next factions in turn, then the known attackers checked longest ago. Changes `d`, returns rows for the log."""
    now = now or time.time()
    for k, v in (("people", {}), ("hits", []), ("muggers", {}), ("seen", {}), ("size", {}), ("unread", [])):
        d.setdefault(k, v)
    start, rows, fails = time.time(), [], 0
    for a in own:  # people who attacked you abroad are worth watching too
        d["muggers"].setdefault(str(a), {"name": None, "level": None, "code": None, "place": None, "seen": 0})
    if now - d.get("listed", 0) > 86400:
        ids = []
        for off in range(0, FACTIONS, 100):
            ids += [f["id"] for f in torn(f"https://api.torn.com/v2/torn/factionhof?cat=respect&limit=100&offset={off}").get("factionhof") or []]
        if ids:
            d["factions"], d["listed"] = ids[:FACTIONS], int(now)
            keep = {str(f) for f in d["factions"]}
            d["seen"] = {k: v for k, v in d["seen"].items() if k in keep}
            d["size"] = {k: v for k, v in d["size"].items() if k in keep}

    last_hit = {}
    for h in d["hits"]:
        if h["by"]:
            last_hit[str(h["by"])] = max(last_hit.get(str(h["by"]), 0), h["at"])

    def overdue(pid):
        ago = now - last_hit.get(pid, 0)
        return (now - d["muggers"][pid]["seen"]) / (1 if ago < 6 * 3600 else 2 if ago < 86400 else 4)

    facs = sorted(d.get("factions") or [], key=lambda f: d["seen"].get(str(f), 0))[:PER_RUN]
    people = sorted((p for p in d["muggers"] if now - d["muggers"][p]["seen"] > 240), key=overdue, reverse=True)[:LOOKUPS]
    jobs = [("f", f) for f in facs]
    for i, p in enumerate(people):  # mixed in, so a short run still covers both
        jobs.insert(min(len(jobs), i * 4), ("p", p))
    for kind, x in jobs:
        if time.time() - start > budget_s or fails >= 4:
            break
        try:
            if kind == "f":
                members = torn(f"https://api.torn.com/v2/faction/{x}/members?striptags=false").get("members") or []
                last = d["seen"].get(str(x))
                for m in members:
                    rows.append(note(d, m["id"], m.get("name"), m.get("level"), m.get("status") or {}, now, last))
                d["seen"][str(x)], d["size"][str(x)] = int(now), len(members)
            else:
                p = torn(f"https://api.torn.com/v2/user/{x}/basic?striptags=false").get("profile") or {}
                rows.append(note(d, x, p.get("name"), p.get("level"), p.get("status") or {}, now, d["muggers"][x]["seen"]))
                d["muggers"][x]["seen"] = int(now)
            fails = 0
        except Exception as e:
            fails += 1
            print("danger scan:", e)
            if "error 5:" in str(e) or "429" in str(e):  # over Torn's calls-per-minute limit: leave the rest for the next run
                break
            if kind == "f":
                d["seen"][str(x)] = int(now)  # a faction that's gone must not block the queue
            else:
                d["muggers"][x]["seen"] = int(now)
        sleep(GAP_S)

    d["hits"] = [h for h in d["hits"] if now - h["at"] < KEEP_S]
    d["people"] = {k: v for k, v in d["people"].items() if now - v[2] < FRESH_S}
    live = {str(h["by"]) for h in d["hits"] if h["by"]} | {str(a) for a in own}
    d["muggers"] = {k: v for k, v in d["muggers"].items() if k in live}
    d["at"] = int(now)
    return [{"ts": int(now), **r} for r in rows if r]


def city(d, code, now):
    """What the sample shows for one country."""
    hits = [h for h in d.get("hits") or [] if h["code"] == code]
    def count(kind, secs):
        return sum(h["kind"] == kind and now - h["at"] <= secs for h in hits)
    places = [v[1] for v in (d.get("people") or {}).values() if v[0] == code and now - v[2] <= FRESH_S]
    known = []
    for pid, m in (d.get("muggers") or {}).items():
        if m.get("code") == code and m.get("place") in ("in", "out") and now - m["seen"] <= FRESH_S:
            mine = [h for h in d["hits"] if str(h["by"]) == pid]
            known.append({"id": int(pid), "name": m["name"], "level": m["level"], "place": m["place"], "seen": m["seen"],
                          "hits": len(mine), "last": max((h["at"] for h in mine), default=None)})
    known.sort(key=lambda m: (m["place"] != "in", -m["hits"]))
    recent = sorted(hits, key=lambda h: -h["at"])[:8]
    return {"here": places.count("in"), "coming": places.count("out"), "leaving": places.count("back"),
            "mugged_15m": count("mugged", 900), "mugged_1h": count("mugged", 3600), "mugged_24h": count("mugged", 86400),
            "hurt_1h": count("hurt", 3600), "hurt_24h": count("hurt", 86400), "muggers": known,
            "recent": [{"at": h["at"], "kind": h["kind"], "by": h["by"], "name": h["name"]} for h in recent]}


def checked(d, now):
    """(players, factions) behind the numbers right now."""
    fresh = [k for k, t in (d.get("seen") or {}).items() if now - t <= FRESH_S]
    return sum(d["size"].get(k, 0) for k in fresh), len(fresh)


def line(d, code, name, now):
    """One line for Telegram, or "" when the sample is old or shows nothing."""
    players, _ = checked(d, now)
    if not players:
        return ""
    c = city(d, code, now)
    there, coming = (sum(m["place"] == p for m in c["muggers"]) for p in ("in", "out"))
    bits = []
    if there:
        bits.append(f"{there} known attacker{'s' * (there > 1)} there now")
    if coming:
        bits.append(f"{coming} flying in")
    if c["mugged_1h"] or c["hurt_1h"]:
        bits.append(f"{c['mugged_1h']} mugged and {c['hurt_1h']} attacked in the last hour")
    return f"Danger in {name}: {', '.join(bits)} (from {players:,} players checked)." if bits else ""
