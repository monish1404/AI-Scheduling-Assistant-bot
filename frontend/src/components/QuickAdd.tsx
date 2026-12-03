import { useState, type FormEvent } from 'react'
import { createEvent } from '../api/client'

function pad(n: number) {
  return String(n).padStart(2, '0')
}

function todayLocal(): string {
  const d = new Date()
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

// Adds minutes to a "YYYY-MM-DDTHH:mm" wall-clock time without involving time zones.
function addMinutes(local: string, minutes: number): string {
  const [date, time] = local.split('T')
  const [y, mo, d] = date.split('-').map(Number)
  const [h, mi] = time.split(':').map(Number)
  const t = new Date(Date.UTC(y, mo - 1, d, h, mi + minutes))
  return t.toISOString().slice(0, 16)
}

export default function QuickAdd({ onCreated }: { onCreated: () => void }) {
  const [summary, setSummary] = useState('')
  const [date, setDate] = useState(todayLocal())
  const [time, setTime] = useState('15:00')
  const [duration, setDuration] = useState(30)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setMessage(null)
    const start = `${date}T${time}`
    try {
      await createEvent({ summary, start: `${start}:00`, end: `${addMinutes(start, duration)}:00` })
      setSummary('')
      setMessage('Added to your calendar.')
      onCreated()
    } catch (err) {
      setMessage(`Could not add event: ${(err as Error).message}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="quick-add" onSubmit={submit}>
      <h3>Quick add</h3>
      <input
        aria-label="Title"
        placeholder="Title"
        value={summary}
        onChange={(e) => setSummary(e.target.value)}
        required
      />
      <div className="row">
        <input aria-label="Date" type="date" value={date} onChange={(e) => setDate(e.target.value)} required />
        <input aria-label="Start time" type="time" value={time} onChange={(e) => setTime(e.target.value)} required />
        <select aria-label="Duration" value={duration} onChange={(e) => setDuration(Number(e.target.value))}>
          {[15, 30, 45, 60, 90, 120].map((m) => (
            <option key={m} value={m}>
              {m} min
            </option>
          ))}
        </select>
      </div>
      <button disabled={busy}>{busy ? 'Adding…' : 'Add event'}</button>
      {message && <p className="small muted">{message}</p>}
    </form>
  )
}
