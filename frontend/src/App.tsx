import { useEffect, useState } from 'react'
import { checkHealth, getMe, loginUrl, logout, type HealthStatus, type User } from './api/client'
import CalendarPanel from './components/CalendarPanel'
import ChatPanel from './components/ChatPanel'
import Reminders from './components/Reminders'
import SettingsDialog from './components/SettingsDialog'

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
  // undefined = still loading, null = signed out
  const [user, setUser] = useState<User | null | undefined>(undefined)
  const [calendarVersion, setCalendarVersion] = useState(0)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const params = new URLSearchParams(window.location.search)
  const authError = params.get('auth_error')
  const [slackConnected, setSlackConnected] = useState(params.get('slack') === 'connected')

  useEffect(() => {
    checkHealth().then(setHealth)
    getMe().then(setUser, () => setUser(null))
  }, [])

  async function signOut() {
    await logout()
    setUser(null)
  }

  return (
    <div className="layout">
      <header className="topbar">
        <h1>AI Scheduling Assistant</h1>
        <div className="statuses">
          <StatusDot label="API" status={health.api} />
          <StatusDot label="Database" status={health.db} />
          {user && (
            <span className="account">
              {user.picture_url && <img src={user.picture_url} alt="" referrerPolicy="no-referrer" />}
              {user.name ?? user.email}
              <button className="link" onClick={() => setSettingsOpen(true)}>
                Preferences
              </button>
              <button className="link" onClick={signOut}>
                Sign out
              </button>
            </span>
          )}
        </div>
      </header>

      {slackConnected && user && (
        <div className="banner" role="status">
          Slack is connected. Send the bot a direct message to manage your calendar from Slack.
          <button className="link" onClick={() => setSlackConnected(false)}>
            Dismiss
          </button>
        </div>
      )}

      {user === null ? (
        <main className="signin">
          <div className="pane">
            <h2>Plan your week by just asking</h2>
            <p className="muted">
              Sign in with Google so the assistant can read your calendar and add events for you.
            </p>
            {authError && <p className="error">Google sign-in was cancelled ({authError}).</p>}
            <a className="button" href={loginUrl}>
              Sign in with Google
            </a>
          </div>
        </main>
      ) : (
        <main className="panes">
          <section className="pane chat" aria-label="Chat">
            {user ? (
              <ChatPanel
                timeZone={user.timezone}
                onCalendarChanged={() => setCalendarVersion((v) => v + 1)}
              />
            ) : (
              <p className="muted">Loading…</p>
            )}
          </section>
          <aside className="pane calendar" aria-label="Calendar">
            {user ? (
              <CalendarPanel key={calendarVersion} user={user} />
            ) : (
              <p className="muted">Loading…</p>
            )}
          </aside>
        </main>
      )}

      {user && <Reminders timeZone={user.timezone} />}
      {user && settingsOpen && <SettingsDialog onClose={() => setSettingsOpen(false)} />}
    </div>
  )
}
