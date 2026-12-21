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
