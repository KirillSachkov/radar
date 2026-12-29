-- What event a judged publication tells about. A channel post adds its voice to that event.
CREATE TABLE IF NOT EXISTS desk_events (
    assessment_id TEXT PRIMARY KEY REFERENCES assessments ON DELETE CASCADE,
    project TEXT NOT NULL, source TEXT NOT NULL, at TEXT NOT NULL, event TEXT NOT NULL,
    channel TEXT, post TEXT
);
CREATE INDEX IF NOT EXISTS events_by_date ON desk_events(project,at);
