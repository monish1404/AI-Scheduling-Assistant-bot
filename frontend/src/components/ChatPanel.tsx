import { useEffect, useRef, useState, type FormEvent } from 'react'
import {
  getConversationMessages,
  listConversations,
  sendChat,
  type Conversation,
  type ToolCall,
} from '../api/client'

interface ChatMessage {
  role: 'user' | 'assistant' | 'error'
  text: string
  tools?: ToolCall[]
}

const TOOL_LABELS: Record<string, string> = {
  list_events: 'Checked your calendar',
  find_free_slots: 'Looked for free time',
  create_event: 'Created an event',
  update_event: 'Updated an event',
  delete_event: 'Cancelled an event',
}

const EXAMPLES = [
  "What's on my calendar tomorrow?",
  'Find 45 minutes for a 1:1 with priya@example.com next week',
  'Move my standup on Friday to 10am',
]

export default function ChatPanel({ onCalendarChanged }: { onCalendarChanged: () => void }) {
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [conversationId, setConversationId] = useState<number | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const bottom = useRef<HTMLDivElement>(null)

  useEffect(() => {
    listConversations().then(setConversations, () => setConversations([]))
  }, [])

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, busy])

  async function openConversation(id: number | null) {
    setConversationId(id)
    setMessages([])
    if (id === null) return
    try {
      setMessages(await getConversationMessages(id))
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
    try {
      const res = await sendChat(message, conversationId)
      setMessages((m) => [...m, { role: 'assistant', text: res.reply, tools: res.tool_calls }])
      if (conversationId === null) {
        setConversationId(res.conversation_id)
        listConversations().then(setConversations, () => {})
      }
      if (res.calendar_changed) onCalendarChanged()
    } catch (e) {
      setMessages((m) => [...m, { role: 'error', text: `Something went wrong: ${(e as Error).message}` }])
    } finally {
      setBusy(false)
    }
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
        {messages.map((m, i) => (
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
        ))}
        {busy && <div className="bubble assistant typing">Thinking…</div>}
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
