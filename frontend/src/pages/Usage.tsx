import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Badge, Button, Card, EmptyState, ErrorState, Input, Label, Select, Spinner, Stat, Table, Td } from '../components/ui'
import { type ApiKey, type ModelAlias, type Page, type RequestLog, type UsageResponse, qs, request } from '../lib/api'
import { dateTime, daysAgo, int, pct, usd } from '../lib/format'

const PAGE = 25

export default function UsagePage() {
  const [start, setStart] = useState(daysAgo(6))
  const [end, setEnd] = useState(daysAgo(0))
  const [metric, setMetric] = useState<'cost' | 'requests'>('cost')
  const [keyId, setKeyId] = useState('')
  const [model, setModel] = useState('')
  const [status, setStatus] = useState('')
  const [offset, setOffset] = useState(0)

  const rangeInvalid = start > end
  const range = { start, end }

  const usage = useQuery({
    queryKey: ['usage', range],
    queryFn: () => request<UsageResponse>(`/admin/usage${qs({ ...range, group_by: 'day' })}`),
    enabled: !rangeInvalid,
    placeholderData: keepPreviousData,
  })
  const logs = useQuery({
    queryKey: ['requests', range, keyId, model, status, offset],
    queryFn: () =>
      request<Page<RequestLog>>(
        `/admin/requests${qs({ ...range, key_id: keyId, model, status, limit: PAGE, offset })}`,
      ),
    enabled: !rangeInvalid,
    placeholderData: keepPreviousData,
  })
  const keys = useQuery({
    queryKey: ['keys'],
    queryFn: () => request<{ data: ApiKey[] }>('/admin/keys').then((r) => r.data),
  })
  const catalog = useQuery({
    queryKey: ['catalog'],
    queryFn: () => request<{ data: ModelAlias[] }>('/admin/catalog').then((r) => r.data),
  })

  const setRange = (days: number) => {
    setStart(daysAgo(days - 1))
    setEnd(daysAgo(0))
    setOffset(0)
  }
  const filter = (fn: () => void) => {
    fn()
    setOffset(0)
  }

  const t = usage.data?.totals
  const chartData = (usage.data?.series ?? []).map((s) => ({
    day: s.bucket.slice(5),
    cost: Number(s.cost_usd),
    requests: s.requests,
  }))

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end gap-3">
        <label>
          <Label>From (UTC)</Label>
          <Input type="date" value={start} max={end} onChange={(e) => filter(() => setStart(e.target.value))} />
        </label>
        <label>
          <Label>To (UTC)</Label>
          <Input type="date" value={end} min={start} onChange={(e) => filter(() => setEnd(e.target.value))} />
        </label>
        <div className="flex gap-1">
          <Button variant="secondary" onClick={() => setRange(1)}>Today</Button>
          <Button variant="secondary" onClick={() => setRange(7)}>7 days</Button>
          <Button variant="secondary" onClick={() => setRange(30)}>30 days</Button>
        </div>
        {usage.isFetching && <span className="text-xs text-slate-400">refreshing…</span>}
      </div>

      {rangeInvalid ? (
        <ErrorState error={new Error('The start date must be on or before the end date.')} />
      ) : usage.isPending ? (
        <Spinner label="Loading usage…" />
      ) : usage.isError ? (
        <ErrorState error={usage.error} onRetry={() => usage.refetch()} />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Requests" value={int(t!.requests)} hint={`${int(t!.attempts)} upstream attempts`} />
            <Stat label="Tokens" value={int(t!.input_tokens + t!.output_tokens)}
              hint={`${int(t!.input_tokens)} in · ${int(t!.output_tokens)} out`} />
            <Stat label="Cost" value={usd(t!.cost_usd, 6)} hint="USD, from catalog prices" />
            <Stat label="Error rate" value={pct(t!.error_rate)} hint={`${int(t!.errors)} failed requests`} />
          </div>

          <Card
            title={`${metric === 'cost' ? 'Cost' : 'Requests'} per day`}
            actions={
              <div className="flex rounded-md ring-1 ring-slate-300">
                {(['cost', 'requests'] as const).map((m) => (
                  <button key={m} onClick={() => setMetric(m)}
                    className={`px-2.5 py-1 text-xs font-medium first:rounded-l-md last:rounded-r-md ${metric === m ? 'bg-indigo-600 text-white' : 'text-slate-600 hover:bg-slate-50'}`}>
                    {m === 'cost' ? 'Cost' : 'Requests'}
                  </button>
                ))}
              </div>
            }
          >
            {t!.requests === 0 && t!.attempts === 0 ? (
              <EmptyState title="No traffic in this range">Send a request from the playground or with curl.</EmptyState>
            ) : (
              <div className="h-64">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chartData} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
                    <CartesianGrid vertical={false} stroke="#e2e8f0" />
                    <XAxis dataKey="day" tickLine={false} axisLine={false} fontSize={12} stroke="#64748b" />
                    <YAxis tickLine={false} axisLine={false} fontSize={12} stroke="#64748b" width={70}
                      tickFormatter={(v: number) => (metric === 'cost' ? usd(v, 4) : int(v))}
                      allowDecimals={metric === 'cost'} />
                    <Tooltip
                      cursor={{ fill: '#eef2ff' }}
                      formatter={(v) => (metric === 'cost' ? usd(Number(v), 6) : int(Number(v)))}
                      labelFormatter={(l) => `Day ${l}`}
                    />
                    <Bar dataKey={metric} fill="#4f46e5" radius={[3, 3, 0, 0]} maxBarSize={40}
                      name={metric === 'cost' ? 'Cost (USD)' : 'Requests'} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </Card>

          <Card title="Error rate by provider deployment">
            {usage.data.deployments.length === 0 ? (
              <EmptyState title="No upstream attempts in this range" />
            ) : (
              <Table head={['Provider', 'Deployment', 'Attempts', 'Errors', 'Error rate', 'Avg latency (ok)']}>
                {usage.data.deployments.map((d) => (
                  <tr key={`${d.provider}/${d.deployment_id}`}>
                    <Td>{d.provider}</Td>
                    <Td className="font-mono text-xs">{d.deployment_id}</Td>
                    <Td className="tabular-nums">{int(d.attempts)}</Td>
                    <Td className="tabular-nums">{int(d.errors)}</Td>
                    <Td>
                      <Badge tone={d.error_rate === 0 ? 'green' : d.error_rate < 0.2 ? 'amber' : 'red'}>{pct(d.error_rate)}</Badge>
                    </Td>
                    <Td className="tabular-nums">{d.avg_latency_ms != null ? `${int(d.avg_latency_ms)} ms` : '—'}</Td>
                  </tr>
                ))}
              </Table>
            )}
          </Card>
        </>
      )}

      {!rangeInvalid && (
        <Card
          title="Recent requests"
          actions={
            <div className="flex flex-wrap gap-2">
              <Select value={keyId} onChange={(e) => filter(() => setKeyId(e.target.value))} aria-label="Filter by key">
                <option value="">All keys</option>
                {keys.data?.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
              </Select>
              <Select value={model} onChange={(e) => filter(() => setModel(e.target.value))} aria-label="Filter by model">
                <option value="">All models</option>
                {catalog.data?.map((m) => <option key={m.alias} value={m.alias}>{m.alias}</option>)}
              </Select>
              <Select value={status} onChange={(e) => filter(() => setStatus(e.target.value))} aria-label="Filter by status">
                <option value="">Any status</option>
                <option value="success">Success</option>
                <option value="error">Errors</option>
                <option value="429">429</option>
                <option value="499">499 (client closed)</option>
                <option value="502">502</option>
                <option value="503">503</option>
                <option value="504">504</option>
              </Select>
            </div>
          }
        >
          {logs.isPending ? (
            <Spinner label="Loading requests…" />
          ) : logs.isError ? (
            <ErrorState error={logs.error} onRetry={() => logs.refetch()} />
          ) : logs.data.data.length === 0 ? (
            <EmptyState title="No requests match these filters" />
          ) : (
            <>
              <Table head={['Time', 'Key', 'Model', 'Served by', 'Status', 'Tokens in/out', 'Cost', 'Latency']}>
                {logs.data.data.map((r) => (
                  <tr key={r.id} title={r.error_message ?? undefined}>
                    <Td className="text-slate-500">{dateTime(r.created_at)}</Td>
                    <Td>{r.key_name ?? '—'}</Td>
                    <Td>{r.model}{r.stream && <span className="ml-1 text-xs text-slate-400">stream</span>}</Td>
                    <Td className="font-mono text-xs">
                      {r.deployment_id ?? '—'}
                      {r.attempt > 1 && <span className="ml-1 font-sans text-amber-700">(attempt {r.attempt})</span>}
                    </Td>
                    <Td>
                      {r.status_code === 200 ? <Badge tone="green">200</Badge> : (
                        <span className="inline-flex items-center gap-1">
                          <Badge tone="red">{r.status_code}</Badge>
                          <span className="max-w-48 truncate text-xs text-slate-500">{r.error_type}</span>
                        </span>
                      )}
                    </Td>
                    <Td className="tabular-nums">
                      {int(r.input_tokens)} / {int(r.output_tokens)}
                      {r.usage_estimated && <span className="ml-1 text-xs text-amber-700" title="Estimated: the upstream sent no usage">≈</span>}
                    </Td>
                    <Td className="tabular-nums">{usd(r.cost_usd, 6)}</Td>
                    <Td className="tabular-nums">{int(r.latency_ms)} ms</Td>
                  </tr>
                ))}
              </Table>
              <div className="mt-3 flex items-center justify-between text-xs text-slate-500">
                <span>
                  {offset + 1}–{offset + logs.data.data.length} of {int(logs.data.total)}
                </span>
                <div className="flex gap-2">
                  <Button variant="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
                  <Button variant="secondary" disabled={offset + PAGE >= logs.data.total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
                </div>
              </div>
            </>
          )}
        </Card>
      )}
    </div>
  )
}
