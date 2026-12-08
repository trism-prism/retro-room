import { useState, type FormEvent } from 'react'
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import { api, ApiError } from '../api'
import { useAuth } from '../auth'
import { Mark } from '../Logo'
import type { User } from '../types'

export function AuthPage({ mode }: { mode: 'login' | 'signup' }) {
  const { user, setUser } = useAuth()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const next = params.get('next') ?? '/'
  const [form, setForm] = useState({ username: '', email: '', login: '', password: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [demoBusy, setDemoBusy] = useState(false)
  const [demoError, setDemoError] = useState<string | null>(null)
  const [demoRetro, setDemoRetro] = useState<string | null>(null)

  // Logged in (including just now): go on. A new demo goes straight to its live retro.
  if (user) return <Navigate to={demoRetro ?? (next.startsWith('/') ? next : '/')} replace />

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (busy) return // EDGE I1: one request in flight per form
    setBusy(true)
    setError(null)
    setFieldErrors({})
    try {
      const body =
        mode === 'signup'
          ? { username: form.username, email: form.email, password: form.password }
          : { login: form.login, password: form.password }
      const u = await api<User>(`/api/auth/${mode}`, { method: 'POST', body })
      setUser(u)
      navigate(next.startsWith('/') ? next : '/', { replace: true })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      if (err instanceof ApiError) setFieldErrors(err.fieldErrors)
    } finally {
      setBusy(false)
    }
  }

  async function tryDemo() {
    if (demoBusy) return
    setDemoBusy(true)
    setDemoError(null)
    try {
      const r = await api<User & { retro_id: string }>('/api/demo', { method: 'POST' })
      setDemoRetro(`/retro/${r.retro_id}`)
      setUser(r)
    } catch (err) {
      setDemoError(err instanceof Error ? err.message : String(err))
      setDemoBusy(false)
    }
  }

  const field = (name: keyof typeof form, label: string, type = 'text', extra: Record<string, unknown> = {}) => (
    <label className="field">
      <span>{label}</span>
      <input
        type={type}
        value={form[name]}
        onChange={(e) => setForm({ ...form, [name]: e.target.value })}
        aria-invalid={Boolean(fieldErrors[name])}
        required
        {...extra}
      />
      {fieldErrors[name] && <small className="error">{fieldErrors[name]}</small>}
    </label>
  )

  return (
    <main className="auth-page">
      <div>
      <div className="auth-intro">
        <Mark />
        <h1>Retros your team actually finishes</h1>
        <p className="muted">Write privately, group together, vote, and leave with action items. Live, for everyone on the call.</p>
        <div className="demo-cta">
          <button className="primary" onClick={() => void tryDemo()} disabled={demoBusy}>
            {demoBusy ? 'Setting up your retro…' : 'Try the demo'}
          </button>
          <span className="muted small">No signup. You get a private retro with two simulated teammates. It's deleted after a day.</span>
          {demoError && <span className="error small">{demoError}</span>}
        </div>
      </div>
      <form className="card auth-card" onSubmit={submit}>
        <h2>{mode === 'signup' ? 'Create an account' : 'Log in'}</h2>
        {mode === 'signup' ? (
          <>
            {field('username', 'Username', 'text', {
              minLength: 3,
              maxLength: 32,
              pattern: '[A-Za-z0-9_]+',
              title: '3–32 letters, digits or _',
              autoComplete: 'username',
            })}
            {field('email', 'Email', 'email', { maxLength: 254, autoComplete: 'email' })}
            {field('password', 'Password', 'password', { minLength: 8, maxLength: 128, autoComplete: 'new-password' })}
          </>
        ) : (
          <>
            {field('login', 'Username or email', 'text', { autoComplete: 'username' })}
            {field('password', 'Password', 'password', { autoComplete: 'current-password' })}
          </>
        )}
        {error && <p className="error">{error}</p>}
        <button type="submit" className="primary" disabled={busy}>
          {busy ? 'Please wait…' : mode === 'signup' ? 'Sign up' : 'Log in'}
        </button>
        <p className="muted">
          {mode === 'signup' ? (
            <>
              Have an account? <Link to={`/login?next=${encodeURIComponent(next)}`}>Log in</Link>
            </>
          ) : (
            <>
              New here? <Link to={`/signup?next=${encodeURIComponent(next)}`}>Create an account</Link>
            </>
          )}
        </p>
      </form>
      </div>
    </main>
  )
}
