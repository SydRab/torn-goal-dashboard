# Torn goal dashboard

Read-only tracker for my Torn account. It uses the official Torn API only and never takes actions in the game.

- `index.html`: dashboard on GitHub Pages (https://sydrab.github.io/torn-goal-dashboard/). Needs the server URL and dashboard password, set once per device.
- `server/`: Cloud Run service in `torn-tracker-518400`. Holds the Torn key (Secret Manager), serves live data and BigQuery history to the dashboard, and runs the tracker every 5 min (Cloud Scheduler): snapshots and market prices to BigQuery, Telegram alerts.
- `deploy.sh`: one-shot setup and redeploy, run in Cloud Shell.
- `bigquery_setup.sql`: the `torn` dataset tables (already created).

## Deploy or update (Cloud Shell)
```
git clone https://github.com/SydRab/torn-goal-dashboard && cd torn-goal-dashboard && bash deploy.sh
```
Change a secret later: `RESET_SECRETS=1 bash deploy.sh`

## Insight layer (BigQuery views)

`insights.sql` defines views over the raw tables. Re-run it any time; it's idempotent and changing a view needs no redeploy.

| View | One row is | Answers |
|---|---|---|
| `crime_attempts` | one nerve-spending crime attempt | base for everything crime-related; items valued at market value; skill at the time |
| `profit_per_nerve` | crime + action, last 14 days | which crime pays most per nerve (cash + items) |
| `skill_curve` | crime + 5-level skill band | how success and value change as skill grows |
| `gym_sessions` / `gym_efficiency` | one gym train | gain per energy by stat, gym and happy state (normal / above max / happy jump) |
| `wasted_regen` | IST day | hours energy and nerve sat full, and regen lost |
| `market_edge` | one item market trade | your price vs market value |

The tracker also loads `item_values` (every item's market value, daily) and sends a **daily insight report to Telegram** on the first run after 00:00 TCT (05:30 IST).

## Goals scorecard and reminders

Targets live in `config.json` (Settings → Goals and reminders): daily nerve, energy, Xanax and travel profit, plus dated goals written as `<what> <number> by YYYY-MM-DD` (`total stats`, a battle stat, `level`, `nerve`, or `<crime> skill`). `goals_daily` and `crime_skills` views supply actuals; `/api/goals` adds pace and projection. Reminders: energy full in 30 min, nerve full while in Torn, landed, not in an OC (every 6 h), OC ready within the hour, evening goal check, and an overnight-run "leave by" reminder timed so the outbound lands before bedtime (return flies while you sleep). OC status changes are logged to `oc_status`.

## Cities and mugger sample

Torn has no list of who is in a country. `server/danger.py` reads the public statuses of members of the 144 biggest factions by respect (36 per 5-minute run, so each about every 20 minutes) and looks up known attackers one by one, up to 50 Torn calls a run. "In an Argentinian hospital", "Mugged by X" gives a mugging, its country and attacker. The last 7 days are kept in `danger.json`, new hits and texts it couldn't read go to `abroad_hits`, and `/api/danger` feeds the Travel tab. Times of muggings are worked back from the hospital time left, so they're approximate. All numbers are a sample.

## Forum summary and guide reader

`server/forum.py` parses and formats; `sync_forum` in `main.py` runs it at the end of the 5-minute job, hourly, with its own state file (`forum.json`), so a forum problem can't affect the rest of the tracker. It uses Torn's API v2 forum endpoints with the same key.

- **Hourly:** thread lists of the followed forums go to `forum_threads`. A new thread in Announcements is sent to Telegram.
- **Daily (default 09:00 IST, first one right after a deploy):** the 6 threads with the most new replies, each with the start of the opening post and the most-liked reply it read (first and last page), then other active threads that match your topics, then new guides. It quotes posts; it doesn't reword them.
- **Guide reader:** lists all of Tutorials & Guides one page an hour, then saves the text of up to 5 guides an hour to `forum_posts`, your topics first and then by rating. `forum_guides` shows what has been read.
- **Opportunities:** Claude reads the saved posts, checks them against the log and market prices, and writes a batch to `forum_opportunities`. The Forum tab and the daily message show the newest batch until each item expires. The server itself has no language model.
- **Dashboard:** the Forum tab (`/api/forum`, cached 15 minutes) shows the busiest threads, the latest announcements and the guides read so far.

Change the time, forums and topics in Settings → Forum summary. If Torn's reply can't be read, Telegram gets one message a day with the reason.

## Merit tracker

The Merits tab (`/api/merits`, cached 10 minutes) lists the honors from the forum guide [Easy Merits](https://www.torn.com/forums.php#/p=threads&f=61&t=16394278). `server/merits.py` holds the list as data: how to get each one, what it costs and which number shows progress.

- **Done or not:** Torn's own honor list, matched by name. An honor that can't be matched says so on the page.
- **Progress:** `personalstats`, plus church donations, prayer run and best skimmer from the log and highest energy from the snapshots.
- **Cost:** today's market value for what is still left, because the guide's prices are from 2024.
- **Groups:** ours, not the guide's colors, which don't come through the API.
- **Unspent merits:** honors + medals + bought merits, minus the cost of your current upgrades. An estimate.

## Restock times and profit calculator

Stock abroad is saved every 5 minutes. `abroad_switches` lists each time an item sold out or came back, and `server/restock.py` turns that into a forecast.

- **The idea:** the wait starts when an item sells out, and for each item it is nearly the same every time. The forecast takes the last sell-out, adds the waits and stays seen in the last 14 days, and plays 200 futures forward. The share of futures with stock at a given minute is the chance shown.
- **Travel tab:** chance of stock when you land, next restock and best time to leave for every run with at least 4 waits on record. "Worth timing to a restock" lists runs to wait for. The calculator lets you change slots, prices, fee, ticket, flight time and waiting time.
- **Telegram:** for the items in Settings → "Leave now" messages, one heads-up in the hour before and one "leave now" per restock. Only while you're home, and for items other than the main one only if you were active in the last 3 hours. Not during a Xanax stack, and never if you could miss your organized crime. Nothing is sent below a 70% chance.
- **Main item:** the first item in that list, Meteorite Fragment by default. `build_plan` puts its flights in first, fills the time before with runs that get you home at least 20 minutes before the last good time to leave, and shows every good time to leave in the next 48 hours. Its Telegram steps are: heads-up, get the cash, leave, be on the page to buy, list and put the money in points. They're sent even when you seem asleep.
- **Cash:** the cash warning stays quiet while the money is for a run you're on or about to start.
- **Tickets:** $0 while the island is rented, because the log shows no fee on airstrip flights.

## Day plan and island week

`server/plan.py` builds a timed list from live bars, cooldowns, flights, OC time and the two best runs. It shows on the Now tab and goes to Telegram when you wake up (first action after 4.5 quiet hours), or by 12:00 IST if no wake-up was seen.

- **Runs:** while awake, the best profit per hour counting the usual wait for stock (`abroad_availability` view, last 3 days). Before sleep, the best profit per trip among items that rarely sell out. Only flowers, plushies and Shark Fins are considered.
- **Organized crime:** no flight is suggested if you could still be away when your crime starts, including one that is ready but waiting. You get a message when you can fly again.
- **Island:** while `island_until` is in the future, capacity is your usual one plus 5 and flights take 70% of your logged times, replaced by logged airstrip flights once there are some. It all returns to normal when the date passes.
- **Reminders:** candy jump possible within 90 minutes, jump window open (repeated once after 45 minutes), what to buy just before landing abroad, a sold-out item back in stock while you wait there, home for 45 minutes without flying, and the island ending in a day.
- **Xanax stack:** set `xanax_stack` to a start date. From your wake-up that day (or 12:00 IST), Telegram sends one message per Xanax when the drug cooldown clears, then a heads-up and the window for the 1,000-energy jump. Doses are counted from the energy bar. Until the jump, training, small-jump and energy reminders are paused, and the plan only suggests flights that land before it. Spending the energy ends the stack.
- **Scorecard:** adds candy jumps. Travel profit now takes off the 5% selling fee.

`update_saved_settings` changes the saved goals once (see `SETTINGS_V`): $3M travel a day, 1 jump a day, 4,500 total stats by 3 January, island until 3 January 19:30, and Tribulus, Camel, Shark Fin and Binder on the sell list. Change any of it in Settings.
