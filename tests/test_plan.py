"""Day plan and its reminders, against made-up game states. Run: python -m pytest tests"""
import datetime
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import main
import plan

H = 3600
T0 = datetime.datetime(2026, 12, 29, 10, 5, tzinfo=plan.IST).timestamp()  # a Tuesday
FIN = {"country": "Hawaii", "name": "Shark Fin", "mins": 180, "one_way": 90, "trip": 950000, "need_cash": 541000,
       "in_stock": 0.4, "avg_wait": 32, "tradeable": True}
CAMEL = {"country": "UAE", "name": "Camel Plushie", "mins": 357, "one_way": 180, "trip": 1320000, "need_cash": 349000,
         "in_stock": 0.73, "avg_wait": 9, "tradeable": True}


def live(**k):
    return {"home_at": T0, "energy": 100, "energy_max": 100, "energy_full_at": T0, "booster_at": T0, "drug_at": T0,
            "oc_at": None, "awake_until": T0 + 14 * H, **k}


def test_runs_by_hour_awake_and_by_trip_for_sleep():
    boots = {**CAMEL, "name": "Combat Boots", "trip": 9e6, "tradeable": False}
    assert plan.pick_runs([CAMEL, FIN, boots]) == (FIN, CAMEL)


def test_full_day_has_one_jump_and_ends_with_a_sleep_run_landed_while_awake():
    steps = plan.build_plan(T0, live(), FIN, CAMEL, 24)
    assert [s["kind"] for s in steps].count("jump") == 1
    flies = [s for s in steps if s["kind"] == "fly"]
    assert "Hawaii" in flies[0]["text"] and "UAE" in flies[-1]["text"] and "Sleep" in flies[-1]["text"]
    assert flies[-1]["at"] + 180 * 60 <= T0 + 14 * H
    jump = next(s for s in steps if s["kind"] == "jump")
    assert plan.clock(jump["at"]) == "10:15 AM" and jump["at"] < flies[0]["at"]


def test_energy_is_saved_when_the_jump_comes_later_today():
    steps = plan.build_plan(T0, live(drug_at=T0 + 3 * H), FIN, CAMEL, 24)
    assert "Save your energy" in next(s for s in steps if s["kind"] == "gym")["text"]
    assert next(s for s in steps if s["kind"] == "jump")["at"] >= T0 + 3 * H


def test_no_flight_is_away_when_the_crime_is_due():
    oc = T0 + 2 * H
    steps = plan.build_plan(T0, live(oc_at=oc), FIN, CAMEL, 24)
    assert any(s["kind"] == "oc" and s["at"] == int(oc) for s in steps)
    assert all(s["at"] > oc for s in steps if s["kind"] == "fly")


def test_nerve_tip_changes_monday_1130_ist():
    mon = lambda h, m: datetime.datetime(2026, 12, 28, h, m, tzinfo=plan.IST).timestamp()
    assert "trash" in plan.nerve_tip(mon(11, 29)) and "Pharmacy" in plan.nerve_tip(mon(11, 31))


@pytest.fixture
def game(monkeypatch):
    until = (datetime.datetime.now(main.IST) + datetime.timedelta(days=5)).strftime("%Y-%m-%d %H:%M")
    g = {"files": {}, "sent": [], "qty": 500, "cfg": {**main.DEFAULT_CFG, "island_until": until}}
    main._cache.clear()

    def query(sql, params=()):
        if "travel_profile" in sql:
            return [{"country_id": 11, "out_secs": 15420, "back_secs": 15060, "fee": 12800, "capacity_seen": 19},
                    {"country_id": 3, "out_secs": 7620, "back_secs": 7800, "fee": 4400, "capacity_seen": 19}]
        if "abroad_availability" in sql:
            return [{"country": "haw", "item_id": 1485, "in_stock": .4, "avg_wait": 32.0, "type": "Other"},
                    {"country": "uae", "item_id": 384, "in_stock": .73, "avg_wait": 9.0, "type": "Plushie"}]
        if "market_prices" in sql:
            return [{"item": "Lollipop", "lowest": 900}]
        return []

    monkeypatch.setattr(main, "bq_query", query)
    monkeypatch.setattr(main, "items", lambda: {"1485": ["Shark Fin", 65587], "384": ["Camel Plushie", 73077]})
    monkeypatch.setattr(main, "yata_export", lambda: {"stocks": {
        "haw": {"update": time.time(), "stocks": [{"id": 1485, "name": "Shark Fin", "quantity": g["qty"], "cost": 22400}]},
        "uae": {"update": time.time(), "stocks": [{"id": 384, "name": "Camel Plushie", "quantity": 900, "cost": 14000}]}}})
    monkeypatch.setattr(main, "goals_payload", lambda cfg: {"targets": cfg["targets"], "days": [{"jumps": 0, "energy": 50, "nerve": 10, "travel_profit": 5}]})
    monkeypatch.setattr(main, "telegram", g["sent"].append)
    monkeypatch.setattr(main, "gcs_get", lambda n, d: g["files"].get(n, d))
    monkeypatch.setattr(main, "gcs_put", lambda n, d: g["files"].__setitem__(n, d))
    return g


def user(energy=20, dest="Torn", left=0, booster=0, drug=0, active_ago=60):
    return {"bars": {"energy": {"current": energy, "maximum": 100, "fulltime": (100 - energy) * 180}},
            "cooldowns": {"booster": booster, "drug": drug}, "travel": {"destination": dest, "time_left": left},
            "status": {"state": "Okay"}, "last_action": {"timestamp": int(time.time()) - active_ago}}


def remind(g, state, u, woke=False):
    n = len(g["sent"])
    main.plan_reminders(state, g["cfg"], u, None, woke)
    return g["sent"][n:]


def test_island_gives_24_slots_and_3_hour_uae_flights_until_it_ends(game):
    rows, meta = main.travel_runs(game["cfg"])
    uae = next(r for r in rows if r["code"] == "uae")
    assert meta["capacity"] == 24 and uae["one_way"] == pytest.approx(180, abs=1)
    assert main.travel_runs(game["cfg"], 21)[1]["capacity"] == 26  # typed in Settings: island slots still added
    rows, meta = main.travel_runs({**game["cfg"], "island_until": "2026-01-01 10:00"})
    assert meta["capacity"] == 19 and next(r for r in rows if r["code"] == "uae")["one_way"] == 257


def test_country_names():
    assert [main.country_code(x) for x in ("UAE", "United Arab Emirates", "United Kingdom", "Hawaii", "Mars")] == ["uae", "uae", "uni", "haw", None]


def test_plan_is_sent_first_time_then_on_waking(game):
    st = {}
    first = remind(game, st, user())
    assert len(first) == 1 and "Your plan from now" in first[0] and "24 slots" in first[0] and "Candy jump: 0 of 1" in first[0]
    assert remind(game, st, user()) == []
    assert main.track_wake({"last_action": int(time.time()) - 6 * H}, user())
    assert not main.track_wake({"last_action": int(time.time()) - 3 * H}, user())
    assert "Your plan" in remind(game, st, user(), woke=True)[0]


def test_jump_heads_up_window_and_one_repeat(game):
    st = {"plan": {"day": datetime.datetime.now(main.IST).date().isoformat()}}
    assert "possible about" in remind(game, st, user(energy=80))[0]
    assert remind(game, st, user(energy=85)) == []
    msg = remind(game, st, user(energy=100))
    assert len(msg) == 1 and "Candy jump window" in msg[0] and "$43,200 for 48" in msg[0]
    assert remind(game, st, user(energy=100)) == []
    st["plan"]["jump_on"] -= 46 * 60
    assert "Still open" in remind(game, st, user(energy=100))[0]
    assert remind(game, st, user(energy=100)) == []


def test_buy_message_before_landing_and_restock_message_while_waiting(game):
    st = {"plan": {"day": datetime.datetime.now(main.IST).date().isoformat()}}
    assert remind(game, st, user(dest="Hawaii", left=2000)) == []
    game["qty"] = 0
    assert "sold out" in remind(game, st, user(dest="Hawaii", left=300))[0]
    assert remind(game, st, user(dest="Hawaii")) == []
    game["qty"] = 2000
    assert "In Hawaii: buy 24 x Shark Fin ($537,600" in remind(game, st, user(dest="Hawaii"))[0]
    assert remind(game, st, user(dest="Hawaii")) == []
    remind(game, st, user(left=4000))  # flying home clears the trip
    assert "Landing in Hawaii" in remind(game, st, user(dest="Hawaii", left=300))[0]


def test_idle_at_home_nags_once_and_only_when_online(game):
    st = {"plan": {"day": datetime.datetime.now(main.IST).date().isoformat(), "home_since": time.time() - 50 * 60, "prep": True}}
    assert remind(game, st, user(active_ago=3000, drug=9000)) == []
    assert "home 45 minutes" in remind(game, st, user(drug=9000))[0]
    assert remind(game, st, user(drug=9000)) == []


def test_saved_goals_change_once(game):
    game["files"]["config.json"] = {"sell_list": ["camel plushie"], "cash_max": 5, "targets": {"nerve_day": 90, "xanax_day": 1},
                                    "dated_goals": ["total stats 3700 by 2027-01-06", "level 20 by 2027-02-01"]}
    st = {}
    main.update_saved_settings(st)
    c = game["files"]["config.json"]
    assert c["sell_list"] == ["camel plushie", "Tribulus Omanense", "Shark Fin", "Binder"] and c["cash_max"] == 5
    assert c["targets"]["travel_profit_day"] == 3000000 and c["island_until"] == "2027-01-03 19:30"
    assert c["dated_goals"] == ["total stats 4500 by 2027-01-03", "level 20 by 2027-02-01", *main.CRIME_GOALS]
    c["targets"]["travel_profit_day"] = 1
    main.update_saved_settings(st)
    assert game["files"]["config.json"]["targets"]["travel_profit_day"] == 1


def test_failed_settings_read_writes_nothing(game):
    st = {}
    main.update_saved_settings(st)
    assert game["files"] == {} and st == {}


def test_crime_goals_keep_edits_made_after_the_first_version(game):
    game["files"]["config.json"] = {"targets": {"energy": 300}, "dated_goals": ["total stats 4000 by 2027-01-05", "shoplifting skill 25 by 2027-01-06"]}
    state = {"settings_v": 1}
    main.update_saved_settings(state)
    c = game["files"]["config.json"]
    assert c["targets"] == {"energy": 300} and c["dated_goals"] == ["total stats 4000 by 2027-01-05", *main.CRIME_GOALS]
    assert state["settings_v"] == main.SETTINGS_V


def test_stack_plan_takes_xanax_between_flights_and_keeps_the_jump_free():
    steps = plan.build_plan(T0, live(stack=0, booster_at=T0 + 10 * H), FIN, CAMEL, 24)
    kinds = [s["kind"] for s in steps]
    assert "jump" not in kinds and "gym" not in kinds
    first, second = [s for s in steps if s["kind"] == "xanax"][:2]
    assert first["at"] == T0 and "Train the energy you have" in first["text"] and "1 of 4" in first["text"]
    assert second["at"] >= T0 + 7 * H and "2 of 4" in second["text"]

    ready = T0 + 5 * H
    steps = plan.build_plan(T0, live(stack=4, energy=1000, drug_at=ready), FIN, CAMEL, 24)
    jump = next(s for s in steps if s["kind"] == "jump")
    assert "1,000 energy" in jump["text"] and ready <= jump["at"] <= ready + H
    before = [s for s in steps if s["kind"] == "fly" and s["at"] < jump["at"]]
    assert all("UAE" not in s["text"] for s in before)  # a 6-hour trip would miss it


def test_xanax_due_in_the_air_is_carried():
    steps = plan.build_plan(T0, live(stack=1, energy=250, drug_at=T0 + 3 * H), None, CAMEL, 24)
    fly = next(s for s in steps if s["kind"] == "fly")
    due = next(s for s in steps if s["kind"] == "xanax")
    assert "1 Xanax in your travel inventory" in fly["text"] and due["at"] == T0 + 3 * H and "travel inventory" in due["text"]


def stack_day(offset=0):
    return (datetime.datetime.now(main.IST) + datetime.timedelta(days=offset)).date().isoformat()


def run(g, st, u):
    n = len(g["sent"])
    main._cache.clear()
    main.track_stack(st, g["cfg"], u)
    main.plan_reminders(st, g["cfg"], u, None, False)
    return g["sent"][n:]


def test_stack_from_first_xanax_to_the_final_jump(game):
    game["cfg"]["xanax_stack"] = stack_day()
    st = {"plan": {"day": stack_day()}, "woke_at": time.time()}
    assert "Xanax stack starts now" in run(game, st, user(energy=100))[0]
    assert run(game, st, user(energy=5)) == []  # trained first, not taken yet
    assert run(game, st, user(energy=255, drug=25000)) == [] and st["stack"]["taken"] == 1
    away = run(game, st, user(energy=255, dest="UAE", left=3000))
    assert any("Xanax 2 of 4 is due" in m and "travel inventory" in m for m in away)
    assert any("Take Xanax 2 of 4 now" in m for m in run(game, st, user(energy=255)))  # not taken on the flight
    assert run(game, st, user(energy=505, drug=25000)) == []
    assert "Take Xanax 3 of 4" in run(game, st, user(energy=505))[0]
    assert "Take Xanax 4 of 4" in run(game, st, user(energy=755))[0]
    assert "All 4 Xanax are in" in run(game, st, user(energy=1000, drug=25000, booster=9000))[0]
    assert "Stack jump window" in run(game, st, user(energy=1000))[0]
    assert run(game, st, user(energy=1000)) == []
    assert "finished" in main.track_stack(st, game["cfg"], user(energy=0, drug=9000, booster=80000))
    assert main.stack_taken(st) is None and main.track_stack(st, game["cfg"], user()) is None


def test_stack_waits_for_the_day_and_for_waking(game, monkeypatch):
    game["cfg"]["xanax_stack"] = stack_day(1)
    st = {"plan": {"day": stack_day()}, "woke_at": time.time()}
    assert "Candy jump window" in run(game, st, user(energy=100))[0]  # the small jump before it is untouched
    midnight = datetime.datetime.strptime(stack_day(1), "%Y-%m-%d").replace(tzinfo=main.IST).timestamp()
    for hours, woke, on in ((3, 0, False), (9, 9, True), (13, 0, True)):
        monkeypatch.setattr(main.time, "time", lambda h=hours: midnight + h * H)
        s = {"woke_at": midnight + woke * H if woke else midnight - 5 * H}
        main.track_stack(s, game["cfg"], user(energy=100))
        assert (main.stack_taken(s) is not None) is on


def test_overdose_ends_the_stack(game):
    game["cfg"]["xanax_stack"] = stack_day()
    st = {"stack": {"key": stack_day(), "on": True, "done": False, "taken": 2}}
    assert "overdose" in main.track_stack(st, game["cfg"], {**user(energy=0), "status": {"state": "Hospital"}})
    assert main.stack_taken(st) is None


def test_stack_date_is_saved_without_touching_goal_edits(game):
    game["files"]["config.json"] = {"dated_goals": ["graffiti skill 40 by 2027-01-09"], "cash_max": 5}
    main.update_saved_settings({"settings_v": 2})
    assert game["files"]["config.json"] == {"dated_goals": ["graffiti skill 40 by 2027-01-09"], "cash_max": 5, "xanax_stack": "2026-12-28"}


@pytest.mark.parametrize("date,energy_message", [(None, True), ("2026-02-31", True), ("today", False)])
def test_whole_job_pauses_training_alerts_only_while_stacking(game, monkeypatch, date, energy_message):
    game["cfg"].update(xanax_stack=stack_day() if date == "today" else date or "", using_xanax=True)
    game["files"]["state.json"] = {"settings_v": main.SETTINGS_V, "flags": {"energy": False, "drug": False}, "woke_at": time.time(),
                                   "plan": {"day": stack_day(), "prep": True}}
    monkeypatch.setattr(main, "TASK_TOKEN", "t")
    monkeypatch.setattr(main, "get_cfg", lambda: game["cfg"])
    monkeypatch.setattr(main, "fetch_user", lambda: user(energy=350, drug=0, booster=5000))
    monkeypatch.setattr(main, "fetch_oc", lambda u: None)
    monkeypatch.setattr(main, "bq_load", lambda *a: None)
    for name in ("scan_market", "record_abroad_stock", "sync_personalstats", "sync_log", "sync_item_values", "daily_report", "sync_forum", "danger_scan"):
        monkeypatch.setattr(main, name, lambda *a, **k: [])
    monkeypatch.setattr(main, "market_alerts", lambda *a: 0)
    res = main.app.test_client().post("/tasks/track", headers={"X-Task-Token": "t"})
    assert res.status_code == 200 and res.get_json()["errors"] == []
    assert any("Energy is full" in m for m in game["sent"]) is energy_message
    assert any("Take Xanax 2 of 4" in m for m in game["sent"]) is not energy_message


def crime(hours, oc_id=7):
    return {"in_oc": True, "oc_id": oc_id, "ready_at": int(time.time() + hours * H)}


def test_plan_says_stay_until_the_crime():
    steps = plan.build_plan(T0, live(oc_at=T0 + 2 * H, booster_at=T0 + 20 * H), None, CAMEL, 24)
    stay = next(s for s in steps if s["kind"] == "wait")
    assert "Don't fly" in stay["text"] and "12:05 PM" in stay["text"]
    assert all(s["at"] >= T0 + 2 * H + 600 for s in steps if s["kind"] == "fly")
    steps = plan.build_plan(T0, live(oc_at=T0 + 600, booster_at=T0 + 20 * H), None, CAMEL, 24)  # due while you're still at home
    assert any(s["kind"] == "fly" for s in steps)
    steps = plan.build_plan(T0, live(oc_at=T0 + 5 * H, awake_until=T0 + 4 * H, booster_at=T0 + 20 * H), None, CAMEL, 24)
    assert "before bed" in steps[-1]["text"] and not any(s["kind"] == "fly" for s in steps)


@pytest.mark.parametrize("oc,flies,words", [(None, True, "round trip fits"), (crime(2), False, "Don't fly to the UAE yet"), (crime(-1), False, "ready but hasn't started"),
                                             (crime(9), True, "round trip fits"), ({"in_oc": False}, True, "round trip fits")])
def test_xanax_message_suggests_a_flight_only_if_home_before_the_crime(game, oc, flies, words):
    st = {"plan": {}}
    lv = main.live_state(user(energy=250), {"stack": {"on": True, "taken": 1}}, game["cfg"], oc)
    main.stack_reminders(st["plan"], {**lv, "stack": 1}, user(energy=250), time.time())
    assert words in game["sent"][0] and ("round trip" in game["sent"][0]) is flies


def test_last_known_crime_counts_when_torn_does_not_answer(game):
    state = {"oc_last": crime(2)}
    assert main.live_state(user(), state, game["cfg"], None)["oc_at"] == state["oc_last"]["ready_at"]


def test_idle_nag_waits_for_the_crime_then_gives_the_all_clear_once(game):
    st = {"plan": {"day": stack_day(), "home_since": time.time() - 50 * 60, "prep": True}}

    def tick(oc):
        n = len(game["sent"])
        if oc is not None:  # the 5-minute job keeps the last good reading
            st["oc_last"] = oc
        main.plan_reminders(st, game["cfg"], user(drug=9000), oc, False)
        return game["sent"][n:]
    assert tick(crime(2)) == [] and tick(crime(-.1)) == []
    late = main.day_plan(user(drug=9000), {}, game["cfg"], crime(-.1))["steps"]
    assert "Don't fly" in next(s for s in late if s["kind"] in ("wait", "fly"))["text"]
    assert tick(None) == []  # a failed read is not an all-clear
    clear = tick({"in_oc": False})
    assert len(clear) == 1 and "you can fly again" in clear[0] and "Fly to" in clear[0]
    assert tick({"in_oc": False}) == []


def test_overnight_message_waits_for_the_crime(game, monkeypatch):
    monkeypatch.setattr(main, "at_ist", lambda hhmm, w: w == 60)
    monkeypatch.setattr(main, "overnight_one_way_min", lambda d, c: 180)
    st = {}
    main.timed_reminders(st, game["cfg"], user(), crime(.5))
    assert game["sent"] == []
    main.timed_reminders(st, game["cfg"], user(), {"in_oc": False})
    assert "Overnight run" in game["sent"][0]


def test_landing_message_does_not_say_fly_again_before_the_crime(game, monkeypatch):
    game["files"]["state.json"] = {"settings_v": main.SETTINGS_V, "flags": {"flying": True}, "plan": {"day": stack_day(), "prep": True}}
    monkeypatch.setattr(main, "TASK_TOKEN", "t")
    monkeypatch.setattr(main, "get_cfg", lambda: game["cfg"])
    monkeypatch.setattr(main, "fetch_user", lambda: user(energy=50, drug=5000, booster=5000))
    monkeypatch.setattr(main, "fetch_oc", lambda u: crime(2))
    monkeypatch.setattr(main, "bq_load", lambda *a: None)
    for name in ("scan_market", "record_abroad_stock", "sync_personalstats", "sync_log", "sync_item_values", "daily_report", "sync_forum", "danger_scan"):
        monkeypatch.setattr(main, name, lambda *a, **k: [])
    monkeypatch.setattr(main, "market_alerts", lambda *a: 0)
    monkeypatch.setattr(main, "timed_reminders", lambda *a: 0)
    res = main.app.test_client().post("/tasks/track", headers={"X-Task-Token": "t"})
    landed = next(m for m in game["sent"] if "You're home" in m)
    assert res.get_json()["errors"] == [] and "Fly again" not in landed and "Don't fly to the UAE yet" in landed
