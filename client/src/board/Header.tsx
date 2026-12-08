import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { api, ApiError } from '../api'
import { useAuth } from '../auth'
import { PHASE_LABELS, PHASES, type Phase } from '../types'
import { remainingVotes } from './Columns'
import { useBoard, userColor } from './context'
import { remainingMs, timerLabel } from './time'

/** A modal confirmation for things that can't be taken back. Native <dialog>: focus trap and Escape for free. */
export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel,
  onConfirm,
  onCancel,
}: {
  open: boolean
  title: string
  children: ReactNode
  confirmLabel: string
  onConfirm: () => void
  onCancel: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) d.showModal()
    if (!open && d.open) d.close()
  }, [open])
  return (
    <dialog ref={ref} className="confirm" aria-labelledby="confirm-title" onClose={onCancel}>
      <h2 id="confirm-title">{title}</h2>
      <div className="muted">{children}</div>
      <div className="row">
        <button onClick={onCancel} autoFocus>
          Cancel
        </button>
        <button className="primary" onClick={onConfirm}>
          {confirmLabel}
        </button>
      </div>
    </dialog>
  )
}

export function PhaseBar() {
  const { state, actions, isFacilitator, online } = useBoard()
  const [confirming, setConfirming] = useState(false)
  const phase = state.board.phase
  const i = PHASES.indexOf(phase)
  const next = PHASES[i + 1]
  const prev = i > 0 && phase !== 'closed' ? PHASES[i - 1] : undefined

  function go(to: Phase) {
    if (to === 'closed') setConfirming(true)
    else actions.setPhase(to)
  }

  return (
    <div className="phase-bar">
      <ol className="stepper" aria-label="Retro phases">
        {PHASES.map((p, j) => (
          <li key={p} className={j === i ? 'current' : j < i ? 'done' : ''} aria-current={j === i ? 'step' : undefined}>
            <span className="step-num" aria-hidden>
              {j < i ? '✓' : j + 1}
            </span>
            <span className="step-label">{PHASE_LABELS[p]}</span>
          </li>
        ))}
      </ol>
      <Timer />
      {isFacilitator && (
        <span className="phase-actions">
          {prev && (
            <button className="ghost" disabled={!online} onClick={() => go(prev)}>
              Back to {PHASE_LABELS[prev]}
            </button>
          )}
          {next && (
            <button className="primary" disabled={!online} onClick={() => go(next)}>
              {next === 'closed' ? 'Close retro' : `Start ${PHASE_LABELS[next]}`}
            </button>
          )}
        </span>
      )}
      <ConfirmDialog
        open={confirming}
        title="Close this retro?"
        confirmLabel="Close retro"
        onCancel={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false)
          actions.setPhase('closed')
        }}
      >
        Notes and votes become read-only for everyone. Action items can still be ticked off.
      </ConfirmDialog>
    </div>
  )
}

/** Votes left as dots: filled = still to spend. */
export function VoteBudget() {
  const { state } = useBoard()
  const budget = state.board.vote_budget
  const left = remainingVotes(budget, state.myVotes)
  return (
    <span className="budget" role="status">
      <span className="budget-dots" aria-hidden>
        {Array.from({ length: budget }, (_, k) => (
          <i key={k} className={k < left ? 'left' : ''} />
        ))}
      </span>
      {left === 0 ? 'All votes used' : `${left} of ${budget} votes left`}
    </span>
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
        !isFacilitator && <span className="muted small">{timerLabel(remaining)}</span>
      ) : (
        // EDGE T3: purely visual at zero. The phase doesn't change and no op is sent.
        <span
          className={`time ${remaining <= 0 ? 'up' : remaining < 30_000 ? 'low' : ''}`}
          role="timer"
          aria-label={remaining <= 0 ? "Time's up" : `Time left ${timerLabel(remaining)}`}
        >
          {remaining <= 0 ? "Time's up" : timerLabel(remaining)}
        </span>
      )}
      {isFacilitator && !closed && !endsAt && (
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
          <button className="small" disabled={!online || minutes < 1 || minutes > 30} onClick={() => actions.timerStart(minutes)}>
            Start timer
          </button>
        </span>
      )}
      {isFacilitator && !closed && endsAt && (
        <span className="row">
          <button className="small" disabled={!online} onClick={() => actions.timerExtend()}>
            +1 min
          </button>
          <button className="small ghost" disabled={!online} onClick={() => actions.timerCancel()}>
            Stop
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
          <li key={m.user_id} className={tabs ? 'online' : 'offline'} title={tabs ? 'Here now' : 'Not here'}>
            <span className="avatar" style={{ background: userColor(m.user_id) }}>
              {m.username.slice(0, 1).toUpperCase()}
            </span>
            {m.username}
            {m.user_id === state.board.facilitator_id && <span className="badge">facilitator</span>}
            {tabs && tabs > 1 ? <span className="muted small">{tabs} tabs</span> : null}
            <span className="visually-hidden">{tabs ? ', here now' : ', not here'}</span>
          </li>
        )
      })}
    </ul>
  )
}

export function Invite() {
  const { state } = useBoard()
  const { user } = useAuth()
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

  if (user?.guest) return null // demo retros are closed: the server refuses invites from guests (EDGE D3)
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
  const { user } = useAuth()
  const [budget, setBudget] = useState(state.board.vote_budget)
  const [handoff, setHandoff] = useState('')
  useEffect(() => setBudget(state.board.vote_budget), [state.board.vote_budget])
  const phase = state.board.phase
  const others = state.members.filter((m) => m.user_id !== me)

  return (
    <div className="tools row">
      {(phase === 'write' || phase === 'group') && (isFacilitator || phase === 'group') && (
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
                className="small"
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
      {/* A demo guest's teammates are simulated and never advance the phase, so handing off would strand them. */}
      {isFacilitator && others.length > 0 && phase !== 'closed' && !user?.guest && (
        <span className="row">
          <select value={handoff} onChange={(e) => setHandoff(e.target.value)} aria-label="Hand facilitator role to">
            <option value="">Make someone else facilitator…</option>
            {others.map((m) => (
              <option key={m.user_id} value={m.user_id}>
                {m.username}
              </option>
            ))}
          </select>
          <button
            className="small"
            disabled={!online || !handoff}
            onClick={() => {
              actions.setFacilitator(handoff)
              setHandoff('')
            }}
          >
            Hand over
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
