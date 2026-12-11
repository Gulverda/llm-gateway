import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Badge, Button, Card, CopyButton, EmptyState, ErrorState, Input, Spinner, Table, Td } from '../components/ui'
import { type ApiKey, type CreatedKey, request, storage } from '../lib/api'
import { dateTime, relative, usd } from '../lib/format'

export default function KeysPage() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const [rpm, setRpm] = useState('')
  const [budget, setBudget] = useState('')
  const [created, setCreated] = useState<CreatedKey | null>(null)
  const [confirming, setConfirming] = useState<string | null>(null)

  const keys = useQuery({
    queryKey: ['keys'],
    queryFn: () => request<{ data: ApiKey[] }>('/admin/keys').then((r) => r.data),
  })

  const create = useMutation({
    mutationFn: (n: string) =>
      request<CreatedKey>('/admin/keys', {
        method: 'POST',
        body: JSON.stringify({
          name: n,
          rpm_limit: rpm ? Number(rpm) : null,
          budget_usd: budget ? budget : null,
        }),
      }),
    onSuccess: (k) => {
      setCreated(k)
      setName('')
      setRpm('')
      setBudget('')
      qc.invalidateQueries({ queryKey: ['keys'] })
    },
  })

  const revoke = useMutation({
    mutationFn: (id: string) => request<ApiKey>(`/admin/keys/${id}`, { method: 'DELETE' }),
    onSuccess: () => {
      setConfirming(null)
      qc.invalidateQueries({ queryKey: ['keys'] })
    },
  })

  return (
    <div className="space-y-6">
      <Card title="Create an API key">
        <form
          className="flex flex-col gap-2 sm:flex-row"
          onSubmit={(e) => {
            e.preventDefault()
            if (name.trim()) create.mutate(name.trim())
          }}
        >
          <Input
            placeholder="Key name, e.g. backend-prod"
            value={name}
            maxLength={200}
            onChange={(e) => setName(e.target.value)}
            aria-label="Key name"
          />
          <Input
            className="sm:w-36"
            type="number"
            min={1}
            placeholder="Req/min (optional)"
            value={rpm}
            onChange={(e) => setRpm(e.target.value)}
            aria-label="Requests per minute limit"
          />
          <Input
            className="sm:w-40"
            type="number"
            min={0}
            step="0.01"
            placeholder="USD cap (optional)"
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            aria-label="Spending cap in USD"
          />
          <Button type="submit" disabled={!name.trim() || create.isPending}>
            {create.isPending ? 'Creating…' : 'Create key'}
          </Button>
        </form>
        {create.isError && <div className="mt-3"><ErrorState error={create.error} /></div>}

        {created && (
          <div className="mt-4 rounded-md border border-amber-300 bg-amber-50 p-3">
            <div className="text-sm font-medium text-amber-900">
              Copy the secret for “{created.name}” now. It will not be shown again.
            </div>
            <div className="mt-2 flex flex-col gap-2 sm:flex-row">
              <code className="flex-1 select-all break-all rounded bg-white px-2 py-1.5 font-mono text-xs ring-1 ring-amber-200">
                {created.key}
              </code>
              <CopyButton text={created.key} />
              <Button
                variant="secondary"
                onClick={() => {
                  storage.setPlaygroundKey(created.key)
                  navigate('/playground')
                }}
              >
                Use in playground
              </Button>
              <Button variant="ghost" onClick={() => setCreated(null)}>Done</Button>
            </div>
          </div>
        )}
      </Card>

      <Card title="API keys">
        {keys.isPending ? (
          <Spinner label="Loading keys…" />
        ) : keys.isError ? (
          <ErrorState error={keys.error} onRetry={() => keys.refetch()} />
        ) : keys.data.length === 0 ? (
          <EmptyState title="No API keys yet">Create one above to call the gateway.</EmptyState>
        ) : (
          <>
            {revoke.isError && <div className="mb-3"><ErrorState error={revoke.error} /></div>}
            <Table head={['Name', 'Key', 'Status', 'Limits', 'Spent', 'Created', 'Last used', '']}>
              {keys.data.map((k) => (
                <tr key={k.id} className={k.status === 'revoked' ? 'text-slate-400' : ''}>
                  <Td className="font-medium">{k.name}</Td>
                  <Td className="font-mono text-xs">{k.prefix}…</Td>
                  <Td>
                    {k.status === 'active' ? <Badge tone="green">active</Badge> : <Badge>revoked {relative(k.revoked_at)}</Badge>}
                  </Td>
                  <Td className="text-xs text-slate-600">
                    {k.rpm_limit ? `${k.rpm_limit}/min` : '—'}
                    {' · '}
                    {k.budget_usd ? `cap ${usd(k.budget_usd, 4)}` : 'no cap'}
                  </Td>
                  <Td className="tabular-nums">{usd(k.spent_usd, 6)}</Td>
                  <Td>{dateTime(k.created_at)}</Td>
                  <Td title={k.last_used_at ?? undefined}>{relative(k.last_used_at)}</Td>
                  <Td className="text-right">
                    {k.status === 'active' &&
                      (confirming === k.id ? (
                        <span className="inline-flex gap-2">
                          <Button variant="danger" disabled={revoke.isPending} onClick={() => revoke.mutate(k.id)}>
                            {revoke.isPending ? 'Revoking…' : 'Confirm revoke'}
                          </Button>
                          <Button variant="ghost" onClick={() => setConfirming(null)}>Cancel</Button>
                        </span>
                      ) : (
                        <Button variant="danger" onClick={() => setConfirming(k.id)}>Revoke</Button>
                      ))}
                  </Td>
                </tr>
              ))}
            </Table>
          </>
        )}
      </Card>
    </div>
  )
}
