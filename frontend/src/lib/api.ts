// Thin fetch wrapper for the gateway. Errors are parsed from the OpenAI error format.

const configured = import.meta.env.VITE_API_URL as string | undefined
export const API_URL: string = configured ? configured.replace(/\/+$/, '') : 'http://localhost:8000'

const ADMIN_KEY = 'gw.adminToken'
const PLAYGROUND_KEY = 'gw.playgroundKey'

export const storage = {
  adminToken: () => localStorage.getItem(ADMIN_KEY),
  setAdminToken: (t: string | null) =>
    t ? localStorage.setItem(ADMIN_KEY, t) : localStorage.removeItem(ADMIN_KEY),
  playgroundKey: () => localStorage.getItem(PLAYGROUND_KEY) ?? '',
  setPlaygroundKey: (k: string) => localStorage.setItem(PLAYGROUND_KEY, k),
}

export class ApiError extends Error {
  status: number
  code: string | null

  constructor(message: string, status: number, code: string | null = null) {
    super(message)
    this.status = status
    this.code = code
  }
}

export async function errorFrom(res: Response): Promise<ApiError> {
  try {
    const body = await res.json()
    const e = body?.error
    if (e?.message) return new ApiError(e.message, res.status, e.code ?? null)
  } catch {
    /* not JSON */
  }
  return new ApiError(`HTTP ${res.status} ${res.statusText}`, res.status)
}

export function networkError(): ApiError {
  return new ApiError(`Cannot reach the gateway at ${API_URL}. Is it running?`, 0, 'network')
}

export async function request<T>(
  path: string,
  opts: RequestInit & { token?: string | null } = {},
): Promise<T> {
  const token = opts.token === undefined ? storage.adminToken() : opts.token
  const headers = new Headers(opts.headers)
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (opts.body) headers.set('Content-Type', 'application/json')
  let res: Response
  try {
    res = await fetch(`${API_URL}${path}`, { ...opts, headers })
  } catch {
    throw networkError()
  }
  if (!res.ok) throw await errorFrom(res)
  return res.json() as Promise<T>
}

export function qs(params: Record<string, string | number | boolean | null | undefined>) {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
  }
  const s = p.toString()
  return s ? `?${s}` : ''
}

// ---- types ----------------------------------------------------------------------

export type ApiKey = {
  id: string
  name: string
  prefix: string
  created_at: string
  last_used_at: string | null
  revoked_at: string | null
  status: 'active' | 'revoked'
  rpm_limit: number | null
  budget_usd: string | null
  spent_usd: string
}

export type CreatedKey = ApiKey & { key: string }

export type Fault = {
  deployment_id: string
  status: number | null
  timeout: boolean
  remaining: number | null
}

export type Deployment = {
  id: string
  provider: string
  model: string
  input_price_per_1m: string
  output_price_per_1m: string
  fault: Fault | null
  circuit: { state: 'closed' | 'open' | 'half_open'; consecutive_failures: number; retry_in_seconds: number | null }
}

export type ModelAlias = { alias: string; description: string; deployments: Deployment[] }

export type Metrics = {
  requests: number
  errors: number
  error_rate: number
  attempts: number
  input_tokens: number
  output_tokens: number
  cost_usd: string
}

export type DeploymentHealth = {
  provider: string
  deployment_id: string
  attempts: number
  errors: number
  error_rate: number
  avg_latency_ms: number | null
}

export type UsageResponse = {
  start: string
  end: string
  group_by: string
  totals: Metrics
  series: (Metrics & { bucket: string; key_name?: string })[]
  deployments: DeploymentHealth[]
}

export type RequestLog = {
  id: string
  request_id: string
  created_at: string
  key_id: string | null
  key_name: string | null
  model: string
  deployment_id: string | null
  provider: string | null
  upstream_model: string | null
  attempt: number
  is_final: boolean
  stream: boolean
  status_code: number
  error_type: string | null
  error_message: string | null
  input_tokens: number
  output_tokens: number
  usage_estimated: boolean
  cost_usd: string
  latency_ms: number
}

export type Page<T> = { total: number; limit: number; offset: number; data: T[] }
