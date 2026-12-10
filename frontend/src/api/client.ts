export type HealthStatus = 'checking' | 'ok' | 'down'

export interface User {
  id: number
  email: string
  name: string | null
  picture_url: string | null
  timezone: string
  calendar_connected: boolean
}

export interface EventTime {
  date_time: string | null
  date: string | null
  time_zone: string | null
}

export interface CalendarEvent {
  id: string
  summary: string
  description: string | null
  location: string | null
  start: EventTime
  end: EventTime
  attendees: string[]
  html_link: string | null
  all_day: boolean
  organizer: string | null
  organized_by_me: boolean
  my_email: string | null
  // Guest email -> needsAction | accepted | declined | tentative
  responses: Record<string, string>
}

export interface NewEvent {
  summary: string
  start: string // local ISO datetime without offset, interpreted in the user's time zone
  end: string
  attendees?: string[]
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!res.ok) {
    let detail = `${res.status}`
    try {
      const body = await res.json()
      if (typeof body.detail === 'string') detail = body.detail
    } catch {
      /* body was not JSON */
    }
    throw new ApiError(res.status, detail)
  }
  return (res.status === 204 ? undefined : await res.json()) as T
}

export async function checkHealth(): Promise<{ api: HealthStatus; db: HealthStatus }> {
  const api = await request('/api/health').then(() => 'ok' as const, () => 'down' as const)
  if (api === 'down') return { api, db: 'down' }
  const db = await request('/api/health/db').then(() => 'ok' as const, () => 'down' as const)
  return { api, db }
}

export async function getMe(): Promise<User | null> {
  try {
    return await request<User>('/api/auth/me')
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) return null
    throw e
  }
}

export const loginUrl = '/api/auth/google/login'

export const logout = () => request<void>('/api/auth/logout', { method: 'POST' })

export const listEvents = () => request<CalendarEvent[]>('/api/calendar/events')

export const createEvent = (event: NewEvent) =>
  request<CalendarEvent>('/api/calendar/events', { method: 'POST', body: JSON.stringify(event) })

export interface ToolCall {
  name: string
  ok: boolean
}

export interface EventSummary {
  event_id?: string
  summary: string
  start?: string
  end?: string
  all_day?: boolean
  date?: string
  attendees?: string[]
  location?: string
}

// A guest's calendar at the proposed time; "unknown" when it isn't shared with the user.
export type Availability = 'free' | 'busy' | 'unknown'

export type ActionPreview =
  | {
      kind: 'create'
      summary: string
      start: string
      end: string
      attendees: string[]
      location: string | null
      conflicts: EventSummary[]
      availability?: Record<string, Availability>
    }
  | {
      kind: 'update'
      event_id: string
      current: EventSummary
      changes: Partial<Pick<EventSummary, 'summary' | 'start' | 'end' | 'attendees' | 'location'>>
      conflicts: EventSummary[]
      availability?: Record<string, Availability>
    }
  | ({ kind: 'delete'; event_id: string } & EventSummary)

// pending -> running -> confirmed | failed, or pending -> cancelled | superseded
export type ActionStatus =
  | 'pending'
  | 'running'
  | 'confirmed'
  | 'cancelled'
  | 'failed'
  | 'superseded'

export interface Action {
  id: number
  tool: 'create_event' | 'update_event' | 'delete_event'
  status: ActionStatus
  preview: ActionPreview
  result: Record<string, unknown> | null
}

export interface ActionResult {
  action: Action
  message: string
  calendar_changed: boolean
}

export interface ChatResponse {
  conversation_id: number
  reply: string
  tool_calls: ToolCall[]
  actions: Action[]
  calendar_changed: boolean
}

export interface Conversation {
  id: number
  title: string
  updated_at: string
}

export interface DisplayItem {
  role: 'user' | 'assistant' | 'action'
  text?: string
  action?: Action
}

export const sendChat = (message: string, conversationId: number | null) =>
  request<ChatResponse>('/api/chat', {
    method: 'POST',
    body: JSON.stringify({ message, conversation_id: conversationId }),
  })

export interface StreamHandlers {
  onText: (text: string) => void
  onTool: (tool: ToolCall) => void
}

/** POST /api/chat/stream: calls the handlers as the reply is written, resolves with the
 *  full response at the end. */
export async function sendChatStream(
  message: string,
  conversationId: number | null,
  handlers: StreamHandlers,
): Promise<ChatResponse> {
  const res = await fetch('/api/chat/stream', {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify({ message, conversation_id: conversationId }),
  })
  if (!res.ok || !res.body) {
    let detail = `${res.status}`
    try {
      const body = await res.json()
      if (typeof body.detail === 'string') detail = body.detail
    } catch {
      /* body was not JSON */
    }
    throw new ApiError(res.status, detail)
  }

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += value
    let cut: number
    while ((cut = buffer.indexOf('\n\n')) >= 0) {
      const chunk = buffer.slice(0, cut)
      buffer = buffer.slice(cut + 2)
      let event = 'message'
      let data = ''
      for (const line of chunk.split('\n')) {
        if (line.startsWith('event: ')) event = line.slice(7)
        else if (line.startsWith('data: ')) data += line.slice(6)
      }
      const payload = data ? JSON.parse(data) : {}
      if (event === 'text') handlers.onText(payload.text)
      else if (event === 'tool') handlers.onTool(payload)
      else if (event === 'done') return payload as ChatResponse
      else if (event === 'error') throw new ApiError(payload.status ?? 500, payload.detail)
    }
  }
  throw new ApiError(0, 'The connection closed before the reply finished')
}

export const listConversations = () => request<Conversation[]>('/api/conversations')

export const getConversationMessages = (id: number) =>
  request<DisplayItem[]>(`/api/conversations/${id}/messages`)

export const confirmAction = (id: number) =>
  request<ActionResult>(`/api/actions/${id}/confirm`, { method: 'POST' })

export const cancelAction = (id: number) =>
  request<ActionResult>(`/api/actions/${id}/cancel`, { method: 'POST' })

export interface Preferences {
  work_start: string // "HH:MM" or "HH:MM:SS"
  work_end: string
  work_days: number[] // Monday = 0 ... Sunday = 6
  buffer_minutes: number
  default_duration_minutes: number
  reminder_minutes: number | null // null = no reminders before events
}

export const getPreferences = () => request<Preferences>('/api/preferences')

export const savePreferences = (prefs: Preferences) =>
  request<Preferences>('/api/preferences', { method: 'PUT', body: JSON.stringify(prefs) })

export interface Reminder {
  id: number
  kind: 'event' | 'note' | 'notice'
  text: string
  remind_at: string
  event_start: string | null
  due: boolean
}

export const listReminders = () => request<Reminder[]>('/api/reminders')

export const dismissReminder = (id: number) =>
  request<void>(`/api/reminders/${id}/dismiss`, { method: 'POST' })
