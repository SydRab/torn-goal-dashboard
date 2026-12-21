# Torn goal dashboard

Read-only tracker for my Torn account. It uses the official Torn API only and never takes actions in the game.

- `index.html`: dashboard (GitHub Pages). Paste a Limited Access key in Settings; it stays in your browser.
- `scripts/tracker.py`: runs every 10 min on GitHub Actions. Sends Telegram alerts, saves a daily snapshot to `data/history.json`, and loads data into BigQuery if set up.
- `config.json`: market watchlist and alert thresholds.

## Secrets (Settings → Secrets and variables → Actions)
| Name | Type | What |
|---|---|---|
| TORN_API_KEY | Secret | Limited Access key from Torn |
| TELEGRAM_BOT_TOKEN | Secret | From @BotFather |
| TELEGRAM_CHAT_ID | Secret | Your chat ID |
| GCP_SA_KEY | Secret | Service account JSON (optional, BigQuery) |
| BQ_PROJECT | Variable | Google Cloud project ID (optional, BigQuery) |

For BigQuery, run `bigquery_setup.sql` once.
