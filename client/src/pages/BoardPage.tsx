import { useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { Link, Navigate, useLocation, useParams } from 'react-router-dom'
import { useAuth } from '../auth'
import { makeActions } from '../board/actions'
import { Columns } from '../board/Columns'
import { BoardContext, type BoardCtx } from '../board/context'
import { Discuss } from '../board/Discuss'
import { FacilitatorTools, Invite, PhaseBar, Presence, UndoControls, VoteBudget } from '../board/Header'
import { BoardStore, type Status } from '../board/store'
import { useAnnouncer } from '../board/useAnnouncer'

const PILL_TEXT: Record<Status, string> = {
  connecting: 'Connecting…',
  open: 'Live',
  reconnecting: 'Reconnecting…',
  denied: 'No access',
  logged_out: 'Logged out',
}

function StatusPill({ status }: { status: Status }) {
  return (
    <span className={`pill ${status}`} role="status" title="Connection status">
      {PILL_TEXT[status]}
    </span>
  )
}

const HINTS: Partial<Record<string, string>> = {
  write: 'Your notes are private until the facilitator starts Group.',
  group: 'Drag a note onto another to group them, or use Move. Drop on a column to take it out of a group.',
  vote: 'Votes stay hidden until Discuss.',
}

const STATUS_TEXT: Partial<Record<Status, string>> = {
  connecting: 'Connecting…',
  reconnecting: 'Reconnecting… Changes are paused until you’re back online.',
}

export function BoardPage() {
  const { id = '' } = useParams()
  const { setUser } = useAuth()
  const location = useLocation()
  const [store] = useState(() => new BoardStore(id))
  useEffect(() => {
    store.start()
    return () => store.stop()
  }, [store])
  const view = useSyncExternalStore(store.subscribe, store.getView)
  const actions = useMemo(() => makeActions(store), [store])
  const announcement = useAnnouncer(view.state, view)

  // Auto-dismiss notices.
  useEffect(() => {
    if (!view.notices.length) return
    const oldest = view.notices[0]!
    const t = setTimeout(() => store.dismiss(oldest.id), Math.max(0, oldest.at + 6000 - Date.now()))
    return () => clearTimeout(t)
  }, [view.notices, store])

  useEffect(() => {
    if (view.status === 'logged_out') setUser(null) // EDGE W10: session ended elsewhere
  }, [view.status, setUser])

  if (view.status === 'logged_out') return <Navigate to={`/login?next=${encodeURIComponent(location.pathname)}`} replace />
  if (view.status === 'denied')
    return (
      <main className="center">
        <p>This retro doesn't exist, or you haven't been invited to it.</p>
        <Link to="/">Back to your retros</Link>
      </main>
    )
  if (!view.state)
    return (
      <main className="center muted">
        {STATUS_TEXT[view.status] ?? 'Loading…'}
      </main>
    )

  const state = view.state
  const me = state.me.user_id
  const names = new Map(state.members.map((m) => [m.user_id, m.username]))
  const ctx: BoardCtx = {
    state,
    view,
    store,
    actions,
    me,
    isFacilitator: state.board.facilitator_id === me,
    online: view.status === 'open',
    memberName: (uid) => (uid ? (names.get(uid) ?? 'someone') : 'nobody'),
  }
  const phase = state.board.phase

  return (
    <BoardContext.Provider value={ctx}>
      <main className="board">
        {STATUS_TEXT[view.status] && <div className="banner warn">{STATUS_TEXT[view.status]}</div>}
        {phase === 'closed' && (
          <div className="banner">This retro is closed. It's read-only, but action items can still be ticked off.</div>
        )}
        <header className="board-header">
          <div className="board-meta">
            <div className="board-title">
              <h1>{state.board.title}</h1>
              <StatusPill status={view.status} />
            </div>
            <div className="row wrap">
              <Presence />
              <Invite />
            </div>
          </div>
          <PhaseBar />
          <div className="board-meta">
            <div className="row wrap">
              {phase === 'vote' && <VoteBudget />}
              {HINTS[phase] && <p className="hint">{HINTS[phase]}</p>}
            </div>
            <div className="row wrap">
              <FacilitatorTools />
              {phase !== 'closed' && <UndoControls />}
            </div>
          </div>
        </header>
        {phase === 'discuss' || phase === 'closed' ? <Discuss /> : <Columns />}
      </main>
      <div className="visually-hidden" aria-live="polite">
        {announcement}
      </div>
      <div className="toasts" role="status" aria-live="polite">
        {view.notices.map((n) => (
          <div key={n.id} className={`toast ${n.code}`}>
            <span>{n.text}</span>
            <button className="icon" onClick={() => store.dismiss(n.id)} aria-label="Dismiss">
              ×
            </button>
          </div>
        ))}
      </div>
    </BoardContext.Provider>
  )
}
