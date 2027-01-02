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
    monkeypatch.setattr(main, "points_price", lambda: 33400)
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
    after(arg, 30 + lead - 10)
    cash = remind(arg, st, {**u, "points": 300})
    assert len(cash) == 1 and "Sell 250 points" in cash[0] and remind(arg, st, u) == []
    after(arg, 30 + lead + 15)
    go = remind(arg, st, u)
    assert len(go) == 1 and "Leave now for Argentina: 24 x Meteorite Fragment" in go[0] and "you need $8,332,000 more" in go[0]
    assert remind(arg, st, u) == []


def test_no_leave_message_when_asleep_away_held_or_not_watched(arg):
    after(arg, 30)
    lead = next(r for r in main.travel_runs(arg["cfg"])[0] if r["code"] == "arg")["leave_in"]
    after(arg, 30 + lead + 15)
    said = lambda st, u, cfg=None: [m for m in remind({**arg, "cfg": cfg or arg["cfg"]}, st, u) if "Leave now" in m]
    others = {**arg["cfg"], "restock_watch": ["Shark Fin", "Meteorite Fragment"]}
    assert said(today(), user(drug=90000, active_ago=5 * H), others) == []
    assert len(said(today(), user(drug=90000, active_ago=5 * H))) == 1  # the main item is worth waking up for
    assert said(today(), user(drug=90000, dest="UAE", left=5000)) == []
    assert said({**today(), "oc_last": {"in_oc": True, "oc_id": 1, "ready_at": time.time() + 2 * H}}, user(drug=90000)) == []
    assert said(today(), user(drug=90000), {**arg["cfg"], "restock_watch": []}) == []
    assert len(said(today(), user(drug=90000))) == 1


def test_plan_lists_timed_runs_and_landing_gives_the_restock_time(arg):
    after(arg, 30)
    p = main.day_plan(user(), {}, arg["cfg"], None)
    assert p["timed"] == [] and "METEORITE FRAGMENT FLIGHTS" in plan.plan_text(p, time.time()) and len(p["main"]["lines"]) >= 3
    p = main.day_plan(user(), {}, {**arg["cfg"], "restock_watch": ["Shark Fin", "Meteorite Fragment"]}, None)
    assert p["main"] is None and "Meteorite Fragment (Argentina): leave" in p["timed"][0]
    msg = remind(arg, today(), user(dest="Argentina", drug=90000))
    assert len(msg) == 1 and "sold out right now. Restock expected about" in msg[0]
    arg["frag"] = 4000
    msg = remind(arg, today(), {**user(dest="Argentina", drug=90000), "money_onhand": 9e6})
    assert "buy 24 x Meteorite Fragment" in msg[0]


T0 = 1798864200  # 2 Jan 2027, 10:00 IST
FRAG = {"country": "Argentina", "name": "Meteorite Fragment", "mins": 215, "one_way": 108, "trip": 2365000, "need_cash": 8832000}
CAMEL = {"country": "UAE", "name": "Camel Plushie", "mins": 364, "one_way": 181, "trip": 1338000, "need_cash": 336000, "avg_wait": 9}
SHORT = {"country": "Mexico", "name": "Dahlia", "mins": 40, "one_way": 20, "trip": 250000, "need_cash": 9000, "avg_wait": 0}


def build(first, last, others=(), **k):
    live = {"home_at": T0, "energy": 20, "energy_max": 100, "energy_full_at": T0 + 4 * H, "booster_at": T0 + 20 * H, "drug_at": T0 + 20 * H,
            "oc_at": None, "awake_until": T0 + 14 * H, **k}
    return plan.build_plan(T0, live, CAMEL, CAMEL, 24, {"run": FRAG, "windows": [(T0 + first * H, T0 + last * H, .93)]}, others)


def test_plan_fits_a_camel_run_before_the_fragment_flight():
    steps = build(8.6, 9.2)
    main_step = next(s for s in steps if s["kind"] == "main")
    flights = [s for s in steps if s["kind"] == "fly" and s["at"] < main_step["at"]]
    assert len(flights) == 1 and flights[0]["home"] <= main_step["at"]
    assert T0 + 8.6 * H <= main_step["at"] <= T0 + 9.2 * H
    cash = next(s for s in steps if s["kind"] == "cash")
    assert cash["at"] == main_step["at"] - 600 and "$8,832,000" in cash["text"]
    assert next(s for s in steps if s["kind"] == "sell")["at"] == main_step["home"]


def test_plan_waits_or_takes_a_short_run_when_camels_would_miss_it():
    steps = build(3, 3.5)
    assert [s["kind"] for s in steps if s["kind"] in ("fly", "wait", "main")][:2] == ["wait", "main"]
    steps = build(3, 3.5, others=[SHORT])
    before = [s for s in steps if s["kind"] in ("fly", "wait", "main")]
    assert "Mexico" in before[0]["text"] and any(s["kind"] == "main" for s in before)


def test_fragment_flight_never_risks_the_organized_crime_or_lands_while_asleep():
    assert not any(s["kind"] == "main" for s in build(3, 3.5, oc_at=T0 + 5 * H))
    assert not any(s["kind"] == "main" for s in build(13, 13.5))


def test_windows_list_one_per_restock_and_get_less_certain():
    fc = restock.forecast(restock.cycles(switches()), (SOLD_OUT + 30) * 60, False)
    w = restock.windows(fc, 108)
    assert len(w) >= 2 and w[0][2] > .85 and w[1][2] < w[0][2] and w[1][0] - w[0][1] > 10 * 60


def test_sold_out_for_hours_suggests_another_item_but_due_soon_waits(arg, monkeypatch):
    stocks, catalog = main.yata_export(), {**main.items(), "256": ["Tear Gas", 52838]}
    stocks["stocks"]["arg"]["stocks"].append({"id": 256, "name": "Tear Gas", "quantity": 90, "cost": 15000})
    monkeypatch.setattr(main, "yata_export", lambda: stocks)
    monkeypatch.setattr(main, "items", lambda: catalog)
    there = {**user(dest="Argentina", drug=90000), "money_onhand": 9e6}
    after(arg, 30)
    assert "buy 24 x Tear Gas" in remind(arg, today(), there)[0]
    after(arg, 30)
    wait = next(r for r in main.travel_runs(arg["cfg"])[0] if r["code"] == "arg" and r["id"] == 1488)
    after(arg, 30 + (wait["restock_at"] - time.time()) / 60 - 10)
    st = today()
    msg = remind(arg, st, there)
    assert len(msg) == 1 and "isn't back yet" in msg[0] and remind(arg, st, there) == []


def test_cash_warning_is_quiet_only_while_the_money_is_for_a_run(arg):
    after(arg, 30)
    assert main.cash_needed_now({**user(dest="Argentina", left=900), "money_onhand": 9e6}, arg["cfg"])
    assert not main.cash_needed_now({**user(), "money_onhand": 9e6}, arg["cfg"])
    assert main.main_country(arg["cfg"]) == "arg"


def test_stacked_energy_keeps_the_fragment_flight_and_puts_the_jump_after_it():
    steps = build(8.4, 9.1, stack=3, energy=750, drug_at=T0 + 2.3 * H, booster_at=T0)
    kinds = [s["kind"] for s in steps if s["kind"] in ("xanax", "main", "jump")]
    assert kinds == ["xanax", "main", "jump"] and not any(s["kind"] == "gym" or "Candy jump" in s["text"] for s in steps)
    jump, flight = (next(s for s in steps if s["kind"] == k) for k in ("jump", "main"))
    assert jump["at"] >= flight["home"] and "1,000 energy" in jump["text"]


def test_stack_jump_goes_first_when_there_is_time_and_xanax_is_carried_when_there_is_not():
    steps = build(8.4, 9.1, stack=4, energy=1000, drug_at=T0 + 5 * H, booster_at=T0)
    assert [s["kind"] for s in steps if s["kind"] in ("main", "jump")] == ["jump", "main"]
    steps = build(.5, .8, stack=3, energy=750, drug_at=T0 + 2 * H, booster_at=T0)
    flight = next(s for s in steps if s["kind"] == "main")
    assert "travel inventory" in flight["text"] and next(s for s in steps if s["kind"] == "xanax")["at"] == T0 + 2 * H


def test_saved_energy_starts_the_stack_without_a_date_and_stops_candy_jump_messages(arg):
    st = today()
    st["plan"]["prep"] = False
    assert main.track_stack(st, arg["cfg"], user(energy=250)) is None and main.stack_taken(st) is None
    main.track_stack(st, arg["cfg"], user(energy=750))
    assert main.stack_taken(st) == 3
    msgs = remind(arg, st, user(energy=750))
    assert len(msgs) == 1 and msgs[0].startswith("Take Xanax 4 of 4 now") and not any("andy jump" in m for m in msgs)
    main.track_stack(st, arg["cfg"], user(energy=1000))
    assert main.stack_taken(st) == 4 and "finished" in main.track_stack(st, arg["cfg"], user(energy=5))
    assert main.stack_taken(st) is None


def test_stack_jump_message_waits_for_the_fragment_flight(arg):
    r = next(r for r in main.travel_runs(arg["cfg"])[0] if r["code"] == "arg")
    after(arg, 30 + r["leave_in"] - 20)  # the flight leaves in about 20 minutes
    st = today()
    main.track_stack(st, arg["cfg"], user(energy=1000))
    msgs = remind(arg, st, user(energy=1000))
    assert any("flight comes first" in m for m in msgs) and not any("Stack jump window" in m for m in msgs)
    assert any("Coming up: Meteorite Fragment" in m for m in msgs)
