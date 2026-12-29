CREATE TABLE IF NOT EXISTS erased (
    source TEXT NOT NULL, external_id TEXT NOT NULL,
    PRIMARY KEY(source,external_id)
);
