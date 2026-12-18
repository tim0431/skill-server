"""任务问题反馈：用户在任务详情页提交，管理控制台查看并标记处理。

与「上传定稿」的定稿反馈（feedback.py）无关；这里只记录用户写的文字意见。
"""
import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_reports (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    username   TEXT NOT NULL,
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'open',
    created    TEXT NOT NULL,
    handled_by TEXT,
    handled    TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_reports_task ON task_reports(task_id);
CREATE INDEX IF NOT EXISTS idx_task_reports_status ON task_reports(status, id);
"""
_READY = False
STATUSES = ("open", "done")


def _ensure():
    global _READY
    if _READY:
        return
    with db._LOCK:
        db._CONN.executescript(_SCHEMA)
        db._CONN.commit()
    _READY = True


def add(task_id, username, text):
    _ensure()
    return db.x("INSERT INTO task_reports(task_id,username,text,status,created) VALUES(?,?,?,'open',?)",
                (task_id, username, text, db.now()))


def recent_count(username, minutes=60):
    _ensure()
    row = db.one("SELECT COUNT(*) AS n FROM task_reports WHERE username=? "
                 "AND created >= datetime('now','localtime',?)", (username, "-%d minutes" % minutes))
    return int(row["n"]) if row else 0


def for_task(task_id, username=None):
    _ensure()
    sql = "SELECT id,username,text,status,created,handled FROM task_reports WHERE task_id=?"
    args = [task_id]
    if username:
        sql += " AND username=?"
        args.append(username)
    return db.q(sql + " ORDER BY id DESC LIMIT 50", tuple(args))


def list_admin(status=None, limit=500):
    _ensure()
    sql = ("SELECT r.id,r.task_id,r.username,r.text,r.status,r.created,r.handled_by,r.handled,"
           "COALESCE(t.title,'') AS task_title,COALESCE(t.kind,'') AS task_kind,"
           "COALESCE(t.status,'') AS task_status,COALESCE(u.display_name,'') AS display_name "
           "FROM task_reports r LEFT JOIN tasks t ON t.id=r.task_id "
           "LEFT JOIN users u ON u.username=r.username")
    args = ()
    if status:
        sql += " WHERE r.status=?"
        args = (status,)
    return db.q(sql + " ORDER BY r.id DESC LIMIT ?", args + (int(limit),))


def open_count():
    _ensure()
    row = db.one("SELECT COUNT(*) AS n FROM task_reports WHERE status='open'")
    return int(row["n"]) if row else 0


def set_status(rid, status, actor):
    _ensure()
    if status not in STATUSES:
        raise ValueError("状态无效")
    if status == "done":
        sql, args = "UPDATE task_reports SET status='done',handled_by=?,handled=? WHERE id=?", (actor, db.now(), rid)
    else:
        sql, args = "UPDATE task_reports SET status='open',handled_by=NULL,handled=NULL WHERE id=?", (rid,)
    with db._LOCK:
        cur = db._CONN.execute(sql, args)
        db._CONN.commit()
        return cur.rowcount
