import { useEffect, useRef, useState } from 'react'
import { getPreferences, savePreferences, type Preferences } from '../api/client'

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const hhmm = (t: string) => t.slice(0, 5)

export default function SettingsDialog({ onClose }: { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [prefs, setPrefs] = useState<Preferences | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    dialog.current?.showModal()
    getPreferences().then(setPrefs, (e: Error) => setError(e.message))
  }, [])

  function set<K extends keyof Preferences>(key: K, value: Preferences[K]) {
    setPrefs((p) => (p ? { ...p, [key]: value } : p))
  }

  function toggleDay(day: number) {
    if (!prefs) return
    const days = prefs.work_days.includes(day)
      ? prefs.work_days.filter((d) => d !== day)
      : [...prefs.work_days, day].sort()
    set('work_days', days)
  }

  async function save(e: React.FormEvent) {
    e.preventDefault()
    if (!prefs) return
    setSaving(true)
    setError(null)
    try {
      await savePreferences(prefs)
      onClose()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <dialog ref={dialog} className="settings" onClose={onClose} aria-labelledby="settings-title">
      <form onSubmit={save}>
        <h2 id="settings-title">Scheduling preferences</h2>
        <p className="small muted">
          The assistant suggests times inside these hours and keeps the buffer free around your
          meetings. You can also just tell it, like “no meetings before 10”.
        </p>
        {!prefs && !error && <p className="muted">Loading…</p>}
        {prefs && (
          <>
            <fieldset>
              <legend>Working hours</legend>
              <div className="row">
                <label>
                  From{' '}
                  <input
                    type="time"
                    value={hhmm(prefs.work_start)}
                    onChange={(e) => set('work_start', e.target.value)}
                    required
                  />
                </label>
                <label>
                  to{' '}
                  <input
                    type="time"
                    value={hhmm(prefs.work_end)}
                    onChange={(e) => set('work_end', e.target.value)}
                    required
                  />
                </label>
              </div>
              <div className="days-picker" role="group" aria-label="Working days">
                {DAYS.map((name, i) => (
                  <label key={name} className={prefs.work_days.includes(i) ? 'on' : ''}>
                    <input type="checkbox" checked={prefs.work_days.includes(i)} onChange={() => toggleDay(i)} />
                    {name}
                  </label>
                ))}
              </div>
            </fieldset>

            <fieldset>
              <legend>Meetings</legend>
              <label className="field">
                Default length
                <select
                  value={prefs.default_duration_minutes}
                  onChange={(e) => set('default_duration_minutes', Number(e.target.value))}
                >
                  {[15, 25, 30, 45, 50, 60, 90].map((m) => (
                    <option key={m} value={m}>
                      {m} min
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                Buffer between meetings
                <select value={prefs.buffer_minutes} onChange={(e) => set('buffer_minutes', Number(e.target.value))}>
                  {[0, 5, 10, 15, 30].map((m) => (
                    <option key={m} value={m}>
                      {m === 0 ? 'None' : `${m} min`}
                    </option>
                  ))}
                </select>
              </label>
            </fieldset>

            <fieldset>
              <legend>Reminders</legend>
              <label className="field">
                Remind me before events
                <select
                  value={prefs.reminder_minutes ?? 'off'}
                  onChange={(e) => set('reminder_minutes', e.target.value === 'off' ? null : Number(e.target.value))}
                >
                  <option value="off">Off</option>
                  {[0, 5, 10, 15, 30, 60].map((m) => (
                    <option key={m} value={m}>
                      {m === 0 ? 'When it starts' : `${m} min before`}
                    </option>
                  ))}
                </select>
              </label>
            </fieldset>
          </>
        )}
        {error && <p className="error small">{error}</p>}
        <div className="action-buttons">
          <button type="submit" disabled={!prefs || saving || prefs.work_days.length === 0}>
            {saving ? 'Saving…' : 'Save'}
          </button>
          <button type="button" className="secondary" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </dialog>
  )
}
