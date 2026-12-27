"""Merit tracker against made-up Torn replies. Run: python -m pytest tests"""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import main
import merits

HONORS = {str(i): {"name": e["name"]} for i, e in enumerate(merits.CATALOG, 100)}
ID = {h["name"]: int(i) for i, h in HONORS.items()}


def user(done=(), upgrades=None, **stats):
    return {"honors_awarded": [ID[n] for n in done], "honors_time": [1000 + i for i, _ in enumerate(done)],
            "medals_awarded": [1, 2, 3], "medals_time": [1, 2, 3], "merits": upgrades or {}, "personalstats": stats}


def rows(u, facts=None, prices=None, honors=HONORS, points=None):
    d = merits.build(u, honors, facts or {}, prices or {}, points)
    return d, {r["name"]: r for r in d["rows"]}


def test_catalog_is_the_whole_guide_with_valid_groups():
    names = [e["name"] for e in merits.CATALOG]
    assert len(names) == len(set(map(merits.key, names))) == 56  # 55 in the guide, plus Saintly it mentions under Pious
    assert all(e["group"] in merits.GROUPS for e in merits.CATALOG)


def test_done_comes_from_torn_not_from_progress():
    d, r = rows(user(["Pocket Money"], onehitkills=1))
    assert r["Pocket Money"]["done"] and r["Pocket Money"]["at"] == 1000 and d["done"] == 1
    assert not r["Flatline"]["done"] and r["Flatline"]["pct"] == 1
    assert d["rows"][-1]["name"] == "Pocket Money"


def test_names_match_despite_punctuation_and_a_missing_one_is_flagged():
    _, r = rows({**user(), "honors_awarded": [7]}, honors={"7": {"name": "Boo-boo"}})
    assert r["Booboo"]["done"]
    assert not r["Homing"]["found"] and not r["Homing"]["done"]


def test_cost_is_for_what_is_left_and_unknown_without_a_price():
    prices = {"cannabis": 10000, "xanax": 865000}
    _, r = rows(user(cantaken=10), {"energy_best": 250, "church_donated": 100000}, prices)
    assert r["Who's Frank?"]["cost"] == 400000
    assert r["Energetic"]["cost"] == 4 * 865000
    assert r["Saintly"]["cost"] == 900000
    assert r["Clotted"]["cost"] is None and r["Fresh Start"]["cost"] is None


def test_merits_left_to_spend():
    d, _ = rows(user(["Pious"], {"Education Length": 2, "Nerve Bar": 1, "Brawn": 0}))
    assert (d["earned"], d["spent"], d["unspent"]) == (4, 4, 0)
    assert rows(user(["Pious"]))[0]["unspent"] == 4


def test_prayer_run_resets_after_a_day():
    now, h = 1_800_000_000, 3600
    assert merits.pray_days([now - 60 * h, now - 40 * h, now - 20 * h, now - h, now - 60], now) == 4  # twice in one day counts once
    assert merits.pray_days([now - 60 * h, now - 20 * h], now) == 1
    assert merits.pray_days([now - 30 * h], now) == 0 and merits.pray_days([], now) == 0


def test_unreadable_reply_is_an_error():
    with pytest.raises(RuntimeError, match="honors_awarded"):
        merits.build({}, HONORS, {}, {})


def test_endpoint(monkeypatch):
    main._cache.clear()
    monkeypatch.setattr(main, "PASSWORD", "pw")
    monkeypatch.setattr(main, "torn", lambda url: {"honors": HONORS} if "/torn/" in url else user(["Pious"], alcoholused=25))
    monkeypatch.setattr(main, "items", lambda: {"180": ["Bottle of Beer", 1000]})
    monkeypatch.setattr(main, "torn_static", lambda: {"ptLow": 33000})
    monkeypatch.setattr(main, "bq_query", lambda *a: [{"donated": 100000, "skimmer": 75, "prayers": [int(time.time())], "energy": 250}])
    c = main.app.test_client()
    assert c.get("/api/merits").status_code == 401
    d = c.get("/api/merits", headers={"Authorization": "Bearer pw"}).get_json()["merits"]
    r = {x["name"]: x for x in d["rows"]}
    assert r["Alcoholic"]["have"] == 25 and r["Alcoholic"]["cost"] == 475000
    assert r["Fresh Start"]["cost"] == 500 * 33000 and r["Forgiven"]["have"] == 1
    main._cache.clear()
