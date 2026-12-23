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
