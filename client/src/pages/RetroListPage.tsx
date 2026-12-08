import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, ApiError } from '../api'
import { PHASE_LABELS, type RetroSummary } from '../types'
import { uuid } from '../uuid'

export function RetroListPage() {
  const navigate = useNavigate()
  const [retros, setRetros] = useState<RetroSummary[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [title, setTitle] = useState('')
  const [busy, setBusy] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)
  // EDGE I2: one id per create attempt, reused if the user retries after a timeout/error.
  const pendingId = useRef<string | null>(null)

  const load = useCallback(() => {
    setLoadError(null)
    api<RetroSummary[]>('/api/retros')
      .then(setRetros)
      .catch((e: unknown) => setLoadError(e instanceof Error ? e.message : String(e)))
  }, [])
  useEffect(load, [load])

  async function create(e: FormEvent) {
    e.preventDefault()
    if (busy) return // EDGE I1
    setBusy(true)
    setCreateError(null)
    pendingId.current ??= uuid()
    try {
      const retro = await api<RetroSummary>('/api/retros', {
        method: 'POST',
        body: { id: pendingId.current, title },
      })
      pendingId.current = null
      navigate(`/retro/${retro.id}`)
    } catch (err) {
      setCreateError(
        err instanceof ApiError && err.fieldErrors.title ? err.fieldErrors.title : err instanceof Error ? err.message : String(err),
      )
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="page">
      <section className="card">
        <h2>New retro</h2>
        <form className="row" onSubmit={create}>
          <input
            value={title}
            onChange={(e) => {
              setTitle(e.target.value)
              pendingId.current = null
            }}
            placeholder="Sprint 42 retro"
            maxLength={120}
            required
            aria-label="Retro title"
          />
          <button className="primary" disabled={busy || !title.trim()}>
            {busy ? 'Creating…' : 'Create'}
          </button>
        </form>
        {createError && <p className="error">{createError}</p>}
      </section>

      <section>
        <h2>Your retros</h2>
        {loadError ? (
          <div className="card">
            <p className="error">{loadError}</p>
            <button onClick={load}>Retry</button>
          </div>
        ) : retros === null ? (
          <p className="muted">Loading…</p>
        ) : retros.length === 0 ? (
          <p className="muted empty">No retros yet. Create one above, or ask a teammate to invite you.</p>
        ) : (
          <ul className="retro-list">
            {retros.map((r) => (
              <li key={r.id}>
                <Link to={`/retro/${r.id}`} className="card retro-item">
                  <span className="retro-title">{r.title}</span>
                  <span className={`badge phase-${r.phase}`}>{PHASE_LABELS[r.phase]}</span>
                  <span className="muted small">
                    {r.member_count} member{r.member_count === 1 ? '' : 's'} · active{' '}
                    {new Date(r.updated_at).toLocaleString()}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  )
}
