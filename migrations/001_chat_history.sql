CREATE TABLE IF NOT EXISTS chat_turns (
    id BIGSERIAL PRIMARY KEY,
    user_key TEXT NOT NULL,
    request_id TEXT NOT NULL,
    user_message TEXT NOT NULL,
    assistant_message TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_key, request_id)
);

CREATE INDEX IF NOT EXISTS idx_chat_turns_user_created_at
    ON chat_turns (user_key, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_chat_turns_created_at
    ON chat_turns (created_at);
