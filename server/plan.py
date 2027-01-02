"""Day plan: turns live bars, cooldowns, flights and the two best runs into a timed list. Pure functions, no network."""
import datetime

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
JUMP_CANDIES = 48  # 48 x 30 min of booster cooldown fills Torn's 24-hour limit
HOME_MIN = 20      # minutes at home between flights: sell, nerve, gym
BUY_MIN = 5        # minutes abroad when the item is in stock
STACK = 4          # Xanax in a stack: 250 energy each, up to Torn's 1,000 limit
FILLER_MIN = 200000  # a run before the main one must earn at least this
CASH_MIN = 10      # minutes before the main flight to turn points into cash
XANAX_GAP = 7 * 3600  # middle of the 6 to 8 hour cooldown, for doses not taken yet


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


def crime_blocks(oc, leave, back):
    """True if a flight leaving at `leave` could still be away when the organized crime starts (10 minutes of slack each side)."""
    return bool(oc) and leave < oc + 600 and back > oc - 600


def jump_ready_at(now, live):
    """When a full bar and both clear cooldowns line up."""
    return max(now, live["energy_full_at"], live["booster_at"], live["drug_at"])


def jump_clashes(ready, windows):
    """True if a stack jump opening at `ready` wouldn't be done 20 minutes before the next main flight can leave.
    The flight goes first then: the energy keeps, the stock doesn't."""
    return bool(windows) and ready < windows[0][1] and next_quarter(ready) + 35 * 60 > windows[0][0]


def build_plan(now, live, awake, sleep, cap, main=None, others=()):
    """live: home_at, energy, energy_max, energy_full_at, booster_at, drug_at, oc_at (or None), awake_until,
    and stack = Xanax already taken in a running stack, or None.
    main: the run everything else is planned around, {"run": row, "windows": [(leave from, leave until, chance)]} in timestamps.
    others: runs to fill the time before it when neither awake nor sleep is back soon enough."""
    windows = list(main["windows"]) if main else []
    steps, t = [], max(now, live["home_at"])
    energy_t, energy, top = now, live["energy"], live["energy_max"] or 100
    cooldown_at = max(live["booster_at"], live["drug_at"])
    jumped = False
    stack, drug_at = live.get("stack"), live["drug_at"]

    def energy_at(x):
        return min(top, energy + max(0, x - energy_t) / 900 * 5)

    def add(at, kind, text, **more):
        steps.append({"at": int(at), "kind": kind, "text": text, **more})

    def reachable(w, t):
        """You're home, awake on landing and not needed for the organized crime."""
        go = max(w[0], t)
        return (go + (main["run"]["one_way"] + 15) * 60 <= live["awake_until"]
                and not crime_blocks(live.get("oc_at"), go, go + (main["run"]["mins"] + 30) * 60))

    for _ in range(10):
        if t >= live["awake_until"]:
            break
        oc = live.get("oc_at")
        add(t, "nerve", f"Spend all nerve: {nerve_tip(t)}.")
        leave = t + HOME_MIN * 60
        full = energy_t + max(0, top - energy) / 5 * 900
        ready = max(t, full, cooldown_at)
        stack_jump = None  # when the final jump opens, once every Xanax is in
        if stack is not None:
            if stack < STACK and drug_at - t <= 45 * 60 and not (windows and t < windows[0][1] < drug_at + 5 * 60):
                at, stack = max(t, drug_at), stack + 1
                first = "Train the energy you have, then take" if stack == 1 and energy_at(at) >= 30 else "Take"
                add(at, "xanax", f"{first} Xanax {stack} of {STACK}. No training or attacks after it.")
                drug_at, leave = at + XANAX_GAP, max(leave, at + 5 * 60)
            if stack >= STACK:
                stack_jump = max(t, drug_at, live["booster_at"])
                if stack_jump - t <= 45 * 60 and not jump_clashes(stack_jump, windows):
                    at = next_quarter(stack_jump)
                    add(at, "jump", f"Stack jump: {JUMP_CANDIES} candies, then 1 Ecstasy, then train all 1,000 energy before {clock(at + 900)}.")
                    stack = stack_jump = None
                    jumped, energy, energy_t, leave = True, 0, at, at + 15 * 60
        elif not jumped and ready - t <= 45 * 60 and not (windows and t < windows[0][1] < next_quarter(ready) + 15 * 60):  # worth a short wait: a jump is most of the day's gains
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

        windows = [w for w in windows if w[1] >= leave]
        anchor = windows[0] if windows else None

        def fits(r):
            """Not if the crime comes due while you're away, and only if you're awake to buy on landing."""
            home = leave + (r["mins"] + (r.get("avg_wait") or 0) + BUY_MIN) * 60
            if anchor and home + HOME_MIN * 60 > anchor[1]:
                return False  # back too late for the main run
            if stack_jump and stack_jump < live["awake_until"] and home > stack_jump + 15 * 60:
                return False  # the stack jump needs you in Torn
            return not crime_blocks(oc, leave, home) and leave + (r["one_way"] + 15) * 60 <= live["awake_until"]

        def span(r):
            return (r["mins"] + (r.get("avg_wait") or 0) + BUY_MIN) * 60

        run, last = None, False
        if awake and fits(awake) and (not sleep or leave + span(awake) + (HOME_MIN + sleep["one_way"] + 15) * 60 <= live["awake_until"]):
            run = awake
        elif sleep and fits(sleep):
            run, last = sleep, True
        elif awake and fits(awake):
            run, last = awake, leave + span(awake) > live["awake_until"]
        if run is None and anchor:
            run = next((x for x in others if x["trip"] >= FILLER_MIN and fits(x)), None)
        jump_first = stack_jump and anchor and leave < stack_jump < min(live["awake_until"], anchor[0]) and not jump_clashes(stack_jump, windows)
        if run is None and anchor and reachable(anchor, leave) and not jump_first:
            m, go = main["run"], max(anchor[0], leave)
            if go - leave > 20 * 60:
                add(leave, "wait", f"Stay in Torn. No worthwhile run gets you back before the {m['name']} flight.")
            add(max(t, go - CASH_MIN * 60), "cash", f"Get ${m['need_cash']:,.0f} in cash by selling points, and no more than that.")
            there, t = go + m["one_way"] * 60, go + (m["mins"] + BUY_MIN) * 60
            until = f" (any time until {clock(anchor[1])})" if anchor[1] - go >= 10 * 60 else ""
            due = stack is not None and stack < STACK and drug_at < t
            add(go, "main", f"Fly to {m['country']} for {cap} x {m['name']}{until}. Land {clock(there)} with a {anchor[2]:.0%} chance of stock. "
                            f"Be on the page when you land, buy and fly straight back. Home about {clock(t)}, about ${m['trip']:,.0f} profit."
                            + (" Put 1 Xanax in your travel inventory first." if due else ""), home=int(t))
            if due:
                stack += 1
                add(drug_at, "xanax", f"Take Xanax {stack} of {STACK} from your travel inventory. If you can't, take it when you land in Torn.")
                drug_at += XANAX_GAP
            add(t, "sell", f"List the {cap} {m['name']}s just under the cheapest listing. Put the money into points when they sell.")
            windows.pop(0)
            continue
        if run is None:
            if oc and leave < oc + 600 and oc <= live["awake_until"]:
                add(leave, "wait", f"Don't fly. Stay in Torn until your organized crime starts at about {clock(oc)}.")
                add(oc, "oc", "Organized crime. Fly only after it has started.")
                t = max(t, oc + 600)
                live = {**live, "oc_at": None}
                continue
            if stack_jump and stack_jump < live["awake_until"]:
                add(leave, "wait", f"Stay in Torn. No run gets you back before the stack jump at about {clock(stack_jump)}.")
                t = stack_jump
                continue
            if oc and leave < oc + 600 and oc - leave < 12 * 3600:
                add(leave, "wait", f"Don't fly before bed. Your organized crime starts at about {day_clock(oc, now)} and you need to be in Torn.")
            break
        there = leave + run["one_way"] * 60
        home = leave + span(run)
        due = stack is not None and stack < STACK and drug_at < home
        add(leave, "fly", f"Fly to {run['country']} for {cap} x {run['name']} (carry ${run['need_cash']:,.0f}). Land {clock(there)}, "
                          f"home about {clock(home)}." + (" Sleep on the way back." if last else "")
                          + (" Put 1 Xanax in your travel inventory first." if due else ""), home=int(home))
        if due and drug_at < (there + BUY_MIN * 60 if last else home):
            stack += 1
            add(drug_at, "xanax", f"Take Xanax {stack} of {STACK} from your travel inventory. If you can't, take it when you land in Torn.")
            drug_at += XANAX_GAP
        if last:
            break
        t = home
    return sorted(steps, key=lambda s: s["at"])


def plan_text(p, now):
    """The Telegram version of the plan."""
    out = ["Your plan from now"]
    for s in p["steps"]:
        out.append(f"{day_clock(s['at'], now)}: {s['text']}")
    if p.get("main"):
        out += ["", p["main"]["name"].upper() + " FLIGHTS", *p["main"]["lines"]]
    if p.get("timed"):
        out += ["", "TIMED TO A RESTOCK", *p["timed"]]
    if p["progress"]:
        out += ["", "TODAY'S TARGETS"]
        out += [f"{x['label']}: {x['text']}" for x in p["progress"]]
    if p.get("candy"):
        out += ["", p["candy"]]
    if p.get("island"):
        out += ["", p["island"]]
    return "\n".join(out)
