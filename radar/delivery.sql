CREATE TABLE IF NOT EXISTS bot_recipients (project TEXT PRIMARY KEY, recipient INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS bot_settings (
    project TEXT, recipient INTEGER, settings TEXT NOT NULL, paused INTEGER DEFAULT 0,
    next_update INTEGER DEFAULT 0,
    PRIMARY KEY (project,recipient)
);

-- Keep a content-free delivery key even when erasure removes all its inputs.
CREATE TABLE IF NOT EXISTS bot_delivery (
    id INTEGER PRIMARY KEY, project TEXT, recipient INTEGER, change_id TEXT,
    queued REAL, urgent INTEGER, status TEXT, attempted REAL, message_id INTEGER,
    UNIQUE (project,recipient,change_id)
);
CREATE INDEX IF NOT EXISTS bot_queue ON bot_delivery(project,recipient,status,queued);
CREATE TABLE IF NOT EXISTS bot_cards (
    delivery INTEGER REFERENCES bot_delivery ON DELETE CASCADE,
    assessment_id TEXT REFERENCES assessments ON DELETE CASCADE,
    PRIMARY KEY (delivery,assessment_id)
);
CREATE INDEX IF NOT EXISTS bot_assessment ON bot_cards(assessment_id);
-- Other messages of the bot. Their numbers tell whether an unconfirmed card has reached the chat.
CREATE TABLE IF NOT EXISTS bot_replies (
    project TEXT, recipient INTEGER, message_id INTEGER, at REAL, PRIMARY KEY (project,recipient,message_id)
);

-- One quiet notice per uninterrupted gap, even if the chat process restarts.
CREATE TABLE IF NOT EXISTS bot_outages (
    project TEXT, recipient INTEGER, source TEXT, gap TEXT NOT NULL,
    PRIMARY KEY(project,recipient,source),
    FOREIGN KEY(project,source) REFERENCES grants ON DELETE CASCADE
);
