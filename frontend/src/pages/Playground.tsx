import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Badge, Button, Card, EmptyState, ErrorState, Input, Label, Select, Spinner } from '../components/ui'
import { type ModelAlias, type Page, type RequestLog, qs, request, storage } from '../lib/api'
import { int, usd } from '../lib/format'
import { type ChatResult, chat } from '../lib/stream'

type Run = { status: 'running' | 'done'; text: string; result: ChatResult | null; error: unknown }

export default function PlaygroundPage() {
  const catalog = useQuery({
    queryKey: ['catalog'],
    queryFn: () => request<{ data: ModelAlias[] }>('/admin/catalog').then((r) => r.data),
  })

  const [apiKey, setApiKey] = useState(storage.playgroundKey())
  const [model, setModel] = useState('')
  const [system, setSystem] = useState('You are a concise, helpful assistant.')
  const [user, setUser] = useState('Explain in two sentences what an LLM gateway does.')
  const [stream, setStream] = useState(true)
  const [temperature, setTemperature] = useState('0.7')
  const [maxTokens, setMaxTokens] = useState('300')
  const [run, setRun] = useState<Run | null>(null)
  const abort = useRef<AbortController | null>(null)

  useEffect(() => {
    if (!model && catalog.data?.length) setModel(catalog.data[0].alias)
  }, [catalog.data, model])

  const send = async () => {
    storage.setPlaygroundKey(apiKey.trim())
    const ctrl = new AbortController()
    abort.current = ctrl
    setRun({ status: 'running', text: '', result: null, error: null })
    try {
      const messages = [
        ...(system.trim() ? [{ role: 'system' as const, content: system }] : []),
        { role: 'user' as const, content: user },
      ]
      const t = Number(temperature)
      const result = await chat({
        apiKey: apiKey.trim(),
        model,
        messages,
        stream,
        temperature: Number.isFinite(t) && temperature !== '' ? t : undefined,
        maxTokens: Number(maxTokens) || undefined,
        signal: ctrl.signal,
        onToken: (text) => setRun((r) => (r ? { ...r, text } : r)),
      })
      setRun({ status: 'done', text: result.text, result, error: result.error })
    } catch (e) {
      setRun((r) => ({ status: 'done', text: r?.text ?? '', result: null, error: e }))
    } finally {
      abort.current = null
    }
  }

  const running = run?.status === 'running'
  const canSend = !!apiKey.trim() && !!model && !!user.trim() && !running

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
      <div className="space-y-6">
        <Card title="Prompt">
          <div className="space-y-3">
            <label className="block">
              <Label>System message</Label>
              <textarea
                className="h-20 w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                value={system}
                onChange={(e) => setSystem(e.target.value)}
              />
            </label>
            <label className="block">
              <Label>User message</Label>
              <textarea
                className="h-28 w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                value={user}
                onChange={(e) => setUser(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && canSend) send()
                }}
              />
            </label>
            <div className="flex items-center gap-2">
              {running ? (
                <Button variant="danger" onClick={() => abort.current?.abort()}>Stop</Button>
              ) : (
                <Button onClick={send} disabled={!canSend}>Send</Button>
              )}
              <span className="text-xs text-slate-400">Ctrl/⌘ + Enter</span>
              {!apiKey.trim() && <span className="text-xs text-amber-700">Paste an API key on the right first.</span>}
            </div>
          </div>
        </Card>

        <Card title="Response" actions={running && <Badge tone="indigo">{stream ? 'streaming…' : 'waiting…'}</Badge>}>
          {!run ? (
            <EmptyState title="No response yet">Send a prompt to see the answer here.</EmptyState>
          ) : (
            <div className="space-y-4">
              {run.text ? (
                <div className="whitespace-pre-wrap text-sm leading-relaxed">
                  {run.text}
                  {running && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-indigo-500 align-middle" />}
                </div>
              ) : running ? (
                <Spinner label="Waiting for the first token…" />
              ) : null}
              {run.result?.aborted && <Badge tone="amber">Stopped by you. Partial usage is still recorded.</Badge>}
              {run.error != null && <ErrorState error={run.error} />}
              {run.status === 'done' && run.result?.requestId && <RunDetails result={run.result} />}
            </div>
          )}
        </Card>
      </div>

      <div className="space-y-6">
        <Card title="Settings">
          <div className="space-y-3">
            <label className="block">
              <Label hint="a gateway key, not the admin token">API key</Label>
              <Input
                type="password"
                placeholder="gw-…"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                autoComplete="off"
              />
              <span className="mt-1 block text-xs text-slate-500">
                No key? <Link className="text-indigo-600 hover:underline" to="/keys">Create one</Link>, then “Use in playground”.
              </span>
            </label>
            <label className="block">
              <Label>Model</Label>
              {catalog.isPending ? (
                <Spinner label="Loading models…" />
              ) : catalog.isError ? (
                <ErrorState error={catalog.error} onRetry={() => catalog.refetch()} />
              ) : (
                <Select className="w-full" value={model} onChange={(e) => setModel(e.target.value)}>
                  {catalog.data.map((m) => (
                    <option key={m.alias} value={m.alias}>{m.alias}</option>
                  ))}
                </Select>
              )}
            </label>
            <div className="grid grid-cols-2 gap-3">
              <label className="block">
                <Label>Temperature</Label>
                <Input type="number" min={0} max={2} step={0.1} value={temperature} onChange={(e) => setTemperature(e.target.value)} />
              </label>
              <label className="block">
                <Label>Max tokens</Label>
                <Input type="number" min={1} value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} />
              </label>
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={stream} onChange={(e) => setStream(e.target.checked)} className="h-4 w-4 accent-indigo-600" />
              Stream the response
            </label>
          </div>
        </Card>

        {catalog.data && model && <FaultPanel alias={catalog.data.find((m) => m.alias === model)} />}
      </div>
    </div>
  )
}

function RunDetails({ result }: { result: ChatResult }) {
  // The gateway records the request a moment after the response ends; poll briefly.
  const logs = useQuery({
    queryKey: ['run', result.requestId],
    queryFn: () =>
      request<Page<RequestLog>>(`/admin/requests${qs({ request_id: result.requestId, attempts: true, limit: 20 })}`),
    refetchInterval: (q) => (q.state.data?.data.some((r) => r.is_final) || q.state.dataUpdateCount > 10 ? false : 400),
  })
  const chain = [...(logs.data?.data ?? [])].sort((a, b) => a.attempt - b.attempt)
  const final = chain.find((r) => r.is_final)

  return (
    <div className="rounded-md border border-slate-200 bg-slate-50 p-3 text-sm">
      {logs.isError ? (
        <ErrorState error={logs.error} />
      ) : !final ? (
        <Spinner label="Fetching usage…" />
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-3">
            <Detail label="Served by">
              <span className="font-mono text-xs">{final.deployment_id}</span>
              <div className="text-xs text-slate-500">{final.provider} · {final.upstream_model}</div>
            </Detail>
            <Detail label="Tokens in / out">
              {int(final.input_tokens)} / {int(final.output_tokens)}
              {final.usage_estimated && <Badge tone="amber">estimated</Badge>}
            </Detail>
            <Detail label="Cost">{usd(chain.reduce((s, r) => s + Number(r.cost_usd), 0), 8)}</Detail>
            <Detail label="Latency">
              {int(final.latency_ms)} ms <span className="text-xs text-slate-500">(gateway)</span>
              <div className="text-xs text-slate-500">{int(result.clientLatencyMs)} ms end to end</div>
            </Detail>
            <Detail label="Status">
              {final.status_code === 200 ? <Badge tone="green">200</Badge> : <Badge tone="red">{final.status_code}</Badge>}
            </Detail>
            <Detail label="Request ID"><span className="font-mono text-xs">{final.request_id.slice(0, 16)}…</span></Detail>
          </dl>
          {chain.length > 1 && (
            <div className="mt-3 border-t border-slate-200 pt-3">
              <div className="mb-1 text-xs font-medium text-slate-600">Fallback chain</div>
              <ol className="space-y-1">
                {chain.map((r) => (
                  <li key={r.id} className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="text-slate-400">{r.attempt}.</span>
                    <span className="font-mono">{r.deployment_id}</span>
                    {r.status_code === 200 ? <Badge tone="green">200</Badge> : <Badge tone="red">{r.status_code}</Badge>}
                    {r.error_message && <span className="text-slate-500">{r.error_message}</span>}
                  </li>
                ))}
              </ol>
            </div>
          )}
        </>
      )}
    </div>
  )
}

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-slate-500">{label}</dt>
      <dd className="flex flex-wrap items-center gap-1 font-medium">{children}</dd>
    </div>
  )
}

function FaultPanel({ alias }: { alias?: ModelAlias }) {
  const qc = useQueryClient()
  // Keep circuit states fresh while the panel is open.
  useQuery({ queryKey: ['catalog'], queryFn: () => request<{ data: ModelAlias[] }>('/admin/catalog').then((r) => r.data), refetchInterval: 3000 })
  const change = useMutation({
    mutationFn: ({ id, body }: { id: string; body: object | null }) =>
      body
        ? request(`/admin/faults/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(body) })
        : request(`/admin/faults/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    onSettled: () => qc.invalidateQueries({ queryKey: ['catalog'] }),
  })
  if (!alias) return null

  return (
    <Card title="Fault injection">
      <p className="mb-3 text-xs text-slate-500">
        Make a deployment fail to watch the gateway fall back to the next one, in order.
        After 3 failures in a row its circuit opens and it is skipped for 30 s.
      </p>
      {change.isError && <div className="mb-3"><ErrorState error={change.error} /></div>}
      <ol className="space-y-2">
        {alias.deployments.map((d, i) => (
          <li key={d.id} className="rounded-md border border-slate-200 p-2">
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="truncate text-sm font-medium">
                  <span className="text-slate-400">{i + 1}.</span> {d.id}
                </div>
                <div className="truncate text-xs text-slate-500">
                  {d.model} · ${d.input_price_per_1m} / ${d.output_price_per_1m} per 1M
                </div>
              </div>
              <div className="flex shrink-0 flex-col items-end gap-1">
                {d.fault && <Badge tone="red">{d.fault.timeout ? 'timeout' : `HTTP ${d.fault.status}`}</Badge>}
                {d.circuit.state === 'open' ? (
                  <Badge tone="amber">circuit open{d.circuit.retry_in_seconds != null && ` · ${Math.ceil(d.circuit.retry_in_seconds)}s`}</Badge>
                ) : d.circuit.state === 'half_open' ? (
                  <Badge tone="amber">probing</Badge>
                ) : !d.fault ? (
                  <Badge tone="green">healthy</Badge>
                ) : null}
              </div>
            </div>
            <div className="mt-2 flex gap-1.5">
              <Button variant="secondary" className="px-2 py-1 text-xs" disabled={change.isPending}
                onClick={() => change.mutate({ id: d.id, body: { status: 503 } })}>503</Button>
              <Button variant="secondary" className="px-2 py-1 text-xs" disabled={change.isPending}
                onClick={() => change.mutate({ id: d.id, body: { status: 429 } })}>429</Button>
              <Button variant="secondary" className="px-2 py-1 text-xs" disabled={change.isPending}
                onClick={() => change.mutate({ id: d.id, body: { timeout: true } })}>Timeout</Button>
              <Button variant="secondary" className="px-2 py-1 text-xs" disabled={change.isPending}
                onClick={() => change.mutate({ id: d.id, body: { status: 400 } })} title="Non-retryable: no fallback">400</Button>
              {d.fault && (
                <Button variant="ghost" className="px-2 py-1 text-xs" disabled={change.isPending}
                  onClick={() => change.mutate({ id: d.id, body: null })}>Clear</Button>
              )}
            </div>
          </li>
        ))}
      </ol>
    </Card>
  )
}
