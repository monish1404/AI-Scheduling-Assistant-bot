import { useState } from 'react'
import {
  cancelAction,
  confirmAction,
  type Action,
  type ActionResult,
  type Availability,
  type EventSummary,
} from '../api/client'

function when(tz: string, start?: string, end?: string): string {
  if (!start) return ''
  const day = new Date(start).toLocaleDateString(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    timeZone: tz,
  })
  const t = (iso: string) =>
    new Date(iso).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', timeZone: tz })
  return end ? `${day}, ${t(start)} – ${t(end)}` : `${day}, ${t(start)}`
}

function Conflicts({ items, tz }: { items: EventSummary[]; tz: string }) {
  if (items.length === 0) return <p className="ok small">No conflicts on your calendar</p>
  return (
    <p className="warn small">
      Overlaps {items.map((c) => `“${c.summary}” (${when(tz, c.start, c.end)})`).join(', ')}
    </p>
  )
}

function Guests({ availability }: { availability?: Record<string, Availability> }) {
  const entries = Object.entries(availability ?? {})
  if (entries.length === 0) return null
  const label = { free: 'free', busy: 'busy', unknown: "calendar not shared" }
  return (
    <ul className="guests small">
      {entries.map(([email, state]) => (
        <li key={email} className={`guest-${state}`}>
          <span className="dot" aria-hidden /> {email}: {label[state]}
        </li>
      ))}
    </ul>
  )
}

const TITLES = { create_event: 'New event', update_event: 'Change event', delete_event: 'Cancel event' }
const BUTTONS = { create_event: 'Book it', update_event: 'Save change', delete_event: 'Cancel event' }
const STATUS_TEXT = {
  confirmed: 'Done',
  cancelled: 'Cancelled, nothing changed',
  failed: 'Failed',
  superseded: 'Replaced by a newer draft',
  running: 'Working on it…',
  pending: '',
}

export default function ActionCard({
  action,
  timeZone,
  onResolved,
}: {
  action: Action
  timeZone: string
  onResolved: (result: ActionResult) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const p = action.preview

  async function act(fn: (id: number) => Promise<ActionResult>) {
    setBusy(true)
    setError(null)
    try {
      onResolved(await fn(action.id))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={`action-card ${action.status}`} role="group" aria-label={TITLES[action.tool]}>
      <div className="action-head">
        <span className="action-kind">{TITLES[action.tool]}</span>
        {action.status !== 'pending' && <span className="action-status">{STATUS_TEXT[action.status]}</span>}
      </div>

      {p.kind === 'create' && (
        <>
          <h4>{p.summary}</h4>
          <p>{when(timeZone, p.start, p.end)}</p>
          {p.attendees.length > 0 && <p className="small muted">Invites {p.attendees.join(', ')}</p>}
          {p.location && <p className="small muted">{p.location}</p>}
          <Conflicts items={p.conflicts} tz={timeZone} />
          <Guests availability={p.availability} />
        </>
      )}

      {p.kind === 'update' && (
        <>
          <h4>{p.changes.summary ?? p.current.summary}</h4>
          {p.changes.start ? (
            <p>
              <s className="muted">{when(timeZone, p.current.start, p.current.end)}</s>
              <br />
              {when(timeZone, p.changes.start, p.changes.end)}
            </p>
          ) : (
            <p>{when(timeZone, p.current.start, p.current.end)}</p>
          )}
          {p.changes.summary && <p className="small muted">Renamed from “{p.current.summary}”</p>}
          {p.changes.attendees && <p className="small muted">Guests: {p.changes.attendees.join(', ') || 'none'}</p>}
          {p.changes.start && <Conflicts items={p.conflicts} tz={timeZone} />}
          <Guests availability={p.availability} />
        </>
      )}

      {p.kind === 'delete' && (
        <>
          <h4>{p.summary}</h4>
          <p>{p.all_day ? p.date : when(timeZone, p.start, p.end)}</p>
          {p.attendees && p.attendees.length > 0 && <p className="small muted">Guests will be notified</p>}
        </>
      )}

      {action.status === 'pending' && (
        <div className="action-buttons">
          <button className={action.tool === 'delete_event' ? 'danger' : ''} disabled={busy} onClick={() => act(confirmAction)}>
            {busy ? 'Working…' : BUTTONS[action.tool]}
          </button>
          <button className="secondary" disabled={busy} onClick={() => act(cancelAction)}>
            {action.tool === 'delete_event' ? 'Keep it' : 'Cancel'}
          </button>
        </div>
      )}
      {error && <p className="error small">{error}</p>}
    </div>
  )
}
