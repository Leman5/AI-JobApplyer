# workflowAI — autonomous job application agent

Applies to 5–10 quality AI engineer roles per day on the user's behalf. Targets:

- **Australia** — any company, any work mode (remote, hybrid, onsite).
- **India** — remote-only, OR FAANG / big product-based companies.

Runs on the user's Windows machine via Task Scheduler. Uses real Chrome (residential IP, persistent logged-in sessions) for the lowest detection risk. Pings the user via Telegram only when it hits a question it can't answer.

See `C:\Users\Coditas-Admin\.claude\plans\tell-me-all-the-sequential-avalanche.md` for the full design plan.

## Status

**Phase 1 (Foundation) — in progress.** Scaffolding, schema, dashboard skeleton, no LLM/browser/Telegram yet.

| Phase | Status |
|---|---|
| 1 — Foundation (config, schema, dashboard skeleton) | DONE |
| 2 — Discovery (6 ATS adapters + 4 boards) | DONE |
| 3 — Scoring (gpt-4o + Structured Outputs + 20s throttle) | DONE |
| 4 — Apply / dry-run (browser-use + Telegram + review queue) | DONE |
| 5a — Production glue (daily digest + cost alerts + Task Scheduler + smoketest) | DONE |
| 5b — LinkedIn browser discovery (default OFF in Phase 6; toggle via env) | DONE |
| 5c — Recruiter response watcher (Gmail + sender-domain pre-filter + gpt-4o-mini) | DONE |
| 6 — Cost reduction + real-submission gap fix + prompt opt (200/200 tests) | DONE |

## Quickstart

```powershell
# (one-time) Install deps
uv sync --all-extras

# (one-time) Fill in .env and profile.yaml
Copy-Item .env.example .env
# edit .env (OpenAI key + Telegram token + chat_id)
# edit profile.yaml (identity, work auth, salary expectations)

# (one-time) Log into LinkedIn/Seek in the agent's isolated Chrome profile
.\scripts\install_chrome_profile.ps1

# (one-time) Gmail OAuth — see "Gmail setup" below for how to get credentials.json,
# then this script handles consent
uv run python scripts/setup_gmail_oauth.py

# (one-time) Install NSSM (https://nssm.cc) if not present, then register
# the reply watcher as an always-on Windows service
.\scripts\install_watcher_service.ps1

# (one-time) Register the daily Task Scheduler entries
.\scripts\register_tasks.ps1

# Verify scheduled tasks
Get-ScheduledTask -TaskName workflowAI-*
nssm status workflowAI-reply-watcher

# Manually trigger anything (optional, useful for testing)
uv run python -m workflowai.pipelines.discover_cmd
uv run python -m workflowai.pipelines.score_cmd --limit 100
uv run python -m workflowai.pipelines.apply_cmd
uv run python -m workflowai.pipelines.digest_cmd

# Open the dashboard (review queue, today's apps, scoring funnel)
uv run streamlit run src\workflowai\dashboard\app.py

# Uninstall (if you ever need to)
.\scripts\unregister_tasks.ps1
.\scripts\uninstall_watcher_service.ps1
```

## Daily schedule (configured by `register_tasks.ps1`)

| Time | Task | What it does |
|---|---|---|
| 06:30 + 12:30 + 18:30 | `workflowAI-responses`         | Poll Gmail for recruiter replies, classify, alert on interview/offer |
| 08:00 + 18:00         | `workflowAI-discover`          | Hits 28 ATS slugs + 4 boards, inserts new jobs |
| 08:15 + 18:15         | `workflowAI-score`             | Filter + gpt-4o on unscored jobs (20s throttle = ~15 min/run) |
| 09:00                 | `workflowAI-linkedin-discover` | Browser-driven LinkedIn job search in your logged-in Chrome (rate-capped) |
| 11:00                 | `workflowAI-apply`             | Top-5 fit jobs → dry-run form filling → Telegram review |
| 21:00                 | `workflowAI-digest`            | Daily summary + cost-alert tripwires |
| 23:30                 | `workflowAI-smoketest`         | Health check; pings Telegram on failure |

**Cap:** `max_apps_per_day: 5` in [profile.yaml](profile.yaml) — apply task respects this hard ceiling.

**Auto-pause:** if month-to-date OpenAI spend is ≥95% of the $200 cap, apply task self-skips and pings Telegram. Discovery + scoring still run (they're cheap).

**Machine off:** every task uses `-StartWhenAvailable`. If your machine was off at the scheduled time, the task fires shortly after the next boot. Daily tasks fire only ONCE on catch-up (no flood if you were off for days).

## Ongoing interaction (after setup)

You only need to interact via **two surfaces**:

- **Telegram**: tap Approve/Reject on dry-run reviews; reply with answers when the agent hits an unknown question; receive the daily 21:00 digest.
- **Streamlit dashboard** at `localhost:8501`: review queue, scoring funnel, today's apps, question bank.

No PowerShell commands during normal daily operation.

## Prerequisites you (the user) need to set up

### 1. OpenAI API key
- Go to https://platform.openai.com/api-keys, create a key, paste into `.env` as `OPENAI_API_KEY=...`.
- Set a $200/month hard cap at https://platform.openai.com/settings/organization/limits.
- **Never paste the key into a chat with an AI.** If you do, rotate it immediately.

### 2. Telegram bot
1. In Telegram, message `@BotFather`, send `/newbot`, give it a name. Copy the **bot token** it returns.
2. Message your new bot once (anything, e.g. `/start`).
3. Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser, copy the `"chat":{"id":...}` value.
4. Put both into `.env`:
   ```
   TELEGRAM_BOT_TOKEN=...
   TELEGRAM_CHAT_ID=...
   ```

### 3. Resume
Drop two versions into `data/resumes/`:
- `base_resume.pdf` — what gets uploaded to forms
- `base_resume.txt` (or `.docx`) — what the LLM reads when tailoring cover letters

### 4. profile.yaml
Edit `profile.yaml` with your contact info, work auth status, salary expectations, etc. The agent's quality is bounded by what's in this file — fill it carefully.

### 5. Chrome profile (one-time, Phase 4)
Once Phase 4 is up, run `scripts\install_chrome_profile.ps1` to open a Chrome window pointed at `data/chrome-profile/`. Log into LinkedIn (and Seek for AU coverage). Close the window. Done — your sessions persist for future runs.

### 6. Gmail OAuth (one-time, Phase 5c)

Required for the recruiter-response classifier to read your inbox. Read-only scope only — workflowAI never sends mail.

1. Go to [console.cloud.google.com](https://console.cloud.google.com). Create a project (or pick an existing personal one).
2. **APIs & Services → Library** → search "Gmail API" → **Enable**.
3. **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
   - Application type: **Desktop app**
   - Name: `workflowAI` (anything works)
4. Download the JSON file. Rename to `gmail_credentials.json` and place in `data/`.
5. Run `uv run python scripts/setup_gmail_oauth.py`. Browser opens for consent. Grant `gmail.readonly`. Token saves to `data/gmail_token.json`.

Both files are gitignored. Token auto-refreshes; you only do this once.

## Project layout

```
src/workflowai/
├── config.py            settings + env loader
├── logging_setup.py     structlog → JSONL in data/logs/
├── db/                  schema.sql, migrations.py, dao.py
├── discovery/           Phase 2 — ATS APIs + boards + LinkedIn browser
├── scoring/             Phase 3 — gpt-4o scorer
├── apply/               Phase 4 — browser-use form filler
├── notifications/       Phase 4 — Telegram bot + reply watcher
├── dashboard/           Streamlit dashboard
├── pipelines/           CLI entrypoints for Task Scheduler
└── utils/               http, hashing, time helpers
```

## Cost expectations

At 10 applications/day on `gpt-4o`:

| Component | Monthly cost |
|---|---|
| Form filling (~$0.30–0.50/app) | ~$90–150 |
| Scoring (200 jobs/day on auto-cached gpt-4o) | ~$30 |
| LinkedIn discovery (1 agent run/day) | ~$1/day |
| **Total ceiling** | **~$130–180/mo** |

Hard cap at $200/mo on the OpenAI dashboard.
