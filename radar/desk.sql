-- One round of the stream. Finished stages are kept, so a restart neither pays nor chooses again.
CREATE TABLE IF NOT EXISTS desk_slots (
    project TEXT NOT NULL, slot TEXT NOT NULL, at TEXT NOT NULL, state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0, progress TEXT NOT NULL,
    PRIMARY KEY (project,slot)
);
