export type HealthStatus = 'checking' | 'ok' | 'down'

async function getJson(path: string): Promise<unknown> {
  const res = await fetch(path)
  if (!res.ok) throw new Error(`${path} returned ${res.status}`)
  return res.json()
}

export async function checkHealth(): Promise<{ api: HealthStatus; db: HealthStatus }> {
  const api = await getJson('/api/health').then(() => 'ok' as const, () => 'down' as const)
  if (api === 'down') return { api, db: 'down' }
  const db = await getJson('/api/health/db').then(() => 'ok' as const, () => 'down' as const)
  return { api, db }
}
