"""Torn goal dashboard server (Cloud Run).

- /api/*        password-protected API for the dashboard (live Torn data, BigQuery history, market, travel, config)
- /tasks/track  called every 5 min by Cloud Scheduler: snapshot -> BigQuery, Telegram alerts, market scan

Read-only: it only reads the official Torn API and never takes actions in the game.
The Torn API key lives in Secret Manager and never reaches the browser.
"""
import datetime
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from flask import Flask, jsonify, request
from google.cloud import bigquery, storage

import danger
import forum
import merits
import plan
import restock

PROJECT = os.environ.get("PROJECT", "")
BUCKET = os.environ.get("BUCKET", "")
DATASET = os.environ.get("DATASET", "torn")
ORIGINS = {o.strip() for o in re.split(r"[;,]", os.environ.get("ALLOWED_ORIGINS", "https://sydrab.github.io;null")) if o.strip()}


def secret(name):
    v = os.environ.get(name, "").strip()
    return "" if v.lower() in ("", "-", "none", "skip") else v


TORN_KEY = secret("TORN_API_KEY")
PASSWORD = secret("DASHBOARD_PASSWORD")
TASK_TOKEN = secret("TASK_TOKEN")
TG_TOKEN = secret("TELEGRAM_BOT_TOKEN")
TG_CHAT = secret("TELEGRAM_CHAT_ID")

CRIME_GOALS = ["graffiti skill 35 by 2027-01-03", "graffiti skill 50 by 2027-01-15", "shoplifting skill 30 by 2027-01-15"]
DEFAULT_CFG = {
    "using_xanax": False,
    "cash_max": 200000,
    "fee_pct": 5,
    "deal_pct": 8,
    "min_qty": 10,        # buy alert only when at least this many units sit near the lowest price
    "sell_list": [],      # items you hold and want a sell-high alert for
    # goals scorecard: daily targets per IST day, plus dated goals as "<what> <target> by YYYY-MM-DD"
    "targets": {"nerve_day": 125, "energy_day": 400, "jump_day": 1, "xanax_day": 0, "travel_profit_day": 2000000},
    "dated_goals": ["total stats 4500 by 2027-01-03", *CRIME_GOALS],
    "island_until": "",          # rented private island with airstrip and pilot: "YYYY-MM-DD HH:MM" IST, blank = none
    "xanax_stack": "",           # day a Xanax stack starts, "YYYY-MM-DD" IST: 4 Xanax, then one big candy jump. Blank = none
    "plan_ist": "12:00",         # the plan is sent when you wake up; this is the fallback if no wake-up is seen by then
    "goal_check_ist": "21:00",   # evening Telegram: what's still behind today
    "bedtime_ist": "23:30",      # overnight run: outbound must LAND before this (you buy awake), return flies while you sleep
    "overnight_trip": "UAE",
    # forum tracker: 1 Announcements, 2 General Discussion, 3 the questions forum, 61 Tutorials & Guides
    "forum_ids": [1, 2, 3, 61],
    "forum_digest_ist": "09:00",
    "forum_topics": ["travel", "flying", "plushie", "flower", "private island", "airstrip", "xanax", "ecstasy", "happy jump",
                     "candy", "gym", "shoplifting", "binder", "organized crime", "OC", "stock", "bank", "update", "bug"],
    "restock_watch": ["Meteorite Fragment"],  # "leave now" messages timed to the next restock. The day is planned around the first one
    "market_every_min": 30,
    "watchlist": ["Xanax", "Ecstasy", "Lollipop", "Box of Chocolates", "Bag of Bon Bons", "Energy Drink",
                  "Camel Plushie", "Panda Plushie", "Lion Plushie", "Dahlia", "Orchid", "Ceibo Flower", "Edelweiss"],
}
USER_URL = ("https://api.torn.com/user/?selections=profile,bars,cooldowns,travel,money,battlestats,"
            "workstats,education,networth,refills,stocks")
# code: [name, standard one-way minutes (table), Torn country id, standard ticket $ (table, used until your log has one)]
FLY_META = {"mex": (2, 6500), "cay": (12, 10000), "can": (9, 9000), "haw": (3, 11000), "uni": (10, 18000),
            "arg": (7, 21000), "swi": (8, 27000), "jap": (5, 32000), "chi": (6, 35000), "uae": (11, 32000), "sou": (4, 40000)}
FLY = {"mex": ["Mexico", 26], "cay": ["Cayman Islands", 35], "can": ["Canada", 41], "haw": ["Hawaii", 134],
       "uni": ["United Kingdom", 159], "arg": ["Argentina", 167], "swi": ["Switzerland", 175], "jap": ["Japan", 225],
       "chi": ["China", 242], "uae": ["UAE", 271], "sou": ["South Africa", 297]}

UA = "Mozilla/5.0 (compatible; torn-goal-dashboard/1.0; +https://github.com/SydRab/torn-goal-dashboard)"

app = Flask(__name__)
_clients = {}
_cache = {}
_forecasts = {}
_fails = {}


# ---------------------------------------------------------------- helpers
def bq():
    if "bq" not in _clients:
        _clients["bq"] = bigquery.Client(project=PROJECT)
    return _clients["bq"]


def bucket():
    if "gcs" not in _clients:
        _clients["gcs"] = storage.Client(project=PROJECT)
    return _clients["gcs"].bucket(BUCKET)


def gcs_get(name, default):
    try:
        return json.loads(bucket().blob(name).download_as_text())
    except Exception:
        return default


def gcs_put(name, data):
    bucket().blob(name).upload_from_string(json.dumps(data), content_type="application/json")


def cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val


def torn(url):
    sep = "&" if "?" in url else "?"
    full = f"{url}{sep}key={urllib.parse.quote(TORN_KEY)}&comment=goaldash"
    req = urllib.request.Request(full, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Torn API refused the request (HTTP {e.code}). If this keeps happening, Torn may be blocking Google Cloud servers.") from None
    if "error" in d:
        raise RuntimeError(f"Torn API error {d['error']['code']}: {d['error']['error']}")
    return d


def now_iso(t=None):
    return datetime.datetime.fromtimestamp(t or time.time(), datetime.timezone.utc).isoformat()


def to_int(x):
    try:
        return None if x is None else int(round(float(x)))
    except (TypeError, ValueError):
        return None


def to_float(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def money(n):
    return f"${n:,.0f}"


def get_cfg():
    saved = gcs_get("config.json", {})
    cfg = {**DEFAULT_CFG, **saved}
    cfg["targets"] = {**DEFAULT_CFG["targets"], **(saved.get("targets") or {})}
    return cfg


SETTINGS_V = 3  # bump together with new values below to change saved settings once on the next deploy
SELL_SEED = ["Tribulus Omanense", "Camel Plushie", "Shark Fin", "Binder"]  # what the log shows you selling most, plus Binder
ISLAND_SEED = "2027-01-03 19:30"
TARGET_SEED = {"nerve_day": 125, "energy_day": 400, "jump_day": 1, "xanax_day": 0, "travel_profit_day": 3000000}
STATS_GOAL_SEED = "total stats 4500 by 2027-01-03"
STACK_SEED = "2026-12-28"


def update_saved_settings(state):
    """New goals, written into the saved settings once per version. Later edits in Settings are never overwritten."""
    done = state.get("settings_v") or 0
    if done >= SETTINGS_V:
        return
    saved = gcs_get("config.json", {})
    if not saved:  # a failed read looks the same as no settings, and writing now could wipe them: try next run
        return
    goals = saved.get("dated_goals") or DEFAULT_CFG["dated_goals"]
    if done < 1:  # island week
        old = saved.get("sell_list") or []
        saved["sell_list"] = [*old, *(x for x in SELL_SEED if x.lower() not in {str(o).lower() for o in old})]
        saved["island_until"] = ISLAND_SEED
        saved["targets"] = {**(saved.get("targets") or {}), **TARGET_SEED}
        goals = [STATS_GOAL_SEED, *(g for g in goals if not str(g).lower().startswith("total stats"))]
    if done < 2:  # crime plan: shoplifting 25 was reached on 26 Dec
        goals = [g for g in goals if not str(g).lower().startswith(("shoplifting skill", "graffiti skill"))]
        goals = [*goals, *CRIME_GOALS]
    saved["dated_goals"] = goals
    saved["xanax_stack"] = STACK_SEED
    gcs_put("config.json", saved)
    state["settings_v"] = SETTINGS_V


def island_end(cfg):
    """End of the island rental as a timestamp while it's active, else None."""
    try:
        end = datetime.datetime.strptime(str(cfg.get("island_until") or "").strip(), "%Y-%m-%d %H:%M").replace(tzinfo=IST).timestamp()
    except ValueError:
        return None
    return end if end > time.time() else None


def telegram(text):
    print("ALERT:", text)
    if not (TG_TOKEN and TG_CHAT):
        return
    body = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": text}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", body, headers={"User-Agent": UA}), timeout=15)
    except Exception as e:
        print("Telegram send failed:", type(e).__name__)


def bq_load(table, rows):
    if not rows:
        return
    cfg = bigquery.LoadJobConfig(write_disposition="WRITE_APPEND")
    bq().load_table_from_json(rows, f"{PROJECT}.{DATASET}.{table}", job_config=cfg).result()


def bq_query(sql, params=()):
    cfg = bigquery.QueryJobConfig(query_parameters=list(params))
    return [dict(r) for r in bq().query(sql, job_config=cfg).result()]


# ---------------------------------------------------------------- Torn data
def torn_static():
    d = torn("https://api.torn.com/torn/?selections=bank,stocks,education")
    pt_low = None
    try:
        pm = torn("https://api.torn.com/market/?selections=pointsmarket").get("pointsmarket", {})
        costs = [o.get("cost") for o in pm.values() if o.get("cost")]
        pt_low = min(costs) if costs else None
    except Exception as e:
        print("pointsmarket:", e)
    edu = {i: {"name": c.get("name"), "code": c.get("code", ""), "dur": c.get("duration")} for i, c in (d.get("education") or {}).items()}
    stk = {i: {"name": s.get("name"), "acr": s.get("acronym"), "price": s.get("current_price"), "ben": s.get("benefit") or {}}
           for i, s in (d.get("stocks") or {}).items()}
    return {"bank": d.get("bank") or {}, "edu": edu, "stk": stk, "ptLow": pt_low, "_t": int(time.time() * 1000)}


def items():
    def load():
        d = torn("https://api.torn.com/torn/?selections=items")
        return {i: [v.get("name"), v.get("market_value") or 0] for i, v in d.get("items", {}).items()}
    return cached("items", 86400, load)


def fetch_user():
    u = torn(USER_URL)
    # Torn returns the "bars" selection as top-level energy/nerve/happy/life/chain keys
    if not u.get("bars"):
        u["bars"] = {k: u[k] for k in ("energy", "nerve", "happy", "life", "chain") if isinstance(u.get(k), dict)}
    return u


def user_data(max_age=20):
    return cached("user", max_age, fetch_user)


def scan_market(cfg):
    cat = items()
    by_name = {v[0].lower(): k for k, v in cat.items() if v[0]}
    fee = cfg["fee_pct"] / 100
    rows = []
    names = list(dict.fromkeys([*cfg["watchlist"], *cfg.get("sell_list", []), *(cfg.get("restock_watch") or [])]))
    for name in names:
        iid = by_name.get(str(name).lower())
        if not iid:
            continue
        try:
            d = torn(f"https://api.torn.com/v2/market/{iid}/itemmarket")
        except Exception as e:
            print("market", name, e)
            continue
        listings = (d.get("itemmarket") or {}).get("listings") or d.get("listings") or []
        listings = sorted(listings, key=lambda x: x.get("price") or 0)
        mv = cat[iid][1]
        low = listings[0].get("price") if listings else None
        pct = ((mv * (1 - fee) - low) / low * 100) if low else None
        depth = sum(int(x.get("amount") or 0) for x in listings if low and (x.get("price") or 0) <= low * 1.02)
        rows.append({"ts": now_iso(), "item_id": int(iid), "item": cat[iid][0], "lowest": to_int(low),
                     "lowest_qty": to_int(listings[0].get("amount")) if listings else None, "depth_qty": depth,
                     "market_value": to_int(mv), "profit_pct": to_float(pct)})
        time.sleep(0.6)
    return rows


def fetch_oc(u):
    """Your current organized crime (Torn API v2). None if the key can't read it."""
    try:
        d = torn("https://api.torn.com/v2/user/organizedcrime")
    except Exception as e:
        print("oc:", e)
        return None
    oc = d.get("organizedCrime") or d.get("organized_crime")
    if not oc:
        return {"in_oc": False}
    me = u.get("player_id")
    slot = {}
    for sl in oc.get("slots") or []:
        uid = sl.get("user_id") or (sl.get("user") or {}).get("id")
        if me and uid == me:
            slot = sl
    return {"in_oc": True, "oc_id": to_int(oc.get("id")), "name": oc.get("name"), "difficulty": to_int(oc.get("difficulty")),
            "status": oc.get("status"), "ready_at": to_int(oc.get("ready_at")), "position": slot.get("position"),
            "pass_rate": to_int(slot.get("checkpoint_pass_rate") or slot.get("success_chance"))}


def log_oc(state, oc):
    if oc is None:
        return
    key = json.dumps([oc.get(k) for k in ("in_oc", "oc_id", "status", "position", "pass_rate")])
    if state.get("oc_key") == key:
        return
    row = {"ts": now_iso(), **{k: oc.get(k) for k in ("in_oc", "oc_id", "name", "difficulty", "status", "position", "pass_rate")},
           "ready_at": now_iso(oc["ready_at"]) if oc.get("ready_at") else None}
    bq_load("oc_status", [row])
    state["oc_key"] = key


IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
GOAL_RE = re.compile(r"^\s*(.+?)\s+([\d,.]+)\s*([kmb])?\s+by\s+(\d{4}-\d{2}-\d{2})\s*$", re.I)
STAT_COLS = {"total stats": "total", "stats": "total", "total": "total", "strength": "strength", "defense": "defense",
             "defence": "defense", "speed": "speed", "dexterity": "dexterity", "level": "level", "nerve": "nerve_max",
             "max nerve": "nerve_max", "nnb": "nerve_max"}


def goals_payload(cfg):
    """Targets vs actuals: daily rows from goals_daily, dated goals with pace and projection."""
    def load():
        days = bq_query(f"SELECT * FROM `{PROJECT}.{DATASET}.goals_daily` WHERE day >= DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 13 DAY) ORDER BY day")
        snap = bq_query(f"""SELECT
            ARRAY_AGG(STRUCT(ts, total, strength, defense, speed, dexterity, level, nerve_max) ORDER BY ts DESC LIMIT 1)[OFFSET(0)] cur,
            ARRAY_AGG(STRUCT(ts, total, strength, defense, speed, dexterity, level, nerve_max)
                      ORDER BY ABS(TIMESTAMP_DIFF(ts, TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY), SECOND)) LIMIT 1)[OFFSET(0)] old
            FROM `{PROJECT}.{DATASET}.snapshots` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 8 DAY)""")
        skills = bq_query(f"SELECT crime, skill, skill_7d_ago FROM `{PROJECT}.{DATASET}.crime_skills` ORDER BY skill DESC")
        for d in days:
            d["day"] = d["day"].isoformat()
        return days, (snap[0] if snap else {}), skills
    days, snap, skills = cached("goals", 300, load)
    today = datetime.datetime.now(IST).date()
    dated = []
    for line in cfg.get("dated_goals") or []:
        m = GOAL_RE.match(str(line))
        if not m:
            dated.append({"label": str(line), "error": "Write it as: <what> <number> by YYYY-MM-DD"})
            continue
        what, num, mult, by = m.group(1).strip().lower(), m.group(2), (m.group(3) or "").lower(), m.group(4)
        target = float(num.replace(",", "")) * {"k": 1e3, "m": 1e6, "b": 1e9}.get(mult, 1)
        cur = pace = None
        if what in STAT_COLS and snap.get("cur"):
            col = STAT_COLS[what]
            c, o = snap["cur"], snap.get("old") or snap["cur"]
            cur = c.get(col)
            span = max((c["ts"] - o["ts"]).total_seconds() / 86400, 0)
            pace = (cur - (o.get(col) or 0)) / span if span >= 0.5 and cur is not None else None
        else:
            crime = re.sub(r"\s*skill$", "", what)
            for sk in skills:
                if sk["crime"] == crime:
                    cur, pace = sk["skill"], (sk["skill"] - sk["skill_7d_ago"]) / 7
        days_left = (datetime.date.fromisoformat(by) - today).days
        row = {"label": str(line).strip(), "what": what, "target": target, "by": by, "days_left": days_left,
               "current": cur, "pace": pace}
        if cur is None:
            row["error"] = "No data for this yet (check the spelling)"
        else:
            row["need_per_day"] = (target - cur) / days_left if days_left > 0 else None
            row["projected"] = cur + pace * max(days_left, 0) if pace is not None else None
            row["on_track"] = cur >= target or (row["projected"] is not None and row["projected"] >= target)
        dated.append(row)
    return {"targets": cfg["targets"], "days": days, "dated": dated, "skills": skills}


def behind_today(cfg):
    g = goals_payload(cfg)
    t, today = g["targets"], (g["days"][-1] if g["days"] else {})
    rows = [("Nerve", today.get("nerve", 0), t.get("nerve_day"), "{:,.0f}"),
            ("Energy trained", today.get("energy", 0), t.get("energy_day"), "{:,.0f}"),
            ("Candy jumps", today.get("jumps", 0), t.get("jump_day"), "{:,.0f}"),
            ("Xanax", today.get("xanax", 0), t.get("xanax_day"), "{:,.0f}"),
            ("Travel profit", today.get("travel_profit", 0), t.get("travel_profit_day"), "${:,.0f}")]
    return [(n, a, tg, fm) for n, a, tg, fm in rows if tg and a < tg], g


def at_ist(hhmm, window_min):
    try:
        h, m = (int(x) for x in str(hhmm).split(":"))
    except ValueError:
        return False
    now = datetime.datetime.now(IST)
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return start <= now < start + datetime.timedelta(minutes=window_min)


AIRSTRIP_SPEED, AIRSTRIP_SLOTS = 0.7, 5
STOCK_MIN = 20  # fewer units than this abroad counts as sold out (the abroad_switches view uses the same number)


def flight_mins(code, prof, island):
    """(out, back, measured) in minutes: your logged times, else the standard table x your speed factor.
    With the island's airstrip: logged airstrip flights if there are any, else 70% of the standard time."""
    p = prof.get(FLY_META[code][0]) or {}
    if island and p.get("air_out_secs"):
        return p["air_out_secs"] / 60, (p.get("air_back_secs") or p["air_out_secs"]) / 60, True
    ratios = sorted(q["out_secs"] / 60 / FLY[c][1] for c, (cid, _) in FLY_META.items() for q in [prof.get(cid)] if q and q.get("out_secs"))
    out = p["out_secs"] / 60 if p.get("out_secs") else FLY[code][1] * (ratios[len(ratios) // 2] if ratios else 1.0)
    back = p["back_secs"] / 60 if p.get("back_secs") else out
    k = AIRSTRIP_SPEED if island else 1
    return out * k, back * k, bool(p.get("out_secs"))


def country_code(name):
    n = str(name or "").strip().lower()
    n = {"united arab emirates": "uae", "dubai": "uae", "uk": "uni"}.get(n, n)
    return next((c for c, v in FLY.items() if n in (c, v[0].lower())), None)


def overnight_one_way_min(dest, cfg):
    try:
        prof, _ = travel_profile()
    except Exception:
        prof = {}
    return flight_mins(country_code(dest) or "uae", prof, island_end(cfg))[0]


def leave_by_ist(bedtime, minutes_before):
    try:
        h, m = (int(x) for x in str(bedtime).split(":"))
    except ValueError:
        return None
    t = (h * 60 + m - int(round(minutes_before))) % (24 * 60)
    return f"{t // 60:02d}:{t % 60:02d}"


def timed_reminders(state, cfg, u, oc):
    """Once-a-day reminders at your IST times, plus a 6-hourly nag while you're not in an OC."""
    sent, now, day = 0, time.time(), datetime.datetime.now(IST).date().isoformat()
    r = state.setdefault("reminders", {})
    if at_ist(cfg.get("goal_check_ist", "21:00"), 180) and r.get("goal_check") != day:
        behind, _ = behind_today(cfg)
        if stack_taken(state) is not None:
            behind = [b for b in behind if b[0] not in STACK_PAUSES]
        if behind:
            telegram("Goal check, still behind today:\n" + "\n".join(
                f"{n}: {fm.format(a)} of {fm.format(tg)}" for n, a, tg, fm in behind))
        else:
            telegram("Goal check: every daily target is hit today.")
        r["goal_check"], sent = day, sent + 1
    flying = (u.get("travel", {}).get("time_left") or 0) > 0
    dest = str(cfg.get("overnight_trip", "UAE"))
    one_way = overnight_one_way_min(dest, cfg)
    leave = leave_by_ist(cfg.get("bedtime_ist", "23:30"), one_way + 15)  # 15 min to buy and turn around
    if leave and at_ist(leave, 60) and r.get("overnight") != day and not oc_hold(oc_due(oc, state), now, 2 * one_way + 30):
        big_jump = stack_taken(state) == plan.STACK and max((u.get("cooldowns") or {}).get(k) or 0 for k in ("drug", "booster")) < 7 * 3600
        if not flying and not big_jump:  # the stack jump needs you in Torn
            telegram(f"Overnight run: leave for {dest} by {leave} IST. You land about 15 minutes before your "
                     f"{cfg.get('bedtime_ist', '23:30')} bedtime: buy, start the return flight, then sleep while it flies home.")
            sent += 1
        r["overnight"] = day
    if oc is not None and oc.get("in_oc"):
        r["no_oc"] = 0
    elif oc is not None and now - r.get("no_oc", 0) >= 6 * 3600:
        if r.get("no_oc"):  # the first one is sent by the normal alert on change
            telegram(MESSAGES["no_oc"])
            sent += 1
        r["no_oc"] = now
    return sent


def market_alerts(state, cfg, now):
    """Telegram when an item ENTERS its buy or sell band (not every scan it stays there); 6 h cooldown per item."""
    seen, prev = state.setdefault("mkt_seen", {}), state.get("mkt_sig", {})
    state.pop("deals", None)
    cur, sent = {}, 0
    for m in market_view(cfg):
        if not m["signal"]:
            continue
        key = f"{m['id']}:{m['signal']}"
        cur[key] = True
        if prev.get(key) or now - seen.get(key, 0) < 6 * 3600:
            continue
        if m["signal"] == "buy":
            telegram(f"Buy window: {m['name']} at {money(m['low'])}, {m['qty']} units near that price. "
                     f"Its 7-day low band is {money(m['p20'])}, typical {money(m['med7'])}.")
        else:
            telegram(f"Sell window: {m['name']} cheapest listing is {money(m['low'])}, in its 7-day high band "
                     f"(typical {money(m['med7'])}). List just under {money(m['low'])}.")
        seen[key] = now
        sent += 1
    state["mkt_sig"] = cur
    return sent


def snapshot_row(u):
    b = u.get("bars", {})
    return {
        "ts": now_iso(), "level": to_int(u.get("level")),
        "strength": to_float(u.get("strength")), "defense": to_float(u.get("defense")),
        "speed": to_float(u.get("speed")), "dexterity": to_float(u.get("dexterity")), "total": to_float(u.get("total")),
        "manual_labor": to_int(u.get("manual_labor")), "intelligence": to_int(u.get("intelligence")),
        "endurance": to_int(u.get("endurance")),
        "energy": to_int(b.get("energy", {}).get("current")), "nerve": to_int(b.get("nerve", {}).get("current")),
        "nerve_max": to_int(b.get("nerve", {}).get("maximum")), "happy": to_int(b.get("happy", {}).get("current")),
        "energy_max": to_int(b.get("energy", {}).get("maximum")), "happy_max": to_int(b.get("happy", {}).get("maximum")),
        "cash": to_int(u.get("money_onhand")), "points": to_int(u.get("points")),
        "bank": to_int((u.get("city_bank") or {}).get("amount")), "vault": to_int(u.get("vault_amount")),
        "networth": to_int((u.get("networth") or {}).get("total")),
    }


def flags(u, cfg, oc=None):
    b, cd, tr = u.get("bars", {}), u.get("cooldowns", {}), u.get("travel", {})
    in_torn = (tr.get("time_left") or 0) == 0 and tr.get("destination", "Torn") in ("Torn", "Torn City", None)
    cb = u.get("city_bank") or {}
    f = {}
    if "energy" in b:
        f["energy"] = b["energy"]["current"] >= b["energy"]["maximum"]
    if "nerve" in b:
        f["nerve"] = b["nerve"]["current"] >= b["nerve"]["maximum"] and in_torn
    if "energy" in b:
        f["energy_soon"] = 0 < (b["energy"].get("fulltime") or 0) <= 1800
    if "happy" in b:
        f["happy"] = b["happy"]["current"] > b["happy"]["maximum"]
    f["booster"] = cd.get("booster", 0) == 0
    if cfg.get("using_xanax"):
        f["drug"] = cd.get("drug", 0) == 0
    f["edu"] = u.get("education_timeleft") == 0 and not u.get("education_current")
    f["flying"] = (tr.get("time_left") or 0) > 0  # "landed" = flying -> not flying, worked out in task_track
    f["bank"] = (not cb.get("amount")) or cb.get("time_left", 0) == 0
    f["cash"] = (u.get("money_onhand") or 0) > cfg["cash_max"]
    if oc is not None:
        f["no_oc"] = not oc.get("in_oc")
        ra = oc.get("ready_at") or 0
        f["oc_soon"] = bool(oc.get("in_oc")) and 0 < ra - time.time() <= 3600
    return f


MESSAGES = {
    "energy": "Energy is full. Time to train.",
    "nerve": "Nerve is full. Time for crimes.",
    "happy": "Happy is over max. Train before the next quarter-hour tick.",
    "booster": "Booster cooldown is clear.",
    "drug": "Drug cooldown is clear.",
    "edu": "No course running. Enroll in the next one.",
    "landed": "You're home. List what you bought, spend nerve, then gym. Save the energy if a candy jump is close. Fly again within 20 minutes.",
    "landed_stack": "You're home. List what you bought and spend nerve. Don't train or attack: you're stacking energy.",
    "energy_soon": "Energy is full in under 30 minutes. Plan your gym session.",
    "no_oc": "You're not in an organized crime. Join one on the faction OC page.",
    "oc_soon": "Your OC is ready within the hour. Stay in Torn, don't fly.",
    "bank": "City Bank investment is free. Reinvest.",
    "cash": "Cash on hand can be mugged. Buy points with it (on 2 Jan you got 99.8% back when you sold them), or move it to the faction.",
}



# ---------------------------------------------------------------- event log + lifetime stats
def log_page(frm=None, to=None):
    url = "https://api.torn.com/user/?selections=log"
    if frm:
        url += f"&from={int(frm)}"
    if to:
        url += f"&to={int(to)}"
    raw = torn(url).get("log") or {}
    rows = []
    for lid, e in raw.items():
        ts = e.get("timestamp")
        if not ts:
            continue
        rows.append({"ts": now_iso(ts), "_t": int(ts), "log_id": str(lid), "log_type": to_int(e.get("log")),
                     "title": e.get("title"), "category": e.get("category"),
                     "data": json.dumps(e.get("data") or {}), "params": json.dumps(e.get("params") or {})})
    return rows


def strip(rows):
    return [{k: v for k, v in r.items() if k != "_t"} for r in rows]


def sync_log(state, budget_s=50):
    """Backfills the whole event log (newest to oldest), then keeps it current. Duplicates are removed by the log_clean view."""
    st = state.setdefault("log", {})
    if st.get("error_until", 0) > time.time():
        return 0
    start, loaded = time.time(), 0
    try:
        # new entries since the last run
        if st.get("newest"):
            to = None
            while time.time() - start < budget_s:
                rows = log_page(frm=st["newest"], to=to)
                rows = [r for r in rows if r["_t"] >= st["newest"]]
                if not rows:
                    break
                bq_load("log", strip(rows))
                loaded += len(rows)
                st["newest_seen"] = max(st.get("newest_seen", 0), max(r["_t"] for r in rows))
                if len(rows) < 100:
                    break
                to = min(r["_t"] for r in rows)
                time.sleep(0.7)
            st["newest"] = max(st["newest"], st.pop("newest_seen", 0))
        # backfill older history. v2: a short page no longer ends the backfill; only a page with nothing older does
        if st.get("backfill_v") != 2:
            st["backfill_v"], st["backfill_done"] = 2, False
        while not st.get("backfill_done") and time.time() - start < budget_s:
            rows = log_page(to=st.get("cursor"))
            if st.get("cursor"):
                rows = [r for r in rows if r["_t"] <= st["cursor"]]
            older = [r for r in rows if not st.get("cursor") or r["_t"] < st["cursor"]]
            st["last_page"] = len(rows)
            if not older:
                st["backfill_done"] = True
                break
            bq_load("log", strip(rows))
            loaded += len(rows)
            st["newest"] = max(st.get("newest") or 0, max(r["_t"] for r in rows))
            oldest = min(r["_t"] for r in rows)
            st["cursor"] = oldest
            st["backfilled"] = st.get("backfilled", 0) + len(rows)
            time.sleep(0.7)
        st.pop("error", None)
    except Exception as e:
        st["error"] = str(e)
        # short pause so a fixed key (e.g. a new Full Access key) is picked up within 30 minutes
        st["error_until"] = time.time() + 30 * 60
        print("log sync:", e)
    return loaded


def sync_item_values(state):
    """Once a day: market value of every Torn item -> item_values (used to price crime drops and trades)."""
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    if state.get("iv_day") == day:
        return 0
    d = torn("https://api.torn.com/torn/?selections=items").get("items") or {}
    rows = [{"day": day, "item_id": int(i), "name": v.get("name"), "type": v.get("type"),
             "market_value": to_int(v.get("market_value"))} for i, v in d.items()]
    bq_load("item_values", rows)
    state["iv_day"] = day
    return len(rows)


# ---------------------------------------------------------------- daily insight report (Telegram)
REPORT_V = 2  # bump to send one report right after a deploy
T = f"`{PROJECT}.{DATASET}"


def build_report():
    lines = ["Torn daily insights"]

    try:
        g = goals_payload(get_cfg())
        t = g["targets"]
        y = g["days"][-2] if len(g["days"]) >= 2 else None
        if y:
            def mark(a, tg):
                return "OK" if tg and a >= tg else "MISS"
            lines += ["", f"YESTERDAY vs TARGETS ({y['day']})",
                      f"{mark(y['nerve'], t['nerve_day'])} nerve {y['nerve']:,.0f}/{t['nerve_day']:,.0f}",
                      f"{mark(y['energy'], t['energy_day'])} energy trained {y['energy']:,.0f}/{t['energy_day']:,.0f}",
                      f"{mark(y.get('jumps', 0), t['jump_day'])} candy jump {y.get('jumps', 0)}/{t['jump_day']:g}",
                      f"{mark(y['travel_profit'], t['travel_profit_day'])} travel profit ${y['travel_profit']:,.0f}/${t['travel_profit_day']:,.0f}"]
        dg = [d for d in g["dated"] if not d.get("error")]
        if dg:
            lines += ["", "DATED GOALS"]
            for d in dg:
                proj = f", on pace for {d['projected']:,.0f}" if d.get("projected") is not None else ""
                need = f", need {d['need_per_day']:,.1f}/day" if d.get("need_per_day") and d["need_per_day"] > 0 else ""
                lines.append(f"{'ON TRACK' if d['on_track'] else 'BEHIND'}: {d['label']} (now {d['current']:,.0f}{need}{proj})")
    except Exception as e:
        print("report goals:", e)

    w = bq_query(f"""SELECT * FROM {T}.wasted_regen` WHERE hours_tracked >= 1
                     ORDER BY day DESC LIMIT 2""")
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).date()
    w = [r for r in w if r["day"] < today][:1] or w[:1]
    if w:
        r = w[0]
        label = "Yesterday" if r["day"] < today else "Today so far"
        lines += ["", f"WASTED REGEN ({label}, {r['hours_tracked']}h tracked)",
                  f"Energy full {r['energy_full_hours']}h = ~{r['energy_wasted']:.0f} E lost",
                  f"Nerve full {r['nerve_full_hours']}h = ~{r['nerve_wasted']:.0f} N lost"]

    p = bq_query(f"""SELECT crime, SUM(attempts) attempts, SUM(nerve) nerve, MAX(skill_now) skill,
                       ROUND(SUM(total_value) / SUM(nerve)) vpn, ROUND(100 * SUM(nerve) / SUM(SUM(nerve)) OVER ()) share
                     FROM {T}.profit_per_nerve` GROUP BY crime HAVING attempts >= 5 ORDER BY vpn DESC""")
    if p:
        lines += ["", "VALUE PER NERVE (14 days, cash + items)"]
        lines += [f"{r['crime']}: ${r['vpn']:,.0f}/N, {r['share']:.0f}% of your nerve, skill {r['skill']}" for r in p]
        best, top = p[0], max(p, key=lambda r: r["nerve"])
        if best["crime"] != top["crime"]:
            lines.append(f"Most nerve goes to {top['crime']} (${top['vpn']:,.0f}/N); {best['crime']} pays ${best['vpn']:,.0f}/N.")

    k = bq_query(f"""SELECT crime, COUNT(*) n, ROUND(100 * COUNTIF(NOT failed) / COUNT(*)) success, MAX(skill) skill FROM (
                       SELECT *, ROW_NUMBER() OVER (PARTITION BY crime ORDER BY ts DESC) rn FROM {T}.crime_attempts`
                       WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 14 DAY))
                     WHERE rn <= 30 GROUP BY crime HAVING n >= 10 ORDER BY success DESC""")
    hints = []
    for r in k:
        if r["success"] >= 95:
            hints.append(f"{r['crime']}: {r['success']:.0f}% over last {r['n']} - mastered, try its harder options")
        elif r["success"] < 60:
            hints.append(f"{r['crime']}: {r['success']:.0f}% over last {r['n']} - too hard for now, wasting nerve")
    if hints:
        lines += ["", "SKILL HINTS"] + hints

    g = bq_query(f"""SELECT stat, happy_state, SUM(energy) e, ROUND(SUM(gain), 1) gain, ROUND(SUM(gain) / SUM(energy), 3) gpe
                     FROM {T}.gym_sessions` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
                     GROUP BY stat, happy_state ORDER BY stat, happy_state""")
    if g:
        lines += ["", "GYM (7 days)"]
        lines += [f"{r['stat']} [{r['happy_state']}]: +{r['gain']} from {r['e']} E ({r['gpe']}/E)" for r in g]

    m = bq_query(f"""SELECT side, COUNT(*) n, ROUND(AVG(pct_vs_value), 1) avg_pct,
                       SUM(IF(pct_vs_value < -10, (market_value - price_each) * qty, 0)) left_on_table
                     FROM {T}.market_edge` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
                       AND pct_vs_value IS NOT NULL GROUP BY side""")
    if m:
        lines += ["", "MARKET EDGE (7 days, vs market value)"]
        for r in m:
            extra = f", ${r['left_on_table']:,.0f} sold >10% under value" if r["side"] == "sell" and r["left_on_table"] else ""
            lines.append(f"{r['side']}s: {r['n']}, average {r['avg_pct']:+}%{extra}")
    return "\n".join(lines)


def daily_report(state):
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")  # new UTC day = 05:30 IST
    if state.get("report_day") == day and state.get("report_v") == REPORT_V:
        return False
    telegram(build_report())
    state["report_day"], state["report_v"] = day, REPORT_V
    return True


def sync_personalstats(state):
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    if state.get("ps_day") == day:
        return False
    ps = torn("https://api.torn.com/user/?selections=personalstats").get("personalstats") or {}
    bq_load("personalstats", [{"ts": now_iso(), "day": day, "stats": json.dumps(ps)}])
    state["ps_day"] = day
    return True


# ---------------------------------------------------------------- forum tracker and guide reader
FORUM_URL = "https://api.torn.com/v2/forum"
GUIDES, ANNOUNCEMENTS = 61, 1
FORUM_EVERY_S = 3600
GUIDE_PAGES_MAX = 80  # backfill stops here even if Torn keeps returning pages


def forum_threads(fid, to=None):
    return forum.parse_threads(torn(f"{FORUM_URL}/{fid}/threads?limit=100&sort=DESC" + (f"&to={to}" if to else "")), fid, now_iso())


def forum_posts(fid, tid, total=0):
    """First page of a thread, plus the last page when it is longer than one page (20 posts)."""
    rows = forum.parse_posts(torn(f"{FORUM_URL}/{tid}/posts?offset=0"), fid, tid, now_iso())
    if total > 40:
        time.sleep(0.6)
        seen = {p["post_id"] for p in rows}
        last = forum.parse_posts(torn(f"{FORUM_URL}/{tid}/posts?offset={total - 20}"), fid, tid, now_iso())
        rows += [p for p in last if p["post_id"] not in seen]
    return rows


def forum_scan(fs, cfg):
    """Hourly: thread lists -> forum_threads, and an alert for each new announcement."""
    rows, errors = [], []
    for fid in cfg["forum_ids"]:
        try:
            got = forum_threads(fid)
        except Exception as e:
            errors.append(f"{fid}: {e}")
            continue
        rows += got
        if fid == ANNOUNCEMENTS and got:
            newest = max(t["thread_id"] for t in got)
            if fs.get("ann_id"):  # the first scan only sets the starting point
                for t in sorted(got, key=lambda t: t["thread_id"]):
                    if t["thread_id"] > fs["ann_id"]:
                        telegram(f"New Torn announcement: {t['title']}\n{forum.link(fid, t['thread_id'])}")
            fs["ann_id"] = max(newest, fs.get("ann_id") or 0)
        time.sleep(0.6)
    bq_load("forum_threads", rows)
    if not rows:
        raise RuntimeError("; ".join(errors) or "no threads returned")
    return errors


def forum_opportunities():
    """Claude's picks from the saved posts, written to torn.forum_opportunities by a scheduled read. Empty if the table is missing."""
    try:
        return forum.opportunities(bq_query(f"""SELECT * FROM {T}.forum_opportunities`
                                               QUALIFY ts = MAX(ts) OVER () AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP())
                                               ORDER BY rank"""))
    except Exception as e:
        print("forum opportunities:", e)
        return []


def guide_step(fs, cfg, deadline):
    """Reads the guides forum a little each hour: first every thread title, then the text of the best guides."""
    if not fs.get("guides_listed") and time.time() < deadline:
        rows = forum_threads(GUIDES, fs.get("guide_to"))
        bq_load("forum_threads", rows)
        times = [r["last_post_at"] for r in rows if r["last_post_at"]]
        oldest = int(datetime.datetime.fromisoformat(min(times)).timestamp()) if times else None
        fs["guide_pages"] = fs.get("guide_pages", 0) + 1
        stuck = oldest is None or (fs.get("guide_to") and oldest >= fs["guide_to"])
        if stuck or len(rows) < 2 or fs["guide_pages"] >= GUIDE_PAGES_MAX:
            fs["guides_listed"] = True
        else:
            fs["guide_to"] = oldest
    tried = fs.setdefault("guide_tried", [])
    todo = bq_query(f"""SELECT forum_id, thread_id, title, author_id, rating, views, created_at FROM {T}.forum_guides`
                        WHERE NOT text_read ORDER BY rating DESC, views DESC LIMIT 300""")
    # new guides and announcements hold the short-lived opportunities, so they are read before the old guides
    fresh = bq_query(f"""SELECT forum_id, thread_id, title, author_id, rating, views, created_at FROM {T}.forum_threads`
                         WHERE forum_id IN ({GUIDES}, {ANNOUNCEMENTS})
                           AND created_at > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL IF(forum_id = {ANNOUNCEMENTS}, 70, 14) DAY)
                           AND thread_id NOT IN (SELECT thread_id FROM {T}.forum_posts` WHERE thread_id IS NOT NULL)
                         QUALIFY ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY ts DESC) = 1
                         ORDER BY created_at DESC LIMIT 60""")
    first = {g["thread_id"] for g in fresh}
    todo = fresh + [g for g in todo if g["thread_id"] not in first]
    todo = [g for g in todo if g["thread_id"] not in tried]
    todo.sort(key=lambda g: (g["thread_id"] not in first, not forum.matches(g["title"], cfg["forum_topics"])))  # then your topics, best rated within
    posts, done, fails = [], [], fs.setdefault("guide_fails", {})
    for g in todo[:5]:
        if time.time() > deadline:
            break
        try:
            page = forum_posts(g["forum_id"], g["thread_id"])
        except Exception as e:
            print("guide", g["thread_id"], e)
            key = str(g["thread_id"])
            fails[key] = fails.get(key, 0) + 1
            if fails[key] >= 3:  # give up, so one broken guide can't hold up the rest
                done.append(g["thread_id"])
            continue
        done.append(g["thread_id"])
        opening, _ = forum.opening_and_best(page)
        # long guides continue in the author's own next posts
        posts += [p for p in page if p is opening or (p["author_id"] and p["author_id"] == g["author_id"])]
        time.sleep(0.6)
    bq_load("forum_posts", posts)
    fs["guide_tried"] = (tried + done)[-2000:]


def forum_digest(fs, cfg, deadline):
    trending = bq_query(f"SELECT * FROM {T}.forum_trending`")
    top, topical = forum.choose(trending, cfg["forum_topics"], 6)
    if not top:
        return False
    day_ago = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)
    guides = [r for r in trending if r["forum_id"] == GUIDES and r["created_at"] and r["created_at"] >= day_ago][:5]
    posts = {}
    for r in top:
        if time.time() > deadline:
            break
        try:
            posts[r["thread_id"]] = forum_posts(r["forum_id"], r["thread_id"], r["posts"])
        except Exception as e:
            print("thread", r["thread_id"], e)
        time.sleep(0.6)
    for part in forum.split_message(forum.digest_text(top, topical, guides, posts, fs.get("names") or {}, forum_opportunities())):
        telegram(part)
    fs["digest_day"] = datetime.datetime.now(IST).date().isoformat()
    try:
        bq_load("forum_posts", [p for rows in posts.values() for p in rows])
    except Exception as e:  # already sent, so a storage problem must not send it again
        print("forum posts:", e)
    return True


def sync_forum(cfg, budget_s=35):
    """Runs last in the 5-minute job with its own state file, so a forum problem can't touch the rest of the tracker."""
    now, today = time.time(), datetime.datetime.now(IST).date().isoformat()
    deadline = now + budget_s
    fs = gcs_get("forum.json", {})
    # the first digest goes out right after a deploy, later ones from your chosen time
    digest_due = fs.get("digest_day") != today and (not fs.get("digest_day") or at_ist(cfg["forum_digest_ist"], 720))
    scan_due = now - fs.get("last_scan", 0) >= FORUM_EVERY_S
    if not scan_due and not (digest_due and now - fs.get("last_digest_try", 0) >= 1800):
        return None
    try:
        if scan_due:
            fs["last_scan"] = now
            if not fs.get("names"):
                cats = torn(f"{FORUM_URL}/categories").get("categories") or []
                fs["names"] = {str(c.get("id")): c.get("title") for c in cats if c.get("title")}
            errors = forum_scan(fs, cfg)
            if errors:
                print("forum scan:", errors)
        if digest_due:
            fs["last_digest_try"] = now
            forum_digest(fs, cfg, deadline)
        elif scan_due:
            guide_step(fs, cfg, deadline)
    except Exception as e:
        if fs.get("error_day") != today:  # say it once a day, not every hour
            telegram(f"Forum tracker problem: {str(e)[:300]}")
            fs["error_day"] = today
        raise
    finally:
        gcs_put("forum.json", fs)
    return True


# ---------------------------------------------------------------- web plumbing
@app.after_request
def cors(resp):
    origin = request.headers.get("Origin", "")
    if origin in ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Max-Age"] = "3600"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def authed():
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()
    count, last = _fails.get(ip, (0, 0))
    if count >= 10 and time.time() - last < 900:
        return False
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else ""
    ok = bool(PASSWORD) and hmac.compare_digest(token.encode(), PASSWORD.encode())
    if ok:
        _fails.pop(ip, None)
    else:
        _fails[ip] = (count + 1, time.time())
        time.sleep(1)
    return ok


def guard():
    if request.method == "OPTIONS":
        return ("", 204)
    if not authed():
        return jsonify(error="Wrong or missing password"), 401
    return None


def fail(e):
    print("error:", e)
    return jsonify(error=str(e)), 502


@app.get("/")
def health():
    return jsonify(ok=True, service="torn-goal-dashboard")


@app.route("/api/live", methods=["GET", "OPTIONS"])
def api_live():
    g = guard()
    if g:
        return g
    try:
        u = user_data()
        t = cached("static", 600, torn_static)
        return jsonify(user=u, torn=t, fetched=int(_cache["user"][0] * 1000))
    except Exception as e:
        return fail(e)


@app.route("/api/history", methods=["GET", "OPTIONS"])
def api_history():
    g = guard()
    if g:
        return g
    days = max(1, min(730, int(request.args.get("days", 180))))

    def load():
        rows = bq_query(f"""
            SELECT FORMAT_DATE('%Y-%m-%d', DATE(ts)) AS d, total, strength, defense, speed, dexterity,
                   manual_labor, intelligence, endurance, level, networth, nerve_max, bank
            FROM `{PROJECT}.{DATASET}.snapshots`
            WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @days DAY)
            QUALIFY ROW_NUMBER() OVER (PARTITION BY DATE(ts) ORDER BY ts DESC) = 1
            ORDER BY d""", [bigquery.ScalarQueryParameter("days", "INT64", days)])
        return {r["d"]: {"total": r["total"], "str": r["strength"], "def": r["defense"], "spd": r["speed"],
                         "dex": r["dexterity"], "man": r["manual_labor"], "int": r["intelligence"],
                         "end": r["endurance"], "lvl": r["level"], "nw": r["networth"], "nnb": r["nerve_max"],
                         "bank": r["bank"]} for r in rows}
    try:
        return jsonify(history=cached(f"hist{days}", 300, load))
    except Exception as e:
        return fail(e)


def market_view(cfg):
    """Each item against its OWN last 7 days: low band = cheapest 20% of scans, high band = priciest 20%."""
    rows = bq_query(f"SELECT * FROM `{PROJECT}.{DATASET}.market_bands`")
    buy = {str(w).lower() for w in cfg["watchlist"]}
    sell = {str(w).lower() for w in cfg.get("sell_list", [])}
    out = []
    for r in rows:
        name, low, depth = r["item"], r["low"], r["depth"] or 0
        ready = (r["n"] or 0) >= 48  # about a day of 30-minute scans before bands mean anything
        signal = None
        if ready and low is not None:
            # in the band AND at least 3% from typical, so flat-priced items don't trigger on noise
            if name.lower() in buy and low <= r["p20"] and low <= r["p50"] * 0.97 and depth >= cfg.get("min_qty", 10):
                signal = "buy"
            elif name.lower() in sell and low >= r["p80"] and low >= r["p50"] * 1.03:
                signal = "sell"
        out.append({"id": r["item_id"], "name": name, "low": low, "qty": depth, "mv": r["mv"],
                    "p20": r["p20"], "med7": r["p50"], "p80": r["p80"], "min7": r["min7"], "n": r["n"],
                    "cheap_hour": r["cheap_hour"], "ts": r["ts"].isoformat() if r["ts"] else None,
                    "ready": ready, "signal": signal, "buy": name.lower() in buy, "sell": name.lower() in sell,
                    "vs_med": (low / r["p50"] - 1) * 100 if low and r["p50"] else None})
    out.sort(key=lambda x: (x["signal"] is None, x["vs_med"] if x["vs_med"] is not None else 999))
    return out


@app.route("/api/market", methods=["GET", "OPTIONS"])
def api_market():
    g = guard()
    if g:
        return g
    try:
        return jsonify(market=market_view(get_cfg()))
    except Exception as e:
        return fail(e)


@app.route("/api/scan", methods=["POST", "OPTIONS"])
def api_scan():
    g = guard()
    if g:
        return g
    try:
        cfg = get_cfg()
        bq_load("market_prices", scan_market(cfg))
        return jsonify(market=market_view(cfg))
    except Exception as e:
        return fail(e)


def yata_export():
    def load():
        req = urllib.request.Request("https://yata.yt/api/v1/travel/export/", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    return cached("yata", 300, load)


def record_abroad_stock():
    """Every run: abroad stock -> BigQuery. Restocks and sell-outs are timed from these rows, so closer checks mean better forecasts."""
    rows = []
    for code, o in (yata_export().get("stocks") or {}).items():
        if code not in FLY:
            continue
        upd = now_iso(o["update"]) if o.get("update") else None
        for it in o.get("stocks") or []:
            rows.append({"ts": now_iso(), "country": code, "item_id": to_int(it.get("id")), "item": it.get("name"),
                         "qty": to_int(it.get("quantity")), "cost": to_int(it.get("cost")), "yata_update": upd})
    bq_load("abroad_stock", rows)


def travel_profile():
    def load():
        prof = {r["country_id"]: r for r in bq_query(f"SELECT * FROM `{PROJECT}.{DATASET}.travel_profile`")}
        rates = {(r["country"], r["item_id"]): r["per_min"] or 0 for r in bq_query(
            f"SELECT country, item_id, per_min, mins FROM `{PROJECT}.{DATASET}.abroad_sell_rate` WHERE mins >= 60")}
        return prof, rates
    return cached("travel_profile", 600, load)


def stock_cycles():
    """(country, item id) -> how long it stays sold out and in stock, and when it last switched."""
    def load():
        seen = {}
        for r in bq_query(f"SELECT country, item_id, switched, up, gap_min FROM {T}.abroad_switches` ORDER BY switched"):
            seen.setdefault((r["country"], r["item_id"]), []).append({"at": r["switched"], "up": r["up"], "gap_min": r["gap_min"]})
        return {k: restock.cycles(v) for k, v in seen.items()}
    try:
        return cached("stock_cycles", 600, load)
    except Exception as e:  # no history: runs still show, without restock times
        print("stock cycles:", e)
        return {}


def stock_forecast(code, item_id, qty, rate):
    """Forecast for one item from its stock now, or None without enough history."""
    cyc = stock_cycles().get((code, item_id))
    if not cyc:
        return None
    up = qty >= STOCK_MIN
    left = (qty - STOCK_MIN) / rate if up and rate else None
    hit = _forecasts.get((code, item_id))
    if hit and hit[0] == qty and time.time() - hit[1] < 120:
        return hit[2]
    fc = restock.forecast(cyc, time.time(), up, left)
    _forecasts[(code, item_id)] = (qty, time.time(), fc)
    return fc


def travel_runs(cfg, cap=None, cash=None, speed=1.0):
    """Every abroad item as a run for YOU: real flight times and ticket costs, and whether stock should last until you land."""
    fee, island = cfg["fee_pct"] / 100, island_end(cfg)
    foreign, cat = yata_export(), items()
    try:
        prof, rates = travel_profile()
    except Exception as e:
        print("travel profile:", e)
        prof, rates = {}, {}
    seen_cap = next((p["capacity_seen"] for p in prof.values() if p.get("capacity_seen")), None)
    base = int(cap or seen_cap or 10)  # a typed capacity is the normal one too, so the island slots still go on top
    cap = base + (AIRSTRIP_SLOTS if island else 0)
    out = []
    for code, o in (foreign.get("stocks") or {}).items():
        if code not in FLY:
            continue
        cid, table_fee = FLY_META[code]
        p = prof.get(cid) or {}
        one_way, back, measured = flight_mins(code, prof, island)
        if speed != 1:  # manual override in Settings: standard table x multiplier
            one_way = back = FLY[code][1] * speed
        ticket = 0 if island else p.get("fee") or table_fee  # your own plane has no ticket: the log shows no fee on airstrip flights
        age = time.time() - o["update"] if o.get("update") else 0
        for it in o.get("stocks") or []:
            mv = (cat.get(str(it.get("id"))) or [None, 0])[1]
            if not mv:
                continue
            qty = it.get("quantity") or 0
            rate = rates.get((code, to_int(it.get("id"))))
            at_arrival = qty - rate * (one_way + age / 60) if rate is not None else None
            if qty <= 0:
                risk = "sold out"
            elif qty < cap:
                risk = "not enough stock"
            elif rate is not None:
                risk = "likely gone" if at_arrival < cap else "tight" if at_arrival < cap * 3 else "ok"
            else:
                risk = "tight" if qty < cap * 5 else "ok"
            each = mv * (1 - fee) - it["cost"]
            trip = each * cap - ticket
            mins = one_way + back
            fc = stock_forecast(code, to_int(it.get("id")), qty, rate) if trip > 0 else None
            timing = {}
            if fc:
                chance = restock.chance_at(fc, one_way)
                risk = "ok" if chance >= .8 else "tight" if chance >= .5 else "sold out" if qty <= 0 else "likely gone"
                leave = restock.best_leave(fc, one_way)
                timing = {"chance": chance, "restock_at": fc["next"], "restock_early": fc["early"], "restock_late": fc["late"],
                          "sells_out_at": fc["sells_out"], "wait_typical": fc["wait_min"],
                          "leave_in": leave[0], "leave_until": leave[1], "leave_chance": leave[2]}
            out.append({**timing, "country": FLY[code][0], "code": code, "name": it.get("name"), "id": it.get("id"),
                        "cost": it["cost"], "mv": mv, "qty": qty, "at_arrival": at_arrival, "risk": risk,
                        "sell_per_hr": rate * 60 if rate is not None else None, "each": each, "trip": trip,
                        "ticket": ticket, "ticket_est": not island and not p.get("fee"), "mins": mins, "one_way": one_way,
                        "hr": trip / (mins / 60), "need_cash": it["cost"] * cap + ticket,
                        "affordable": None if cash is None else cash >= it["cost"] * cap + ticket,
                        "time_est": not measured, "age": age})
    out.sort(key=lambda x: -x["hr"])
    return out, {"capacity": cap, "capacity_base": base, "capacity_seen": seen_cap, "island_until": cfg.get("island_until") if island else None}


@app.route("/api/travel", methods=["GET", "OPTIONS"])
def api_travel():
    g = guard()
    if g:
        return g
    try:
        rows, meta = travel_runs(get_cfg(), to_int(request.args.get("capacity") or None), to_float(request.args.get("cash")),
                                 float(request.args.get("speed") or 1))
        return jsonify(travel=rows, **meta)
    except Exception as e:
        return fail(e)


# ---------------------------------------------------------------- who attacks abroad
def danger_load():
    """The saved scan. Unlike gcs_get, a failed read raises, so a hiccup can't wipe a week of history."""
    b = bucket().blob("danger.json")
    return json.loads(b.download_as_text()) if b.exists() else {}


def danger_now():
    """The saved scan for display, or {} when there's none."""
    try:
        return cached("danger", 60, danger_load)
    except Exception as e:
        print("danger:", e)
        return {}


def own_attacks():
    """Attacks on you abroad in the last 60 days, from your log: when, country code, money taken, attacker id (None if anonymous)."""
    def load():
        codes = {str(v[0]): k for k, v in FLY_META.items()}
        rows = bq_query(f"""WITH x AS (
              SELECT ts, title, data, LAST_VALUE(CASE title WHEN 'Travel arrive' THEN JSON_VALUE(data, '$.destination') WHEN 'Travel depart' THEN '1' END
                IGNORE NULLS) OVER (ORDER BY ts) place
              FROM {T}.log_clean` WHERE title IN ('Travel arrive', 'Travel depart') OR title LIKE 'Attack%receive%')
            SELECT UNIX_SECONDS(ts) ts, title, place, CAST(JSON_VALUE(data, '$.money_mugged') AS INT64) money, CAST(JSON_VALUE(data, '$.attacker') AS INT64) attacker
            FROM x WHERE title LIKE 'Attack%' AND ts > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 60 DAY) ORDER BY ts DESC""")
        return [{"at": r["ts"], "code": codes[r["place"]], "kind": "mugged" if "mug" in r["title"] else "attacked", "money": r["money"] or 0,
                 "by": r["attacker"] or None} for r in rows if r["place"] in codes]
    try:
        return cached("own_attacks", 1800, load)
    except Exception as e:
        print("own attacks:", e)
        return []


def danger_scan(budget_s):
    d = danger_load()
    rows = danger.scan(d, torn, budget_s=budget_s, own={a["by"] for a in own_attacks() if a["by"]})
    gcs_put("danger.json", d)
    _cache["danger"] = (time.time(), d)
    bq_load("abroad_hits", [{**r, "ts": now_iso(r["ts"]), "hit_at": now_iso(r["hit_at"])} for r in rows])


def danger_line(code):
    """" Danger in ..." for a message about flying there or landing, or ""."""
    try:
        text = danger.line(danger_now(), code, FLY[code][0], time.time())
    except Exception as e:
        print("danger line:", e)
        text = ""
    return f" {text}" if text else ""


@app.route("/api/danger", methods=["GET", "OPTIONS"])
def api_danger():
    g = guard()
    if g:
        return g
    try:
        d, now, mine = danger_now(), time.time(), own_attacks()
        players, factions = danger.checked(d, now)
        return jsonify(at=d.get("at"), players=players, factions=factions, unread=len(d.get("unread") or []),
                       cities={c: {**danger.city(d, c, now), "yours": [a for a in mine if a["code"] == c][:10]} for c in FLY})
    except Exception as e:
        return fail(e)


# ---------------------------------------------------------------- day plan and its reminders
WAKE_GAP_S = 4.5 * 3600   # this long without any action counts as sleep
AWAKE_S = 14 * 3600
STACK_PAUSES = ("Candy jump", "Candy jumps", "Energy trained")


def stack_taken(state):
    """Xanax taken so far while a stack is running, else None."""
    s = state.get("stack") or {}
    return s["taken"] if s.get("on") else None


def track_stack(state, cfg, u):
    """Starts and ends the Xanax stack, and counts the doses. Returns a message when it ends, else None.

    Normal energy stops at 100 and each Xanax adds 250, so the energy bar itself shows how many were taken.
    Two doses of saved energy start a stack by themselves, with no date in Settings."""
    key, now = str(cfg.get("xanax_stack") or ""), time.time()
    s = state.get("stack") or {}
    if s.get("key") != key:
        s = state["stack"] = {"key": key, "on": False, "done": not key, "taken": 0}
    energy = ((u.get("bars") or {}).get("energy") or {}).get("current")
    if energy is None:
        return None
    if not s["on"] and energy >= 500:
        s.update(on=True, done=False, taken=0, id=f"auto {int(now)}")
    if s["done"]:
        return None
    if not s["on"]:
        start = datetime.datetime.strptime(key, "%Y-%m-%d").replace(tzinfo=IST).timestamp()
        # it waits for your wake-up that day, so a small jump the night before still gets its reminders
        s["on"] = now >= start and ((state.get("woke_at") or 0) >= start or now >= start + 12 * 3600 or energy >= 250)
        if not s["on"]:
            return None
    s["taken"] = max(s["taken"], min(plan.STACK, int(energy // 250)))
    if not s["taken"] or energy >= (750 if s["taken"] >= plan.STACK else 250):
        return None
    # a date still ahead in Settings keeps its own stack
    s["on"], s["done"] = False, not key or datetime.datetime.strptime(key, "%Y-%m-%d").replace(tzinfo=IST).timestamp() <= now
    if (u.get("status") or {}).get("state") == "Hospital" and energy < 100:
        return "Your stacked energy is gone and you're in hospital, which looks like an overdose. The stack is off and your normal plan is back."
    if s["taken"] >= plan.STACK:
        return "Xanax stack finished. The Goals tab shows your new stats within 5 minutes. Your normal plan is back."
    return "Your stacked energy was spent, so the Xanax stack is off. A new one starts by itself once you save up 500 energy, or on a date you set in Settings."


def stack_reminders(r, live, u, now, main=None):
    """One message per Xanax when the drug cooldown clears, then a heads-up and the window for the final jump.
    The main flight goes before the jump when the two would overlap."""
    wins = [w for w in main["windows"] if not plan.crime_blocks(live["oc_at"], max(w[0], now), max(w[0], now) + (main["run"]["mins"] + 30) * 60)] if main else []
    taken, home = live["stack"], live["place"] == "home"
    if (u.get("status") or {}).get("state") in ("Hospital", "Jail"):
        return 0
    online = now - (to_int((u.get("last_action") or {}).get("timestamp")) or 0) < 900
    if taken < plan.STACK:
        if live["drug_at"] > now + 60:
            return 0
        mark = [taken, home]
        again = r.get("pill") == mark and not r.get("pill_nag") and online and now - r["pill_at"] >= 3600
        if r.get("pill") == mark and not again:
            return 0
        n = f"Xanax {taken + 1} of {plan.STACK}"
        if home:
            text = f"Take {n} now."
            if not taken:
                text = (f"Xanax stack starts now. Train the energy you have first, then take {n}. You need {plan.STACK} Xanax, "
                        f"{plan.JUMP_CANDIES} candies and 1 Ecstasy in all.")
            hold = oc_hold(live["oc_at"], now)
            text += (f" The next step is due between {plan.clock(now + 6 * 3600)} and {plan.clock(now + 8 * 3600)}"
                     + (f". {hold} " if hold else ", so a UAE round trip fits. " if not wins or wins[0][1] > now + 7 * 3600
                        else f". Your {main['name']} flight leaves about {plan.day_clock(max(wins[0][0], now), now)}, so only take a run that's back before it. ")
                     + ("Put a Xanax in your travel inventory before you fly, in case you're still away then. " if taken + 1 < plan.STACK else "")
                     + "No training or attacks until the final jump.")
        else:
            text = f"{n} is due. If you have one with you, take it from your travel inventory. If not, take it in Torn, about {plan.clock(live['home_at'])}."
        telegram(("Still due: " if again else "") + text)
        r["pill"], r["pill_at"], r["pill_nag"] = mark, r["pill_at"] if again else now, again
        return 1
    ready_at = max(live["drug_at"], live["booster_at"], live["home_at"])
    clash = plan.jump_clashes(max(ready_at, now), wins)
    if clash and not r.get("big_wait"):
        a, b = max(wins[0][0], now), wins[0][1]
        telegram(f"All {plan.STACK} Xanax are in. The stack jump could open about {plan.day_clock(max(ready_at, now), now)}, but your {main['name']} flight comes first "
                 f"(leave {plan.day_clock(a, now)} to {plan.clock(b)}). Do the jump when you're home, about {plan.day_clock(a + main['run']['mins'] * 60, now)}. "
                 "Your energy keeps until then. No training or attacks.")
        r["big_wait"] = r["big_prep"] = True
        return 1
    if clash:
        return 0
    if home and ready_at <= now + 60:
        first = not r.get("big_on")
        if first:
            r["big_on"], r["big_nag"] = now, False
        again = not first and not r["big_nag"] and now - r["big_on"] >= 45 * 60
        if first or again:
            start = plan.next_quarter(now)
            telegram(f"{'Still open: s' if again else 'S'}tack jump window. Don't fly yet. Start at {plan.clock(start)}: eat {plan.JUMP_CANDIES} candies, take 1 Ecstasy, "
                     f"then train all 1,000 energy before {plan.clock(start + 900)}. {candy_line()}".strip())
            r["big_nag"] = again
            return 1
    elif not r.get("big_prep"):
        telegram(f"All {plan.STACK} Xanax are in. The stack jump opens about {plan.day_clock(ready_at, now)}. Be in Torn by then with "
                 f"{plan.JUMP_CANDIES} candies and 1 Ecstasy, and only take a flight that's back before it. No training or attacks. "
                 + " ".join(x for x in (oc_hold(live["oc_at"], now), candy_line()) if x))
        r["big_prep"] = True
        return 1
    return 0


def is_watched(cfg, name):
    return str(name).lower() in {str(w).lower() for w in cfg.get("restock_watch") or []}


TIMED_CHANCE = .7  # no "leave now" below this chance of finding stock


def timed_runs(rows):
    """Watched items worth timing, best profit per hour first, waiting before the flight not counted."""
    good = [r for r in rows if r.get("watched") and r["trip"] > 0 and (r.get("leave_chance") or 0) >= TIMED_CHANCE]
    return sorted(good, key=lambda r: -r["trip"] * r["leave_chance"] / r["mins"])


def main_name(cfg):
    return str((cfg.get("restock_watch") or [""])[0])


def main_run(rows, cfg, now):
    """The run the day is planned around, with every good time to leave in the next 48 hours, or None."""
    r = next((r for r in rows if r["name"].lower() == main_name(cfg).lower() and r["trip"] > 0), None)
    fc = (_forecasts.get((r["code"], to_int(r["id"]))) or (0, 0, None))[2] if r else None
    if not fc:
        return None
    wins = [(now + a * 60, now + b * 60, c) for a, b, c in restock.windows(fc, r["one_way"])][:3]
    end = island_end(cfg)
    lines = [f"Leave {plan.day_clock(a, now)}" + (f" to {plan.clock(b)}" if b - a >= 600 else "") + f": {c:.0%} chance of stock."
             + (" Your island will have ended, so fewer slots and a longer flight unless you renew." if end and a + r["mins"] * 60 > end else "")
             for a, b, c in wins]
    return {"run": r, "windows": wins, "name": r["name"], "lines": [
        f"{restock_text(r, now)}. About {money(r['trip'])} profit a trip, {money(r['need_cash'])} in cash needed.", *lines]}


def points_price():
    """Cheapest point on the points market, or None."""
    def load():
        d = torn("https://api.torn.com/market/?selections=pointsmarket").get("pointsmarket") or {}
        return min((v["cost"] for v in d.values() if v.get("cost")), default=None)
    try:
        return cached("points_price", 600, load)
    except Exception as e:
        print("points:", e)
        return None


def cash_step(x, u):
    """How to get from the cash on hand to what the run costs, or "" when it's about right."""
    hand, pts, need = to_float(u.get("money_onhand")) or 0, to_int(u.get("points")) or 0, x["need_cash"]
    if hand > need + 1000000:
        return f"You have {money(hand)} on hand. Put {money(hand - need)} into points so it can't be mugged."
    if hand >= need:
        return ""
    short, price = need - hand, points_price()
    n = -(-short // price) if price else 0
    if n and pts >= n:
        return f"Sell {n:,.0f} points at about {money(price)} each for the {money(short)} you still need."
    return f"You have {money(hand)} on hand, so you need {money(short)} more" + (f" and your {pts:,} points cover {money(pts * price)}." if price and pts else ".")


def lowest_listing(name):
    try:
        rows = bq_query(f"""SELECT lowest FROM {T}.market_prices` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 3 HOUR)
            AND LOWER(item) = LOWER(@name) AND lowest IS NOT NULL ORDER BY ts DESC LIMIT 1""", [bigquery.ScalarQueryParameter("name", "STRING", name)])
        return rows[0]["lowest"] if rows else None
    except Exception as e:
        print("lowest listing:", e)
        return None


def restock_text(r, now):
    if r.get("sells_out_at"):
        return f"In stock now ({r['qty']:,}), sells out about {plan.day_clock(r['sells_out_at'], now)}"
    return (f"Restock expected about {plan.day_clock(r['restock_at'], now)} "
            f"({plan.clock(r['restock_early'])} to {plan.clock(r['restock_late'])})")


def timed_line(r, now):
    go = "leave now" if r["leave_in"] <= 5 else f"leave {plan.day_clock(now + r['leave_in'] * 60, now)}"
    if r["leave_until"] - r["leave_in"] >= 10:
        go += f" to {plan.clock(now + r['leave_until'] * 60)}"
    return (f"{r['name']} ({r['country']}): {go}, {r['leave_chance']:.0%} chance of stock, about {money(r['trip'])} profit, "
            f"carry {money(r['need_cash'])}.")


def leave_reminders(r, rows, u, place, left, oc_at, now, cap, cfg):
    """One heads-up within the hour before, one to get the cash, then one "leave now", per restock of a watched item.
    The main item's messages come even while you seem asleep: it's the run worth waking up for."""
    la = to_int((u.get("last_action") or {}).get("timestamp")) or 0
    told, runs = r.setdefault("leave", {}), timed_runs(rows)
    for name, t in list(told.items()):  # the next restock gets its own messages
        x = next((x for x in runs if x["name"] == name), None)
        if now - max(t.values()) > 3600 and (x is None or x["leave_in"] > 60):
            told.pop(name)
    home_min = 0 if place == "home" else left / 60 if place == "back" else None
    runs = [x for x in runs if now - la <= 3 * 3600 or x["name"].lower() == main_name(cfg).lower()]
    if home_min is None or (u.get("status") or {}).get("state") in ("Hospital", "Jail"):
        return 0
    runs = [x for x in runs if x["leave_until"] >= home_min
            and not plan.crime_blocks(oc_at, now + x["leave_in"] * 60, now + (max(x["leave_in"], home_min) + x["mins"] + 30) * 60)]
    ready = [x for x in runs if x["leave_in"] <= 5 and place == "home" and "go" not in told.get(x["name"], {})]
    cash = [x for x in runs if 5 < x["leave_in"] <= 15 and place == "home" and "cash" not in told.get(x["name"], {})]
    soon = [x for x in runs if 15 < x["leave_in"] <= 60 and not told.get(x["name"])]
    if ready:
        x = ready[0]
        short = cash_step(x, u)
        until = f" Leave by {plan.clock(now + x['leave_until'] * 60)}." if x["leave_until"] >= 10 else ""
        telegram(f"Leave now for {x['country']}: {cap} x {x['name']}. {restock_text(x, now)}. You'd land about "
                 f"{plan.clock(now + x['one_way'] * 60)}, with a {x['leave_chance']:.0%} chance of stock.{until} "
                 f"Costs {money(x['need_cash'])}, about {money(x['trip'])} profit.{' ' + short if short else ''}{danger_line(x['code'])}")
        for y in ready:
            told.setdefault(y["name"], {})["go"] = now
        return 1
    if cash:
        x, step = cash[0], cash_step(cash[0], u)
        for y in cash:
            told.setdefault(y["name"], {})["cash"] = now
        if step:
            telegram(f"Get ready for {x['country']}, leaving about {plan.clock(now + x['leave_in'] * 60)}. {step}")
            return 1
    if soon:
        x = soon[0]
        telegram(f"Coming up: {timed_line(x, now)} {restock_text(x, now)}. Don't start another flight before then, and keep your money in points until about 10 minutes before you leave.")
        for y in soon:
            told.setdefault(y["name"], {})["soon"] = now
        return 1
    return 0


def runs_with_stock(cfg):
    """travel_runs plus how often each item was in stock over the last 3 days and the usual wait for a restock."""
    rows, meta = travel_runs(cfg)
    seen = cached("availability", 1800, lambda: {(r["country"], r["item_id"]): r for r in bq_query(
        f"SELECT * FROM {T}.abroad_availability`")})
    out = []
    for r in rows:
        a = seen.get((r["code"], to_int(r["id"]))) or {}
        out.append({**r, "in_stock": a.get("in_stock"), "avg_wait": a.get("avg_wait"),
                    "watched": is_watched(cfg, r["name"]),
                    "tradeable": a.get("type") in ("Plushie", "Flower") or r["name"] == "Shark Fin" or is_watched(cfg, r["name"])})
    return out, meta


def where_now(u):
    """('home' | 'out' | 'back' | 'abroad', country code, seconds left)."""
    tr = u.get("travel") or {}
    left, dest = tr.get("time_left") or 0, tr.get("destination") or "Torn"
    if dest in ("Torn", "Torn City"):
        return ("back" if left > 0 else "home"), None, left
    return ("out" if left > 0 else "abroad"), country_code(dest), left


OC_LATE_S = 6 * 3600  # a crime can wait past its ready time for a member who's away


def oc_due(oc, state):
    """When your organized crime is expected to start, or None. Uses the last known one if Torn didn't answer this time."""
    oc = oc if oc is not None else state.get("oc_last") or {}
    ra, now = oc.get("ready_at"), time.time()
    if not oc.get("in_oc") or not ra or now - ra > OC_LATE_S:
        return None
    return max(ra, now)


def oc_hold(due, now, trip_min=390):
    """The warning to send instead of a flight suggestion, or "" if a trip that long (default: UAE and back) is home before the crime."""
    if not plan.crime_blocks(due, now, now + trip_min * 60):
        return ""
    if due <= now + 60:
        return "Don't fly yet: your organized crime is ready but hasn't started. Stay in Torn until it does."
    return f"Don't fly to the UAE yet: your organized crime starts at about {plan.day_clock(due, now)}. Stay in Torn until it has started."


def live_state(u, state, cfg, oc):
    now, (place, code, left) = time.time(), where_now(u)
    home_at = now + left
    if place in ("out", "abroad"):
        try:
            prof = travel_profile()[0]
        except Exception:
            prof = {}
        home_at += (flight_mins(code, prof, island_end(cfg))[1] if code else 90) * 60 + 300
    b, cd = (u.get("bars") or {}).get("energy") or {}, u.get("cooldowns") or {}
    woke = state.get("woke_at")
    awake_until = woke + AWAKE_S if woke else 0
    return {"place": place, "code": code, "home_at": home_at, "energy": b.get("current") or 0, "energy_max": b.get("maximum") or 100,
            "energy_full_at": now + (b.get("fulltime") or 0), "booster_at": now + (cd.get("booster") or 0),
            "drug_at": now + (cd.get("drug") or 0), "oc_at": oc_due(oc, state),
            # past the usual 14 hours, or no wake-up seen yet: plan the next 8 hours
            "stack": stack_taken(state),
            "awake_until": awake_until if awake_until > now + 3600 else now + 8 * 3600}


def candy_line():
    """Cheapest 25-happiness candy from the latest scan. Empty if none was scanned."""
    try:
        rows = bq_query(f"""SELECT item, lowest FROM {T}.market_prices` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 6 HOUR)
            AND item IN ('Lollipop', 'Box of Chocolate Bars', 'Bag of Bon Bons') AND lowest IS NOT NULL
            QUALIFY ROW_NUMBER() OVER (PARTITION BY item ORDER BY ts DESC) = 1 ORDER BY lowest LIMIT 1""")
    except Exception as e:
        print("candy:", e)
        rows = []
    if not rows:
        return ""
    r = rows[0]
    return f"Cheapest candy: {r['item']} at {money(r['lowest'])}, about {money(r['lowest'] * plan.JUMP_CANDIES)} for {plan.JUMP_CANDIES}."


def day_plan(u, state, cfg, oc):
    now = time.time()
    rows, meta = runs_with_stock(cfg)
    awake, sleep = plan.pick_runs(rows)
    live = live_state(u, state, cfg, oc)
    main = main_run(rows, cfg, now)
    others = sorted((r for r in rows if r["tradeable"] and r["risk"] == "ok"), key=lambda r: -r["trip"] / r["mins"])
    if live["oc_at"]:  # ready but not started: nobody knows when it will, so keep the next half hour free
        live["oc_at"] = max(live["oc_at"], now + 1800)
    g = goals_payload(cfg)
    t, today = g["targets"], (g["days"][-1] if g["days"] else {})
    progress = []
    for label, key, tk, fm in (("Candy jump", "jumps", "jump_day", "{:,.0f}"), ("Energy trained", "energy", "energy_day", "{:,.0f}"),
                               ("Nerve", "nerve", "nerve_day", "{:,.0f}"), ("Travel profit", "travel_profit", "travel_profit_day", "${:,.0f}")):
        if t.get(tk):
            a = today.get(key) or 0
            progress.append({"label": label, "done": a >= t[tk], "text": f"{fm.format(a)} of {fm.format(t[tk])}"})
    if live["stack"] is not None:  # training waits for the final jump, so its daily targets would only mislead
        progress = [{"label": "Xanax stack", "done": live["stack"] >= plan.STACK, "text": f"{live['stack']} of {plan.STACK} taken"},
                    *(x for x in progress if x["label"] not in STACK_PAUSES)]
    end = island_end(cfg)
    timed = [timed_line(r, now) for r in timed_runs(rows) if not main or r["name"] != main["name"]][:3]
    return {"now": int(now), "timed": timed, "main": {"name": main["name"], "lines": main["lines"]} if main else None,
            "steps": plan.build_plan(now, live, awake, sleep, meta["capacity"], main, others), "progress": progress,
            "jump_at": int(plan.jump_ready_at(now, live)), "stack": live["stack"], "candy": candy_line(),
            "island": f"Island until {plan.day_clock(end, now)}, {datetime.datetime.fromtimestamp(end, IST):%d %b}: "
                      f"{meta['capacity']} slots, flights 30% shorter." if end else None}


@app.route("/api/plan", methods=["GET", "OPTIONS"])
def api_plan():
    g = guard()
    if g:
        return g
    try:
        st = gcs_get("state.json", {})
        return jsonify(plan=day_plan(user_data(120), st, get_cfg(), st.get("oc_last")))
    except Exception as e:
        return fail(e)


def track_wake(state, u):
    """Sleep is irregular, so waking is read from your own activity. True on the first action after a long gap."""
    la = to_int((u.get("last_action") or {}).get("timestamp"))
    if not la:
        return False
    prev, state["last_action"] = state.get("last_action"), la
    if prev and la - prev >= WAKE_GAP_S:
        state["woke_at"] = la
        return True
    return False


def stock_here(code, cfg, cash=None):
    """(best item to buy now, best item usually sold there) in one country, among what your cash covers."""
    rows, meta = runs_with_stock(cfg)
    here = [r for r in rows if r["code"] == code and r["trip"] > 0 and r["tradeable"]]
    here = [r for r in here if cash is None or r["cost"] * meta["capacity"] <= cash] or here
    ready = [r for r in here if r["qty"] >= meta["capacity"]]
    return max(ready, key=lambda r: r["trip"], default=None), max(here, key=lambda r: r["trip"], default=None)


def plan_reminders(state, cfg, u, oc, woke):
    """Telegram for the plan: the plan itself, candy jump, landing abroad, restocks abroad, time to fly, island ending."""
    now, sent = time.time(), 0
    day = datetime.datetime.now(IST).date().isoformat()
    r = state.setdefault("plan", {})
    place, code, left = where_now(u)
    live = live_state(u, state, cfg, oc)
    free = (u.get("status") or {}).get("state") not in ("Hospital", "Jail")
    cap = travel_runs(cfg)[1]["capacity"]

    if woke or not r.get("day") or (r["day"] != day and at_ist(cfg.get("plan_ist", "12:00"), 720)):
        telegram(plan.plan_text(day_plan(u, state, cfg, oc), now))
        r["day"], sent = day, sent + 1

    if live["stack"] is not None:
        sid = state["stack"].get("id") or state["stack"]["key"]
        if r.get("stack_key") != sid:  # a new stack starts with no reminders sent
            for k in ("pill", "pill_at", "pill_nag", "big_on", "big_nag", "big_prep", "big_wait"):
                r.pop(k, None)
            r["stack_key"] = sid
        sent += stack_reminders(r, live, u, now, main_run(runs_with_stock(cfg)[0], cfg, now))
    elif cfg["targets"].get("jump_day"):
        ready_at = max(plan.jump_ready_at(now, live), live["home_at"])
        ready = place == "home" and free and ready_at <= now + 60
        if ready:
            if not r.get("jump_on"):
                r["jump_on"], r["jump_nag"] = now, False
            again = not r["jump_nag"] and now - r["jump_on"] >= 45 * 60
            if r["jump_on"] == now or again:
                start = plan.next_quarter(now)
                telegram(f"{'Still open: c' if again else 'C'}andy jump window. Start at {plan.clock(start)}: eat {plan.JUMP_CANDIES} candies, take 1 Ecstasy, "
                         f"then train all energy before {plan.clock(start + 900)}. {candy_line()}".strip())
                r["jump_nag"], sent = again, sent + 1
            r["prep"] = False
        else:
            r["jump_on"] = None
            if 600 < ready_at - now <= 5400 and not r.get("prep"):
                telegram(f"Candy jump possible about {plan.clock(ready_at)}. Have {plan.JUMP_CANDIES} candies and 1 Ecstasy ready, "
                         f"and don't spend energy on attacks. {candy_line()}".strip())
                r["prep"], sent = True, sent + 1

    if place in ("out", "abroad") and code:
        trip = r.setdefault("trip", {})
        if trip.get("code") != code or (place == "out" and trip.get("landed")):
            trip = r["trip"] = {"code": code}
        name = FLY[code][0]
        if place == "abroad":
            trip["landed"] = True
        target = next((x for x in runs_with_stock(cfg)[0] if x["code"] == code and x["name"].lower() == main_name(cfg).lower()), None)
        trip.setdefault("since", now) if place == "abroad" else None
        # the main item is due any minute: wait for it instead of filling up with something else
        due = (target is not None and target["qty"] < cap and bool(target.get("restock_at")) and target["restock_at"] - now <= 40 * 60
               and now - trip.get("since", now) < 75 * 60)
        if (place == "abroad" or left <= 360) and due and not trip.get("buy"):
            if not trip.get("wait"):
                telegram(f"{'Landing in ' + name + f' in {max(1, round(left / 60))} min' if place == 'out' else 'In ' + name}: {target['name']} isn't back yet. "
                         f"{restock_text(target, now)}. Keep refreshing the shop and don't buy anything else yet.")
                trip["wait"], sent = True, sent + 1
        elif (place == "abroad" or left <= 360) and not trip.get("buy"):
            best, usual = stock_here(code, cfg, to_float(u.get("money_onhand")))
            if target and not best:  # the next one is hours away: don't fly home empty
                best = max((x for x in runs_with_stock(cfg)[0] if x["code"] == code and x["trip"] > 0 and x["qty"] >= cap
                            and x["cost"] * cap <= (to_float(u.get("money_onhand")) or 0)), key=lambda x: x["trip"], default=None)
            when = f"Landing in {name} in {max(1, round(left / 60))} min" if place == "out" else f"In {name}"
            if best:
                telegram(f"{when}: buy {cap} x {best['name']} ({money(best['cost'] * cap)}, {best['qty']:,} in stock, "
                         f"about {money(best['trip'])} profit), then fly back at once."
                         + (" Be on the page the moment you land: the longer you stay there, the likelier an attack." if target and best["name"] == target["name"] else "")
                         + danger_line(code))
                trip["buy"], sent = True, sent + 1
            elif usual and not trip.get("wait"):
                w = f" The usual wait is about {usual['avg_wait']:.0f} min." if usual.get("avg_wait") else ""
                if usual.get("restock_at"):
                    w = f" {restock_text(usual, now)}."
                telegram(f"{when}: {usual['name']} is sold out right now.{w} I'll message you when it's back.")
                trip["wait"], sent = True, sent + 1
    elif place in ("back", "home"):
        was = r.pop("trip", None)
        if was:
            r["from"] = was["code"]

    rows = runs_with_stock(cfg)[0]
    timed = timed_runs(rows)
    if live["stack"] is not None:  # other runs would eat into the stack; the main one is planned around it
        timed = [x for x in timed if x["name"].lower() == main_name(cfg).lower()]
    sent += leave_reminders(r, [x for x in rows if x in timed], u, place, left, live["oc_at"], now, cap, cfg)

    known = oc if oc is not None else state.get("oc_last") or {}
    if live["oc_at"] and oc_hold(live["oc_at"], now):
        r["oc_held"] = known.get("oc_id")
    elif r.get("oc_held") and oc is not None and (not oc.get("in_oc") or oc.get("oc_id") != r["oc_held"]):
        if place == "home":  # the all-clear for the flight you were told to hold
            fly = next((s for s in day_plan(u, state, cfg, oc)["steps"] if s["kind"] in ("fly", "jump", "oc", "wait", "cash", "main")), None)
            telegram("Your organized crime is done, so you can fly again." + (f" Next run: {fly['text']}" if fly and fly["kind"] == "fly" else ""))
            r["fly_nag"], sent = True, sent + 1
        r["oc_held"] = None

    if place == "home":
        r.setdefault("home_since", now)
        la = to_int((u.get("last_action") or {}).get("timestamp")) or 0
        if (now - r["home_since"] >= 45 * 60 and not r.get("fly_nag") and now - la < 900 and free
                and not (live["oc_at"] and live["oc_at"] - now < 4 * 3600)):
            fly = next((s for s in day_plan(u, state, cfg, oc)["steps"] if s["kind"] in ("fly", "jump", "oc", "wait", "cash", "main")), None)
            if fly and fly["kind"] == "fly":
                wait = next((x for x in timed if x["leave_in"] * 60 < fly["home"] - now), None)  # it would be missed
                telegram(f"You've been home 45 minutes. Next run: {fly['text']}" + (f" Or wait for this one: {timed_line(wait, now)}" if wait else ""))
                sent += 1
            r["fly_nag"] = True
    else:
        r.pop("home_since", None)
        r["fly_nag"] = False

    end = island_end(cfg)
    if end and end - now <= 86400 and r.get("island_end") != cfg["island_until"]:
        telegram(f"Your island ends {plan.day_clock(end, now)}. Do a last candy jump before then. Renewing is worth up to about "
                 "$450k a day, all in. If you renew, change the date in Settings. If not, lower the travel target to about $2M.")
        r["island_end"], sent = cfg["island_until"], sent + 1
    return sent


def forum_page(cfg):
    """The Forum tab: what's busy now, with the saved text of each thread, plus announcements and guides already read."""
    fs = gcs_get("forum.json", {})
    trending = bq_query(f"SELECT * FROM {T}.forum_trending`")
    top, topical = forum.choose(trending, cfg["forum_topics"], 8)
    ids = [r["thread_id"] for r in top + topical]
    posts = {}
    if ids:
        for p in bq_query(f"""SELECT thread_id, post_id, author_id, is_topic, likes, dislikes, content FROM {T}.forum_posts`
                              WHERE thread_id IN UNNEST(@ids)
                              QUALIFY ROW_NUMBER() OVER (PARTITION BY thread_id, post_id ORDER BY ts DESC) = 1""",
                          [bigquery.ArrayQueryParameter("ids", "INT64", ids)]):
            posts.setdefault(p["thread_id"], []).append(p)
    guides = bq_query(f"""SELECT g.forum_id, g.thread_id, g.title, g.author, g.rating, LEFT(p.content, 1000) content
                          FROM {T}.forum_guides` g JOIN {T}.forum_posts` p USING (thread_id) WHERE p.is_topic
                          QUALIFY ROW_NUMBER() OVER (PARTITION BY g.thread_id ORDER BY p.ts DESC) = 1
                          ORDER BY p.ts DESC, g.rating DESC LIMIT 12""")
    count = bq_query(f"SELECT COUNT(*) known, COUNTIF(text_read) n_read FROM {T}.forum_guides`")[0]
    news = bq_query(f"""SELECT forum_id, thread_id, title, created_at FROM {T}.forum_threads` WHERE forum_id = {ANNOUNCEMENTS}
                        QUALIFY ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY ts DESC) = 1
                        ORDER BY created_at DESC LIMIT 3""")
    names = fs.get("names") or {}

    def item(r):
        opening, best = forum.opening_and_best(posts.get(r["thread_id"]) or [])
        return {"title": r["title"], "url": forum.link(r["forum_id"], r["thread_id"]),
                "forum": names.get(str(r["forum_id"]), f"Forum {r['forum_id']}"), "posts": r["posts"],
                "growth": round(r["growth"]), "estimated": bool(r.get("estimated")),
                "text": forum.short(opening["content"], 400) if opening else None,
                "reply": forum.short(best["content"], 250) if best else None, "reply_likes": best["likes"] if best else None}
    return {"opportunities": forum_opportunities(), "top": [item(r) for r in top], "topical": [item(r) for r in topical],
            "announcements": [{"title": r["title"], "url": forum.link(r["forum_id"], r["thread_id"]),
                               "at": r["created_at"].timestamp() if r["created_at"] else None} for r in news],
            "guides": [{"title": g["title"], "url": forum.link(g["forum_id"], g["thread_id"]), "author": g["author"],
                        "rating": g["rating"], "text": forum.short(g["content"], 300)} for g in guides],
            "guides_read": count["n_read"], "guides_known": count["known"],
            "scanned_at": fs.get("last_scan"), "digest_ist": cfg["forum_digest_ist"]}


@app.route("/api/forum", methods=["GET", "OPTIONS"])
def api_forum():
    g = guard()
    if g:
        return g
    try:
        return jsonify(forum=cached("forum_page", 900, lambda: forum_page(get_cfg())))
    except Exception as e:
        return fail(e)


def merit_facts():
    """Numbers personalstats doesn't have: church, best skimmer and highest energy seen, from the log and snapshots."""
    r = bq_query(f"""SELECT
          SUM(IF(title = 'Church donate', CAST(JSON_VALUE(data, '$.donated') AS INT64), 0)) donated,
          MAX(IF(title = 'Crime success skimming collect card details', CAST(JSON_VALUE(data, '$.card_details') AS INT64), 0)) skimmer,
          ARRAY_AGG(IF(title = 'Church pray', UNIX_SECONDS(ts), NULL) IGNORE NULLS) prayers,
          (SELECT MAX(energy) FROM {T}.snapshots`) energy
        FROM {T}.log_clean`
        WHERE title IN ('Church donate', 'Church pray', 'Crime success skimming collect card details')""")[0]
    return {"church_donated": r["donated"] or 0, "skimmer_best": r["skimmer"] or 0, "energy_best": r["energy"] or 0,
            "pray_days": merits.pray_days(r["prayers"] or [], time.time())}


def merits_page():
    honor_list = cached("honors", 86400, lambda: torn("https://api.torn.com/torn/?selections=honors")["honors"])
    u = torn("https://api.torn.com/user/?selections=honors,medals,merits,personalstats")
    prices = {str(v[0]).lower(): v[1] for v in items().values() if v[0]}
    return merits.build(u, honor_list, merit_facts(), prices, cached("static", 600, torn_static).get("ptLow"))


@app.route("/api/merits", methods=["GET", "OPTIONS"])
def api_merits():
    g = guard()
    if g:
        return g
    try:
        return jsonify(merits=cached("merits_page", 600, merits_page))
    except Exception as e:
        return fail(e)


@app.route("/api/config", methods=["GET", "POST", "OPTIONS"])
def api_config():
    g = guard()
    if g:
        return g
    if request.method == "GET":
        return jsonify(config=get_cfg())
    body = request.get_json(silent=True) or {}
    cfg = get_cfg()
    for k in ("cash_max", "fee_pct", "deal_pct", "market_every_min"):
        if k in body:
            try:
                cfg[k] = max(0.0, float(body[k]))
            except (TypeError, ValueError):
                pass
    cfg["market_every_min"] = max(10, cfg["market_every_min"])
    if "using_xanax" in body:
        cfg["using_xanax"] = bool(body["using_xanax"])
    if "min_qty" in body:
        try:
            cfg["min_qty"] = max(1, int(float(body["min_qty"])))
        except (TypeError, ValueError):
            pass
    if isinstance(body.get("targets"), dict):
        for k in DEFAULT_CFG["targets"]:
            if k in body["targets"]:
                try:
                    cfg["targets"][k] = max(0.0, float(body["targets"][k]))
                except (TypeError, ValueError):
                    pass
    if isinstance(body.get("dated_goals"), list):
        cfg["dated_goals"] = [str(x).strip()[:80] for x in body["dated_goals"] if str(x).strip()][:20]
    if isinstance(body.get("forum_ids"), list):
        ids = [int(x) for x in body["forum_ids"] if re.fullmatch(r"\d{1,4}", str(x))][:8]
        cfg["forum_ids"] = list(dict.fromkeys(ids)) or DEFAULT_CFG["forum_ids"]
    if isinstance(body.get("forum_topics"), list):
        cfg["forum_topics"] = [str(x).strip()[:40] for x in body["forum_topics"] if str(x).strip()][:60]
    if re.fullmatch(r"(\d{4}-\d{2}-\d{2} \d{1,2}:\d{2})?", str(body.get("island_until", "x")).strip()):
        cfg["island_until"] = str(body["island_until"]).strip()
    if re.fullmatch(r"(20\d\d-(0[1-9]|1[0-2])-([0-2]\d|3[01]))?", str(body.get("xanax_stack", "x")).strip()):
        cfg["xanax_stack"] = str(body["xanax_stack"]).strip()
    if isinstance(body.get("restock_watch"), list):
        cfg["restock_watch"] = [str(x).strip()[:60] for x in body["restock_watch"] if str(x).strip()][:20]
    for k in ("goal_check_ist", "bedtime_ist", "forum_digest_ist", "plan_ist"):
        if re.fullmatch(r"\d{1,2}:\d{2}", str(body.get(k, ""))):
            cfg[k] = body[k]
    if body.get("overnight_trip"):
        cfg["overnight_trip"] = str(body["overnight_trip"])[:30]
    if isinstance(body.get("sell_list"), list):
        cfg["sell_list"] = [str(x).strip()[:60] for x in body["sell_list"] if str(x).strip()][:40]
    if isinstance(body.get("watchlist"), list):
        cfg["watchlist"] = [str(x).strip()[:60] for x in body["watchlist"] if str(x).strip()][:40]
    gcs_put("config.json", cfg)
    return jsonify(config=cfg)


@app.route("/api/goals", methods=["GET", "OPTIONS"])
def api_goals():
    g = guard()
    if g:
        return g
    try:
        st = gcs_get("state.json", {})
        return jsonify(goals=goals_payload(get_cfg()), oc=st.get("oc_last"))
    except Exception as e:
        return fail(e)


@app.route("/api/checklist", methods=["GET", "POST", "OPTIONS"])
def api_checklist():
    """Daily checklist ticks, shared by every device. Stored as {tct_day: {item: true}}, last 3 days kept."""
    g = guard()
    if g:
        return g
    data = gcs_get("checklist.json", {})
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        day, item = str(body.get("day", ""))[:10], str(body.get("item", ""))[:120]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not item:
            return jsonify(error="day and item required"), 400
        d = data.setdefault(day, {})
        if body.get("checked"):
            d[item] = True
        else:
            d.pop(item, None)
        data = {k: data[k] for k in sorted(data)[-3:]}
        gcs_put("checklist.json", data)
    return jsonify(checklist=data)


def main_country(cfg):
    """Country code of the main item, or None."""
    name = main_name(cfg).lower()
    try:
        return next((c for c, o in (yata_export().get("stocks") or {}).items() for it in o.get("stocks") or []
                     if c in FLY and str(it.get("name")).lower() == name), None) if name else None
    except Exception as e:
        print("main country:", e)
        return None


def cash_needed_now(u, cfg):
    """Cash on hand is meant for a run: you're flying out, abroad, or about to leave for the main item."""
    place = where_now(u)[0]
    if place in ("out", "abroad"):
        return True
    try:
        rows = [x for x in timed_runs(runs_with_stock(cfg)[0]) if x["leave_in"] <= 15]
    except Exception as e:
        print("cash check:", e)
        rows = []
    return place == "home" and any((u.get("money_onhand") or 0) <= x["need_cash"] + 1000000 for x in rows)


@app.post("/tasks/track")
def task_track():
    token = request.headers.get("X-Task-Token", "")
    if not TASK_TOKEN or not hmac.compare_digest(token.encode(), TASK_TOKEN.encode()):
        return jsonify(error="forbidden"), 403
    now = time.time()
    cfg = get_cfg()
    state = gcs_get("state.json", {})
    before = json.dumps(state, sort_keys=True)
    try:
        update_saved_settings(state)
        cfg = get_cfg()
    except Exception as e:
        print("settings update:", e)
    try:
        u = fetch_user()
    except Exception as e:
        return fail(e)
    _cache["user"] = (now, u)
    oc = fetch_oc(u)
    if oc is not None:
        state["oc_last"] = oc

    woke = track_wake(state, u)
    try:
        ended = track_stack(state, cfg, u)
        if ended:
            telegram(ended)
    except Exception as e:  # for example a date that doesn't exist
        print("stack:", e)
    stacking = stack_taken(state) is not None
    f = flags(u, cfg, oc)
    prev = state.get("flags")
    sent = 0
    if f.get("cash") and cash_needed_now(u, cfg):
        f["cash"] = False  # it's for the run you're on or about to start; the warning comes once you're back
    if prev is not None:
        # landing abroad has its own message with what to buy
        f["landed"] = bool(prev.get("flying")) and not f.get("flying") and where_now(u)[0] == "home"
        jump = bool(cfg["targets"].get("jump_day")) and f.get("energy") and f.get("booster") and not (u.get("cooldowns") or {}).get("drug")
        for k, v in f.items():
            if stacking and k in ("energy", "energy_soon", "booster", "happy", "drug"):
                continue  # these ask you to train or take something: the stack has its own messages
            if k in ("energy", "energy_soon", "booster") and jump:
                continue  # the candy jump message covers these
            if k in MESSAGES and v and not prev.get(k):
                extra = ""
                if k == "landed":
                    extra = f" ({u.get('travel', {}).get('destination', '')})"
                elif k == "cash":
                    extra = f" {money(u.get('money_onhand', 0))} on hand."
                text = MESSAGES["landed_stack"] if stacking and k == "landed" else MESSAGES[k]
                hold = oc_hold(oc_due(oc, state), now) if k == "landed" else ""
                if hold:
                    text = f"{text.replace(' Fly again within 20 minutes.', '')} {hold}"
                if k == "landed" and state.get("plan", {}).get("from") == main_country(cfg):
                    low = lowest_listing(main_name(cfg))
                    text = (f"You're home. List any {main_name(cfg)}s " + (f"just under {money(low)}, the cheapest listing at the last check" if low else "just under the cheapest listing")
                            + ". Put your money into points when they sell. " + ("Spend nerve, but don't train or attack: you're stacking energy." if stacking else "Then nerve and gym.") + (f" {hold}" if hold else ""))
                telegram(text + extra)
                sent += 1
    state["flags"] = f

    errors = []
    try:
        bq_load("snapshots", [snapshot_row(u)])
    except Exception as e:
        errors.append(f"snapshot: {e}")
    try:
        record_abroad_stock()
    except Exception as e:
        errors.append(f"abroad stock: {e}")

    rows = []
    if now - state.get("last_market", 0) >= cfg["market_every_min"] * 60:
        state["last_market"] = now
        try:
            rows = scan_market(cfg)
            bq_load("market_prices", rows)
        except Exception as e:
            errors.append(f"market: {e}")
        try:
            sent += market_alerts(state, cfg, now)
        except Exception as e:
            errors.append(f"market alerts: {e}")

    log_rows = 0
    try:
        sync_personalstats(state)
    except Exception as e:
        errors.append(f"personalstats: {e}")
    try:
        log_oc(state, oc)
    except Exception as e:
        errors.append(f"oc: {e}")
    try:
        sent += timed_reminders(state, cfg, u, oc)
    except Exception as e:
        errors.append(f"reminders: {e}")
    try:
        sent += plan_reminders(state, cfg, u, oc, woke)
    except Exception as e:
        errors.append(f"plan: {e}")
    log_rows = sync_log(state, budget_s=40)
    try:
        sync_item_values(state)
    except Exception as e:
        errors.append(f"item_values: {e}")
    try:
        daily_report(state)
    except Exception as e:
        errors.append(f"report: {e}")

    if json.dumps(state, sort_keys=True) != before:
        gcs_put("state.json", state)
    if time.time() - now < 60:  # leave room inside the 120 s request limit
        try:
            sync_forum(cfg)
        except Exception as e:
            errors.append(f"forum: {e}")
    spent = time.time() - now
    if spent < 80:
        try:
            danger_scan(min(25, 100 - spent))
        except Exception as e:
            errors.append(f"danger: {e}")
    if errors:
        print("track errors:", errors)
    return jsonify(ok=not errors, alerts=sent, market_rows=len(rows), log_rows=log_rows, log=state.get("log"), errors=errors)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
