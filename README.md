# SmartSchedule AI

An AI scheduling assistant you talk to in plain English. Ask it to book, move or cancel meetings and set reminders; it understands the request, asks for anything missing, checks your Google Calendar for conflicts, and confirms before it changes anything.

Inspired by Siraj Raval's [AI for Scheduling](https://www.youtube.com/watch?v=nvLJq4GnCg4) (a 2017 Slack bot built on API.AI). This version replaces hand-built intents with Claude tool calling and runs as a full-stack web app.

## Stack

| Layer | Tech |
| --- | --- |
| Frontend | React 19, TypeScript, Vite |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic |
| Database | PostgreSQL 16 |
| AI | Claude API (tool use, structured extraction) |
| Integrations | Google Calendar API (OAuth 2.0) |

## Architecture

```
React chat UI ──HTTPS──▶ FastAPI
                          ├─ Chat agent (Claude tool-use loop, conversation state) ──▶ Claude API
                          ├─ Scheduling service (free/busy, ranking, conflicts)  ──▶ Google Calendar API
                          └─ Reminder worker (APScheduler)
                          ▼
                       PostgreSQL (users, tokens, conversations, messages, reminders)
```

## Roadmap

- [x] **1. Project setup**: FastAPI + React + Postgres, Docker Compose, migrations, CI
- [x] **2. Google sign-in + Calendar**: OAuth, encrypted token storage, list/create events
- [x] **3. Chat agent**: Claude tool-use loop, calendar tools, saved conversations
- [x] **4. Slot filling + confirm**: follow-up questions, draft events, confirm cards, time zones
- [ ] **5. Smart scheduling + reminders**: multi-attendee free/busy, ranked slots, reminders
- [ ] **6. Polish**: streaming, evals, tests, deploy

## Google Cloud setup (one time, about 10 minutes)

The app signs you in with Google and reads/writes your calendar, so it needs its own OAuth client.

1. Open the [Google Cloud console](https://console.cloud.google.com/) and create a project (e.g. "SmartSchedule AI").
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

- **`tools.py`**: five calendar tools Claude can call (`list_events`, `find_free_slots`, `create_event`, `update_event`, `delete_event`), each with a JSON schema for Claude and a Pydantic model that validates the input before anything touches the calendar. Bad input goes back to Claude as an `is_error` tool result so it can correct itself.
- **`agent.py`**: the tool-use loop. Each user turn is sent with the conversation history; while Claude answers with `tool_use`, the tools run and their results go back in one message; the loop ends on a normal reply (or after 8 steps). Every turn is stored in Postgres exactly as sent and received and replayed unchanged next time, which keeps prompt caching effective.
- **`prompts.py`**: the system prompt. It tells Claude to resolve relative dates and vague times ("Tuesday afternoon") against a context line sent with each message (current time and the user's time zone), fill in defaults (30 minutes, a title from the request), and ask one question at a time only for what's really missing.

**Claude never writes to the calendar on its own.** `create_event`, `update_event` and `delete_event` only *propose*: the input is validated, a preview is built (including conflicts with existing events, and keeping an event's length when it's moved), and the proposal is stored as a `pending_action`. The chat shows it as a card; the change runs only when the user presses Confirm (`POST /api/actions/{id}/confirm`). A newer draft replaces an unanswered one, and a note like `[Action 3 confirmed by the user: ...]` is appended to the conversation so Claude knows what happened.

Requests use adaptive thinking at `medium` effort (`ANTHROPIC_EFFORT`) and the API's server-side refusal fallback.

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
| GET | `/api/conversations` | Your recent conversations |
| GET | `/api/conversations/{id}/messages` | A conversation as displayed in the chat |
| DELETE | `/api/conversations/{id}` | Deletes a conversation |
| POST | `/api/actions/{id}/confirm` | Carries out a proposed change |
| POST | `/api/actions/{id}/cancel` | Discards a proposed change |

Google tokens are encrypted at rest with Fernet, refreshed automatically before they expire, and never sent to the browser. The browser only holds a signed session cookie.

## Tests

```bash
cd backend && uv run pytest        # unit tests; Google is mocked with respx, Claude with a scripted fake
cd frontend && npm run lint && npm run build
```

## Project layout

```
backend/
  app/
    agent/      # Claude tool-use loop, tools, system prompt
    api/        # FastAPI routers (health, auth, calendar, chat)
    models/     # SQLAlchemy models (users, oauth_tokens, conversations, messages, pending_actions)
    services/   # Google OAuth + Calendar clients, free-slot finder
    config.py   # settings from env
    db.py       # async engine, session, Base
    deps.py     # FastAPI dependencies (current user, calendar client)
    security.py # token encryption
    main.py     # app factory
  alembic/      # migrations
  tests/
frontend/
  src/
    api/        # API client
    components/ # ChatPanel, ActionCard, CalendarPanel, QuickAdd
    App.tsx
docker-compose.yml
```
