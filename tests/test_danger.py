"""Mugger sample from made-up player statuses. Run: python -m pytest tests"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import danger
import main

NOW = 1798864200
LINK = '<a href="http://www.torn.com/profiles.php?XID=555">Bad Guy</a>'


def st(state, text, details="", until=0):
    return {"state": state, "description": text, "details": details, "until": until}


@pytest.mark.parametrize("status,want", [
    (st("Abroad", "In Argentina"), ("arg", "in")),
    (st("Traveling", "Traveling to South Africa"), ("sou", "out")),
    (st("Traveling", "Returning to Torn from UAE"), ("uae", "back")),
    (st("Hospital", "In an Argentinian hospital for 21 mins"), ("arg", "in")),
    (st("Hospital", "In a Swiss hospital for 3 hrs"), ("swi", "in")),
    (st("Hospital", "In hospital for 21 mins", "Mugged by " + LINK), (None, None)),
    (st("Okay", "Okay"), (None, None))])
def test_places(status, want):
    code, place, hit, ok = danger.read_status(status)
    assert (code, place) == want and ok and hit is None


def test_hit_has_attacker_even_without_a_link():
    hit = danger.read_status(st("Hospital", "In a Mexican hospital for 30 mins", "Mugged by " + LINK))[2]
    assert hit["kind"] == "mugged" and hit["by"] == 555 and hit["name"] == "Bad Guy"
    hit = danger.read_status(st("Hospital", "In a Mexican hospital for 30 mins", "Attacked by someone"))[2]
    assert hit["kind"] == "hurt" and hit["by"] is None and hit["name"] == "someone"
    assert danger.read_status(st("Hospital", "In a Mexican hospital for 9 mins", "Overdosed on Xanax"))[2] is None


class World:
    def __init__(self):
        self.calls, self.members, self.attacker = [], [], st("Abroad", "In Argentina")

    def torn(self, url):
        self.calls.append(url)
        if "factionhof" in url:
            return {"factionhof": [{"id": i} for i in range(1, 101)]} if "offset=0" in url else {"factionhof": []}
        if "/user/" in url:
            return {"profile": {"id": 555, "name": "Bad Guy", "level": 80, "status": self.attacker}}
        return {"members": self.members if "/faction/1/" in url else []}


def member(i, status):
    return {"id": i, "name": f"P{i}", "level": 20, "status": status}


def run(d, w, now):
    return danger.scan(d, w.torn, now=now, sleep=lambda s: None)


def test_scan_counts_a_mugging_once_and_follows_the_attacker():
    w, d = World(), {}
    mugged = st("Hospital", "In an Argentinian hospital for 30 mins", "Mugged by " + LINK, NOW + 1800)
    w.members = [member(1, mugged), member(2, st("Traveling", "Traveling to Argentina")), member(3, st("Abroad", "In Hawaii"))]
    rows = run(d, w, NOW)
    assert len(rows) == 1 and rows[0]["country"] == "arg" and rows[0]["attacker_id"] == 555 and rows[0]["hit_at"] == NOW - 420
    assert sum("/members" in c for c in w.calls) == danger.PER_RUN
    for k in range(1, 4):  # all 100 factions get a turn, and the same hospital stay isn't counted again
        assert run(d, w, NOW + k * 300) == []
    assert len(d["seen"]) == 100 and len(d["hits"]) == 1
    c = danger.city(d, "arg", NOW + 900)
    assert (c["mugged_1h"], c["here"], c["coming"]) == (1, 2, 1) and c["mugged_15m"] == 0
    assert [(m["name"], m["place"], m["hits"]) for m in c["muggers"]] == [("Bad Guy", "in", 1)]
    text = danger.line(d, "arg", "Argentina", NOW + 900)
    assert "1 known attacker there now" in text and "1 mugged" in text and "3 players checked" in text
    assert danger.line(d, "arg", "Argentina", NOW + 3 * 3600) == ""  # too old to trust
    assert run(d, w, NOW + 8 * 86400) is not None and 555 not in [h["by"] for h in d["hits"] if h["at"] < NOW + 86400]


def test_own_attackers_are_watched_and_limit_stops_the_run():
    w, d = World(), {}
    danger.scan(d, w.torn, now=NOW, own={555}, sleep=lambda s: None)
    assert danger.city(d, "arg", NOW)["muggers"][0]["hits"] == 0
    d, calls = {"factions": [1, 2, 3], "listed": NOW}, []

    def limited(url):
        calls.append(url)
        raise RuntimeError("Torn API error 5: Too many requests")
    danger.scan(d, limited, now=NOW, sleep=lambda s: None)
    assert len(calls) == 1 and d["seen"] == {}


def test_unknown_text_is_kept_once():
    w, d = World(), {}
    w.members = [member(1, st("Abroad", "On the Moon")), member(2, st("Abroad", "On the Moon"))]
    assert [r["kind"] for r in run(d, w, NOW)] == ["unread"]


def test_endpoint(monkeypatch):
    monkeypatch.setattr(main, "guard", lambda: None)
    monkeypatch.setattr(main, "danger_load", lambda: {})
    monkeypatch.setattr(main, "bq_query", lambda *a, **k: [{"ts": NOW, "title": "Attack mug receive", "place": "7", "money": 5, "attacker": 0},
                                                           {"ts": NOW, "title": "Attack mug receive", "place": "1", "money": 5, "attacker": 9}])
    main._cache.clear()
    d = main.app.test_client().get("/api/danger").get_json()
    assert d["players"] == 0 and d["cities"]["arg"]["yours"] == [{"at": NOW, "code": "arg", "kind": "mugged", "money": 5, "by": None}]
    assert len(d["cities"]) == 11 and main.danger_line("arg") == ""
