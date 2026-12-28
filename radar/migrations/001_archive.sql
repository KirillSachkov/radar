CREATE TABLE grants (
    project TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY(project, source)
);
CREATE TABLE batches (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    mode TEXT NOT NULL,
    run TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    adapter_revision TEXT NOT NULL,
    digest TEXT NOT NULL,
    report TEXT,
    UNIQUE(source, mode, run)
);
CREATE TABLE cursors (
    source TEXT NOT NULL,
    mode TEXT NOT NULL,
    position TEXT NOT NULL,
    PRIMARY KEY(source, mode)
);
CREATE TABLE publications (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    UNIQUE(source, external_id)
);
CREATE TABLE versions (
    id INTEGER PRIMARY KEY,
    publication_id INTEGER NOT NULL REFERENCES publications,
    digest TEXT NOT NULL,
    content TEXT NOT NULL,
    UNIQUE(publication_id, digest)
);
CREATE TABLE observations (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches,
    version_id INTEGER NOT NULL REFERENCES versions,
    details TEXT NOT NULL,
    UNIQUE(batch_id, version_id)
);
CREATE INDEX observations_by_version ON observations(version_id);
CREATE TABLE quarantine (
    digest TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    payload TEXT NOT NULL
);
