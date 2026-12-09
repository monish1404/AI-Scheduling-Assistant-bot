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

type Filter = 'all' | 'today' | 'invites' | 'declined' | 'waiting'

const name = (email: string) => email.split('@')[0]

function guests(ev: CalendarEvent): [string, string][] {
  const me = (ev.my_email ?? '').toLowerCase()
  return Object.entries(ev.responses ?? {}).filter(([g]) => g.toLowerCase() !== me)
}

function myReply(ev: CalendarEvent): string | undefined {
  const me = (ev.my_email ?? '').toLowerCase()
  return Object.entries(ev.responses ?? {}).find(([g]) => g.toLowerCase() === me)?.[1]
}

const isInvite = (ev: CalendarEvent) => !ev.organized_by_me && myReply(ev) === 'needsAction'
const declinedBy = (ev: CalendarEvent) =>
  ev.organized_by_me ? guests(ev).filter(([, r]) => r === 'declined').map(([g]) => g) : []
const waitingOn = (ev: CalendarEvent) =>
  ev.organized_by_me ? guests(ev).filter(([, r]) => r === 'needsAction').map(([g]) => g) : []

/** Short status chips for one meeting: invites, declines, missing replies. */
function Badges({ ev }: { ev: CalendarEvent }) {
  const chips: [string, string][] = []
  if (isInvite(ev)) chips.push(['warn', `Invite from ${name(ev.organizer ?? 'someone')}: reply needed`])
  else if (!ev.organized_by_me && ev.organizer) chips.push(['muted', `From ${name(ev.organizer)}`])
  const declined = declinedBy(ev)
  if (declined.length) chips.push(['bad', `${declined.map(name).join(', ')} declined`])
  const waiting = waitingOn(ev)
  if (waiting.length)
    chips.push(['muted', waiting.length === 1 ? `${name(waiting[0])} hasn't replied` : `${waiting.length} haven't replied`])
  if (!chips.length) return null
  return (
    <span className="chips">
      {chips.map(([tone, label]) => (
        <span key={label} className={`chip chip-${tone}`}>
          {label}
        </span>
      ))}
    </span>
  )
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

  const [filter, setFilter] = useState<Filter>('all')
  const today = new Intl.DateTimeFormat('en-CA', { timeZone: user.timezone }).format(new Date())
  const all = events ?? []
  const tests: Record<Filter, (ev: CalendarEvent) => boolean> = {
    all: () => true,
    today: (ev) => dayKey(ev, user.timezone) === today,
    invites: isInvite,
    declined: (ev) => declinedBy(ev).length > 0,
    waiting: (ev) => waitingOn(ev).length > 0,
  }
  const tiles: [Filter, string][] = [
    ['today', 'Today'],
    ['all', 'Next 7 days'],
    ['invites', 'Invites to answer'],
    ['declined', 'Declined'],
    ['waiting', 'Awaiting replies'],
  ]

  const groups = new Map<string, CalendarEvent[]>()
  for (const ev of all.filter(tests[filter])) {
    const key = dayKey(ev, user.timezone)
    groups.set(key, [...(groups.get(key) ?? []), ev])
  }

  return (
    <>
      <div className="pane-head">
        <h2>Your week</h2>
        <button className="link" onClick={load}>
          Refresh
        </button>
      </div>
      <p className="muted small">Times in {user.timezone}</p>
      {events && (
        <div className="tiles" role="group" aria-label="Filter meetings">
          {tiles.map(([key, label]) => (
            <button
              key={key}
              className={`tile${filter === key ? ' on' : ''}`}
              aria-pressed={filter === key}
              onClick={() => setFilter(key)}
            >
              <strong>{all.filter(tests[key]).length}</strong>
              <span>{label}</span>
            </button>
          ))}
        </div>
      )}
      {error && <p className="error">{error}</p>}
      {events === null && !error && <p className="muted">Loading…</p>}
      {events && groups.size === 0 && (
        <p className="muted">{filter === 'all' ? 'Nothing scheduled.' : 'Nothing here.'}</p>
      )}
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
                  <Badges ev={ev} />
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
