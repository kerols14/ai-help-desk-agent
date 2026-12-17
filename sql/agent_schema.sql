-- AI Help Desk Agent: extra tables, added to the help desk's own SQLite database.
-- The agent never changes the help desk's tables' design. It only adds these two,
-- so both apps see the same tickets in real time.

-- One chat between an employee and the agent.
CREATE TABLE IF NOT EXISTS agent_conversations (
    conversation_id  INTEGER PRIMARY KEY,
    requester_id     INTEGER NOT NULL REFERENCES requesters(requester_id),
    mode             TEXT NOT NULL CHECK (mode IN ('offline', 'claude')),
    state            TEXT NOT NULL DEFAULT 'start',   -- where the offline agent is in the conversation
    outcome          TEXT NOT NULL DEFAULT 'open'
                     CHECK (outcome IN ('open', 'self_solved', 'ticket_created', 'answered')),
    ticket_id        INTEGER REFERENCES tickets(ticket_id),
    category         TEXT,                            -- the agent's triage
    priority         TEXT,
    confidence       REAL,
    article_slug     TEXT,                            -- the knowledge base article it suggested
    first_message    TEXT,
    api_messages     TEXT,                            -- Claude mode: the conversation as sent to the API (JSON)
    started_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

-- Every message, plus what the agent did behind the scenes (tool calls, triage) as JSON.
CREATE TABLE IF NOT EXISTS agent_messages (
    message_id       INTEGER PRIMARY KEY,
    conversation_id  INTEGER NOT NULL REFERENCES agent_conversations(conversation_id),
    role             TEXT NOT NULL CHECK (role IN ('user', 'agent')),
    content          TEXT NOT NULL,
    meta             TEXT,
    created_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_messages_conv ON agent_messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_agent_conv_outcome  ON agent_conversations(outcome);
