"""Dated feedback for an authenticated project user. Times come from the server."""
from .archive import utc
from .assessments import Assessments


ACTIONS = ("save", "write", "miss", "late", "known", "repeat", "error", "published", "like")


class Feedback:
    def __init__(self, archive):
        self.db = Assessments(archive).db
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS feedback (
                project TEXT NOT NULL, user TEXT NOT NULL, key TEXT NOT NULL,
                assessment_id TEXT REFERENCES assessments ON DELETE CASCADE,
                action TEXT NOT NULL, active INTEGER NOT NULL, reason TEXT, at TEXT NOT NULL,
                PRIMARY KEY(project, user, key)
            )""")
        self.db.execute("CREATE INDEX IF NOT EXISTS feedback_target ON feedback(assessment_id)")

    def record(self, project, user, assessment_id, action, *, key, at, undo=False, reason=None):
        if (action not in ACTIONS or not isinstance(assessment_id, str) or type(undo) is not bool
                or (reason is not None and (not isinstance(reason, str) or len(reason) > 500))):
            raise ValueError("Недопустимая отметка")
        return self._append(project, user, key, assessment_id, action, not undo, reason, at)

    def set_learning(self, project, user, enabled, *, key, at):
        if type(enabled) is not bool:
            raise ValueError("Нужно указать состояние обучения")
        return self._append(project, user, key, None, "learning", enabled, None, at)

    def learning(self, project, user, *, at):
        row = self.db.execute("""
            SELECT active FROM feedback WHERE project=? AND user=? AND at<=? AND action='learning'
            ORDER BY at DESC,rowid DESC LIMIT 1""", (project, user, utc(at).rstrip("Z"))).fetchone()
        return row is None or bool(row[0])

    def _append(self, project, user, key, target, action, active, reason, at):
        scope = project, user, key
        if not all(isinstance(s, str) and s.strip() for s in scope):
            raise ValueError("Нужны проект, пользователь и ключ повтора")
        command = target, action, active, reason
        timestamp = utc(at).rstrip("Z")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if target is not None and not self.db.execute("""
                    SELECT 1 FROM assessments WHERE project=? AND assessment_id=? AND at<=?
                    AND status!='pending'""", (project, target, timestamp)).fetchone():
                raise PermissionError("Оценка недоступна")
            previous = self.db.execute("""
                SELECT assessment_id,action,active,reason FROM feedback
                WHERE project=? AND user=? AND key=?""", scope).fetchone()
            if previous:
                if tuple(previous) != command:
                    raise ValueError("Ключ уже использован для другой команды")
                return False
            self.db.execute("INSERT INTO feedback VALUES (?,?,?,?,?,?,?,?)", (*scope, *command, timestamp))
            return True

    def list(self, project, user, *, at):
        rows = self.db.execute("""
            SELECT assessment_id,action,reason,at || 'Z' AS at FROM (
                SELECT *, rowid AS id, row_number() OVER (
                    PARTITION BY assessment_id,action ORDER BY at DESC,rowid DESC) AS position
                FROM feedback WHERE project=? AND user=? AND at<=? AND assessment_id IS NOT NULL)
            WHERE position=1 AND active ORDER BY at,id""", (project, user, utc(at).rstrip("Z")))
        return [dict(row) for row in rows]
