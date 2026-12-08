import { useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../api'
import { PHASE_LABELS, PHASES, type Phase } from '../types'
import { remainingVotes } from './Columns'
import { useBoard, userColor } from './context'
import { remainingMs, timerLabel } from './time'

export function PhaseBar() {
  const { state, actions, isFacilitator, online } = useBoard()
  const phase = state.board.phase
  const i = PHASES.indexOf(phase)
  const next = PHASES[i + 1]
  const prev = i > 0 && phase !== 'closed' ? PHASES[i - 1] : undefined

  function go(to: Phase) {
    if (to === 'closed' && !confirm('Close this retro? It becomes read-only (action items can still be ticked off).')) return
    actions.setPhase(to)
  }

  return (
    <div className="phase-bar">
      <ol className="stepper">
        {PHASES.map((p, j) => (
          <li key={p} className={j === i ? 'current' : j < i ? 'done' : ''}>
            {PHASE_LABELS[p]}
          </li>
        ))}
      </ol>
      {isFacilitator && (
        <span className="row">
          {prev && (
            <button disabled={!online} onClick={() => go(prev)}>
              ← Back to {PHASE_LABELS[prev]}
            </button>
          )}
          {next && (
            <button className="primary" disabled={!online} onClick={() => go(next)}>
              {next === 'closed' ? 'Close retro' : `Next: ${PHASE_LABELS[next]} →`}
            </button>
          )}
        </span>
      )}
    </div>
  )
}

export function Timer() {
  const { state, view, actions, isFacilitator, online } = useBoard()
  const [minutes, setMinutes] = useState(5)
  const [, tick] = useState(0)
  const endsAt = state.board.timer_ends_at
  useEffect(() => {
    if (!endsAt) return
    const t = setInterval(() => tick((n) => n + 1), 250)
    return () => clearInterval(t)
  }, [endsAt])
  // EDGE T1: remaining time uses the server clock (local clock + measured offset), never the local clock alone.
  const remaining = remainingMs(endsAt, Date.now(), view.offsetMs)
  const closed = state.board.phase === 'closed'

  return (
    <div className="timer">
      {remaining === null ? (
        <span className="muted">{timerLabel(remaining)}</span>
      ) : (
        // EDGE T3: purely visual at zero. The phase doesn't change and no op is sent.
        <span className={`time ${remaining <= 0 ? 'up' : remaining < 30_000 ? 'low' : ''}`}>{timerLabel(remaining)}</span>
      )}
      {isFacilitator && !closed && (
        <span className="row">
          <input
            type="number"
            min={1}
            max={30}
            value={minutes}
            onChange={(e) => setMinutes(Number(e.target.value))}
            aria-label="Timer minutes"
            className="narrow"
          />
          <button disabled={!online || minutes < 1 || minutes > 30} onClick={() => actions.timerStart(minutes)}>
            Start
          </button>
          <button disabled={!online || !endsAt} onClick={() => actions.timerExtend()}>
            +1 min
          </button>
          <button disabled={!online || !endsAt} onClick={() => actions.timerCancel()}>
            Cancel
          </button>
        </span>
      )}
    </div>
  )
}

export function Presence() {
  const { state, view } = useBoard()
  const online = new Map(view.presence.map((p) => [p.user_id, p.tabs]))
  return (
    <ul className="presence" aria-label="Members">
      {state.members.map((m) => {
        const tabs = online.get(m.user_id)
        return (
          <li key={m.user_id} className={tabs ? 'online' : 'offline'} title={tabs ? `${tabs} tab(s) open` : 'offline'}>
            <span className="avatar" style={{ background: userColor(m.user_id) }}>
              {m.username.slice(0, 1).toUpperCase()}
            </span>
            {m.username}
            {m.user_id === state.board.facilitator_id && <span className="badge">facilitator</span>}
            {tabs && tabs > 1 ? <span className="muted small">×{tabs}</span> : null}
          </li>
        )
      })}
    </ul>
  )
}

export function Invite() {
  const { state } = useBoard()
  const [identifier, setIdentifier] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (busy) return // EDGE I1
    setBusy(true)
    setMsg(null)
    try {
      const r = await api<{ user: { username: string }; added: boolean }>(`/api/retros/${state.board.id}/invites`, {
        method: 'POST',
        body: { identifier },
      })
      setMsg({ ok: true, text: r.added ? `Invited @${r.user.username}` : `@${r.user.username} is already a member` })
      setIdentifier('')
    } catch (err) {
      const text = err instanceof ApiError && err.fieldErrors.identifier ? err.fieldErrors.identifier : (err as Error).message
      setMsg({ ok: false, text })
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="invite row" onSubmit={submit}>
      <input
        value={identifier}
        onChange={(e) => setIdentifier(e.target.value)}
        placeholder="Invite by username or email"
        maxLength={254}
        aria-label="Invite by username or email"
      />
      <button disabled={busy || !identifier.trim()}>{busy ? 'Inviting…' : 'Invite'}</button>
      {msg && <small className={msg.ok ? 'muted' : 'error'}>{msg.text}</small>}
    </form>
  )
}

export function FacilitatorTools() {
  const { state, actions, isFacilitator, online, me } = useBoard()
  const [budget, setBudget] = useState(state.board.vote_budget)
  const [handoff, setHandoff] = useState('')
  useEffect(() => setBudget(state.board.vote_budget), [state.board.vote_budget])
  const phase = state.board.phase
  const others = state.members.filter((m) => m.user_id !== me)

  return (
    <div className="tools row">
      {phase === 'vote' && (
        <span className="badge strong">
          {remainingVotes(state.board.vote_budget, state.myVotes)} of {state.board.vote_budget} votes left
        </span>
      )}
      {(phase === 'write' || phase === 'group') && (
        <span className="row">
          <label className="muted small" htmlFor="budget">
            Votes each
          </label>
          {isFacilitator ? (
            <>
              <input
                id="budget"
                type="number"
                min={1}
                max={10}
                value={budget}
                className="narrow"
                onChange={(e) => setBudget(Number(e.target.value))}
              />
              <button
                disabled={!online || budget === state.board.vote_budget || budget < 1 || budget > 10}
                onClick={() => actions.setBudget(budget)}
              >
                Set
              </button>
            </>
          ) : (
            <strong id="budget">{state.board.vote_budget}</strong>
          )}
        </span>
      )}
      {isFacilitator && others.length > 0 && phase !== 'closed' && (
        <span className="row">
          <select value={handoff} onChange={(e) => setHandoff(e.target.value)} aria-label="Hand facilitator role to">
            <option value="">Hand off facilitator to…</option>
            {others.map((m) => (
              <option key={m.user_id} value={m.user_id}>
                {m.username}
              </option>
            ))}
          </select>
          <button
            disabled={!online || !handoff}
            onClick={() => {
              actions.setFacilitator(handoff)
              setHandoff('')
            }}
          >
            Hand off
          </button>
        </span>
      )}
    </div>
  )
}

/** Undo/redo of my own changes (EDGE U1-U7). Ctrl/Cmd+Z, Shift+Ctrl/Cmd+Z or Ctrl+Y; text fields keep their
 * native undo. Enabled from the server-reported depth, since the server decides what can still be undone. */
export function UndoControls() {
  const { actions, online, view } = useBoard()
  const { undo, redo } = view.undo

  useEffect(() => {
    if (!online) return
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey) return
      const key = e.key.toLowerCase()
      const isRedo = (key === 'z' && e.shiftKey) || (key === 'y' && !e.shiftKey)
      const isUndo = key === 'z' && !e.shiftKey
      if (!isUndo && !isRedo) return
      const t = e.target as HTMLElement | null
      if (t && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName))) return
      e.preventDefault()
      if (isUndo && undo > 0) actions.undo()
      if (isRedo && redo > 0) actions.redo()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [online, undo, redo, actions])

  return (
    <span className="row undo-controls">
      <button
        className="small"
        disabled={!online || undo === 0}
        onClick={() => actions.undo()}
        title="Undo your last change (Ctrl+Z)"
        aria-label="Undo"
      >
        ↶ Undo
      </button>
      <button
        className="small"
        disabled={!online || redo === 0}
        onClick={() => actions.redo()}
        title="Redo (Ctrl+Shift+Z)"
        aria-label="Redo"
      >
        ↷ Redo
      </button>
    </span>
  )
}
