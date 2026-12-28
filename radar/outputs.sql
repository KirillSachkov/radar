CREATE TABLE IF NOT EXISTS output_log (
    id INTEGER PRIMARY KEY,
    project TEXT NOT NULL, edition_id TEXT NOT NULL,
    kind TEXT NOT NULL, recipient TEXT NOT NULL,
    language TEXT NOT NULL, purpose TEXT NOT NULL, access TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    outcome TEXT NOT NULL DEFAULT '{"status":"unknown"}'
);
CREATE INDEX IF NOT EXISTS output_history ON output_log(project,id);
CREATE TABLE IF NOT EXISTS output_claims (
    token TEXT PRIMARY KEY, attempt INTEGER NOT NULL REFERENCES output_log
);

CREATE TABLE IF NOT EXISTS output_readers (
    project TEXT NOT NULL, mailbox TEXT NOT NULL, recipient TEXT NOT NULL, access TEXT NOT NULL,
    PRIMARY KEY(project, mailbox, recipient, access)
);
