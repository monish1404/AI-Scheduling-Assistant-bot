import { useCallback, useEffect, useState } from 'react'
import { listEvents, type CalendarEvent, type User } from '../api/client'
import QuickAdd from './QuickAdd'

function dayKey(ev: CalendarEvent, tz: string): string {
  if (ev.start.date) return ev.start.date
  return new Intl.DateTimeFormat('en-CA', { timeZone: tz }).format(new Date(ev.start.date_time!))
}

function dayLabel(key: string): string {
  const [y, m, d] = key.split('-').map(Number)
  return new Date(y, m - 1, d).toLocaleDateString(undefined, {
    weekday: 'long',
    month: 'short',
    day: 'numeric',
  })
}

function timeRange(ev: CalendarEvent, tz: string): string {
  if (ev.all_day) return 'All day'
  const fmt = new Intl.DateTimeFormat(undefined, { timeZone: tz, hour: 'numeric', minute: '2-digit' })
  return `${fmt.format(new Date(ev.start.date_time!))} – ${fmt.format(new Date(ev.end.date_time!))}`
}

export default function CalendarPanel({ user }: { user: User }) {
  const [events, setEvents] = useState<CalendarEvent[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    listEvents()
      .then((evs) => {
        setEvents(evs)
        setError(null)
      })
      .catch((e: Error) => setError(e.message))
  }, [])

  useEffect(load, [load])

  const groups = new Map<string, CalendarEvent[]>()
  for (const ev of events ?? []) {
    const key = dayKey(ev, user.timezone)
    groups.set(key, [...(groups.get(key) ?? []), ev])
  }

  return (
    <>
      <div className="pane-head">
        <h2>Next 7 days</h2>
        <button className="link" onClick={load}>
          Refresh
        </button>
      </div>
      <p className="muted small">Times in {user.timezone}</p>
      {error && <p className="error">{error}</p>}
      {events === null && !error && <p className="muted">Loading…</p>}
      {events?.length === 0 && <p className="muted">Nothing scheduled.</p>}
      <ul className="days">
        {[...groups].map(([key, evs]) => (
          <li key={key}>
            <h3>{dayLabel(key)}</h3>
            <ul className="events">
              {evs.map((ev) => (
                <li key={ev.id}>
                  <span className="when">{timeRange(ev, user.timezone)}</span>
                  {ev.html_link ? (
                    <a href={ev.html_link} target="_blank" rel="noreferrer">
                      {ev.summary}
                    </a>
                  ) : (
                    <span>{ev.summary}</span>
                  )}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
      <QuickAdd onCreated={load} />
    </>
  )
}
