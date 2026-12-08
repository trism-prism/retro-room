import assert from 'node:assert/strict'
import { afterEach, beforeEach, mock, test } from 'node:test'
import { BoardStore } from '../src/board/store.ts'
import { FakeSocket, installGlobals, note, snapshot } from './fakes.ts'

let store: BoardStore

function open(seq = 1, extra: Record<string, unknown> = {}): FakeSocket {
  store = new BoardStore('b')
  store.start()
  const ws = FakeSocket.last()
  ws.deliver(snapshot(seq, extra))
  return ws
}

beforeEach(() => {
  installGlobals()
  mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
})
afterEach(() => {
  store?.stop()
  mock.timers.reset()
})

test('C8: an early frame is buffered and applied after the missing one, in seq order', () => {
  const ws = open(1)
  ws.deliver({ type: 'op', seq: 3, kind: 'note.create', changes: { notes: [note('n3', 'three')] } })
  assert.equal(store.getView().state!.notes.n3, undefined, 'seq 3 must wait for seq 2')
  ws.deliver({ type: 'op', seq: 2, kind: 'note.create', changes: { notes: [note('n2', 'two')] } })
  const s = store.getView().state!
  assert.equal(s.seq, 3)
  assert.ok(s.notes.n2 && s.notes.n3)
  assert.ok(!ws.sent.some((f) => f.type === 'resync'))
})

test('W11: a gap not filled within 500 ms triggers a resync, and the snapshot replaces state', () => {
  const ws = open(1)
  ws.deliver({ type: 'op', seq: 5, kind: 'note.create', changes: { notes: [note('n5', 'five')] } })
  mock.timers.tick(499)
  assert.ok(!ws.sent.some((f) => f.type === 'resync'))
  mock.timers.tick(1)
  assert.ok(ws.sent.some((f) => f.type === 'resync'))
  ws.deliver(snapshot(6, { notes: [note('n5', 'five'), note('n6', 'six')] }))
  const s = store.getView().state!
  assert.equal(s.seq, 6)
  assert.deepEqual(Object.keys(s.notes).sort(), ['n5', 'n6'])
  // A late duplicate of an already-covered seq is dropped.
  ws.deliver({ type: 'op', seq: 4, kind: 'note.delete', changes: { notes: [{ id: 'n5', deleted: true }] } })
  assert.ok(store.getView().state!.notes.n5)
})

test('W9: my own op is shown at once and confirmed by op_id without flicker', () => {
  const ws = open(1)
  const seen: boolean[] = []
  store.subscribe(() => seen.push(Boolean(Object.values(store.getView().state?.notes ?? {}).length)))
  store.send('note.create', { note_id: 'x', column_key: 'ideas', text: 'hi' }, (s) => ({
    ...s,
    notes: { ...s.notes, x: note('x', 'hi') },
  }))
  const sent = ws.sent.find((f) => f.type === 'note.create')!
  assert.equal(store.getView().state!.notes.x!.text, 'hi')
  ws.deliver({ type: 'op', seq: 2, op_id: sent.op_id, kind: 'note.create', changes: { notes: [note('x', 'hi')] } })
  assert.equal(store.getView().state!.notes.x!.text, 'hi')
  assert.ok(seen.every(Boolean), 'the note never disappeared between optimistic apply and confirmation')
})

test('a rejected op rolls back and is flagged for the snap-back animation', () => {
  const ws = open(1, { notes: [note('n', 'before')] })
  store.send('note.edit', { note_id: 'n', text: 'after', expected_version: 1 }, (s) => ({
    ...s,
    notes: { ...s.notes, n: note('n', 'after', 2) },
  }), ['n'])
  assert.equal(store.getView().state!.notes.n!.text, 'after')
  const opId = ws.sent.at(-1)!.op_id
  ws.deliver({ type: 'error', op_id: opId, code: 'conflict', detail: 'Note changed by someone else',
    current: { notes: [note('n', 'theirs', 2)] } })
  const v = store.getView()
  assert.equal(v.state!.notes.n!.text, 'before')
  assert.ok(v.rolledBack.n)
  assert.match(v.notices.at(-1)!.text, /theirs/) // EDGE C2: the winning text is shown
})

test('W6: a dropped socket shows reconnecting, disables sends, and reconnects from a snapshot', () => {
  const ws = open(1)
  store.send('note.create', { note_id: 'a', column_key: 'ideas', text: 'keep me' })
  store.send('note.move', { note_id: 'a', column_key: 'went_well' })
  ws.drop(1006)
  assert.equal(store.getView().status, 'reconnecting')
  assert.equal(store.send('note.create', { note_id: 'z', column_key: 'ideas', text: 'offline' }), false)
  mock.timers.tick(10_000)
  const ws2 = FakeSocket.last()
  assert.notEqual(ws2, ws)
  ws2.deliver(snapshot(7))
  assert.equal(store.getView().status, 'open')
  // Idempotent ops are retried after the snapshot; the non-idempotent move is dropped.
  assert.deepEqual(ws2.sent.map((f) => f.type), ['note.create'])
})

test('W1/W10: policy and logout closes stop reconnecting', () => {
  let ws = open(1)
  ws.drop(1008)
  mock.timers.tick(20_000)
  assert.equal(store.getView().status, 'denied')
  assert.equal(FakeSocket.instances.length, 1)
  store.stop()
  ws = open(1)
  ws.drop(4001)
  assert.equal(store.getView().status, 'logged_out')
})

test('P2: a phase-change snapshot at the next seq replaces state and confirms my op', () => {
  const ws = open(1, { notes: [{ id: 'o', column_key: 'ideas', author_id: 'u2', group_id: null, created_at: 'x', placeholder: true }] })
  store.send('phase.set', { to: 'group' })
  const opId = ws.sent.at(-1)!.op_id as string
  ws.deliver(snapshot(2, { op_id: opId, board: { ...snapshot(1).board, phase: 'group' },
    notes: [{ ...note('o', 'revealed'), author_id: 'u2' }] }))
  const s = store.getView().state!
  assert.equal(s.board.phase, 'group')
  assert.equal(s.notes.o!.text, 'revealed')
})

test('U2/U7: undo has no optimistic effect, its result arrives as an op, and it is never resent', () => {
  const ws = open(1, { notes: [note('n1', 'one')] })
  ws.deliver({ type: 'undo_state', undo: 1, redo: 0 })
  assert.deepEqual(store.getView().undo, { undo: 1, redo: 0 })
  store.send('undo', {})
  assert.ok(store.getView().state!.notes.n1, 'nothing changes until the server answers')
  const sent = ws.sent.find((f) => f.type === 'undo')!
  ws.deliver({ type: 'op', seq: 2, kind: 'undo', op_id: sent.op_id, changes: { notes: [{ id: 'n1', deleted: true }] } })
  ws.deliver({ type: 'undo_state', undo: 0, redo: 1 })
  assert.equal(store.getView().state!.notes.n1, undefined)
  assert.deepEqual(store.getView().undo, { undo: 0, redo: 1 })
  // An undone action.create arrives as a tombstone and disappears.
  ws.deliver({
    type: 'op', seq: 3, kind: 'action.create',
    changes: { action_items: [{ id: 'a1', text: 't', owner_id: null, done: false, created_by: 'me', created_at: '' }] },
  })
  ws.deliver({ type: 'op', seq: 4, kind: 'undo', changes: { action_items: [{ id: 'a1', deleted: true }] } })
  assert.equal(store.getView().state!.actionItems.a1, undefined)
  // In flight when the socket drops: not resent (the server may already have applied it).
  store.send('redo', {})
  ws.drop(1006)
  mock.timers.tick(10_000)
  const ws2 = FakeSocket.last()
  ws2.deliver(snapshot(9))
  assert.deepEqual(ws2.sent.map((f) => f.type), [])
})
