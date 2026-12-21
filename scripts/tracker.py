"""Runs every 10 minutes on GitHub Actions.

Reads your Torn account through the official API (read-only), sends Telegram
alerts when something changes, saves a daily snapshot to data/history.json,
and (optionally) loads snapshots and market prices into BigQuery.
It never takes any action in the game.
"""
import datetime
import json
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config.json")))
STATE_DIR = os.path.join(ROOT, ".state")
STATE_PATH = os.path.join(STATE_DIR, "state.json")
ITEMS_PATH = os.path.join(STATE_DIR, "items.json")
HIST_PATH = os.path.join(ROOT, "data", "history.json")

KEY = os.environ.get("TORN_API_KEY", "").strip()
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
BQ_PROJECT = os.environ.get("BQ_PROJECT", "").strip()
GCP_SA_KEY = os.environ.get("GCP_SA_KEY", "").strip()


def api(url):
    sep = "&" if "?" in url else "?"
    full = f"{url}{sep}key={urllib.parse.quote(KEY)}&comment=goaldash-action"
    with urllib.request.urlopen(full, timeout=30) as r:
        d = json.load(r)
    if "error" in d:
        raise RuntimeError(f"Torn API error {d['error']['code']}: {d['error']['error']}")
    return d


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)


def telegram(text):
    print("ALERT:", text)
    if not (TG_TOKEN and TG_CHAT):
        return
    body = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": text}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", body, timeout=20)
    except Exception as e:
        print("Telegram send failed:", type(e).__name__)


def money(n):
    return f"${n:,.0f}"


def flags(u):
    b = u.get("bars", {})
    cd = u.get("cooldowns", {})
    tr = u.get("travel", {})
    cb = u.get("city_bank", {}) or {}
    f = {}
    if "energy" in b:
        f["energy"] = b["energy"]["current"] >= b["energy"]["maximum"]
    if "nerve" in b:
        f["nerve"] = b["nerve"]["current"] >= b["nerve"]["maximum"]
    if "happy" in b:
        f["happy"] = b["happy"]["current"] > b["happy"]["maximum"]
    f["booster"] = cd.get("booster", 0) == 0
    if CFG.get("using_xanax"):
        f["drug"] = cd.get("drug", 0) == 0
    f["edu"] = u.get("education_timeleft") == 0 and not u.get("education_current")
    f["landed"] = tr.get("time_left", 0) == 0
    f["bank"] = (not cb.get("amount")) or cb.get("time_left", 0) == 0
    f["cash"] = u.get("money_onhand", 0) > CFG.get("cash_max", 200000)
    return f


MESSAGES = {
    "energy": "Energy is full. Time to train.",
    "nerve": "Nerve is full. Time for crimes.",
    "happy": "Happy is over max. Train before the next quarter-hour tick.",
    "booster": "Booster cooldown is clear.",
    "drug": "Drug cooldown is clear.",
    "edu": "No course running. Enroll in the next one.",
    "landed": "Your flight has landed.",
    "bank": "City Bank investment is free. Reinvest.",
    "cash": "Cash on hand can be mugged. Move it to the faction vault.",
}


def items_catalog(state):
    cat = load(ITEMS_PATH, None)
    if cat and time.time() - cat.get("_t", 0) < 86400:
        return cat
    d = api("https://api.torn.com/torn/?selections=items")
    cat = {"_t": time.time(), "m": {i: [v["name"], v.get("market_value") or 0] for i, v in d["items"].items()}}
    save(ITEMS_PATH, cat)
    return cat


def scan_market(state, now):
    every = CFG.get("market_every_min", 30) * 60
    if now - state.get("last_market", 0) < every:
        return []
    state["last_market"] = now
    cat = items_catalog(state)
    by_name = {v[0].lower(): k for k, v in cat["m"].items()}
    fee = CFG.get("fee_pct", 5) / 100
    rows, seen = [], state.setdefault("deals", {})
    for name in CFG.get("watchlist", []):
        iid = by_name.get(name.lower())
        if not iid:
            print("Not in item list:", name)
            continue
        try:
            d = api(f"https://api.torn.com/v2/market/{iid}/itemmarket")
        except Exception as e:
            print("Market error for", name, e)
            continue
        listings = sorted((d.get("itemmarket") or {}).get("listings") or d.get("listings") or [], key=lambda x: x["price"])
        mv = cat["m"][iid][1]
        low = listings[0]["price"] if listings else None
        qty = listings[0]["amount"] if listings else None
        pct = ((mv * (1 - fee) - low) / low * 100) if low else None
        rows.append({"ts": datetime.datetime.utcfromtimestamp(now).isoformat(), "item_id": int(iid), "item": cat["m"][iid][0],
                     "lowest": low, "lowest_qty": qty, "market_value": mv, "profit_pct": pct})
        is_deal = pct is not None and pct >= CFG.get("deal_pct", 8)
        last = seen.get(iid, 0)
        if is_deal and now - last > 6 * 3600:
            telegram(f"Market deal: {cat['m'][iid][0]} at {money(low)} (x{qty}), value {money(mv)}, about +{pct:.0f}% after fee.")
            seen[iid] = now
        time.sleep(0.8)
    return rows


def bigquery_load(snapshot, market_rows):
    if not (BQ_PROJECT and GCP_SA_KEY):
        return
    from google.cloud import bigquery
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_info(json.loads(GCP_SA_KEY))
    client = bigquery.Client(project=BQ_PROJECT, credentials=creds)
    cfg = bigquery.LoadJobConfig(write_disposition="WRITE_APPEND")
    client.load_table_from_json([snapshot], f"{BQ_PROJECT}.torn.snapshots", job_config=cfg).result()
    if market_rows:
        client.load_table_from_json(market_rows, f"{BQ_PROJECT}.torn.market_prices", job_config=cfg).result()
    print("BigQuery: loaded", 1, "snapshot and", len(market_rows), "market rows")


def main():
    if not KEY:
        print("TORN_API_KEY secret is not set yet. Nothing to do.")
        return
    now = time.time()
    state = load(STATE_PATH, {})
    u = api("https://api.torn.com/user/?selections=profile,bars,cooldowns,travel,money,battlestats,workstats,education,networth")

    f = flags(u)
    prev = state.get("flags")
    if prev is not None:
        for k, v in f.items():
            if v and not prev.get(k):
                extra = ""
                if k == "landed":
                    extra = f" ({u.get('travel', {}).get('destination', '')})"
                if k == "cash":
                    extra = f" {money(u.get('money_onhand', 0))} on hand."
                telegram(MESSAGES[k] + extra)
    state["flags"] = f

    b = u.get("bars", {})
    snap = {
        "ts": datetime.datetime.utcfromtimestamp(now).isoformat(),
        "level": u.get("level"),
        "strength": u.get("strength"), "defense": u.get("defense"),
        "speed": u.get("speed"), "dexterity": u.get("dexterity"), "total": u.get("total"),
        "manual_labor": u.get("manual_labor"), "intelligence": u.get("intelligence"), "endurance": u.get("endurance"),
        "energy": b.get("energy", {}).get("current"), "nerve": b.get("nerve", {}).get("current"),
        "nerve_max": b.get("nerve", {}).get("maximum"), "happy": b.get("happy", {}).get("current"),
        "cash": u.get("money_onhand"), "points": u.get("points"),
        "bank": (u.get("city_bank") or {}).get("amount"), "vault": u.get("vault_amount"),
        "networth": (u.get("networth") or {}).get("total"),
    }

    market_rows = scan_market(state, now)

    hist = load(HIST_PATH, {})
    day = datetime.datetime.utcfromtimestamp(now).strftime("%Y-%m-%d")
    if day not in hist:
        hist[day] = {"total": snap["total"], "str": snap["strength"], "def": snap["defense"], "spd": snap["speed"],
                     "dex": snap["dexterity"], "man": snap["manual_labor"], "int": snap["intelligence"],
                     "end": snap["endurance"], "lvl": snap["level"], "nw": snap["networth"]}
        save(HIST_PATH, hist)
        print("Saved daily snapshot for", day)

    save(STATE_PATH, state)
    try:
        bigquery_load(snap, market_rows)
    except Exception as e:
        print("BigQuery load failed:", e)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("Run failed:", e)
        sys.exit(1)
