import { useEffect, useRef, useState, type FormEvent } from 'react'
import {
  getConversationMessages,
  listConversations,
  sendChatStream,
  type Action,
  type ActionResult,
  type Conversation,
  type ToolCall,
} from '../api/client'
import ActionCard from './ActionCard'

interface ChatMessage {
  role: 'user' | 'assistant' | 'error' | 'action' | 'note'
  text: string
  tools?: ToolCall[]
  action?: Action
}

const TOOL_LABELS: Record<string, string> = {
  list_events: 'Checked your calendar',
  find_free_slots: 'Looked for free time',
  create_event: 'Drafted an event',
  update_event: 'Drafted a change',
  delete_event: 'Drafted a cancellation',
  update_preferences: 'Saved your preferences',
  set_reminder: 'Set a reminder',
  list_reminders: 'Checked your reminders',
  cancel_reminder: 'Cancelled a reminder',
}

const EXAMPLES = [
  "What's on my calendar tomorrow?",
  'Find 45 minutes for a 1:1 with priya@example.com next week',
  'Move my standup on Friday to 10am',
  'No meetings before 10, and keep 15 minutes between them',
  'Remind me to send the deck at 4pm',
]

export default function ChatPanel({
  timeZone,
  onCalendarChanged,
}: {
  timeZone: string
  onCalendarChanged: () => void
}) {
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [conversationId, setConversationId] = useState<number | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  // The reply as it streams in, before the turn is finished.
  const [live, setLive] = useState<{ text: string; tools: ToolCall[] } | null>(null)
  const bottom = useRef<HTMLDivElement>(null)

  useEffect(() => {
    listConversations().then(setConversations, () => setConversations([]))
  }, [])

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, busy, live])

  async function openConversation(id: number | null) {
    setConversationId(id)
    setMessages([])
    if (id === null) return
    try {
      const items = await getConversationMessages(id)
      setMessages(items.map((i) => ({ role: i.role, text: i.text ?? '', action: i.action })))
    } catch (e) {
      setMessages([{ role: 'error', text: (e as Error).message }])
    }
  }

  async function send(text: string) {
    const message = text.trim()
    if (!message || busy) return
    setDraft('')
    setBusy(true)
    setMessages((m) => [...m, { role: 'user', text: message }])
    setLive({ text: '', tools: [] })
    try {
      const res = await sendChatStream(message, conversationId, {
        onText: (t) => setLive((l) => (l ? { ...l, text: l.text + t } : l)),
        // Text written before a tool call was thinking aloud; the final reply follows it.
        onTool: (tool) => setLive((l) => (l ? { text: '', tools: [...l.tools, tool] } : l)),
      })
      setMessages((m) => [
        // The server supersedes unanswered drafts when a new one arrives; mirror that.
        ...(res.actions.length > 0
          ? m.map((msg) =>
              msg.action?.status === 'pending'
                ? { ...msg, action: { ...msg.action, status: 'superseded' as const } }
                : msg,
            )
          : m),
        ...res.actions.map((a) => ({ role: 'action' as const, text: '', action: a })),
        { role: 'assistant', text: res.reply, tools: res.tool_calls },
      ])
      if (conversationId === null) {
        setConversationId(res.conversation_id)
        listConversations().then(setConversations, () => {})
      }
      if (res.calendar_changed) onCalendarChanged()
    } catch (e) {
      setMessages((m) => [...m, { role: 'error', text: `Something went wrong: ${(e as Error).message}` }])
    } finally {
      setLive(null)
      setBusy(false)
    }
  }

  function onActionResolved(res: ActionResult) {
    setMessages((m) => [
      ...m.map((msg) => (msg.action?.id === res.action.id ? { ...msg, action: res.action } : msg)),
      { role: 'note', text: res.message },
    ])
    if (res.calendar_changed) onCalendarChanged()
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    send(draft)
  }

  return (
    <>
      <div className="pane-head">
        <h2>Assistant</h2>
        <div className="conv-picker">
          <select
            aria-label="Conversation"
            value={conversationId ?? ''}
            onChange={(e) => openConversation(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">New conversation</option>
            {conversations.map((c) => (
              <option key={c.id} value={c.id}>
                {c.title}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="messages" aria-live="polite">
        {messages.length === 0 && !busy && (
          <div className="empty">
            <p className="muted">Ask in plain English. For example:</p>
            {EXAMPLES.map((ex) => (
              <button key={ex} className="chip" onClick={() => send(ex)}>
                {ex}
              </button>
            ))}
          </div>
        )}
        {messages.map((m, i) =>
          m.role === 'action' && m.action ? (
            <ActionCard
              key={`a${m.action.id}`}
              action={m.action}
              timeZone={timeZone}
              onResolved={onActionResolved}
            />
          ) : (
          <div key={i} className={`bubble ${m.role}`}>
            {m.tools && m.tools.length > 0 && (
              <div className="tools">
                {m.tools.map((t, j) => (
                  <span key={j} className={`tool ${t.ok ? '' : 'failed'}`}>
                    {TOOL_LABELS[t.name] ?? t.name}
                    {t.ok ? '' : ' (failed)'}
                  </span>
                ))}
              </div>
            )}
            <p>{m.text}</p>
          </div>
          ),
        )}
        {busy && live && (live.text || live.tools.length > 0) ? (
          <div className="bubble assistant streaming">
            {live.tools.length > 0 && (
              <div className="tools">
                {live.tools.map((t, j) => (
                  <span key={j} className={`tool ${t.ok ? '' : 'failed'}`}>
                    {TOOL_LABELS[t.name] ?? t.name}
                    {t.ok ? '' : ' (failed)'}
                  </span>
                ))}
              </div>
            )}
            {live.text ? <p>{live.text}</p> : <p className="muted">Working…</p>}
          </div>
        ) : (
          busy && <div className="bubble assistant typing">Thinking…</div>
        )}
        <div ref={bottom} />
      </div>

      <form className="composer" onSubmit={submit}>
        <input
          placeholder="e.g. Book 30 minutes with sam@example.com tomorrow at 3pm"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          disabled={busy}
          aria-label="Message"
        />
        <button disabled={busy || !draft.trim()}>Send</button>
      </form>
    </>
  )
}
