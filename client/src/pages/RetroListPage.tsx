import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, ApiError } from '../api'
import { PHASE_LABELS, type ColumnColor, type ColumnDef, type RetroSummary, type Template } from '../types'
import { uuid } from '../uuid'

const PALETTE: ColumnColor[] = ['green', 'orange', 'purple', 'blue', 'red', 'teal']
const CUSTOM = 'custom'

/** A column key from its label: lowercase, [a-z0-9_], unique within the template (EDGE X4). */
function keysFor(labels: string[]): ColumnDef[] {
  const seen = new Set<string>()
  return labels.map((label, i) => {
    const base = label.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 20) || 'col'
    let key = base
    for (let n = 2; seen.has(key); n++) key = `${base}_${n}`
    seen.add(key)
    return { key, label: label.trim(), color: PALETTE[i % PALETTE.length]! }
  })
}

function Preview({ columns }: { columns: ColumnDef[] }) {
  return (
    <div className="template-preview" aria-label="Columns">
      {columns.map((c) => (
        <span key={c.key} style={{ '--col': `var(--col-${c.color})` } as React.CSSProperties}>
          {c.label}
        </span>
      ))}
    </div>
  )
}

const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })
/** "5 minutes ago", "yesterday": the exact time is in the tooltip. */
function ago(iso: string): string {
  const s = (Date.parse(iso) - Date.now()) / 1000
  const units: [Intl.RelativeTimeFormatUnit, number][] = [['year', 31536000], ['month', 2592000], ['week', 604800], ['day', 86400], ['hour', 3600], ['minute', 60]]
  for (const [unit, size] of units) if (Math.abs(s) >= size) return rtf.format(Math.round(s / size), unit)
  return 'just now'
}

const STEPS: { title: string; text: string; color: string }[] = [
  { title: 'Write', text: 'Everyone adds notes. Nobody sees anyone else’s yet.', color: 'blue' },
  { title: 'Group', text: 'Notes are revealed. Drag similar ones together.', color: 'orange' },
  { title: 'Vote', text: 'Each person spends a few votes on what matters most.', color: 'purple' },
  { title: 'Discuss', text: 'Talk through the top items and agree on actions.', color: 'green' },
]

function Onboarding() {
  return (
    <section className="onboarding" aria-labelledby="how">
      <h2 id="how">How a retro works</h2>
      <ol>
        {STEPS.map((s, i) => (
          <li key={s.title} style={{ '--step-color': `var(--col-${s.color})` } as React.CSSProperties}>
            <strong>
              {i + 1}. {s.title}
            </strong>
            <span className="muted">{s.text}</span>
          </li>
        ))}
      </ol>
      <p className="muted small">Create one above, then invite your team from the board.</p>
    </section>
  )
}

export function RetroListPage() {
  const navigate = useNavigate()
  const [retros, setRetros] = useState<RetroSummary[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [title, setTitle] = useState('')
  const [busy, setBusy] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)
  // EDGE I2: one id per create attempt, reused if the user retries after a timeout/error.
  const pendingId = useRef<string | null>(null)
  const [templates, setTemplates] = useState<Template[]>([])
  const [templateId, setTemplateId] = useState('')
  const [custom, setCustom] = useState<string[]>(['Went well', 'To improve', 'Ideas'])
  const [saveAs, setSaveAs] = useState('')
  const [carryFrom, setCarryFrom] = useState('')
  useEffect(() => {
    api<Template[]>('/api/templates')
      .then((t) => {
        setTemplates(t)
        setTemplateId((cur) => cur || t[0]?.id || '')
      })
      .catch(() => setTemplates([])) // the default template still applies server-side
  }, [])
  const customColumns = keysFor(custom.filter((l) => l.trim()))
  const chosen = templateId === CUSTOM ? customColumns : templates.find((t) => t.id === templateId)?.columns ?? []
  const carrySource = retros?.find((r) => r.id === carryFrom)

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
      const body: Record<string, unknown> = { id: pendingId.current, title }
      if (templateId === CUSTOM) {
        body.columns = customColumns
        if (saveAs.trim()) {
          const t = await api<Template>('/api/templates', {
            method: 'POST',
            body: { id: uuid(), name: saveAs.trim(), columns: customColumns },
          })
          setTemplates((all) => [...all, t])
        }
      } else if (templateId) body.template_id = templateId
      if (carryFrom) body.carry_from = carryFrom
      const retro = await api<RetroSummary>('/api/retros', { method: 'POST', body })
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
      <div className="page-head">
        <h1>Your retros</h1>
      </div>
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
            autoFocus={retros?.length === 0}
            maxLength={120}
            required
            aria-label="Retro title"
          />
          <button className="primary" disabled={busy || !title.trim() || (templateId === CUSTOM && !customColumns.length)}>
            {busy ? 'Creating…' : 'Create'}
          </button>
        </form>
        <div className="create-options">
          <label>
            Template
            <select
              value={templateId}
              onChange={(e) => {
                setTemplateId(e.target.value)
                pendingId.current = null
              }}
            >
              {templates.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                  {t.builtin ? '' : ' (yours)'}
                </option>
              ))}
              <option value={CUSTOM}>Custom columns…</option>
            </select>
          </label>
          {templateId === CUSTOM && (
            <div className="create-options">
              {custom.map((label, i) => (
                <span className="row" key={i}>
                  <input
                    value={label}
                    maxLength={40}
                    aria-label={`Column ${i + 1}`}
                    onChange={(e) => setCustom(custom.map((l, j) => (j === i ? e.target.value : l)))}
                  />
                  <button
                    type="button"
                    className="small"
                    disabled={custom.length <= 1}
                    onClick={() => setCustom(custom.filter((_, j) => j !== i))}
                    aria-label={`Remove column ${i + 1}`}
                  >
                    ×
                  </button>
                </span>
              ))}
              {custom.length < 6 && (
                <button type="button" className="small" onClick={() => setCustom([...custom, ''])}>
                  + Column
                </button>
              )}
              <label>
                Save as a template (optional)
                <input value={saveAs} maxLength={60} placeholder="Template name" onChange={(e) => setSaveAs(e.target.value)} />
              </label>
            </div>
          )}
          {chosen.length > 0 && <Preview columns={chosen} />}
          <label>
            Carry over unfinished action items from
            <select value={carryFrom} onChange={(e) => setCarryFrom(e.target.value)}>
              <option value="">Nothing (start fresh)</option>
              {(retros ?? []).map((r) => (
                <option key={r.id} value={r.id}>
                  {r.title}
                </option>
              ))}
            </select>
          </label>
          {carrySource && (
            <p className="muted small">
              Its {carrySource.member_count} member{carrySource.member_count === 1 ? '' : 's'} will be added too, so
              every action item keeps its owner.
            </p>
          )}
        </div>
        {createError && <p className="error">{createError}</p>}
      </section>

      <section aria-label="Your retros">
        {loadError ? (
          <div className="card">
            <p className="error">{loadError}</p>
            <button onClick={load}>Retry</button>
          </div>
        ) : retros === null ? (
          <p className="muted">Loading…</p>
        ) : retros.length === 0 ? (
          <Onboarding />
        ) : (
          <ul className="retro-list">
            {retros.map((r) => (
              <li key={r.id}>
                <Link to={`/retro/${r.id}`} className="card retro-item">
                  <span className="retro-title">{r.title}</span>
                  <span className={`badge phase-${r.phase}`}>{PHASE_LABELS[r.phase]}</span>
                  <span className="muted small">
                    {r.member_count} member{r.member_count === 1 ? '' : 's'} · active{' '}
                    <time dateTime={r.updated_at} title={new Date(r.updated_at).toLocaleString()}>
                      {ago(r.updated_at)}
                    </time>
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
