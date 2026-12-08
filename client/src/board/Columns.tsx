import { useEffect, useState, type FormEvent, type KeyboardEvent } from 'react'
import type { ColumnKey, Group, Note } from '../types'
import type { DropTarget } from './actions'
import { useBoard, userColor } from './context'
import { useNoteDrag, type DragState } from './useNoteDrag'
import { useRolledBack } from './useRolledBack'

export function remainingVotes(budget: number, myVotes: Record<string, number>): number {
  return budget - Object.values(myVotes).reduce((a, b) => a + b, 0)
}

export function VoteControls({ targetId }: { targetId: string }) {
  const { state, actions, online } = useBoard()
  const mine = state.myVotes[targetId] ?? 0
  const left = remainingVotes(state.board.vote_budget, state.myVotes)
  return (
    <span className="vote-controls" aria-label="Your votes">
      <button className="icon" disabled={!online || mine === 0} onClick={() => actions.vote(targetId, -1)} aria-label="Remove vote">
        −
      </button>
      <span className={`dots ${mine ? 'has-votes' : ''}`}>{mine ? '●'.repeat(mine) : '○'}</span>
      <button className="icon" disabled={!online || left <= 0} onClick={() => actions.vote(targetId, 1)} aria-label="Add vote">
        +
      </button>
    </span>
  )
}

function Avatar({ userId }: { userId: string }) {
  const { memberName } = useBoard()
  const name = memberName(userId)
  return (
    <span className="avatar" style={{ background: userColor(userId) }} title={name}>
      {name.slice(0, 1).toUpperCase()}
    </span>
  )
}

function NoteCard({
  note,
  drag,
  onPointerDown,
  showVotes,
}: {
  note: Note
  drag: DragState | null
  onPointerDown?: (e: React.PointerEvent<HTMLElement>, id: string) => void
  showVotes: boolean
}) {
  const { state, actions, me, isFacilitator, online } = useBoard()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const phase = state.board.phase
  const mine = note.author_id === me
  const canEdit = online && phase === 'write' && mine && !note.placeholder
  const canDelete = online && phase === 'write' && (mine || isFacilitator)
  const dragging = drag?.noteId === note.id
  const rolledBack = useRolledBack(note.id)

  function save() {
    const text = draft.trim()
    setEditing(false)
    if (text && text !== note.text) actions.editNote(note, text)
  }

  return (
    <div
      className={`note ${note.placeholder ? 'placeholder' : ''} ${dragging ? 'dragging' : ''} ${
        drag?.over === `note:${note.id}` && !dragging ? 'drop-over' : ''
      } ${onPointerDown ? 'draggable' : ''} ${rolledBack ? 'rolled-back' : ''}`}
      data-drop={`note:${note.id}`}
      onPointerDown={onPointerDown ? (e) => onPointerDown(e, note.id) : undefined}
    >
      <Avatar userId={note.author_id} />
      {editing ? (
        <div className="note-edit">
          <textarea
            autoFocus
            value={draft}
            maxLength={280}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                save()
              }
              if (e.key === 'Escape') setEditing(false)
            }}
          />
          <div className="row">
            <button className="small primary" onClick={save}>
              Save
            </button>
            <button className="small" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <p className="note-text">
          {note.placeholder ? <span className="muted">Someone is writing…</span> : note.text}
        </p>
      )}
      {!editing && (canEdit || canDelete || showVotes) && (
        <div className="note-actions">
          {canEdit && (
            <button
              className="small link"
              onClick={() => {
                setDraft(note.text ?? '')
                setEditing(true)
              }}
            >
              Edit
            </button>
          )}
          {canDelete && (
            <button className="small link danger" onClick={() => actions.deleteNote(note.id)}>
              Delete
            </button>
          )}
          {showVotes && <VoteControls targetId={note.id} />}
        </div>
      )}
    </div>
  )
}

function GroupCard({
  group,
  notes,
  drag,
  onPointerDown,
}: {
  group: Group
  notes: Note[]
  drag: DragState | null
  onPointerDown?: (e: React.PointerEvent<HTMLElement>, id: string) => void
}) {
  const { state, actions, online } = useBoard()
  const [title, setTitle] = useState<string | null>(null)
  const phase = state.board.phase
  const shown = title ?? group.title ?? ''
  const rolledBack = useRolledBack(group.id)

  function commit() {
    const t = (title ?? '').trim()
    setTitle(null)
    if (t && t !== group.title) actions.renameGroup(group.id, t)
  }

  return (
    <div
      className={`group ${drag?.over === `group:${group.id}` ? 'drop-over' : ''} ${rolledBack ? 'rolled-back' : ''}`}
      data-drop={`group:${group.id}`}
    >
      <div className="group-head">
        {phase === 'group' ? (
          <input
            className="group-title"
            value={shown}
            maxLength={120}
            disabled={!online}
            aria-label="Group title"
            onChange={(e) => setTitle(e.target.value)}
            onBlur={commit}
            onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => {
              if (e.key === 'Enter') e.currentTarget.blur()
              if (e.key === 'Escape') setTitle(null)
            }}
          />
        ) : (
          <strong className="group-title">{group.placeholder ? 'Group' : group.title}</strong>
        )}
        {phase === 'vote' && <VoteControls targetId={group.id} />}
      </div>
      {notes.map((n) => (
        <NoteCard key={n.id} note={n} drag={drag} onPointerDown={onPointerDown} showVotes={false} />
      ))}
    </div>
  )
}

function AddNote({ column }: { column: ColumnKey }) {
  const { actions, me, online } = useBoard()
  const [text, setText] = useState('')
  function submit(e?: FormEvent) {
    e?.preventDefault()
    const t = text.trim()
    if (!t) return
    if (actions.createNote(column, t, me)) setText('')
  }
  return (
    <form className="add-note" onSubmit={submit}>
      <textarea
        value={text}
        maxLength={280}
        placeholder="Add a note… (Enter to add)"
        disabled={!online}
        data-add-note={column}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) submit(e)
        }}
      />
      <div className="row space">
        <small className="muted">{text.length}/280</small>
        <button className="small primary" disabled={!online || !text.trim()}>
          Add
        </button>
      </div>
    </form>
  )
}

type Item = { kind: 'note'; note: Note } | { kind: 'group'; group: Group; notes: Note[] }

export function topLevelItems(notes: Note[], groups: Group[]): Item[] {
  const byGroup = new Map<string, Note[]>()
  for (const n of notes) if (n.group_id) byGroup.set(n.group_id, [...(byGroup.get(n.group_id) ?? []), n])
  const items: Item[] = [
    ...notes.filter((n) => !n.group_id || !groups.some((g) => g.id === n.group_id)).map((note) => ({ kind: 'note' as const, note })),
    ...groups.map((group) => ({ kind: 'group' as const, group, notes: byGroup.get(group.id) ?? [] })),
  ]
  const created = (i: Item) => (i.kind === 'note' ? i.note.created_at : i.group.created_at)
  return items.sort((a, b) => created(a).localeCompare(created(b)))
}

export function Columns() {
  const { state, actions, online } = useBoard()
  const phase = state.board.phase
  const canDrag = online && phase === 'group'
  const { drag, onPointerDown } = useNoteDrag(canDrag, (noteId: string, target: DropTarget) => {
    const note = state.notes[noteId]
    if (!note) return
    // Drops that wouldn't change anything don't send an op.
    if (target.kind === 'note' && target.noteId === noteId) return
    if (target.kind === 'group' && note.group_id === target.groupId) return
    if (target.kind === 'note' && note.group_id && state.notes[target.noteId]?.group_id === note.group_id) return
    if (target.kind === 'column' && !note.group_id && note.column_key === target.column) return
    actions.moveNote(note, target)
  })
  const notes = Object.values(state.notes)
  const groups = Object.values(state.groups)
  const dragged = drag ? state.notes[drag.noteId] : undefined
  const columns = state.board.columns
  const [focused, setFocused] = useState<ColumnKey>(columns[0]?.key ?? '')

  // Keyboard shortcut: N starts a note in the focused column (the one last hovered or clicked).
  useEffect(() => {
    if (phase !== 'write' || !online) return
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key.toLowerCase() !== 'n' || e.ctrlKey || e.metaKey || e.altKey) return
      const t = e.target as HTMLElement | null
      if (t && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName))) return
      const box = document.querySelector<HTMLTextAreaElement>(`textarea[data-add-note="${focused}"]`)
      if (box) {
        e.preventDefault()
        box.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [phase, online, focused])

  return (
    <>
      <div className="columns" style={{ '--cols': columns.length } as React.CSSProperties}>
        {columns.map((c) => {
          const items = topLevelItems(
            notes.filter((n) => n.column_key === c.key),
            groups.filter((g) => g.column_key === c.key),
          )
          return (
            <section
              key={c.key}
              style={{ '--col': `var(--col-${c.color})` } as React.CSSProperties}
              className={`column ${drag?.over === `column:${c.key}` ? 'drop-over' : ''} ${
                phase === 'write' && focused === c.key ? 'focused' : ''
              }`}
              data-drop={`column:${c.key}`}
              onPointerEnter={() => setFocused(c.key)}
              onFocus={() => setFocused(c.key)}
            >
              <h3>
                {c.label} <span className="muted small">{items.length}</span>
              </h3>
              {phase === 'write' && <AddNote column={c.key} />}
              {items.length === 0 && (
                <div className="empty-state">
                  <span className="icon-lg" aria-hidden>
                    {phase === 'write' ? '✎' : '∅'}
                  </span>
                  {phase === 'write' ? (
                    <span>
                      No notes yet. Press <span className="kbd">N</span> to add one here.
                    </span>
                  ) : phase === 'group' ? (
                    <span>Drop a note here to move it to {c.label}.</span>
                  ) : (
                    <span>Nothing in {c.label}.</span>
                  )}
                </div>
              )}
              {items.map((it) =>
                it.kind === 'note' ? (
                  <NoteCard
                    key={it.note.id}
                    note={it.note}
                    drag={drag}
                    onPointerDown={canDrag ? onPointerDown : undefined}
                    showVotes={phase === 'vote'}
                  />
                ) : (
                  <GroupCard
                    key={it.group.id}
                    group={it.group}
                    notes={it.notes}
                    drag={drag}
                    onPointerDown={canDrag ? onPointerDown : undefined}
                  />
                ),
              )}
            </section>
          )
        })}
      </div>
      {drag && dragged && (
        <div
          className="note drag-ghost"
          style={{ left: drag.x - drag.offsetX, top: drag.y - drag.offsetY, width: drag.width }}
          aria-hidden
        >
          <p className="note-text">{dragged.text}</p>
        </div>
      )}
    </>
  )
}
