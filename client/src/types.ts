export type Phase = 'write' | 'group' | 'vote' | 'discuss' | 'closed'
/** Column keys come from the board's template (EDGE X1). */
export type ColumnKey = string
export type ColumnColor = 'green' | 'orange' | 'purple' | 'blue' | 'red' | 'teal'
export interface ColumnDef {
  key: ColumnKey
  label: string
  color: ColumnColor
}
export interface Template {
  id: string
  name: string
  columns: ColumnDef[]
  builtin: boolean
}

export const PHASES: Phase[] = ['write', 'group', 'vote', 'discuss', 'closed']
export const PHASE_LABELS: Record<Phase, string> = {
  write: 'Write',
  group: 'Group',
  vote: 'Vote',
  discuss: 'Discuss',
  closed: 'Closed',
}

export interface User {
  id: string
  username: string
  email: string
  /** A demo sandbox visitor: the account and everything in it is deleted at expires_at. */
  guest?: boolean
  expires_at?: string
}

export interface RetroSummary {
  id: string
  title: string
  phase: Phase
  facilitator_id: string
  member_count: number
  created_at: string
  updated_at: string
}

/** A note as presented to this viewer. Placeholders (other people's notes during `write`) have no text. */
export interface Note {
  id: string
  column_key: ColumnKey
  author_id: string
  group_id: string | null
  created_at: string
  text?: string
  version?: number
  placeholder?: boolean
}

export interface Group {
  id: string
  column_key: ColumnKey
  created_at: string
  title?: string
  placeholder?: boolean
}

export interface Tombstone {
  id: string
  deleted: true
}

export interface BoardInfo {
  id: string
  title: string
  phase: Phase
  facilitator_id: string
  vote_budget: number
  timer_ends_at: string | null
  columns: ColumnDef[]
}

export interface Member {
  user_id: string
  username: string
}

export interface ActionItem {
  id: string
  text: string
  owner_id: string | null
  done: boolean
  created_by: string
  created_at: string
  carried_from?: string | null
  carried_from_title?: string | null
}

export interface PresenceUser {
  user_id: string
  tabs: number
}

export interface Changes {
  notes?: (Note | Tombstone)[]
  groups?: (Group | Tombstone)[]
  board?: BoardInfo
  members?: Member[]
  action_items?: (ActionItem | Tombstone)[]
  my_votes?: Record<string, number>
}

export interface SnapshotFrame {
  type: 'snapshot'
  seq: number
  op_id?: string
  server_now: string
  me: { user_id: string; username: string }
  board: BoardInfo
  members: Member[]
  notes: Note[]
  groups: Group[]
  my_votes: Record<string, number>
  vote_totals: Record<string, number> | null
  action_items: ActionItem[]
  presence: PresenceUser[]
}

export interface OpFrame {
  type: 'op'
  seq: number
  op_id?: string
  kind: string
  changes: Changes
}

export interface ErrorFrame {
  type: 'error'
  op_id?: string
  code: string
  detail: string
  current?: Changes
}

export type ServerFrame =
  | SnapshotFrame
  | OpFrame
  | ErrorFrame
  | { type: 'ack'; op_id: string; current?: Changes }
  | { type: 'presence'; users: PresenceUser[] }
  | { type: 'pong'; server_now: string }
  | ({ type: 'undo_state' } & UndoState)

/** How many of my own steps on this board can be undone / redone (server-reported, EDGE U1-U7). */
export interface UndoState {
  undo: number
  redo: number
}
