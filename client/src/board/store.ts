/**
 * Client side of the sync model (PRD §5.3).
 *
 * - `confirmed` is server truth: built from a snapshot and advanced only by seq-ordered frames.
 * - `pending` holds my optimistic ops. What the UI shows is `pending` replayed over `confirmed`, so a
 *   confirmation (same op_id) or a rejection just drops the op from the list: no flicker, no manual undo
 *   (EDGE W9).
 * - Frames are applied strictly in seq order. A gap is buffered for up to 500 ms, then we ask for a fresh
 *   snapshot (EDGE C8, W11).
 * - While the socket is down, editing is disabled and we reconnect with capped, jittered backoff (EDGE W6).
 */
import type {
  ActionItem,
  BoardInfo,
  Changes,
  Group,
  Member,
  Note,
  OpFrame,
  PresenceUser,
  ServerFrame,
  SnapshotFrame,
  UndoState,
} from '../types.ts'
import { uuid } from '../uuid.ts'

export interface BoardState {
  seq: number
  me: { user_id: string; username: string }
  board: BoardInfo
  members: Member[]
  notes: Record<string, Note>
  groups: Record<string, Group>
  myVotes: Record<string, number>
  voteTotals: Record<string, number> | null
  actionItems: Record<string, ActionItem>
}

export type Status = 'connecting' | 'open' | 'reconnecting' | 'denied' | 'logged_out'

export interface Notice {
  id: string
  code: string
  text: string
  at: number
}

export interface View {
  state: BoardState | null
  status: Status
  presence: PresenceUser[]
  notices: Notice[]
  /** Server clock minus local clock, in ms (EDGE T1). */
  offsetMs: number
  /** Entity ids whose optimistic change was just rejected, for the snap-back animation. */
  rolledBack: Record<string, number>
  /** My undo/redo availability on this board. Private per user, so it arrives outside the seq stream. */
  undo: UndoState
}

type Apply = (s: BoardState) => BoardState

interface PendingOp {
  opId: string
  frame: Record<string, unknown>
  apply: Apply
  touches: string[]
}

// Retrying these after a reconnect is safe: creates are keyed by client UUID and votes by op_id
// (EDGE C1, C5, I2, I3). Anything else that was in flight is dropped and the snapshot shows the truth.
const RESENDABLE = new Set(['note.create', 'vote.add', 'vote.remove', 'action.create', 'action.update'])
const GAP_WAIT_MS = 500
const HEARTBEAT_MS = 25_000
const MAX_BACKOFF_MS = 10_000

export function fromSnapshot(f: SnapshotFrame): BoardState {
  return {
    seq: f.seq,
    me: f.me,
    board: f.board,
    members: f.members,
    notes: Object.fromEntries(f.notes.map((n) => [n.id, n])),
    groups: Object.fromEntries(f.groups.map((g) => [g.id, g])),
    myVotes: f.my_votes,
    voteTotals: f.vote_totals,
    actionItems: Object.fromEntries(f.action_items.map((a) => [a.id, a])),
  }
}

export function applyChanges(s: BoardState, c: Changes): BoardState {
  const next = { ...s }
  if (c.notes) {
    next.notes = { ...s.notes }
    for (const n of c.notes) {
      if ('deleted' in n) delete next.notes[n.id]
      else next.notes[n.id] = n
    }
  }
  if (c.groups) {
    next.groups = { ...s.groups }
    for (const g of c.groups) {
      if ('deleted' in g) delete next.groups[g.id]
      else next.groups[g.id] = g
    }
  }
  if (c.board) next.board = c.board
  if (c.members) next.members = c.members
  if (c.my_votes) next.myVotes = c.my_votes
  if (c.action_items) {
    next.actionItems = { ...s.actionItems }
    for (const a of c.action_items) {
      if ('deleted' in a) delete next.actionItems[a.id] // an undone action.create (EDGE U2)
      else next.actionItems[a.id] = a
    }
  }
  return next
}

export class BoardStore {
  private readonly boardId: string
  private ws: WebSocket | null = null
  private confirmed: BoardState | null = null
  private pending: PendingOp[] = []
  private lastSeq = 0
  private buffer = new Map<number, OpFrame | SnapshotFrame>()
  private gapTimer: ReturnType<typeof setTimeout> | null = null
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private heartbeat: ReturnType<typeof setInterval> | null = null
  private attempt = 0
  private awaitingSnapshot = true
  private stopped = false
  private pingSentAt = 0
  private listeners = new Set<() => void>()
  private view: View = {
    state: null,
    status: 'connecting',
    presence: [],
    notices: [],
    offsetMs: 0,
    rolledBack: {},
    undo: { undo: 0, redo: 0 },
  }

  constructor(boardId: string) {
    this.boardId = boardId
  }

  // --- useSyncExternalStore plumbing ---
  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => this.listeners.delete(fn)
  }
  getView = () => this.view

  private emit(patch: Partial<View>, recompute = false) {
    const state = recompute ? this.computeState() : this.view.state
    this.view = { ...this.view, ...patch, state }
    for (const fn of this.listeners) fn()
  }

  private computeState(): BoardState | null {
    if (!this.confirmed) return null
    return this.pending.reduce((s, p) => p.apply(s), this.confirmed)
  }

  // --- lifecycle ---
  start() {
    this.stopped = false
    this.connect()
  }

  stop() {
    this.stopped = true
    this.clearTimers()
    this.ws?.close(1000)
    this.ws = null
  }

  private clearTimers() {
    if (this.gapTimer) clearTimeout(this.gapTimer)
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer)
    if (this.heartbeat) clearInterval(this.heartbeat)
    this.gapTimer = this.reconnectTimer = this.heartbeat = null
  }

  private connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    const ws = new WebSocket(`${proto}://${location.host}/ws?board=${encodeURIComponent(this.boardId)}`)
    this.ws = ws
    this.awaitingSnapshot = true
    ws.onmessage = (ev) => {
      if (this.ws !== ws) return
      try {
        this.onFrame(JSON.parse(String(ev.data)) as ServerFrame)
      } catch (err) {
        console.error('bad frame', err)
        this.resync()
      }
    }
    ws.onclose = (ev) => {
      if (this.ws !== ws) return
      this.ws = null
      this.clearTimers()
      if (this.stopped) return
      if (ev.code === 1008) return this.emit({ status: 'denied' }) // EDGE W1: no access, don't retry
      if (ev.code === 4001) return this.emit({ status: 'logged_out' }) // EDGE W10
      // EDGE W6: exponential backoff with jitter, capped at 10 s.
      const base = Math.min(MAX_BACKOFF_MS, 500 * 2 ** this.attempt)
      this.attempt += 1
      this.reconnectTimer = setTimeout(() => this.connect(), base * (0.5 + Math.random() * 0.5))
      this.emit({ status: 'reconnecting' })
    }
  }

  private sendRaw(frame: Record<string, unknown>) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(frame))
  }

  private resync() {
    this.sendRaw({ type: 'resync' })
  }

  // --- inbound ---
  private onFrame(f: ServerFrame) {
    switch (f.type) {
      case 'snapshot':
        if (this.awaitingSnapshot) return this.onConnectSnapshot(f)
        return this.onSequenced(f)
      case 'op':
        return this.onSequenced(f)
      case 'error':
        return this.onError(f.op_id, f.code, f.detail, f.current)
      case 'ack':
        return this.settle(f.op_id)
      case 'presence':
        return this.emit({ presence: f.users })
      case 'undo_state':
        return this.emit({ undo: { undo: f.undo, redo: f.redo } })
      case 'pong': {
        // NTP-style: assume the server read its clock halfway through the round trip (EDGE T1).
        const now = Date.now()
        const offsetMs = Date.parse(f.server_now) - (this.pingSentAt + now) / 2
        return this.emit({ offsetMs })
      }
    }
  }

  private onConnectSnapshot(f: SnapshotFrame) {
    this.awaitingSnapshot = false
    this.attempt = 0
    this.confirmed = fromSnapshot(f)
    this.lastSeq = f.seq
    this.buffer.clear()
    // Reconnect: retry what is safe to retry, drop the rest (the snapshot is the truth).
    this.pending = this.pending.filter((p) => RESENDABLE.has(String(p.frame.type)))
    for (const p of this.pending) this.sendRaw(p.frame)
    this.heartbeat = setInterval(() => this.ping(), HEARTBEAT_MS)
    this.emit(
      { status: 'open', presence: f.presence, offsetMs: Date.parse(f.server_now) - Date.now() },
      true,
    )
  }

  private ping() {
    this.pingSentAt = Date.now()
    this.sendRaw({ type: 'ping' })
  }

  private onSequenced(f: OpFrame | SnapshotFrame) {
    if (f.op_id) this.dropPending(f.op_id) // my op is confirmed, whether or not this frame is new
    if (f.type === 'snapshot') {
      // A snapshot is complete state at its seq (phase change or resync), so it never waits behind a gap.
      if (f.seq >= this.lastSeq) this.applySequenced(f)
    } else if (f.seq === this.lastSeq + 1) {
      this.applySequenced(f)
    } else if (f.seq > this.lastSeq + 1) {
      this.buffer.set(f.seq, f) // EDGE C8/W11: hold it and wait briefly for the missing seq
    }
    // else: seq <= lastSeq is already covered (e.g. by a resync snapshot): drop it.
    this.flush()
    this.emit({}, true)
  }

  private flush() {
    for (const seq of this.buffer.keys()) if (seq <= this.lastSeq) this.buffer.delete(seq)
    let nextFrame = this.buffer.get(this.lastSeq + 1)
    while (nextFrame) {
      this.buffer.delete(nextFrame.seq)
      this.applySequenced(nextFrame)
      nextFrame = this.buffer.get(this.lastSeq + 1)
    }
    if (!this.buffer.size) {
      if (this.gapTimer) clearTimeout(this.gapTimer)
      this.gapTimer = null
    } else if (!this.gapTimer) {
      this.gapTimer = setTimeout(() => {
        this.gapTimer = null
        if (this.buffer.size) this.resync() // EDGE W11: gap not filled within 500 ms
      }, GAP_WAIT_MS)
    }
  }

  private applySequenced(f: OpFrame | SnapshotFrame) {
    if (f.type === 'snapshot') {
      // A phase change (or resync) carries a full per-recipient snapshot at its seq (EDGE P2).
      this.confirmed = fromSnapshot(f)
      if (f.presence) this.view = { ...this.view, presence: f.presence }
    } else if (this.confirmed) {
      this.confirmed = applyChanges(this.confirmed, f.changes)
    }
    this.lastSeq = f.seq
    if (this.confirmed) this.confirmed = { ...this.confirmed, seq: f.seq }
  }

  private dropPending(opId: string): PendingOp | undefined {
    const op = this.pending.find((p) => p.opId === opId)
    if (op) this.pending = this.pending.filter((p) => p !== op)
    return op
  }

  private settle(opId: string) {
    this.dropPending(opId)
    this.emit({}, true)
  }

  private onError(opId: string | undefined, code: string, detail: string, current?: Changes) {
    const op = opId ? this.dropPending(opId) : undefined
    let text = detail
    // EDGE C2: a lost compare-and-set shows the winning text instead of merging silently.
    const cur = current?.notes?.[0]
    if (code === 'conflict' && cur && 'text' in cur && cur.text) text = `${detail}. It now reads: “${cur.text}”`
    const rolledBack = { ...this.view.rolledBack }
    const now = Date.now()
    for (const id of op?.touches ?? []) rolledBack[id] = now
    this.notify(code, text, { rolledBack })
    // `current` is informational only: confirmed state only ever advances by seq-ordered frames, and the
    // rejected op never changed anything, so dropping it from `pending` is the whole rollback.
  }

  notify(code: string, text: string, extra: Partial<View> = {}) {
    const notice = { id: uuid(), code, text, at: Date.now() }
    this.emit({ ...extra, notices: [...this.view.notices.slice(-3), notice] }, true)
  }

  dismiss(id: string) {
    this.emit({ notices: this.view.notices.filter((n) => n.id !== id) })
  }

  // --- outbound ---
  /** Send a mutating op with its optimistic effect. Returns false if offline (editing is disabled). */
  send(type: string, fields: Record<string, unknown>, apply: Apply = (s) => s, touches: string[] = []): boolean {
    if (this.view.status !== 'open' || !this.ws) return false
    const opId = uuid()
    const frame = { type, op_id: opId, ...fields }
    this.pending.push({ opId, frame, apply, touches })
    this.sendRaw(frame)
    this.emit({}, true)
    return true
  }
}
