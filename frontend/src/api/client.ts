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

export interface ChatResponse {
  conversation_id: number
  reply: string
  tool_calls: ToolCall[]
  calendar_changed: boolean
}

export interface Conversation {
  id: number
  title: string
  updated_at: string
}

export interface DisplayMessage {
  role: 'user' | 'assistant'
  text: string
}

export const sendChat = (message: string, conversationId: number | null) =>
  request<ChatResponse>('/api/chat', {
    method: 'POST',
    body: JSON.stringify({ message, conversation_id: conversationId }),
  })

export const listConversations = () => request<Conversation[]>('/api/conversations')

export const getConversationMessages = (id: number) =>
  request<DisplayMessage[]>(`/api/conversations/${id}/messages`)
