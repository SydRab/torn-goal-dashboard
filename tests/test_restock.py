"""Restock forecasts and "leave now" messages, on the real Meteorite Fragment history. Run: python -m pytest tests"""
import time

import pytest

from test_plan import H, game, main, plan, remind, user  # noqa: F401  (game is a fixture)
import restock

# Argentina, 23 Dec to 2 Jan: + came back, - sold out, in minutes since the epoch minus 29,700,000
METEORITE = ("+267702 -267942 +268647 -268843 +269635 -269933 +270687 -270995 +271690 -271850 +272592 -272833 +273570 -273795 +274555 "
             "-274687 +275320 -275557 +276228 -276422 +277182 -277313 +278062 -278295 +278995 -279097 +279865 -280058 +280715 -280905")
SOLD_OUT = 280905


def switches(shift_min=0, upto=None):
    return [{"at": (int(x[1:]) + shift_min) * 60, "up": x[0] == "+", "gap_min": 33} for x in METEORITE.split() if upto is None or int(x[1:]) <= upto]


def test_wait_runs_from_the_sell_out():
    now = (SOLD_OUT + 30) * 60
    fc = restock.forecast(restock.cycles(switches()), now, False)
    assert 11.5 * 60 < fc["next"] / 60 - SOLD_OUT < 13 * 60 and fc["early"] < fc["next"] < fc["late"]
    first, last, chance = restock.best_leave(fc, 108)
    landed = 30 + first + 108
    assert restock.chance_at(fc, 108) == 0 and chance > .85 and 12 * 60 < landed < 14.5 * 60 and last >= first


def test_past_restocks_predicted_from_what_was_known_then():
    """Each time since the 8th sell-out, a flight timed by the forecast would have found stock."""
    sw, hits = switches(), []
    for i in range(15, len(sw) - 2, 2):
        now = sw[i]["at"] + 1800
        first, last, _ = restock.best_leave(restock.forecast(restock.cycles(sw[:i + 1]), now, False), 108)
        land = now + ((first + last) / 2 + 108) * 60
        hits.append(sw[i + 1]["at"] <= land <= sw[i + 2]["at"])
    assert len(hits) == 7 and sum(hits) >= 6


def test_falling_stock_is_gone_by_landing():
    now = (280715 + 75) * 60  # 2,000 left, selling 27 a minute, 108 minutes away
    fc = restock.forecast(restock.cycles(switches(upto=280715)), now, True, 1980 / 27)
    assert restock.chance_at(fc, 108) < .2 and fc["sells_out"] < now + 108 * 60


def test_too_little_history_and_holes_give_no_forecast():
    assert restock.forecast(restock.cycles(switches()[:5]), time.time(), False) is None
    assert restock.forecast(restock.cycles([]), time.time(), False) is None
    assert restock.cycles([{**s, "gap_min": 600} for s in switches()])["waits"] == []


def test_overdue_restock_is_expected_soon():
    now = (SOLD_OUT + 20 * 60) * 60
    fc = restock.forecast(restock.cycles(switches()), now, False)
    assert now < fc["next"] <= now + 1800


@pytest.fixture
def arg(game, monkeypatch):
    """Meteorite Fragment sold out `ago` minutes ago, next to the usual test items."""
    base, items, query = main.yata_export(), {**main.items(), "1488": ["Meteorite Fragment", 491118]}, main.bq_query
    game["ago"], game["frag"] = 30, 0

    def rows(sql, params=()):
        if "abroad_switches" in sql:
            shift = int(time.time() / 60) - game["ago"] - SOLD_OUT
            return [{"country": "arg", "item_id": 1488, "switched": s["at"], "up": s["up"], "gap_min": 33} for s in switches(shift)]
        return query(sql, params)

    monkeypatch.setattr(main, "bq_query", rows)
    monkeypatch.setattr(main, "items", lambda: items)
    monkeypatch.setattr(main, "yata_export", lambda: {"stocks": {**base["stocks"], "arg": {"update": time.time(), "stocks": [
        {"id": 1488, "name": "Meteorite Fragment", "quantity": game["frag"], "cost": 368000}]}}})
    main._forecasts.clear()
    return game


def after(g, ago):
    g["ago"] = ago
    main._cache.clear()
    main._forecasts.clear()


def today():
    import datetime
    return {"plan": {"day": datetime.datetime.now(main.IST).date().isoformat(), "prep": True}}


def test_runs_carry_forecast_and_no_ticket_on_the_island(arg):
    r = next(r for r in main.travel_runs(arg["cfg"])[0] if r["code"] == "arg")
    assert r["ticket"] == 0 and r["trip"] == pytest.approx(24 * (491118 * .95 - 368000))
    assert r["risk"] == "sold out" and r["chance"] == 0 and r["leave_in"] > 8 * 60 and r["leave_chance"] > .85
    off = next(r for r in main.travel_runs({**arg["cfg"], "island_until": ""})[0] if r["code"] == "arg")
    assert off["ticket"] == 21000


def test_leave_messages_once_per_restock(arg):
    st, u = today(), {**user(drug=90000), "money_onhand": 500000}
    assert remind(arg, st, u) == []
    lead = next(r for r in main.travel_runs(arg["cfg"])[0] if r["code"] == "arg")["leave_in"]
    after(arg, 30 + lead - 40)
    soon = remind(arg, st, u)
    assert len(soon) == 1 and "Coming up: Meteorite Fragment (Argentina)" in soon[0] and remind(arg, st, u) == []
    after(arg, 30 + lead + 15)
    go = remind(arg, st, u)
    assert len(go) == 1 and "Leave now for Argentina: 24 x Meteorite Fragment" in go[0] and "take out $8,332,000 first" in go[0]
    assert remind(arg, st, u) == []


def test_no_leave_message_when_asleep_away_held_or_not_watched(arg):
    after(arg, 30)
    lead = next(r for r in main.travel_runs(arg["cfg"])[0] if r["code"] == "arg")["leave_in"]
    after(arg, 30 + lead + 15)
    said = lambda st, u, cfg=None: [m for m in remind({**arg, "cfg": cfg or arg["cfg"]}, st, u) if "Leave now" in m]
    assert said(today(), user(drug=90000, active_ago=5 * H)) == []
    assert said(today(), user(drug=90000, dest="UAE", left=5000)) == []
    assert said({**today(), "oc_last": {"in_oc": True, "oc_id": 1, "ready_at": time.time() + 2 * H}}, user(drug=90000)) == []
    assert said(today(), user(drug=90000), {**arg["cfg"], "restock_watch": []}) == []
    assert len(said(today(), user(drug=90000))) == 1


def test_plan_lists_timed_runs_and_landing_gives_the_restock_time(arg):
    after(arg, 30)
    p = main.day_plan(user(), {}, arg["cfg"], None)
    assert "Meteorite Fragment (Argentina): leave" in p["timed"][0] and "TIMED TO A RESTOCK" in plan.plan_text(p, time.time())
    msg = remind(arg, today(), user(dest="Argentina", drug=90000))
    assert len(msg) == 1 and "sold out right now. Restock expected about" in msg[0]
    arg["frag"] = 4000
    msg = remind(arg, today(), {**user(dest="Argentina", drug=90000), "money_onhand": 9e6})
    assert "buy 24 x Meteorite Fragment" in msg[0]
