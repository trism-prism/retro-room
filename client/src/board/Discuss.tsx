import { useEffect, useState, type FormEvent } from 'react'
import type { ActionItem } from '../types'
import { topLevelItems } from './Columns'
import { useBoard } from './context'
import { useRolledBack } from './useRolledBack'

export function Discuss() {
  const { state } = useBoard()
  const totals = state.voteTotals ?? {}
  // Sorted by total votes; ties broken by creation order (PRD §4.1.11).
  const items = topLevelItems(Object.values(state.notes), Object.values(state.groups))
    .map((it) => {
      const id = it.kind === 'note' ? it.note.id : it.group.id
      return { it, id, votes: totals[id] ?? 0 }
    })
    .sort((a, b) => b.votes - a.votes) // stable sort keeps creation order for ties
  const column = (key: string) => state.board.columns.find((c) => c.key === key)
  const label = (key: string) => column(key)?.label ?? key
  const colorOf = (key: string) =>
    ({ '--col': `var(--col-${column(key)?.color ?? 'blue'})` }) as React.CSSProperties
  const [focus, setFocus] = useState(false)
  const [at, setAt] = useState(0)
  const current = items[Math.min(at, items.length - 1)]

  // Focus view: ←/→ step through items (not while typing).
  useEffect(() => {
    if (!focus) return
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null
      if (t && ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName)) return
      if (e.key === 'ArrowRight') setAt((i) => Math.min(i + 1, items.length - 1))
      if (e.key === 'ArrowLeft') setAt((i) => Math.max(i - 1, 0))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [focus, items.length])

  return (
    <div className="discuss">
      <section className="ranked" aria-labelledby="top-items">
        <div className="section-head">
          <h2 id="top-items" className="h3">
            Top items
          </h2>
          {items.length > 0 && (
            <button className="small" aria-pressed={focus} onClick={() => setFocus(!focus)}>
              {focus ? 'Show all' : 'Focus'}
            </button>
          )}
        </div>
        {items.length === 0 && <div className="empty-state">No notes were added in this retro.</div>}
        {focus && current ? (
          <div className="card focus" style={colorOf(current.it.kind === 'note' ? current.it.note.column_key : current.it.group.column_key)}>
            <span className="focus-rank">
              {Math.min(at, items.length - 1) + 1} of {items.length} · {current.votes} vote{current.votes === 1 ? '' : 's'} ·{' '}
              {label(current.it.kind === 'note' ? current.it.note.column_key : current.it.group.column_key)}
            </span>
            <p className="focus-text" aria-live="polite">
              {current.it.kind === 'note' ? current.it.note.text : current.it.group.title}
            </p>
            {current.it.kind === 'group' && (
              <ul>
                {current.it.notes.map((n) => (
                  <li key={n.id}>{n.text}</li>
                ))}
              </ul>
            )}
            <div className="focus-nav">
              <button disabled={at === 0} onClick={() => setAt(at - 1)}>
                Previous
              </button>
              <span className="muted small">
                <span className="kbd">←</span> <span className="kbd">→</span> to step through
              </span>
              <button className="primary" disabled={at >= items.length - 1} onClick={() => setAt(at + 1)}>
                Next
              </button>
            </div>
          </div>
        ) : (
        <ol>
          {items.map(({ it, id, votes }) => (
            <li key={id} className="card ranked-item" style={colorOf(it.kind === 'note' ? it.note.column_key : it.group.column_key)}>
              <span className="votes">
                {votes}
                <small>vote{votes === 1 ? '' : 's'}</small>
              </span>
              <div>
                <small className="muted">{label(it.kind === 'note' ? it.note.column_key : it.group.column_key)}</small>
                {it.kind === 'note' ? (
                  <p>{it.note.text}</p>
                ) : (
                  <>
                    <strong>{it.group.title}</strong>
                    <ul className="group-notes">
                      {it.notes.map((n) => (
                        <li key={n.id}>{n.text}</li>
                      ))}
                    </ul>
                  </>
                )}
              </div>
            </li>
          ))}
        </ol>
        )}
      </section>
      <ActionItems />
    </div>
  )
}

function ActionRow({ item }: { item: ActionItem }) {
  const { state, actions, online } = useBoard()
  const [text, setText] = useState<string | null>(null)
  const rolledBack = useRolledBack(item.id)
  const editable = online && state.board.phase === 'discuss'
  // A closed retro stays read-only except for ticking action items off (PRD §4.1.13).
  const canTick = online && (state.board.phase === 'discuss' || state.board.phase === 'closed')

  function commit() {
    const t = (text ?? '').trim()
    setText(null)
    if (t && t !== item.text) actions.updateAction(item.id, { text: t })
  }

  return (
    <li className={`action-item ${item.done ? 'done' : ''} ${rolledBack ? 'rolled-back' : ''}`}>
      <input
        type="checkbox"
        checked={item.done}
        disabled={!canTick}
        aria-label={`Done: ${item.text}`}
        onChange={(e) => actions.updateAction(item.id, { done: e.target.checked })}
      />
      {editable ? (
        <input
          className="action-text"
          aria-label="Action item"
          value={text ?? item.text}
          maxLength={280}
          onChange={(e) => setText(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
        />
      ) : (
        <span className="action-text">{item.text}</span>
      )}
      {item.carried_from_title && (
        <span className="carried" title="Carried over: not done in the earlier retro">
          from {item.carried_from_title}
        </span>
      )}
      <select
        className="action-owner"
        value={item.owner_id ?? ''}
        disabled={!editable}
        aria-label="Owner"
        onChange={(e) => actions.updateAction(item.id, { owner_id: e.target.value || null })}
      >
        <option value="">No owner</option>
        {state.members.map((m) => (
          <option key={m.user_id} value={m.user_id}>
            {m.username}
          </option>
        ))}
      </select>
    </li>
  )
}

function ActionItems() {
  const { state, actions, online, me } = useBoard()
  const [text, setText] = useState('')
  const [owner, setOwner] = useState('')
  const items = Object.values(state.actionItems).sort((a, b) => a.created_at.localeCompare(b.created_at))
  const canAdd = online && state.board.phase === 'discuss'

  function submit(e: FormEvent) {
    e.preventDefault()
    const t = text.trim()
    if (!t) return
    if (actions.createAction(t, owner || null, me)) {
      setText('')
      setOwner('')
    }
  }

  return (
    <section className="actions card" aria-labelledby="action-items">
      <h2 id="action-items" className="h3 section-head">
        Action items
      </h2>
      {items.length === 0 && (
        <div className="empty-state">
          <span>No action items yet.</span>
          {state.board.phase === 'discuss' && <span>Add one for each thing the team will do.</span>}
        </div>
      )}
      <ul>
        {items.map((a) => (
          <ActionRow key={a.id} item={a} />
        ))}
      </ul>
      {canAdd && (
        <form className="row" onSubmit={submit}>
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="New action item"
            maxLength={280}
            aria-label="New action item"
          />
          <select value={owner} onChange={(e) => setOwner(e.target.value)} aria-label="Owner">
            <option value="">No owner</option>
            {state.members.map((m) => (
              <option key={m.user_id} value={m.user_id}>
                {m.username}
              </option>
            ))}
          </select>
          <button className="primary" disabled={!text.trim()}>
            Add
          </button>
        </form>
      )}
    </section>
  )
}
