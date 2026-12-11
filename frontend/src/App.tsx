import { useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { NavLink, Navigate, Route, Routes } from 'react-router-dom'
import { Button, Card, ErrorState, Input, Label } from './components/ui'
import { API_URL, request, storage } from './lib/api'
import KeysPage from './pages/Keys'
import PlaygroundPage from './pages/Playground'
import UsagePage from './pages/Usage'

export default function App() {
  const [token, setToken] = useState(storage.adminToken())
  const qc = useQueryClient()

  if (!token) return <Login onLogin={setToken} />

  const logout = () => {
    storage.setAdminToken(null)
    qc.clear()
    setToken(null)
  }

  const link = ({ isActive }: { isActive: boolean }) =>
    `rounded-md px-3 py-1.5 text-sm font-medium ${isActive ? 'bg-indigo-50 text-indigo-700' : 'text-slate-600 hover:bg-slate-100'}`

  return (
    <div className="min-h-screen">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center gap-6 px-4 py-3">
          <div className="text-sm font-semibold">LLM Gateway</div>
          <nav className="flex gap-1">
            <NavLink to="/keys" className={link}>API keys</NavLink>
            <NavLink to="/playground" className={link}>Playground</NavLink>
            <NavLink to="/usage" className={link}>Usage</NavLink>
          </nav>
          <div className="ml-auto flex items-center gap-3 text-xs text-slate-500">
            <span className="hidden sm:inline">{API_URL}</span>
            <Button variant="ghost" onClick={logout}>Sign out</Button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-6">
        <Routes>
          <Route path="/keys" element={<KeysPage />} />
          <Route path="/playground" element={<PlaygroundPage />} />
          <Route path="/usage" element={<UsagePage />} />
          <Route path="*" element={<Navigate to="/usage" replace />} />
        </Routes>
      </main>
    </div>
  )
}

function Login({ onLogin }: { onLogin: (t: string) => void }) {
  const [value, setValue] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await request('/admin/keys', { token: value.trim() }) // checks the token
      storage.setAdminToken(value.trim())
      onLogin(value.trim())
    } catch (err) {
      setError(err)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center px-4">
      <Card title="LLM Gateway console" className="w-full max-w-md">
        <form onSubmit={submit} className="space-y-3">
          <label className="block">
            <Label>Admin token</Label>
            <Input type="password" value={value} onChange={(e) => setValue(e.target.value)} autoFocus
              placeholder="gwadm-… or ADMIN_TOKEN from .env" />
          </label>
          <p className="text-xs text-slate-500">
            The seed script prints an admin token in the api logs on first start
            (<code>docker compose logs api</code>). It is kept in this browser only.
          </p>
          {error != null && <ErrorState error={error} />}
          <Button type="submit" disabled={!value.trim() || busy} className="w-full">
            {busy ? 'Checking…' : 'Sign in'}
          </Button>
        </form>
      </Card>
    </div>
  )
}
