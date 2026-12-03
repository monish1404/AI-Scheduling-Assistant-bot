import { useEffect, useState } from 'react'
import { checkHealth, type HealthStatus } from './api/client'

function StatusDot({ label, status }: { label: string; status: HealthStatus }) {
  return (
    <span className={`status status-${status}`}>
      <span className="dot" aria-hidden /> {label}: {status}
    </span>
  )
}

export default function App() {
  const [health, setHealth] = useState<{ api: HealthStatus; db: HealthStatus }>({
    api: 'checking',
    db: 'checking',
  })

  useEffect(() => {
    checkHealth().then(setHealth)
  }, [])

  return (
    <div className="layout">
      <header className="topbar">
        <h1>SmartSchedule AI</h1>
        <div className="statuses">
          <StatusDot label="API" status={health.api} />
          <StatusDot label="Database" status={health.db} />
        </div>
      </header>
      <main className="panes">
        <section className="pane chat" aria-label="Chat">
          <h2>Assistant</h2>
          <p className="muted">
            Ask in plain English, e.g. “Book 30 minutes with Priya next Tuesday afternoon.”
            The chat agent arrives in milestone 3.
          </p>
          <form className="composer" onSubmit={(e) => e.preventDefault()}>
            <input placeholder="Type a request…" disabled />
            <button disabled>Send</button>
          </form>
        </section>
        <aside className="pane calendar" aria-label="Calendar">
          <h2>Your calendar</h2>
          <p className="muted">Google Calendar connects in milestone 2.</p>
        </aside>
      </main>
    </div>
  )
}
