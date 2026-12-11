import { API_URL, ApiError, errorFrom, networkError } from './api'

export type ChatMessage = { role: 'system' | 'user' | 'assistant'; content: string }

export type ChatResult = {
  text: string
  requestId: string | null
  deployment: string | null
  usage: { prompt_tokens: number; completion_tokens: number } | null
  clientLatencyMs: number
  aborted: boolean
  error: ApiError | null // a mid-stream error, after some output may have arrived
}

type Options = {
  apiKey: string
  model: string
  messages: ChatMessage[]
  stream: boolean
  temperature?: number
  maxTokens?: number
  signal?: AbortSignal
  onToken?: (text: string) => void
}

/** Calls POST /v1/chat/completions with a gateway API key, streamed or not. */
export async function chat(opts: Options): Promise<ChatResult> {
  const started = performance.now()
  const body: Record<string, unknown> = {
    model: opts.model,
    messages: opts.messages,
    stream: opts.stream,
  }
  if (opts.temperature !== undefined) body.temperature = opts.temperature
  if (opts.maxTokens) body.max_tokens = opts.maxTokens
  if (opts.stream) body.stream_options = { include_usage: true }

  let res: Response
  try {
    res = await fetch(`${API_URL}/v1/chat/completions`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${opts.apiKey}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: opts.signal,
    })
  } catch (e) {
    if ((e as Error).name === 'AbortError') {
      return { text: '', requestId: null, deployment: null, usage: null, clientLatencyMs: 0, aborted: true, error: null }
    }
    throw networkError()
  }
  if (!res.ok) throw await errorFrom(res)

  const result: ChatResult = {
    text: '',
    requestId: res.headers.get('X-Request-ID'),
    deployment: res.headers.get('X-Gateway-Deployment'),
    usage: null,
    clientLatencyMs: 0,
    aborted: false,
    error: null,
  }

  if (!opts.stream) {
    const data = await res.json()
    result.text = data.choices?.[0]?.message?.content ?? ''
    result.usage = data.usage ?? null
    opts.onToken?.(result.text)
    result.clientLatencyMs = Math.round(performance.now() - started)
    return result
  }

  const reader = res.body!.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let sep: number
      while ((sep = buffer.indexOf('\n\n')) !== -1) {
        const block = buffer.slice(0, sep)
        buffer = buffer.slice(sep + 2)
        for (const line of block.split('\n')) {
          if (!line.startsWith('data:')) continue
          const data = line.slice(5).trim()
          if (!data || data === '[DONE]') continue
          const event = JSON.parse(data)
          if (event.error) {
            result.error = new ApiError(event.error.message ?? 'Stream error', 502, event.error.code ?? null)
            continue
          }
          if (event.usage) result.usage = event.usage
          const delta = event.choices?.[0]?.delta?.content
          if (delta) {
            result.text += delta
            opts.onToken?.(result.text)
          }
        }
      }
    }
  } catch (e) {
    if ((e as Error).name === 'AbortError') result.aborted = true
    else result.error = new ApiError('The stream was interrupted.', 0, 'stream_interrupted')
  }
  result.clientLatencyMs = Math.round(performance.now() - started)
  return result
}
