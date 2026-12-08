import { createContext, useContext, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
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

/** Moves a note unless the drop wouldn't change anything; shared by drag-and-drop and the Move menu. */
const MoveContext = createContext<((noteId: string, target: DropTarget) => void) | null>(null)

const excerpt = (t: string | null | undefined, n = 48) => (t && t.length > n ? `${t.slice(0, n - 1)}…` : (t ?? ''))

/** The keyboard (and click) alternative to dragging a note (PRD §4.1.7): the same three drops, as a menu. */
function MoveMenu({ note }: { note: Note }) {
  const { state } = useBoard()
  const move = useContext(MoveContext)
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState<{ top: number; right: number }>({ top: 0, right: 0 })
  const wrap = useRef<HTMLSpanElement>(null)
  const button = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!open) return
    wrap.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus()
    const away = (e: PointerEvent) => !wrap.current?.contains(e.target as Node) && setOpen(false)
    // Fixed-position (the columns scroll sideways and would clip it), so close it when anything moves.
    const close = () => setOpen(false)
    window.addEventListener('pointerdown', away)
    window.addEventListener('resize', close)
    window.addEventListener('scroll', close, true)
    return () => {
      window.removeEventListener('pointerdown', away)
      window.removeEventListener('resize', close)
      window.removeEventListener('scroll', close, true)
    }
  }, [open])

  if (!move) return null
  const columns = state.board.columns
  const groups = Object.values(state.groups).filter((g) => g.id !== note.group_id)
  const others = Object.values(state.notes).filter((n) => n.id !== note.id && !n.group_id)
  const choose = (target: DropTarget) => {
    setOpen(false)
    button.current?.focus()
    move(note.id, target)
  }
  const onKey = (e: React.KeyboardEvent) => {
    const items = [...(wrap.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])]
    const at = items.indexOf(document.activeElement as HTMLElement)
    if (e.key === 'Escape') {
      e.preventDefault()
      setOpen(false)
      button.current?.focus()
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const step = e.key === 'ArrowDown' ? 1 : -1
      items[(at + step + items.length) % items.length]?.focus()
    }
  }

  return (
    <span className="move" ref={wrap} onKeyDown={onKey}>
      <button
        ref={button}
        className="small ghost"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => {
          const r = button.current!.getBoundingClientRect()
          setPos({ top: Math.min(r.bottom + 4, window.innerHeight - 200), right: Math.max(8, window.innerWidth - r.right) })
          setOpen(!open)
        }}
      >
        Move
      </button>
      {open && (
        <div className="move-menu" role="menu" aria-label="Move note" style={pos}>
          <span className="menu-label">To column</span>
          {columns
            .filter((c) => note.group_id || c.key !== note.column_key)
            .map((c) => (
              <button key={c.key} role="menuitem" onClick={() => choose({ kind: 'column', column: c.key })}>
                {c.key === note.column_key ? `Take out of group (stay in ${c.label})` : c.label}
              </button>
            ))}
          {groups.length > 0 && <span className="menu-label">Into group</span>}
          {groups.map((g) => (
            <button key={g.id} role="menuitem" onClick={() => choose({ kind: 'group', groupId: g.id })}>
              {excerpt(g.title) || 'Untitled group'}
            </button>
          ))}
          {others.length > 0 && <span className="menu-label">Group with note</span>}
          {others.map((n) => (
            <button key={n.id} role="menuitem" onClick={() => choose({ kind: 'note', noteId: n.id })}>
              {excerpt(n.text)}
            </button>
          ))}
        </div>
      )}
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
  const canMove = online && phase === 'group' && !note.placeholder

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
      {onPointerDown && !editing ? (
        <span className="grip" aria-hidden title="Drag to move">
          ⋮⋮
        </span>
      ) : (
        <span />
      )}
      {!editing && (canEdit || canDelete || showVotes || canMove) && (
        <div className="note-actions">
          {canMove && <MoveMenu note={note} />}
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
        placeholder="Add a note…"
        disabled={!online}
        data-add-note={column}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) submit(e)
        }}
      />
      <div className="row space">
        <small className="muted">{text.length > 240 ? `${280 - text.length} characters left` : 'Enter to add'}</small>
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
  const move = (noteId: string, target: DropTarget) => {
    const note = state.notes[noteId]
    if (!note) return
    // Drops that wouldn't change anything don't send an op.
    if (target.kind === 'note' && target.noteId === noteId) return
    if (target.kind === 'group' && note.group_id === target.groupId) return
    if (target.kind === 'note' && note.group_id && state.notes[target.noteId]?.group_id === note.group_id) return
    if (target.kind === 'column' && !note.group_id && note.column_key === target.column) return
    actions.moveNote(note, target)
  }
  const { drag, onPointerDown } = useNoteDrag(canDrag, move)
  useEffect(() => {
    document.body.classList.toggle('is-dragging', Boolean(drag))
    return () => document.body.classList.remove('is-dragging')
  }, [drag])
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
    <MoveContext.Provider value={canDrag ? move : null}>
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
              <div className="column-head">
                <h2 className="h3">{c.label}</h2>
                <span className="count" aria-label={`${items.length} item${items.length === 1 ? '' : 's'}`}>
                  {items.length}
                </span>
              </div>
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
    </MoveContext.Provider>
  )
}
