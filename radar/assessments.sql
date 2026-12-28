CREATE TABLE IF NOT EXISTS assessments (
    assessment_id TEXT PRIMARY KEY, project TEXT NOT NULL, revision TEXT NOT NULL,
    at TEXT NOT NULL, status TEXT NOT NULL, snapshot TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS assessments_by_project ON assessments(project,at);
CREATE INDEX IF NOT EXISTS pending_changes ON assessments(project,revision,json_extract(snapshot,'$.change_id'))
    WHERE status='pending';
CREATE TABLE IF NOT EXISTS assessment_inputs (
    assessment_id TEXT REFERENCES assessments ON DELETE CASCADE,
    project TEXT NOT NULL, source TEXT NOT NULL,
    version INTEGER REFERENCES versions ON DELETE CASCADE,
    PRIMARY KEY (assessment_id,version),
    FOREIGN KEY(project,source) REFERENCES grants ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS assessment_grants ON assessment_inputs(project,source);
CREATE INDEX IF NOT EXISTS assessment_versions ON assessment_inputs(version);
CREATE TRIGGER IF NOT EXISTS expire_assessment AFTER DELETE ON assessment_inputs
BEGIN
    DELETE FROM assessments WHERE assessment_id=OLD.assessment_id;
END;
CREATE TRIGGER IF NOT EXISTS expire_policy_assessments AFTER DELETE ON model_policy
BEGIN
    DELETE FROM assessment_inputs WHERE project=OLD.project AND source=OLD.source;
END;

CREATE TABLE IF NOT EXISTS editions (
    edition_id TEXT PRIMARY KEY, project TEXT NOT NULL, at TEXT NOT NULL, snapshot TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS editions_by_project ON editions(project,at);
CREATE TABLE IF NOT EXISTS edition_inputs (
    edition_id TEXT REFERENCES editions ON DELETE CASCADE,
    assessment_id TEXT REFERENCES assessments ON DELETE CASCADE,
    PRIMARY KEY (edition_id,assessment_id)
);
CREATE INDEX IF NOT EXISTS edition_members ON edition_inputs(assessment_id);
CREATE TRIGGER IF NOT EXISTS expire_edition AFTER DELETE ON edition_inputs
BEGIN
    DELETE FROM editions WHERE edition_id=OLD.edition_id;
END;
