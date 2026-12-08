/** Ops with their optimistic effects. Each `apply` mirrors the server's rule closely enough that the
 * confirmation replaces it without a visible change; if it doesn't, server truth wins anyway. */
import type { ActionItem, ColumnKey, Group, Note } from '../types'
import { uuid } from '../uuid'
import type { BoardState, BoardStore } from './store'

export type DropTarget =
  | { kind: 'column'; column: ColumnKey }
  | { kind: 'group'; groupId: string }
  | { kind: 'note'; noteId: string }

const GROUP_TITLE_MAX = 40

export function defaultGroupTitle(text: string | undefined): string {
  const t = (text ?? '').split(/\s+/).filter(Boolean).join(' ') || 'Group'
  return t.length <= GROUP_TITLE_MAX ? t : t.slice(0, GROUP_TITLE_MAX - 1).trimEnd() + '…'
}

function patchNote(s: BoardState, id: string, patch: Partial<Note>): BoardState {
  const n = s.notes[id]
  return n ? { ...s, notes: { ...s.notes, [id]: { ...n, ...patch } } } : s
}

function dissolveIfThin(notes: Record<string, Note>, groups: Record<string, Group>, groupId: string | null) {
  if (!groupId) return
  const rest = Object.values(notes).filter((n) => n.group_id === groupId)
  if (rest.length <= 1) {
    delete groups[groupId]
    for (const n of rest) notes[n.id] = { ...n, group_id: null }
  }
}

function moveApply(noteId: string, target: DropTarget, newGroupId: string) {
  return (s: BoardState): BoardState => {
    const note = s.notes[noteId]
    if (!note) return s
    const notes = { ...s.notes }
    const groups = { ...s.groups }
    let groupId: string | null = null
    let column = note.column_key
    if (target.kind === 'column') {
      column = target.column
    } else if (target.kind === 'group') {
      const g = groups[target.groupId]
      if (!g) return s
      groupId = g.id
      column = g.column_key
    } else {
      const t = notes[target.noteId]
      if (!t) return s
      column = t.column_key
      if (t.group_id && groups[t.group_id]) {
        groupId = t.group_id
      } else {
        groupId = newGroupId
        groups[groupId] = {
          id: groupId,
          column_key: column,
          created_at: new Date().toISOString(),
          title: defaultGroupTitle(t.text),
        }
        notes[t.id] = { ...t, group_id: groupId }
      }
    }
    notes[noteId] = { ...note, group_id: groupId, column_key: column }
    if (note.group_id !== groupId) dissolveIfThin(notes, groups, note.group_id)
    return { ...s, notes, groups }
  }
}

export function makeActions(store: BoardStore) {
  return {
    // No optimistic effect: the server decides whether the step still applies (compare-and-set, EDGE U1)
    // and the result arrives as an ordinary op frame.
    undo() {
      return store.send('undo', {})
    },
    redo() {
      return store.send('redo', {})
    },
    createNote(column: ColumnKey, text: string, authorId: string) {
      const id = uuid()
      return store.send('note.create', { note_id: id, column_key: column, text }, (s) => ({
        ...s,
        notes: {
          ...s.notes,
          [id]: { id, column_key: column, author_id: authorId, group_id: null, created_at: new Date().toISOString(), text, version: 1 },
        },
      }), [id])
    },
    editNote(note: Note, text: string) {
      // EDGE C2: compare-and-set against the version this edit was based on.
      return store.send(
        'note.edit',
        { note_id: note.id, text, expected_version: note.version ?? 1 },
        (s) => patchNote(s, note.id, { text, version: (s.notes[note.id]?.version ?? 1) + 1 }),
        [note.id],
      )
    },
    deleteNote(id: string) {
      return store.send('note.delete', { note_id: id }, (s) => {
        const notes = { ...s.notes }
        const groups = { ...s.groups }
        const gid = notes[id]?.group_id ?? null
        delete notes[id]
        dissolveIfThin(notes, groups, gid)
        return { ...s, notes, groups }
      }, [id])
    },
    moveNote(note: Note, target: DropTarget) {
      const newGroupId = uuid()
      const fields: Record<string, unknown> = { note_id: note.id, column_key: note.column_key }
      if (target.kind === 'column') fields.column_key = target.column
      if (target.kind === 'group') fields.group_id = target.groupId
      if (target.kind === 'note') {
        fields.onto_note_id = target.noteId
        fields.new_group_id = newGroupId
      }
      return store.send('note.move', fields, moveApply(note.id, target, newGroupId), [note.id])
    },
    renameGroup(id: string, title: string) {
      return store.send('group.rename', { group_id: id, title }, (s) =>
        s.groups[id] ? { ...s, groups: { ...s.groups, [id]: { ...s.groups[id], title } } } : s,
        [id],
      )
    },
    vote(targetId: string, delta: 1 | -1) {
      return store.send(delta > 0 ? 'vote.add' : 'vote.remove', { target_id: targetId }, (s) => {
        const count = Math.max(0, (s.myVotes[targetId] ?? 0) + delta)
        const myVotes = { ...s.myVotes, [targetId]: count }
        if (!count) delete myVotes[targetId]
        return { ...s, myVotes }
      }, [targetId])
    },
    // Phase changes aren't optimistic: the server's per-recipient snapshot decides what becomes visible.
    setPhase(to: string) {
      return store.send('phase.set', { to })
    },
    setBudget(budget: number) {
      return store.send('budget.set', { budget }, (s) => ({ ...s, board: { ...s.board, vote_budget: budget } }))
    },
    // Timer values come from DB time, so there's nothing sensible to predict locally.
    timerStart(minutes: number) {
      return store.send('timer.start', { minutes })
    },
    timerExtend() {
      return store.send('timer.extend', {})
    },
    timerCancel() {
      return store.send('timer.cancel', {})
    },
    setFacilitator(userId: string) {
      return store.send('facilitator.set', { user_id: userId })
    },
    createAction(text: string, ownerId: string | null, me: string) {
      const id = uuid()
      return store.send('action.create', { action_id: id, text, owner_id: ownerId }, (s) => ({
        ...s,
        actionItems: {
          ...s.actionItems,
          [id]: { id, text, owner_id: ownerId, done: false, created_by: me, created_at: new Date().toISOString() },
        },
      }), [id])
    },
    updateAction(id: string, patch: Partial<Pick<ActionItem, 'text' | 'owner_id' | 'done'>>) {
      // EDGE I3: `done` is sent as an explicit value, never as a toggle.
      return store.send('action.update', { action_id: id, ...patch }, (s) =>
        s.actionItems[id] ? { ...s, actionItems: { ...s.actionItems, [id]: { ...s.actionItems[id], ...patch } } } : s,
        [id],
      )
    },
  }
}

export type Actions = ReturnType<typeof makeActions>
