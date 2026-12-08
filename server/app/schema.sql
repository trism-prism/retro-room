-- retro-room schema. Idempotent: applied on every server start under an advisory lock (EDGE F5).
-- Every statement must be safe to run against an already-migrated database.

CREATE EXTENSION IF NOT EXISTS citext;

CREATE TABLE IF NOT EXISTS users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username      citext NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_]{3,32}$'),
    email         citext NOT NULL UNIQUE CHECK (char_length(email) BETWEEN 3 AND 254),
    password_hash text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- Only a hash of the session token is stored (PRD §4.1.1).
CREATE TABLE IF NOT EXISTS sessions (
    token_hash bytea PRIMARY KEY,
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions(user_id);

CREATE TABLE IF NOT EXISTS boards (
    id             uuid PRIMARY KEY,
    title          text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 120),
    phase          text NOT NULL DEFAULT 'write'
                   CHECK (phase IN ('write', 'group', 'vote', 'discuss', 'closed')),
    -- Commit-ordered, gap-free op counter. Every mutating op starts with seq = seq + 1 (PRD §5.3.1).
    seq            bigint NOT NULL DEFAULT 0,
    facilitator_id uuid NOT NULL REFERENCES users(id),
    created_by     uuid NOT NULL REFERENCES users(id),
    vote_budget    int NOT NULL DEFAULT 3 CHECK (vote_budget BETWEEN 1 AND 10),
    timer_ends_at  timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS board_members (
    board_id   uuid NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    -- votes_used <= vote_budget is cross-table, so it is enforced by a conditional UPDATE under the
    -- board lock (ops.vote_add), not by a CHECK. This CHECK keeps the floor (EDGE C4).
    votes_used int NOT NULL DEFAULT 0 CHECK (votes_used >= 0),
    joined_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (board_id, user_id)
);
CREATE INDEX IF NOT EXISTS board_members_user_idx ON board_members(user_id);

CREATE TABLE IF NOT EXISTS groups (
    id         uuid PRIMARY KEY,
    board_id   uuid NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    -- Must be one of the board's columns (checked in ops under the board lock, EDGE X1); format only here.
    column_key text NOT NULL CONSTRAINT groups_column_key_format CHECK (column_key ~ '^[a-z0-9_]{1,24}$'),
    title      text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 120),
    deleted    boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (board_id, id)
);

CREATE TABLE IF NOT EXISTS notes (
    id         uuid PRIMARY KEY,  -- client-generated (EDGE C1, I2)
    board_id   uuid NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    column_key text NOT NULL CONSTRAINT notes_column_key_format CHECK (column_key ~ '^[a-z0-9_]{1,24}$'),
    author_id  uuid NOT NULL REFERENCES users(id),
    text       text NOT NULL CHECK (char_length(text) BETWEEN 1 AND 280),
    group_id   uuid,
    version    int NOT NULL DEFAULT 1,
    deleted    boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    -- Composite FK: a note can only point at a group on its own board.
    FOREIGN KEY (board_id, group_id) REFERENCES groups(board_id, id)
);
CREATE INDEX IF NOT EXISTS notes_board_idx ON notes(board_id);
CREATE INDEX IF NOT EXISTS groups_board_idx ON groups(board_id);

CREATE TABLE IF NOT EXISTS votes (
    board_id  uuid NOT NULL,
    user_id   uuid NOT NULL,
    target_id uuid NOT NULL,  -- a top-level note id or a group id
    count     int NOT NULL CHECK (count > 0),
    PRIMARY KEY (board_id, user_id, target_id),
    FOREIGN KEY (board_id, user_id) REFERENCES board_members(board_id, user_id) ON DELETE CASCADE
);

-- Idempotency log for non-create ops (EDGE C5).
CREATE TABLE IF NOT EXISTS applied_ops (
    board_id   uuid NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    op_id      uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (board_id, op_id)
);

CREATE TABLE IF NOT EXISTS action_items (
    id         uuid PRIMARY KEY,  -- client-generated (EDGE I2)
    board_id   uuid NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    text       text NOT NULL CHECK (char_length(text) BETWEEN 1 AND 280),
    owner_id   uuid,
    done       boolean NOT NULL DEFAULT false,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    -- The owner must be a member of this board (EDGE V4).
    FOREIGN KEY (board_id, owner_id) REFERENCES board_members(board_id, user_id)
);
CREATE INDEX IF NOT EXISTS action_items_board_idx ON action_items(board_id);

-- Op log (phase 3, EDGE M1-M3). One row per committed seq, written in the op's own transaction, so rows become
-- visible in seq order with no gaps. Every worker fans out from here, never from an in-process result.
-- `payload` holds the raw changed rows (codec: realtime/oplog.py); rendering per recipient happens at delivery.
CREATE TABLE IF NOT EXISTS board_ops (
    board_id   uuid NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    seq        bigint NOT NULL,
    kind       text NOT NULL,
    user_id    uuid NOT NULL REFERENCES users(id),
    op_id      uuid,
    payload    jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (board_id, seq)
);

-- Live sockets across all workers (EDGE M4). Rows whose worker stopped heartbeating are ignored, then deleted.
CREATE TABLE IF NOT EXISTS presence (
    conn_id      uuid PRIMARY KEY,
    worker_id    uuid NOT NULL,
    board_id     uuid NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    heartbeat_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS presence_board_idx ON presence(board_id);
CREATE INDEX IF NOT EXISTS presence_worker_idx ON presence(worker_id);

-- Undo (phase 3, EDGE U1-U7). Action items get a tombstone so `action.create` can be undone and redone.
ALTER TABLE action_items ADD COLUMN IF NOT EXISTS deleted boolean NOT NULL DEFAULT false;

-- Each member's undo history on a board: `undo`/`redo` are op specs with a compare-and-set precondition
-- (realtime/undo.py). Rows with undone = false form the undo stack; undone = true rows form the redo chain.
CREATE TABLE IF NOT EXISTS undo_steps (
    id         bigserial PRIMARY KEY,
    board_id   uuid NOT NULL,
    user_id    uuid NOT NULL,
    undo       jsonb NOT NULL,
    redo       jsonb NOT NULL,
    undone     boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (board_id, user_id) REFERENCES board_members(board_id, user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS undo_steps_member_idx ON undo_steps(board_id, user_id, id);

-- Templates (phase 3, EDGE X1-X5). A board's columns are data, fixed when it is created. Boards from before
-- templates get the original three (EDGE X5). Colors are names from a fixed palette, so contrast holds.
ALTER TABLE boards ADD COLUMN IF NOT EXISTS columns jsonb NOT NULL DEFAULT
    '[{"key": "went_well", "label": "Went well", "color": "green"},
      {"key": "to_improve", "label": "To improve", "color": "orange"},
      {"key": "ideas", "label": "Ideas", "color": "purple"}]'::jsonb;

-- Databases created before templates still carry the fixed three-column CHECKs: swap them for the format check.
ALTER TABLE notes DROP CONSTRAINT IF EXISTS notes_column_key_check;
ALTER TABLE groups DROP CONSTRAINT IF EXISTS groups_column_key_check;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'notes_column_key_format') THEN
        ALTER TABLE notes ADD CONSTRAINT notes_column_key_format CHECK (column_key ~ '^[a-z0-9_]{1,24}$');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'groups_column_key_format') THEN
        ALTER TABLE groups ADD CONSTRAINT groups_column_key_format CHECK (column_key ~ '^[a-z0-9_]{1,24}$');
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS templates (
    id         uuid PRIMARY KEY,  -- client-generated (EDGE I2)
    owner_id   uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
    columns    jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS templates_owner_idx ON templates(owner_id);

-- Carry-over: unfinished action items copied from an earlier retro remember where they came from.
ALTER TABLE action_items ADD COLUMN IF NOT EXISTS carried_from uuid REFERENCES boards(id) ON DELETE SET NULL;
ALTER TABLE action_items ADD COLUMN IF NOT EXISTS carried_from_title text;

-- Demo sandboxes (docs/tasks/v3-7-demo-sandbox.md, EDGE D1-D6). Each "Try the demo" visit gets a throwaway
-- guest account and two simulated teammates (bot = true). They expire together and are deleted, with
-- everything they own, by the cleanup in app/demo.py. NULL expires_at = a normal, permanent account.
ALTER TABLE users ADD COLUMN IF NOT EXISTS expires_at timestamptz;
ALTER TABLE users ADD COLUMN IF NOT EXISTS bot boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS users_expires_idx ON users(expires_at) WHERE expires_at IS NOT NULL;

-- The sandbox's live retro, where the simulated teammates act. `done` records one-off bot steps so a
-- visitor undoing them (say, ungrouping the bots' group) doesn't see them redone.
CREATE TABLE IF NOT EXISTS demo_boards (
    board_id uuid PRIMARY KEY REFERENCES boards(id) ON DELETE CASCADE,
    guest_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    bot_ids  uuid[] NOT NULL,
    done     text[] NOT NULL DEFAULT '{}'
);
