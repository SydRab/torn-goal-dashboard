#!/usr/bin/env bash
# Deploys the Torn goal dashboard server to Google Cloud. Run it in Cloud Shell:
#   git clone https://github.com/SydRab/torn-goal-dashboard && cd torn-goal-dashboard && bash deploy.sh
# Safe to run again: it updates what exists and only asks for secrets that are missing.
# To change a secret later: RESET_SECRETS=1 bash deploy.sh
set -euo pipefail

PROJECT="${PROJECT:-torn-tracker-518400}"
REGION="${REGION:-us-central1}"
SERVICE="torn-dash"
SA_NAME="torn-dash"
SA="${SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
BUCKET="${PROJECT}-state"
ORIGINS="https://sydrab.github.io,null"

say() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }

gcloud config set project "$PROJECT" >/dev/null

say "Turning on the Google Cloud services this needs (first time takes ~1 min)"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com cloudscheduler.googleapis.com bigquery.googleapis.com \
  storage.googleapis.com billingbudgets.googleapis.com cloudbilling.googleapis.com

say "Service account $SA"
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$SA_NAME" --display-name="Torn dashboard server"
for ROLE in roles/bigquery.dataEditor roles/bigquery.jobUser roles/secretmanager.secretAccessor; do
  gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$SA" --role="$ROLE" \
    --condition=None >/dev/null
done

say "Storage bucket for alert state and settings"
gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1 || \
  gcloud storage buckets create "gs://$BUCKET" --location="$REGION" --uniform-bucket-level-access
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --member="serviceAccount:$SA" \
  --role=roles/storage.objectAdmin >/dev/null

put_secret() { # name, prompt, hidden(1/0)
  local name="$1" prompt="$2" hidden="$3" value=""
  if gcloud secrets describe "$name" >/dev/null 2>&1 && [ "${RESET_SECRETS:-0}" != "1" ]; then
    echo "  $name: already set (keeping it)"; return
  fi
  if [ "$hidden" = "1" ]; then read -r -s -p "  $prompt: " value; echo; else read -r -p "  $prompt: " value; fi
  [ -z "$value" ] && value="skip"
  if gcloud secrets describe "$name" >/dev/null 2>&1; then
    printf '%s' "$value" | gcloud secrets versions add "$name" --data-file=- >/dev/null
  else
    printf '%s' "$value" | gcloud secrets create "$name" --replication-policy=automatic --data-file=- >/dev/null
  fi
  echo "  $name: saved"
}

say "Secrets (typed values are hidden and go straight into Secret Manager)"
put_secret torn-api-key "Torn API key (Limited Access)" 1
put_secret dashboard-password "Dashboard password (pick a long one, you'll type it once per device)" 1
put_secret telegram-bot-token "Telegram bot token (press Enter to skip for now)" 1
put_secret telegram-chat-id "Telegram chat ID (press Enter to skip for now)" 0
if ! gcloud secrets describe task-token >/dev/null 2>&1; then
  openssl rand -hex 24 | tr -d '\n' | gcloud secrets create task-token --replication-policy=automatic --data-file=- >/dev/null
  echo "  task-token: generated"
fi

say "Giving the build service the permissions newer projects leave out"
PNUM="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:${PNUM}-compute@developer.gserviceaccount.com" \
  --role=roles/cloudbuild.builds.builder --condition=None >/dev/null 2>&1 || true

say "Building and deploying the server (3-5 min the first time)"
if gcloud run deploy --help 2>/dev/null | grep -q -- "--allow-unauthenticated"; then PUBLIC="--allow-unauthenticated"; else PUBLIC="--no-invoker-iam-check"; fi
gcloud run deploy "$SERVICE" --source server --region "$REGION" --service-account "$SA" \
  $PUBLIC --max-instances 2 --memory 512Mi --timeout 120 \
  --set-env-vars "PROJECT=$PROJECT,BUCKET=$BUCKET,DATASET=torn,ALLOWED_ORIGINS=$ORIGINS" \
  --set-secrets "TORN_API_KEY=torn-api-key:latest,DASHBOARD_PASSWORD=dashboard-password:latest,TELEGRAM_BOT_TOKEN=telegram-bot-token:latest,TELEGRAM_CHAT_ID=telegram-chat-id:latest,TASK_TOKEN=task-token:latest" \
  --quiet
URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"

say "Scheduling the tracker every 5 minutes"
TOKEN="$(gcloud secrets versions access latest --secret=task-token)"
if gcloud scheduler jobs describe torn-track --location "$REGION" >/dev/null 2>&1; then
  gcloud scheduler jobs update http torn-track --location "$REGION" --schedule="*/5 * * * *" \
    --uri="$URL/tasks/track" --http-method=POST --update-headers="X-Task-Token=$TOKEN" \
    --attempt-deadline=120s >/dev/null
else
  gcloud scheduler jobs create http torn-track --location "$REGION" --schedule="*/5 * * * *" \
    --uri="$URL/tasks/track" --http-method=POST --headers="X-Task-Token=$TOKEN" \
    --attempt-deadline=120s --time-zone="Etc/UTC" >/dev/null
fi

say "Budget alert (Rs 100/month on this project)"
BILLING="$(gcloud billing projects describe "$PROJECT" --format='value(billingAccountName)' 2>/dev/null | sed 's#billingAccounts/##')"
if [ -n "$BILLING" ] && ! gcloud billing budgets list --billing-account="$BILLING" --format='value(displayName)' 2>/dev/null | grep -qx "torn-tracker"; then
  gcloud billing budgets create --billing-account="$BILLING" --display-name="torn-tracker" \
    --budget-amount=100INR --filter-projects="projects/$PROJECT" \
    --threshold-rule=percent=0.5 --threshold-rule=percent=1.0 >/dev/null \
    && echo "  Budget alert created (emails you at 50% and 100%)" \
    || echo "  Could not create the budget automatically. Add one in Billing > Budgets & alerts."
else
  echo "  Budget alert already exists or billing account not readable. Skipping."
fi

say "First tracker run"
gcloud scheduler jobs run torn-track --location "$REGION" >/dev/null && sleep 20
curl -s "$URL/" && echo

say "Done"
echo "  Server URL: $URL"
echo "  Paste this URL and your dashboard password into the dashboard's Settings tab:"
echo "  https://sydrab.github.io/torn-goal-dashboard/"
