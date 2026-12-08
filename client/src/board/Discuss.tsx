import { useState, type FormEvent } from 'react'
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
  const label = (key: string) => state.board.columns.find((c) => c.key === key)?.label ?? key

  return (
    <div className="discuss">
      <section className="ranked">
        <h3>Top items</h3>
        {items.length === 0 && <div className="empty-state">No notes were added in this retro.</div>}
        <ol>
          {items.map(({ it, id, votes }) => (
            <li key={id} className="card ranked-item">
              <span className="votes" title="Total votes">
                {votes}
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
        aria-label="Done"
        onChange={(e) => actions.updateAction(item.id, { done: e.target.checked })}
      />
      {editable ? (
        <input
          className="action-text"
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
    <section className="actions card">
      <h3>Action items</h3>
      {items.length === 0 && (
        <div className="empty-state">
          <span>No action items yet.</span>
          {state.board.phase === 'discuss' && <span>Add one below for each thing the team will actually do.</span>}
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
