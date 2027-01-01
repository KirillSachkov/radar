CREATE TABLE IF NOT EXISTS model_policy (
    project TEXT NOT NULL, source TEXT NOT NULL, can_index INTEGER NOT NULL,
    providers TEXT NOT NULL, PRIMARY KEY(project,source),
    FOREIGN KEY(project,source) REFERENCES grants ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS model_limits (
    scope TEXT PRIMARY KEY, ceiling INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS model_cache (
    key TEXT PRIMARY KEY, value TEXT
);
CREATE TABLE IF NOT EXISTS model_inputs (
    key TEXT NOT NULL REFERENCES model_cache ON DELETE CASCADE,
    project TEXT NOT NULL, source TEXT NOT NULL,
    version INTEGER NOT NULL REFERENCES versions ON DELETE CASCADE,
    PRIMARY KEY(key,version),
    FOREIGN KEY(project,source) REFERENCES model_policy ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS inputs_by_policy ON model_inputs(project,source);
CREATE INDEX IF NOT EXISTS inputs_by_version ON model_inputs(version);
CREATE TRIGGER IF NOT EXISTS expire_result AFTER DELETE ON model_inputs
BEGIN
    DELETE FROM model_cache WHERE key=OLD.key;
END;

CREATE TABLE IF NOT EXISTS model_calls (
    id INTEGER PRIMARY KEY, project TEXT NOT NULL, stage TEXT NOT NULL, mode TEXT NOT NULL,
    request TEXT NOT NULL, provider TEXT NOT NULL, amount INTEGER NOT NULL,
    tokens INTEGER, cost INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS unsettled ON model_calls(project,request) WHERE cost IS NULL;
CREATE INDEX IF NOT EXISTS by_stage ON model_calls(project,stage,mode);

-- The owner's calendar day of a call, for the daily limit.
CREATE TABLE IF NOT EXISTS model_days (
    id INTEGER PRIMARY KEY REFERENCES model_calls, day TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS spending_by_day ON model_days(day);

-- Which model answered and how much of the request its provider had in the cache. No foreign key: a release without
-- this table must still be able to restore a copy made with it.
CREATE TABLE IF NOT EXISTS model_usage (
    id INTEGER PRIMARY KEY, model TEXT NOT NULL,
    prompt INTEGER NOT NULL, cached INTEGER NOT NULL, output INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS model_delay (
    provider TEXT PRIMARY KEY, earliest REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS model_slots (
    id INTEGER PRIMARY KEY, provider TEXT NOT NULL, expires REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS active_slots ON model_slots(provider,expires);

CREATE TABLE IF NOT EXISTS model_profile_calls (
    id INTEGER PRIMARY KEY REFERENCES model_calls,
    project TEXT NOT NULL, profile TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS profile_spending ON model_profile_calls(project,profile);
