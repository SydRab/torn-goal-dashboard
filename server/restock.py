"""When an item abroad will be back in stock, and when to leave so it's there when you land. Pure functions, no network.

What the saved stock shows: the wait starts when an item SELLS OUT, and for each item that wait is nearly the same every time
(Meteorite Fragment 10.5 to 13 hours). So a forecast takes the last sell-out, adds the waits seen before, then the times it
stayed in stock, and repeats. Two hundred such futures give the chance that it's in stock at any minute."""
import random

MIN_CYCLES = 4         # fewer restocks seen than this: no forecast
STEP = 5               # minutes between forecast points
HORIZON = 48 * 60      # minutes ahead
PATHS = 200
MAX_GAP_MIN = 90       # a switch seen across a longer hole in the data is too vague to measure from
BLUR = 15              # minutes either way: a switch happened somewhere between two checks
LEAVE_WITHIN = 16 * 60  # look this far ahead for the best time to leave


def cycles(switches):
    """switches: [{"at": ts, "up": bool, "gap_min": minutes between the two checks around it}] oldest first, for one item.
    Returns waits and stays in minutes, plus the last switch."""
    waits, stays = [], []
    for a, b in zip(switches, switches[1:]):
        if a["up"] == b["up"] or max(a["gap_min"] or 0, b["gap_min"] or 0) > MAX_GAP_MIN:
            continue
        (waits if b["up"] else stays).append((b["at"] - a["at"]) / 60)
    last = switches[-1] if switches else None
    return {"waits": waits, "stays": stays, "up": last["up"] if last else None, "since": last["at"] if last else None}


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def forecast(cyc, now, up, left_min=None):
    """up: in stock right now. left_min: minutes until it sells out at the current pace, if known.
    Returns None without enough history, else {"next", "early", "late": restock timestamps, "sells_out", "wait_min", "chance": [..]}
    where chance[k] is the chance it's in stock k * STEP minutes from now."""
    waits, stays = cyc["waits"], cyc["stays"]
    if len(waits) < MIN_CYCLES or len(stays) < MIN_CYCLES:
        return None
    rnd = random.Random(7)  # same answer every time for the same data
    known = cyc["up"] == up and cyc["since"] is not None
    spent = max(0, (now - cyc["since"]) / 60) if known else 0
    size = HORIZON // STEP + 1
    diff, firsts, outs = [0] * (size + 1), [], []
    late_waits = [w - spent for w in waits if w > spent - BLUR] or [10, 20, 30]  # overdue: expect it any minute
    late_stays = [s - spent for s in stays if s > spent] or [10, 20, 30]

    def mark(a, b):
        a, b = max(0, int(-(-a // STEP))), min(size, int(-(-b // STEP)))
        if a < b:
            diff[a] += 1
            diff[b] -= 1

    for _ in range(PATHS):
        if up:
            t = left_min * rnd.uniform(.75, 1.25) if left_min is not None else rnd.choice(late_stays)
            mark(0, t)
            outs.append(t)
            t += rnd.choice(waits) + rnd.uniform(-BLUR, BLUR)
        else:
            t = max(0, rnd.choice(late_waits) + rnd.uniform(-BLUR, BLUR))
        firsts.append(t)
        while t < HORIZON:
            end = t + rnd.choice(stays)
            mark(t, end)
            t = end + rnd.choice(waits)
    chance, run = [], 0
    for d in diff[:size]:
        run += d
        chance.append(run / PATHS)
    at = lambda m: int(now + m * 60)
    return {"next": at(pct(firsts, .5)), "early": at(pct(firsts, .1)), "late": at(pct(firsts, .9)),
            "sells_out": at(pct(outs, .5)) if outs else None, "wait_min": pct(waits, .5), "chance": chance}


def chance_at(fc, minutes):
    return fc["chance"][min(len(fc["chance"]) - 1, max(0, round(minutes / STEP)))]


def best_leave(fc, one_way):
    """(minutes until the first good time to leave, minutes until the last one, chance in stock on landing).
    Good = within 5 points of the best chance in the next 16 hours."""
    k0 = round(one_way / STEP)
    land = fc["chance"][k0:k0 + LEAVE_WITHIN // STEP + 1]
    if not land:
        return None
    good = max(land) - .05
    i = next(k for k, c in enumerate(land) if c >= good)
    j = i
    while j + 1 < len(land) and land[j + 1] >= good:
        j += 1
    return i * STEP, j * STEP, max(land[i:j + 1])


def windows(fc, one_way, floor=.5):
    """Every good time to leave in the forecast: [(first minute, last minute, chance on landing)], one per restock.
    Later ones are less certain, so their best chance is lower."""
    k0 = round(one_way / STEP)
    land, out, k = fc["chance"][k0:], [], 0
    while k < len(land):
        if land[k] < floor:
            k += 1
            continue
        end = k
        while end + 1 < len(land) and land[end + 1] >= floor:
            end += 1
        top = max(land[k:end + 1])
        good = [x for x in range(k, end + 1) if land[x] >= top - .05]
        last = good[0]
        while last + 1 in good:
            last += 1
        if (end - k + 1) * STEP >= 30:  # shorter ones are noise
            out.append((good[0] * STEP, last * STEP, top))
        k = end + 1
    return out
