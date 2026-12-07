/** Minimal browser globals so BoardStore can run under `node --test`. */
import type { Note } from '../src/types.ts'

export class FakeSocket {
  static OPEN = 1
  static instances: FakeSocket[] = []
  readyState = 1
  sent: Record<string, unknown>[] = []
  onmessage: ((ev: { data: string }) => void) | null = null
  onclose: ((ev: { code: number }) => void) | null = null
  url: string
  constructor(url: string) {
    this.url = url
    FakeSocket.instances.push(this)
  }
  send(text: string) {
    this.sent.push(JSON.parse(text) as Record<string, unknown>)
  }
  close() {}
  deliver(frame: unknown) {
    this.onmessage?.({ data: JSON.stringify(frame) })
  }
  drop(code: number) {
    this.readyState = 3
    this.onclose?.({ code })
  }
  static last(): FakeSocket {
    return FakeSocket.instances[FakeSocket.instances.length - 1]!
  }
}

export function installGlobals() {
  const g = globalThis as Record<string, unknown>
  g.WebSocket = FakeSocket
  g.location = { protocol: 'http:', host: 'test.local' }
  FakeSocket.instances = []
}

export function snapshot(seq: number, extra: Record<string, unknown> = {}) {
  return {
    type: 'snapshot',
    seq,
    server_now: new Date().toISOString(),
    me: { user_id: 'me', username: 'me' },
    board: { id: 'b', title: 'T', phase: 'write', facilitator_id: 'me', vote_budget: 3, timer_ends_at: null },
    members: [{ user_id: 'me', username: 'me' }],
    notes: [],
    groups: [],
    my_votes: {},
    vote_totals: null,
    action_items: [],
    presence: [{ user_id: 'me', tabs: 1 }],
    ...extra,
  }
}

export function note(id: string, text: string, version = 1): Note {
  return { id, column_key: 'ideas', author_id: 'me', group_id: null, created_at: '2026-01-01T00:00:00Z', text, version }
}
