"""Day plan: turns live bars, cooldowns, flights and the two best runs into a timed list. Pure functions, no network."""
import datetime

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
JUMP_CANDIES = 48  # 48 x 30 min of booster cooldown fills Torn's 24-hour limit
HOME_MIN = 20      # minutes at home between flights: sell, nerve, gym
BUY_MIN = 5        # minutes abroad when the item is in stock


def clock(t):
    d = datetime.datetime.fromtimestamp(t, IST)
    return d.strftime("%I:%M %p").lstrip("0")


def day_clock(t, now):
    d, n = datetime.datetime.fromtimestamp(t, IST), datetime.datetime.fromtimestamp(now, IST)
    return clock(t) if d.date() == n.date() else f"{d:%a} {clock(t)}"


def next_quarter(t):
    """Extra happiness is wiped at :00, :15, :30 and :45, so a jump starts just after one of them."""
    return (int(t) // 900 + 1) * 900


def nerve_tip(t):
    """Graffiti first for crime experience, then money crimes. Trash can hold Binders at weekends, until collection on Monday 06:00 TCT (11:30 IST)."""
    u = datetime.datetime.fromtimestamp(t, datetime.timezone.utc)
    trash = u.weekday() >= 5 or (u.weekday() == 0 and u.hour < 6)
    return "East Side graffiti for the first 100 a day, then " + ("Search for Cash in the trash" if trash else "Pharmacy shoplifting")


def pick_runs(rows):
    """(awake, sleep): best profit per hour counting the usual wait for stock, and best profit per trip that rarely needs a wait."""
    good = [r for r in rows if r["trip"] > 0 and r.get("in_stock") is not None and r.get("tradeable")]
    def per_hour(r):
        return r["trip"] / (r["mins"] + (r.get("avg_wait") or 0))
    awake = max((r for r in good if r["in_stock"] >= 0.35), key=per_hour, default=None)
    sleep = max((r for r in good if r["in_stock"] >= 0.7), key=lambda r: r["trip"], default=None)
    return awake, sleep


def jump_ready_at(now, live):
    """When a full bar and both clear cooldowns line up."""
    return max(now, live["energy_full_at"], live["booster_at"], live["drug_at"])


def build_plan(now, live, awake, sleep, cap):
    """live: home_at, energy, energy_max, energy_full_at, booster_at, drug_at, oc_at (or None), awake_until."""
    steps, t = [], max(now, live["home_at"])
    energy_t, energy, top = now, live["energy"], live["energy_max"] or 100
    cooldown_at = max(live["booster_at"], live["drug_at"])
    jumped = False

    def energy_at(x):
        return min(top, energy + max(0, x - energy_t) / 900 * 5)

    def add(at, kind, text):
        steps.append({"at": int(at), "kind": kind, "text": text})

    for _ in range(8):
        if t >= live["awake_until"]:
            break
        oc = live.get("oc_at")
        add(t, "nerve", f"Spend all nerve: {nerve_tip(t)}.")
        leave = t + HOME_MIN * 60
        full = energy_t + max(0, top - energy) / 5 * 900
        ready = max(t, full, cooldown_at)
        if not jumped and ready - t <= 45 * 60:  # worth a short wait: a jump is most of the day's gains
            at = next_quarter(ready)
            add(at, "jump", f"Candy jump: {JUMP_CANDIES} candies, then 1 Ecstasy, then train all energy before {clock(at + 900)}.")
            jumped, energy, energy_t = True, 0, at
            leave = at + 15 * 60
        elif energy_at(t) >= 30:
            if not jumped and cooldown_at <= t + 6 * 3600:
                add(t, "gym", "Save your energy for the candy jump. No attacks.")
            else:
                add(t, "gym", f"Train about {int(energy_at(t) // 5 * 5)} energy.")
                energy, energy_t = 0, t

        def fits(r):
            """Not if the crime comes due while you're away, and only if you're awake to buy on landing."""
            home = leave + (r["mins"] + (r.get("avg_wait") or 0) + BUY_MIN) * 60
            return (not oc or oc < leave or home < oc - 600) and leave + (r["one_way"] + 15) * 60 <= live["awake_until"]

        def span(r):
            return (r["mins"] + (r.get("avg_wait") or 0) + BUY_MIN) * 60

        run, last = None, False
        if awake and fits(awake) and (not sleep or leave + span(awake) + (HOME_MIN + sleep["one_way"] + 15) * 60 <= live["awake_until"]):
            run = awake
        elif sleep and fits(sleep):
            run, last = sleep, True
        elif awake and fits(awake):
            run, last = awake, leave + span(awake) > live["awake_until"]
        if run is None:
            if oc and leave <= oc <= live["awake_until"]:
                add(oc, "oc", "Be in Torn for the organized crime. Too close to fly before it.")
                t = oc + 600
                live = {**live, "oc_at": None}
                continue
            break
        there = leave + run["one_way"] * 60
        home = leave + span(run)
        add(leave, "fly", f"Fly to {run['country']} for {cap} x {run['name']} (carry ${run['need_cash']:,.0f}). Land {clock(there)}, "
                          f"home about {clock(home)}." + (" Sleep on the way back." if last else ""))
        if last:
            break
        t = home
    return sorted(steps, key=lambda s: s["at"])


def plan_text(p, now):
    """The Telegram version of the plan."""
    out = ["Your plan from now"]
    for s in p["steps"]:
        out.append(f"{day_clock(s['at'], now)}: {s['text']}")
    if p["progress"]:
        out += ["", "TODAY'S TARGETS"]
        out += [f"{x['label']}: {x['text']}" for x in p["progress"]]
    if p.get("candy"):
        out += ["", p["candy"]]
    if p.get("island"):
        out += ["", p["island"]]
    return "\n".join(out)
