"""Merit tracker: the honors from the forum guide "Easy Merits", checked against what Torn says you have.

Pure logic, no network or storage. Each honor awarded gives one merit. Names follow Torn's own spelling (the guide
has a few typos), because an honor is matched to Torn's list by name.
"""
import datetime
import re

GUIDE_URL = "https://www.torn.com/forums.php#/p=threads&f=61&t=16394278"

# The guide's difficulty colors don't survive in the API text, so these groups are ours, from its cost and time notes.
GROUPS = {"quick": "Do it now", "friend": "Needs another player", "cost": "Costs money", "time": "Takes time",
          "tricky": "Trickier"}


def m(name, group, how, **k):
    """progress=(source, target) reads a number from facts(). items=[(name, qty)] is priced at market value.
    cash and points are flat costs. energy is per try. clash warns about cooldowns shared with jumps and Xanax."""
    return {"name": name, "group": group, "how": how, **k}


ATTACK = 25
CATALOG = [
    m("Lovestruck", "quick", "Defeat both halves of a married couple, one right after the other. The guide names monkey_D and Left4Dead12.", energy=50),
    m("Clotted", "quick", "Use one Ipecac Syrup to put yourself in hospital.", items=[("Ipecac Syrup", 1)]),
    m("Gone Fishing", "quick", "Lose to someone fighting with a trout. The guide names pops333. Take your armor off first.", energy=ATTACK),
    m("Zero Liability", "time", "Install a card skimmer at the Bus Station and leave it about 3 weeks, until it holds 250 card details.", progress=("skimmer_best", 250)),
    m("Pious", "quick", "Give the church $100,000 in total.", progress=("church_donated", 100000), cash=100000),
    m("Saintly", "cost", "Give the church $1,000,000 in total. What you gave for Pious should count.", progress=("church_donated", 1000000), cash=1000000),
    m("Domino Effect", "quick", "Defeat someone who is displaying this honor. The guide names L3Milk.", energy=ATTACK),
    m("Double Dragon", "friend", "Join an attack that someone else finishes. An NPC attack with the loot rangers also counts.", progress=("attacksassisted", 1), energy=ATTACK),
    m("Going Postal", "quick", "Defeat a weaker co-worker from your company.", energy=ATTACK),
    m("Friendly Fire", "quick", "Defeat a weaker member of your own faction. Ask them first.", energy=ATTACK),
    m("Leonidas", "time", "Finish a weak target with a kick. Needs the self defense courses up to Kick-boxing.", energy=ATTACK),
    m("Foul Play", "cost", "Use Dog Poop on someone weaker than you, or you end up in hospital.", items=[("Dog Poop", 1)]),
    m("Stinker", "cost", "Use Stink Bombs on someone weaker than you, or you end up in hospital.", items=[("Stink Bombs", 1)]),
    m("Wipeout", "cost", "Use Toilet Paper on someone weaker than you, or you end up in hospital.", items=[("Toilet Paper", 1)]),
    m("Church Mouse", "friend", "Have someone mug you for exactly $1."),
    m("Phoenix", "friend", "Lose to a friend of about your strength, heal, then defeat them within 10 minutes.", energy=ATTACK),
    m("Foot Soldier", "quick", "Beat 10 different players at Russian Roulette. Set the bet to about $10."),
    m("Deadly Duo", "friend", "Marry someone, then defeat a weak target together.", energy=ATTACK),
    m("Yoink", "friend", "Mug someone who has just mugged someone else.", energy=ATTACK),
    m("Guardian Angel", "friend", "Defeat someone while they are attacking another player.", energy=ATTACK),
    m("Wholesaler", "time", "Sell 1,000 points on the points market. Buy and resell a small batch many times.", progress=("pointssold", 1000)),
    m("Landlord", "friend", "Buy a trailer and rent it to someone, even for free. It must be a property you own."),
    m("Historian", "quick", "Open any chronicle in the newspaper and stay on the page about 15 minutes."),
    m("Who's Frank?", "time", "Take 50 Cannabis.", progress=("cantaken", 50), items=[("Cannabis", 50)], clash="Uses the drug cooldown you need for Xanax and Ecstasy."),
    m("Alcoholic", "time", "Drink 500 bottles of alcohol. The guide says about 24 a day.", progress=("alcoholused", 500), items=[("Bottle of Beer", 500)], clash="Fills the booster cooldown you need for candy jumps."),
    m("Forgiven", "time", "Pray at the church every day for about 14 days. The guide says a gap over 24 hours starts it again, so pray twice a day.", progress=("pray_days", 14)),
    m("Eco Friendly", "time", "Trash 5,000 items. The guide says its old cheap method no longer works.", progress=("itemsdumped", 5000)),
    m("Finale", "tricky", "Hit with a pillow until the last turn, then win with a HEG on turn 25. Pick someone with about half your stats.", items=[("HEG", 1), ("Pillow", 1)], energy=ATTACK),
    m("Energetic", "cost", "Reach 1,000 energy by stacking 4 Xanax without spending any energy.", progress=("energy_best", 1000), items=[("Xanax", 4)], prorate=False),
    m("Flatline", "quick", "Kill a full-health target with one hit.", progress=("onehitkills", 1), energy=ATTACK),
    m("Semper Fortis", "tricky", "Alone, defeat someone with more battle stats than you.", energy=ATTACK),
    m("Manu Forti", "tricky", "Alone, defeat someone with at least double your battle stats.", energy=ATTACK),
    m("Vae Victis", "tricky", "Alone, defeat someone with 5 times your battle stats. The guide names penguinbob, who has only strength.", energy=ATTACK),
    m("Carnage", "time", "Make one hit worth 10 respect. The guide's way is a chain: the 10th hit gives a bonus.", energy=250),
    m("Riddled", "tricky", "Hit 10 different body parts in one fight and win. Use fists on a weak target.", energy=ATTACK),
    m("Invictus", "friend", "Win a defend against someone with at least double your stats. A friend or a paid loss works; a timeout doesn't count."),
    m("Self Defense", "cost", "Win 50 defends. The guide puts bought losses at up to $250,000 each.", progress=("defendswon", 50), cash=12500000),
    m("Blood Money", "friend", "Make $1,000,000 from one mugging. The guide has a friend hold about $15M.", progress=("largestmug", 1000000), energy=ATTACK),
    m("Vengeance", "tricky", "Hit back at someone who just attacked a faction member. The guide thinks the limit is 5 minutes.", progress=("retals", 1), energy=ATTACK),
    m("Boss Fight", "friend", "Join a loot NPC attack. Loot ranger times are on yata.yt.", energy=ATTACK),
    m("Dead or Alive", "cost", "Collect $10,000,000 in bounties. A friend can place them for you to claim.", progress=("totalbountyreward", 10000000)),
    m("Kill Streaker 1", "quick", "Win 10 attacks in a row.", progress=("bestkillstreak", 10), energy=250),
    m("Surplus", "time", "Fire 100 rounds of special ammo, from the mission shop or Big Al's.", progress=("specialammoused", 100)),
    m("Booboo", "time", "Go to the hospital 250 times.", progress=("hospital", 250)),
    m("Souvenir", "tricky", "Buy your own perfect souvenir abroad. YATA's awards page shows which item is yours."),
    m("Pocket Money", "quick", "Put money in the city bank once.", progress=("moneyinvested", 1)),
    m("Lavish", "cost", "Trash one item worth at least $1,000,000. The item is gone.", cash=1000000),
    m("Daddy's New Shoes", "tricky", "Win a $100,000,000 pot at Russian Roulette. You and a friend each need $50M."),
    m("One in Six", "time", "Win 50 games of Russian Roulette. Small bets count."),
    m("Twenty-One", "tricky", "At blackjack get a natural, a double down, an insurance win and a six card charlie. Bet $10 a hand."),
    m("Fresh Start", "cost", "Reset your merits. The guide says 500 points, and that the first one may now be free. Check the price in the game first.", points=500),
    m("Backdrop", "cost", "Unlock a profile backdrop in the Token Shop. The guide says points building, but the wiki lists it under tokens."),
    m("Hairy", "cost", "Unlock a hairstyle in the Token Shop. The guide says points building, but the wiki lists it under tokens."),
    m("Radaway", "cost", "Use irradiated blood, then a Neumune Tablet to clear the radiation.", items=[("Neumune Tablet", 1), ("Blood Bag : Irradiated", 1)]),
    m("Homing", "quick", "In Burglary, pick one target such as Beach Hut and press Locate. Costs 9 nerve.", nerve=9),
    m("The Affronted", "tricky", "Upset every job interviewer at the same time. The guide links a separate walkthrough."),
]
ORDER = list(GROUPS)


def key(name):
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def awarded(user, kind):
    """{id: unix time or None} from the user's honors or medals."""
    ids = user.get(f"{kind}_awarded")
    if not isinstance(ids, list):
        raise RuntimeError(f"Torn's reply has no {kind}_awarded list")
    times = user.get(f"{kind}_time") or []
    return {int(i): (times[n] if n < len(times) else None) for n, i in enumerate(ids)}


def pray_days(times, now):
    """Days in the current run of prayers, by the guide's rule that a gap over 24 hours starts it again."""
    times = sorted(times)
    if not times or now - times[-1] > 86400:
        return 0
    run = [times[-1]]
    for t in reversed(times[:-1]):
        if run[-1] - t > 86400:
            break
        run.append(t)
    return len({datetime.datetime.fromtimestamp(t, datetime.timezone.utc).date() for t in run})


def merits_spent(upgrades):
    """Level n of an upgrade costs n merits, so level 9 has cost 1 + 2 + ... + 9."""
    return sum(int(v) * (int(v) + 1) // 2 for v in (upgrades or {}).values() if str(v).isdigit())


def cost_of(e, have, prices, point_price):
    """What is still left to pay in dollars, or None if a price is missing or the cost isn't known."""
    if not any(k in e for k in ("items", "cash", "points")):
        return None
    total = e.get("cash", 0)
    for name, qty in e.get("items", []):
        if not prices.get(name.lower()):
            return None
        total += prices[name.lower()] * qty
    if e.get("points"):
        if not point_price:
            return None
        total += e["points"] * point_price
    if e.get("progress") and e.get("prorate", True) and have:
        total *= max(0, 1 - have / e["progress"][1])
    return round(total)


def build(user, honor_list, facts, prices, point_price=None):
    """The Merits tab. user: honors, medals, merits and personalstats. honor_list: Torn's {id: {name, ...}}."""
    honors, medals = awarded(user, "honors"), awarded(user, "medals")
    ids = {key(h.get("name")): int(i) for i, h in honor_list.items()}
    numbers = {**(user.get("personalstats") or {}), **facts}
    rows = []
    for e in CATALOG:
        hid = ids.get(key(e["name"]))
        done = hid in honors
        row = {"name": e["name"], "group": e["group"], "how": e["how"], "clash": e.get("clash"),
               "energy": e.get("energy"), "nerve": e.get("nerve"), "done": done, "at": honors.get(hid),
               "found": hid is not None, "have": None, "target": None, "pct": None, "cost": None}
        have = None
        if e.get("progress"):
            src, row["target"] = e["progress"]
            have = numbers.get(src)
            if have is not None:
                row["have"], row["pct"] = have, min(1, have / row["target"])
        if not done:
            row["cost"] = cost_of(e, have, prices, point_price)
        rows.append(row)
    # target reached but no honor yet usually means Torn or our number is behind, so those come first
    rows.sort(key=lambda r: (r["done"], ORDER.index(r["group"]), -(r["pct"] or 0), r["cost"] or 0))
    earned = len(honors) + len(medals) + int(numbers.get("meritsbought") or 0)
    spent = merits_spent(user.get("merits"))
    return {"rows": rows, "groups": GROUPS, "done": sum(r["done"] for r in rows), "total": len(rows),
            "honors": len(honors), "medals": len(medals), "earned": earned, "spent": spent,
            "unspent": max(0, earned - spent), "guide": GUIDE_URL}
