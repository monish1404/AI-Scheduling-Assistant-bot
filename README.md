# AI Scheduling Assistant

An AI scheduling assistant you talk to in plain English. Ask it to book, move or cancel meetings and set reminders; it understands the request, asks for anything missing, checks your Google Calendar for conflicts, and confirms before it changes anything.

![Asking for a meeting in plain English: the assistant finds a free time, names the meeting and shows a card to book it](docs/demo-chat.png)

## What it does

- **Books, moves and cancels meetings from a chat message**, in the web app or in Slack. It asks for anything it needs, picks a title if you don't give one, and always shows a card so you confirm before your calendar changes.
- **Checks everyone's calendar**: your conflicts, plus each guest's free/busy where their calendar is shared with you.
- **Finds times that suit everyone**, inside your working hours and with the gaps you set between meetings.
- **Keeps an eye on your meetings**: if a guest declines it suggests new times, it tells you who hasn't replied a day before, and it reports invites that someone else moves or cancels.
- **Reminds you** before meetings and at times you ask for, in the browser and in Slack.

<img src="docs/demo-week.png" alt="Your week: counts of today's meetings, invites to answer, declines and missing replies, with a decline notice suggesting new times" width="412">

Inspired by Siraj Raval's [AI for Scheduling](https://www.youtube.com/watch?v=nvLJq4GnCg4) (a 2017 Slack bot built on API.AI). This version replaces hand-built intents with Claude tool calling and runs as a full-stack web app, with an optional Slack bot.

## Stack

| Layer | Tech |
| --- | --- |
| Frontend | React 19, TypeScript, Vite |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic |
| Database | PostgreSQL 16 |
| AI | Claude API (tool use, structured extraction) |
| Integrations | Google Calendar API (OAuth 2.0), Slack (optional bot) |

## Architecture

```
React chat UI ──HTTPS──▶ FastAPI
Slack DMs ──Socket Mode──▶  │
                          ├─ Chat agent (Claude tool-use loop, conversation state) ──▶ Claude API
                          ├─ Scheduling service (free/busy, ranking, conflicts)  ──▶ Google Calendar API
                          ├─ Reminder sync (background task, every 60 s) ──▶ Google Calendar API
                          └─ Slack bot (optional: same agent, buttons, reminder DMs)
                          ▼
                       PostgreSQL (users, tokens, preferences, conversations, messages, actions, reminders, slack_links)
```

## Roadmap

- [x] **1. Project setup**: FastAPI + React + Postgres, Docker Compose, migrations, CI
- [x] **2. Google sign-in + Calendar**: OAuth, encrypted token storage, list/create events
- [x] **3. Chat agent**: Claude tool-use loop, calendar tools, saved conversations
- [x] **4. Slot filling + confirm**: follow-up questions, draft events, confirm cards, time zones
- [x] **5. Smart scheduling + reminders**: times that suit several people, working hours and buffers, reminders
- [x] **6. Polish**: streamed replies, an eval set, a production Docker image and deploy guide

## Google Cloud setup (one time, about 10 minutes)

The app signs you in with Google and reads/writes your calendar, so it needs its own OAuth client.

1. Open the [Google Cloud console](https://console.cloud.google.com/) and create a project (e.g. "AI Scheduling Assistant").
2. **APIs & Services > Library**: enable the **Google Calendar API**.
3. **APIs & Services > OAuth consent screen** (Google Auth Platform): choose **External**, fill in the app name and your email. Under **Audience**, add your own Google account as a **test user**. Under **Data access**, add the scopes `openid`, `email`, `profile`, `.../auth/calendar.events` and `.../auth/calendar.readonly`.
4. **APIs & Services > Credentials > Create credentials > OAuth client ID**: type **Web application**.
   - Authorized JavaScript origin: `http://localhost:5173`
   - Authorized redirect URI: `http://localhost:5173/api/auth/google/callback`
5. Copy the client ID and secret into `backend/.env`:

```bash
cd backend
cp .env.example .env
# then fill in:
#   GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET   from step 5
#   SESSION_SECRET        python -c "import secrets; print(secrets.token_urlsafe(48))"
#   TOKEN_ENCRYPTION_KEY  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

While the consent screen is in "Testing", only the test users you added can sign in, and Google shows an "unverified app" warning. That is expected for a personal project; click **Continue**.

## Claude API setup

The chat agent calls Claude (`claude-opus-5-5` by default). Put a key from the [Claude Console](https://platform.claude.com/) in `backend/.env`:

```bash
ANTHROPIC_API_KEY=sk-ant-...
```

For running the backend directly on your machine (not in Docker), `ant auth login` also works: the SDK picks up that sign-in when no key is set.

## How the agent works

`backend/app/agent/` holds the AI part:

- **`tools.py`**: the tools Claude can call. Five work on the calendar (`list_events`, `find_free_slots`, `create_event`, `update_event`, `delete_event`) and four on the app's own data (`update_preferences`, `set_reminder`, `list_reminders`, `cancel_reminder`). Each has with a JSON schema for Claude and a Pydantic model that validates the input before anything touches the calendar. Bad input goes back to Claude as an `is_error` tool result so it can correct itself.
- **`agent.py`**: the tool-use loop. Each user turn is sent with the conversation history; while Claude answers with `tool_use`, the tools run and their results go back in one message; the loop ends on a normal reply (or after 8 steps). Every turn is stored in Postgres exactly as sent and received and replayed unchanged next time, which keeps prompt caching effective.
- **`prompts.py`**: the system prompt. It tells Claude to resolve relative dates and vague times ("Tuesday afternoon") against a context line sent with each message (current time, the user's time zone and their scheduling preferences), fill in defaults (their default meeting length, a title from the request), and ask one question at a time only for what's really missing.

**Claude never writes to the calendar on its own.** `create_event`, `update_event` and `delete_event` only *propose*: the input is validated, a preview is built (including conflicts with existing events, and keeping an event's length when it's moved), and the proposal is stored as a `pending_action`. The chat shows it as a card; the change runs only when the user presses Confirm (`POST /api/actions/{id}/confirm`). A newer draft replaces an unanswered one, and a note like `[Action 3 confirmed by the user: ...]` is appended to the conversation so Claude knows what happened.

## Slack bot (optional)

You can also use the assistant from Slack: DM the bot, and it replies with the same agent, the same confirmation cards (as **Book it** / **Cancel** buttons) and the same conversation history as the web app. Due reminders arrive as Slack DMs too. The web app still has to run, because Slack users connect their Google account through it.

**Set up (about 5 minutes, free on any Slack plan):**

1. Go to [api.slack.com/apps](https://api.slack.com/apps) > **Create New App** > **From an app manifest**, pick your workspace, and paste [`slack-app-manifest.yml`](slack-app-manifest.yml).
2. **Basic Information** > **App-Level Tokens** > **Generate Token** with the `connections:write` scope. Copy it (`xapp-...`) into `SLACK_APP_TOKEN`.
3. **Install App** > **Install to Workspace**, then copy the **Bot User OAuth Token** (`xoxb-...`) into `SLACK_BOT_TOKEN`.
4. Restart the backend. It connects to Slack with **Socket Mode**, so it works on your own computer without a public URL.
5. In Slack, open the app (under **Apps**) and send it a message. The first time, it replies with a **Connect Google Calendar** button; sign in with Google and you're set.

Say **new** to start a fresh conversation, or **help** for examples. In channels it only answers mentions with a pointer to DMs, so your calendar stays private.

*HTTP mode instead of Socket Mode:* leave `SLACK_APP_TOKEN` empty, set `SLACK_SIGNING_SECRET` (Basic Information > App Credentials), turn off Socket Mode in the Slack app, and set both **Event Subscriptions** and **Interactivity** request URLs to `https://YOUR-DOMAIN/api/slack/events`. With several API workers, run Socket Mode in only one.

## Smart scheduling and reminders

- **Preferences.** Each user has working hours, working days, a default meeting length, a buffer to keep free around meetings, and how early to be reminded of events. They can set these under *Preferences* in the header or just tell the assistant ("no meetings before 10"). `find_free_slots` only suggests times inside working hours on working days, with the buffer kept free.
- **Times that suit several people.** Pass attendees to `find_free_slots` and it asks Google's free/busy API for everyone's calendar at once; a slot must be free for all of them. Google only shares another person's free/busy when their calendar is visible to you (usually the same Google Workspace, or a calendar they shared). Anyone it can't see is listed so the assistant can say so. Confirmation cards also show each guest as free, busy, or "calendar not shared" at the proposed time.
- **Meeting watch.** The same background pass compares the next two weeks of meetings with what it saw last time and sends a notice (web pop-up and Slack DM) when a guest declines one of your meetings, with up to three times everyone is free; when guests still haven't replied a day before; and when someone else moves or cancels a meeting you're invited to (`app/services/meeting_watch.py`). A meeting is only recorded the first time it's seen, so turning this on doesn't replay old replies.
- **Your week.** The calendar panel shows counts for today, the next 7 days, invites you haven't answered, declines and meetings still waiting on replies; click one to filter the list. Each meeting carries chips such as "sam declined" or "Invite from jordan: reply needed".
- **Reminders.** A background task (`app/services/reminders.py`, started with the app) checks each user's calendar every `REMINDER_SYNC_SECONDS` and keeps one reminder ready for every event starting soon, moving or removing it if the event changes. "Remind me to ..." in chat adds a one-off reminder. The web app checks for due reminders every 30 seconds and shows them as pop-ups, plus desktop notifications if you allow them. If you run several API workers, set `REMINDER_SYNC_SECONDS=0` on all but one.

Replies stream to the browser as Claude writes them (`POST /api/chat/stream`, server-sent events). Requests use adaptive thinking at `medium` effort (`ANTHROPIC_EFFORT`) and the API's server-side refusal fallback.

## Run it locally

### With Docker

```bash
docker compose up --build
```

Create `backend/.env` first (see Google Cloud setup above); Compose loads it.

- App: http://localhost:5173
- API docs: http://localhost:8000/docs

### Without Docker

Needs Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 22, and a running PostgreSQL.

```bash
# backend
cd backend
cp .env.example .env          # edit DATABASE_URL if needed
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload

# frontend (new terminal)
cd frontend
npm install
npm run dev
```

## API

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/api/health`, `/api/health/db` | Liveness and database readiness |
| GET | `/api/auth/google/login` | Starts Google sign-in |
| GET | `/api/auth/google/callback` | OAuth redirect target; creates the user and stores tokens |
| GET | `/api/auth/me` | Current user, or 401 |
| POST | `/api/auth/logout` | Clears the session |
| GET | `/api/calendar/events?start=&end=` | Events from your primary calendar (default: next 7 days) |
| POST | `/api/calendar/events` | Creates an event (times are in your calendar's time zone) |
| POST | `/api/chat` | Sends a message to the assistant; starts or continues a conversation |
| POST | `/api/chat/stream` | Same, as server-sent events: `text` pieces, `tool` steps, then `done` (or `error`) |
| GET | `/api/conversations` | Your recent conversations |
| GET | `/api/conversations/{id}/messages` | A conversation as displayed in the chat |
| DELETE | `/api/conversations/{id}` | Deletes a conversation |
| POST | `/api/actions/{id}/confirm` | Carries out a proposed change |
| POST | `/api/actions/{id}/cancel` | Discards a proposed change |
| GET, PUT | `/api/preferences` | Your scheduling preferences |
| GET | `/api/slack/link?t=` | Opened from Slack's "Connect Google Calendar" button; links the Slack user |
| POST | `/api/slack/events` | Slack events and button clicks (HTTP mode only) |
| GET | `/api/reminders` | Reminders not yet dismissed; `due` ones should show now |
| POST | `/api/reminders/{id}/dismiss` | Dismisses a reminder |

Google tokens are encrypted at rest with Fernet, refreshed automatically before they expire, and never sent to the browser. The browser only holds a signed session cookie.

## Tests

```bash
cd backend && uv run pytest        # unit tests; Google is mocked with respx, Claude with a scripted fake
cd frontend && npm run lint && npm run build
```

## Evals

Unit tests use a scripted Claude, so they check the plumbing, not the judgement. The eval set in `backend/evals/` checks the judgement: 16 realistic requests (booking, follow-up questions, moving and cancelling, ambiguous requests, group availability, preferences, reminders, staying on topic), each run against the **real** Claude API with a fake in-memory calendar and a fixed date. Each case checks what the agent *did*: which tools it called, what it proposed, what it saved.

```bash
cd backend
ANTHROPIC_API_KEY=... uv run python -m evals.run                  # all cases
uv run python -m evals.run -k cancel --repeat 3                    # by name or tag, repeated
uv run python -m evals.run --model claude-sonnet-5-5 --json out.json
```

It prints PASS/FAIL per case with the reasons and exits non-zero below a 90% pass rate. Run it after any change to the prompt or tools. On GitHub, the **Evals** workflow runs it on demand (Actions tab, Run workflow) once you add an `ANTHROPIC_API_KEY` repository secret.

## Deploy

The root `Dockerfile` builds one production image: the React app is compiled and served by FastAPI, so the app, the API, the session cookie and the Google sign-in redirect all live on one origin. On start it applies migrations, then runs uvicorn on `$PORT` (default 8000). CI builds it and smoke-tests it against Postgres on every push.

**Before any deploy**, in Google Cloud Console add your production redirect URI to the OAuth client: `https://YOUR-DOMAIN/api/auth/google/callback`. While the OAuth consent screen is in *Testing*, only the test users you list there can sign in.

Settings to provide (see `backend/.env.example`): `DATABASE_URL`, `PUBLIC_URL` (your https URL, no trailing slash), `SESSION_SECRET` (long random string), `TOKEN_ENCRYPTION_KEY` (Fernet key), `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `ANTHROPIC_API_KEY`. `postgres://` URLs from hosting providers are accepted as is.

### Render (one click)

`render.yaml` is a Render Blueprint: in Render choose **New > Blueprint**, pick this repo, and paste the secrets it asks for. It creates the web service and a Postgres database. On the free plan the service sleeps when idle (so reminders only sync while it's awake) and the free database expires after a while; use paid plans for real use.

### Any server with Docker

```bash
cp backend/.env.example .env      # fill it in; PUBLIC_URL is your https URL
POSTGRES_PASSWORD=something-long docker compose -f docker-compose.prod.yml up -d --build
```

Put a TLS proxy (Caddy, nginx or a cloud load balancer) in front of port 8000. Run a single app container, or set `REMINDER_SYNC_SECONDS=0` on all but one, so reminders aren't prepared twice.

## Project layout

```
backend/
  app/
    agent/      # Claude tool-use loop, tools, system prompt
    slack/      # Slack bot: DMs, buttons, reminders, account linking
    api/        # FastAPI routers (health, auth, calendar, chat, preferences, reminders)
    models/     # SQLAlchemy models (users, tokens, preferences, conversations, messages,
                #   pending_actions, reminders)
    services/   # Google OAuth + Calendar clients, free-slot finder, preferences, reminders
    config.py   # settings from env
    db.py       # async engine, session, Base
    deps.py     # FastAPI dependencies (current user, calendar client)
    security.py # token encryption
    main.py     # app factory
  alembic/      # migrations
  evals/        # eval set run against the real Claude API
  tests/
frontend/
  src/
    api/        # API client
    components/ # ChatPanel, ActionCard, CalendarPanel, QuickAdd, SettingsDialog, Reminders
    App.tsx
docker-compose.yml       # local development (db, backend, Vite)
docker-compose.prod.yml  # production image + Postgres on one server
Dockerfile               # production image (frontend built into the backend)
render.yaml              # Render Blueprint
slack-app-manifest.yml   # Slack app setup (paste into api.slack.com/apps)
```
