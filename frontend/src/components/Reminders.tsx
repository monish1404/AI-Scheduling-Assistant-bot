import { useCallback, useEffect, useRef, useState } from 'react'
import { dismissReminder, listReminders, type Reminder } from '../api/client'

const POLL_MS = 30_000

function canNotify() {
  return typeof Notification !== 'undefined'
}

/** Shows due reminders as toasts (and as browser notifications when allowed). */
export default function Reminders({ timeZone }: { timeZone: string }) {
  const [due, setDue] = useState<Reminder[]>([])
  const [permission, setPermission] = useState(canNotify() ? Notification.permission : 'denied')
  const notified = useRef(new Set<number>())

  const poll = useCallback(async () => {
    try {
      const items = (await listReminders()).filter((r) => r.due)
      setDue(items)
      if (canNotify() && Notification.permission === 'granted') {
        for (const r of items) {
          if (notified.current.has(r.id)) continue
          notified.current.add(r.id)
          new Notification(r.text, { body: describe(r, timeZone), tag: `reminder-${r.id}` })
        }
      }
    } catch {
      /* offline or signed out: try again on the next tick */
    }
  }, [timeZone])

  useEffect(() => {
    const first = setTimeout(poll, 0)
    const timer = setInterval(poll, POLL_MS)
    return () => {
      clearTimeout(first)
      clearInterval(timer)
    }
  }, [poll])

  async function dismiss(id: number) {
    setDue((items) => items.filter((r) => r.id !== id))
    await dismissReminder(id).catch(() => poll())
  }

  async function enable() {
    setPermission(await Notification.requestPermission())
  }

  if (due.length === 0) return null
  return (
    <div className="toasts" role="status" aria-live="polite">
      {due.map((r) => (
        <div key={r.id} className="toast">
          <div>
            <strong>{r.text}</strong>
            <p className="small muted">{describe(r, timeZone)}</p>
          </div>
          <button className="secondary" onClick={() => dismiss(r.id)}>
            Dismiss
          </button>
        </div>
      ))}
      {canNotify() && permission === 'default' && (
        <button className="link small" onClick={enable}>
          Also show reminders as desktop notifications
        </button>
      )}
    </div>
  )
}

function describe(r: Reminder, tz: string): string {
  const time = (iso: string) =>
    new Date(iso).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', timeZone: tz })
  if (r.kind === 'event' && r.event_start) {
    const mins = Math.round((new Date(r.event_start).getTime() - Date.now()) / 60_000)
    if (mins > 0) return `Starts in ${mins} min (${time(r.event_start)})`
    return `Started at ${time(r.event_start)}`
  }
  if (r.kind === 'notice') return 'Calendar update'
  return `Reminder for ${time(r.remind_at)}`
}
