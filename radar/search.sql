CREATE TABLE IF NOT EXISTS search_docs (
    id INTEGER PRIMARY KEY,
    project TEXT NOT NULL, source TEXT NOT NULL,
    version INTEGER NOT NULL REFERENCES versions ON DELETE CASCADE,
    published TEXT, ready_at TEXT, UNIQUE(project,version),
    FOREIGN KEY(project,source) REFERENCES model_policy ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS docs_by_source ON search_docs(project,source);
CREATE INDEX IF NOT EXISTS docs_by_version ON search_docs(version);
CREATE VIRTUAL TABLE IF NOT EXISTS search_words USING fts5(body);
CREATE TRIGGER IF NOT EXISTS expire_words AFTER DELETE ON search_docs
BEGIN
    DELETE FROM search_words WHERE rowid=OLD.id;
END;

CREATE TABLE IF NOT EXISTS search_links (
    doc INTEGER NOT NULL REFERENCES search_docs ON DELETE CASCADE,
    space TEXT NOT NULL, key TEXT NOT NULL REFERENCES model_cache ON DELETE CASCADE,
    ready_at TEXT, PRIMARY KEY(doc,space)
);
CREATE INDEX IF NOT EXISTS links_by_key ON search_links(key);
CREATE TABLE IF NOT EXISTS search_bands (
    space TEXT NOT NULL, band INTEGER NOT NULL,
    key TEXT NOT NULL REFERENCES model_cache ON DELETE CASCADE,
    PRIMARY KEY(space,band,key)
);
CREATE INDEX IF NOT EXISTS bands_by_key ON search_bands(key);

CREATE TABLE IF NOT EXISTS search_progress (
    project TEXT NOT NULL, mode TEXT NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY(project,mode)
);
