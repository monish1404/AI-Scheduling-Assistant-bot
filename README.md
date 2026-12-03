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
- [ ] **2. Google sign-in + Calendar**: OAuth, encrypted token storage, list/create events
- [ ] **3. Chat agent**: Claude tool-use loop, calendar tools, saved conversations
- [ ] **4. Slot filling + confirm**: follow-up questions, draft events, confirm cards, time zones
- [ ] **5. Smart scheduling + reminders**: multi-attendee free/busy, ranked slots, reminders
- [ ] **6. Polish**: streaming, evals, tests, deploy

## Run it locally

### With Docker

```bash
docker compose up --build
```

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

## Tests

```bash
cd backend && uv run pytest        # unit tests (SQLite in memory)
cd frontend && npm run lint && npm run build
```

## Project layout

```
backend/
  app/
    api/        # FastAPI routers
    config.py   # settings from env
    db.py       # async engine, session, Base
    main.py     # app factory
  alembic/      # migrations
  tests/
frontend/
  src/
    api/        # API client
    App.tsx
docker-compose.yml
```
