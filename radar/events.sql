CREATE TABLE IF NOT EXISTS event_edits (
    id INTEGER PRIMARY KEY,
    project TEXT NOT NULL,
    at TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    from_change TEXT,
    to_change TEXT,
    subject_fact TEXT,
    target_fact TEXT,
    undoes INTEGER REFERENCES event_edits ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS event_inputs (
    edit INTEGER NOT NULL REFERENCES event_edits ON DELETE CASCADE,
    project TEXT NOT NULL,
    source TEXT NOT NULL,
    observation INTEGER NOT NULL REFERENCES observations ON DELETE CASCADE,
    fact TEXT NOT NULL,
    PRIMARY KEY (edit, fact),
    FOREIGN KEY(project,source) REFERENCES grants ON DELETE CASCADE
);

CREATE TRIGGER IF NOT EXISTS forget_event_edit AFTER DELETE ON event_inputs
BEGIN
    DELETE FROM event_edits WHERE id=old.edit;
END;
