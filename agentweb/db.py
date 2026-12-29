"""门户数据库：账号、会话、任务、用量。

单文件 SQLite + WAL，一把全局锁串行化写入（50 人量级足够，不需要连接池）。
"""
import re
import sqlite3
import threading
import time
from pathlib import Path

_LOCK = threading.RLock()
_CONN = None

# 新建账号：小写字母开头，仅小写字母/数字，最长40位。
USERNAME_RE = re.compile(r"^[a-z][a-z0-9]{0,39}$")
# 管理既有账号：兼容历史账号中的大写、下划线、点、连字符。
LEGACY_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,40}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username  TEXT PRIMARY KEY,
    pwd       TEXT NOT NULL,
    role      TEXT NOT NULL DEFAULT 'user',
    active    INTEGER NOT NULL DEFAULT 1,
    created   TEXT NOT NULL,
    last_login TEXT,
    display_name TEXT NOT NULL DEFAULT '',
    must_change INTEGER NOT NULL DEFAULT 0,
    password_updated TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token   TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    created TEXT NOT NULL,
    expires TEXT NOT NULL,
    ua      TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(username);
CREATE TABLE IF NOT EXISTS account_audit (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL,
    actor  TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON account_audit(ts);
CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    username    TEXT NOT NULL,
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL,
    title       TEXT,
    params      TEXT,
    upstream_id TEXT,
    result      TEXT,
    error       TEXT,
    created     TEXT NOT NULL,
    started     TEXT,
    finished    TEXT,
    tokens      INTEGER NOT NULL DEFAULT 0,
    cost        REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_user ON tasks(username, created);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE TABLE IF NOT EXISTS usage (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    username TEXT NOT NULL,
    task_id TEXT,
    kind    TEXT,
    tokens_in  INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost    REAL NOT NULL DEFAULT 0,
    note    TEXT
);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);
CREATE TABLE IF NOT EXISTS user_model_keys (
  username TEXT PRIMARY KEY,
  api_key TEXT NOT NULL DEFAULT '',
  base_url TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT '',
  updated TEXT
);

CREATE TABLE IF NOT EXISTS skill_state (
    skill_id TEXT PRIMARY KEY,
    disabled INTEGER NOT NULL DEFAULT 0 CHECK(disabled IN (0,1)),
    updated_by TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_chat (
    skill_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
    updated_by TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_order (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    ids TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    updated_by TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_names (
    skill_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated TEXT NOT NULL
);
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def init(path):
    """打开（必要时创建）数据库。旧库按需增列，可重复执行。"""
    global _CONN
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    _CONN = sqlite3.connect(str(p), check_same_thread=False, timeout=30)
    _CONN.row_factory = sqlite3.Row
    with _LOCK:
        _CONN.execute("PRAGMA journal_mode=WAL")
        _CONN.execute("PRAGMA synchronous=NORMAL")
        _CONN.executescript(SCHEMA)
        _migrate_users()
        _migrate_usage()
        _CONN.commit()
    return _CONN


def _migrate_usage():
    # 2026-12-02 计费补漏：记账行带模型调用次数，管理页不再把「记账条数」当调用次数
    have = {r["name"] for r in _CONN.execute("PRAGMA table_info(usage)").fetchall()}
    if "calls" not in have:
        _CONN.execute("ALTER TABLE usage ADD COLUMN calls INTEGER NOT NULL DEFAULT 0")
        _CONN.commit()


def _migrate_users():
    """幂等补齐 users 新增列；旧账号保持 must_change=0。"""
    have = {r["name"] for r in _CONN.execute("PRAGMA table_info(users)").fetchall()}
    for col, ddl in (
            ("display_name", "ALTER TABLE users ADD COLUMN display_name TEXT NOT NULL DEFAULT ''"),
            ("must_change", "ALTER TABLE users ADD COLUMN must_change INTEGER NOT NULL DEFAULT 0"),
            ("password_updated", "ALTER TABLE users ADD COLUMN password_updated TEXT")):
        if col not in have:
            _CONN.execute(ddl)



def q(sql, args=()):
    """查询，返回 dict 列表。"""
    with _LOCK:
        cur = _CONN.execute(sql, args)
        return [dict(r) for r in cur.fetchall()]


def one(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql, args=()):
    """写入，返回 lastrowid 或受影响行数。"""
    with _LOCK:
        cur = _CONN.execute(sql, args)
        _CONN.commit()
        return cur.lastrowid if cur.lastrowid else cur.rowcount


# ---------------------------------------------------------------- 账号

_USER_SET_COLS = frozenset((
    "pwd", "role", "active", "display_name", "must_change",
    "password_updated", "last_login"))


def normalize_new_username(name):
    """新建账号用户名：小写、字母开头、字母数字、最长40位。"""
    if not isinstance(name, str):
        raise ValueError("用户名格式无效")
    s = name.strip().lower()
    if not USERNAME_RE.fullmatch(s):
        raise ValueError("用户名须以小写字母开头，仅含小写字母和数字，最长40位")
    return s


def normalize_existing_username(name):
    """管理既有账号：保留历史账号可用字符（大写、_ . -）。"""
    if not isinstance(name, str):
        raise ValueError("用户名格式无效")
    s = name.strip()
    if not LEGACY_USERNAME_RE.fullmatch(s):
        raise ValueError("用户名只能包含字母数字与 _. -")
    return s


def normalize_display_name(name):
    """显示姓名：0-60 字，不含控制字符/换行；空串表示恢复未设置。"""
    import unicodedata
    if not isinstance(name, str):
        raise ValueError("显示姓名必须为文本")
    s = name.strip()
    if len(s) > 60:
        raise ValueError("显示姓名限60字以内")
    for c in s:
        cat = unicodedata.category(c)
        if cat.startswith("C") or cat in ("Zl", "Zp"):
            raise ValueError("显示姓名不得包含换行或控制字符")
    return s


def _user_row(name):
    """精确匹配优先，其次大小写不敏感（仅用于既有账号兼容）。"""
    row = one("SELECT * FROM users WHERE username=?", (name,))
    if row:
        return row
    key = str(name).casefold()
    for r in q("SELECT * FROM users"):
        if r["username"].casefold() == key:
            return r
    return None


def _user_conflict(name):
    key = str(name).casefold()
    for r in q("SELECT username FROM users"):
        if r["username"].casefold() == key:
            return True
    return False


def _audit(actor, action, target, detail=""):
    """只记录安全元数据：不含密码、口令哈希或任务正文。"""
    _CONN.execute("INSERT INTO account_audit(ts,actor,action,target,detail) VALUES(?,?,?,?,?)",
                  (now(), str(actor)[:40], str(action)[:20], str(target)[:40], str(detail)[:200]))


def user_get(name):
    return one("SELECT * FROM users WHERE username=?", (name,))


def user_resolve(name):
    """管理动作解析账号：精确优先，兼容旧账号大小写差异。"""
    return _user_row(name)


def user_add(name, pwd, role="user", display_name="", must_change=False):
    """新增账号；默认不强制改密，保持既有调用与测试夹具语义。"""
    display_name = normalize_display_name(display_name)
    return x("INSERT INTO users(username,pwd,role,active,created,display_name,must_change) "
             "VALUES(?,?,?,1,?,?,?)",
             (name, pwd, role, now(), display_name, 1 if must_change else 0))


def user_set(name, **kw):
    if not kw:
        return 0
    bad = set(kw) - _USER_SET_COLS
    if bad:
        raise ValueError("不允许修改字段：%s" % ",".join(sorted(bad)))
    cols = ", ".join("%s=?" % k for k in kw)
    return x("UPDATE users SET %s WHERE username=?" % cols, tuple(kw.values()) + (name,))


def set_user_model_key(actor, username, api_key, base_url="", model=""):
    """写入或清除个人模型 Key；空串表示清除（回落服务器默认 Key）。"""
    if not api_key:
        x("DELETE FROM user_model_keys WHERE username=?", (username,))
        return
    x("INSERT INTO user_model_keys(username,api_key,base_url,model,updated_by,updated) "
      "VALUES(?,?,?,?,?,?) ON CONFLICT(username) DO UPDATE SET api_key=excluded.api_key,"
      "base_url=excluded.base_url,model=excluded.model,updated_by=excluded.updated_by,updated=excluded.updated",
      (username, api_key, base_url, model, actor, now()))


def user_model_key(username):
    rows = q("SELECT api_key,base_url,model FROM user_model_keys WHERE username=?", (username,))
    return rows[0] if rows else None


def user_list():
    """账号清单，不含口令哈希；附带任务与会话计数。"""
    rows = q("SELECT u.username,u.role,u.active,u.created,u.last_login,"
             "u.display_name,u.must_change,u.password_updated,"
             "COALESCE(k.api_key,'') AS model_key,COALESCE(k.model,'') AS model_name,"
             "COALESCE(k.updated,'') AS key_updated,COALESCE(k.updated_by,'') AS key_updated_by,"
             "(SELECT COUNT(*) FROM tasks t WHERE t.username=u.username) AS task_count,"
             "(SELECT COUNT(*) FROM tasks t WHERE t.username=u.username "
             " AND t.status IN ('queued','running')) AS active_tasks,"
             "(SELECT COUNT(*) FROM tasks t WHERE t.username=u.username "
             " AND t.status='paused') AS paused_tasks,"
             "(SELECT COUNT(*) FROM sessions s WHERE s.username=u.username) AS session_count "
             "FROM users u LEFT JOIN user_model_keys k ON k.username=u.username "
             "ORDER BY u.created")
    for row in rows:
        key = row.pop('model_key', '') or ''
        row['has_model_key'] = bool(key)
        row['model_key_hint'] = (key[:6] + '…' + key[-4:]) if len(key) > 12 else ('已设置' if key else '')
    return rows


def user_count():
    r = one("SELECT COUNT(*) AS n FROM users WHERE role='user'")
    return r["n"] if r else 0


def admin_create_user(actor, name, pwd_hash, role="user", display_name=""):
    """管理员建号：默认强制首改密；大小写冲突拒绝，绝不覆盖。"""
    name = normalize_new_username(name)
    if role not in ("user", "admin"):
        raise ValueError("角色无效")
    display_name = normalize_display_name(display_name)
    with _LOCK:
        if _user_conflict(name):
            raise ValueError("账号已存在")
        try:
            _CONN.execute("INSERT INTO users(username,pwd,role,active,created,display_name,"
                          "must_change) VALUES(?,?,?,1,?,?,1)",
                          (name, pwd_hash, role, now(), display_name))
            _audit(actor, "create", name,
                   "role=%s display_name=%s" % (role, "set" if display_name else "empty"))
            _CONN.commit()
        except Exception:
            _CONN.rollback()
            raise
    return name


def admin_reset_password(actor, name, pwd_hash):
    """重置口令：与撤销会话同一事务提交，并置 must_change=1。"""
    with _LOCK:
        row = _user_row(name)
        if not row:
            return None
        try:
            _CONN.execute("UPDATE users SET pwd=?,must_change=1,password_updated=? "
                          "WHERE username=?", (pwd_hash, now(), row["username"]))
            _CONN.execute("DELETE FROM sessions WHERE username=?", (row["username"],))
            _audit(actor, "reset", row["username"], "must_change=1 sessions_revoked=1")
            _CONN.commit()
        except Exception:
            _CONN.rollback()
            raise
    return row["username"]


def admin_set_active(actor, name, active):
    """显式幂等启停；停用时撤销会话，最后一个活动管理员受保护。"""
    if not isinstance(active, bool):
        raise ValueError("active 须为布尔值")
    with _LOCK:
        row = _user_row(name)
        if not row:
            return "missing"
        if (not active and row["role"] == "admin" and int(row["active"] or 0)):
            n = _CONN.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0]
            if n <= 1:
                return "last_admin"
        try:
            _CONN.execute("UPDATE users SET active=? WHERE username=?",
                          (1 if active else 0, row["username"]))
            if not active:
                _CONN.execute("DELETE FROM sessions WHERE username=?", (row["username"],))
            _audit(actor, "activate" if active else "deactivate", row["username"],
                   "sessions_revoked=%d" % (0 if active else 1))
            _CONN.commit()
        except Exception:
            _CONN.rollback()
            raise
    return "ok"


def admin_set_profile(actor, name, display_name):
    """只改显示姓名，不触碰任务 owner / 用户 ID。"""
    display_name = normalize_display_name(display_name)
    with _LOCK:
        row = _user_row(name)
        if not row:
            return None
        try:
            _CONN.execute("UPDATE users SET display_name=? WHERE username=?",
                          (display_name, row["username"]))
            _audit(actor, "profile", row["username"],
                   "display_name=%s" % ("set" if display_name else "empty"))
            _CONN.commit()
        except Exception:
            _CONN.rollback()
            raise
    return row["username"]


def audit_list(limit=50):
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 50
    limit = max(1, min(limit, 200))
    return q("SELECT id,ts,actor,action,target,detail FROM account_audit "
             "ORDER BY id DESC LIMIT ?", (limit,))



# ---------------------------------------------------------------- 会话

def sess_add(token, username, expires, ua=""):
    return x("INSERT INTO sessions(token,username,created,expires,ua) VALUES(?,?,?,?,?)",
             (token, username, now(), expires, ua[:200]))


def sess_get(token):
    return one("SELECT * FROM sessions WHERE token=?", (token,))


def sess_del(token):
    return x("DELETE FROM sessions WHERE token=?", (token,))


def sess_purge():
    return x("DELETE FROM sessions WHERE expires < ?", (now(),))


def login_session(name, pwd_hash, token, expires, ua=""):
    """校验与建会话同锁原子完成：重置/停用与登录竞争时不会留下有效会话。"""
    with _LOCK:
        row = _user_row(name)
        if not row or not int(row["active"] or 0) or row["pwd"] != pwd_hash:
            return None
        try:
            _CONN.execute("INSERT INTO sessions(token,username,created,expires,ua) "
                          "VALUES(?,?,?,?,?)",
                          (token, row["username"], now(), expires, (ua or "")[:200]))
            _CONN.execute("UPDATE users SET last_login=? WHERE username=?",
                          (now(), row["username"]))
            _CONN.commit()
        except Exception:
            _CONN.rollback()
            raise
    return row


def password_change(name, old_hash, new_hash):
    """自助改密：以旧哈希做比较交换，更新与全量撤会话同一事务。"""
    with _LOCK:
        try:
            cur = _CONN.execute("UPDATE users SET pwd=?,must_change=0,password_updated=? "
                                "WHERE username=? AND pwd=?",
                                (new_hash, now(), name, old_hash))
            if cur.rowcount != 1:
                _CONN.rollback()
                return False
            _CONN.execute("DELETE FROM sessions WHERE username=?", (name,))
            _audit(name, "password_change", name, "sessions_revoked=1")
            _CONN.commit()
        except Exception:
            _CONN.rollback()
            raise
    return True



# ---------------------------------------------------------------- 门户技能开关

def skill_states():
    return {row['skill_id']:row for row in q('SELECT * FROM skill_state')}


def skill_set(skill_id, disabled, updated_by):
    if not isinstance(disabled,bool):raise ValueError('disabled须为布尔值')
    return x('INSERT INTO skill_state(skill_id,disabled,updated_by,updated) VALUES(?,?,?,?) '
             'ON CONFLICT(skill_id) DO UPDATE SET disabled=excluded.disabled, '
             'updated_by=excluded.updated_by,updated=excluded.updated',
             (skill_id,int(disabled),updated_by,now()))


# ---------------------------------------------------------------- 门户技能显示名称（不修改执行ID）

def skill_chat_map():
    return {row['skill_id']:bool(row['enabled']) for row in q('SELECT skill_id,enabled FROM skill_chat')}


def skill_chat_enabled(skill_id):
    """技能是否保留对话框：未设置时默认开启。"""
    rows = q('SELECT enabled FROM skill_chat WHERE skill_id=?', (skill_id,))
    return True if not rows else bool(rows[0]['enabled'])


def skill_chat_set(skill_id, enabled, updated_by):
    if not isinstance(enabled, bool):
        raise ValueError('enabled 须为布尔值')
    return x('INSERT INTO skill_chat(skill_id,enabled,updated_by,updated) VALUES(?,?,?,?) '
             'ON CONFLICT(skill_id) DO UPDATE SET enabled=excluded.enabled, '
             'updated_by=excluded.updated_by,updated=excluded.updated',
             (skill_id, int(enabled), updated_by, now()))


def skill_names():
    return {row['skill_id']:row for row in q('SELECT * FROM skill_names')}


def normalize_skill_name(name):
    import unicodedata
    if (not isinstance(name,str) or len(name.strip())>60 or
        any(unicodedata.category(c).startswith('C') or unicodedata.category(c) in ('Zl','Zp') for c in name)):
        raise ValueError('名称限60字以内，不得包含换行或不可见控制字符')
    return name.strip()


def skill_name_set(skill_id, name, updated_by):
    name=normalize_skill_name(name)
    if not name:return x('DELETE FROM skill_names WHERE skill_id=?',(skill_id,))
    return x('INSERT INTO skill_names(skill_id,name,updated_by,updated) VALUES(?,?,?,?) '
             'ON CONFLICT(skill_id) DO UPDATE SET name=excluded.name,updated_by=excluded.updated_by,updated=excluded.updated',
             (skill_id,name,updated_by,now()))


# ---------------------------------------------------------------- 全局技能卡片顺序

def skill_order_get():
    import json
    row=one('SELECT * FROM skill_order WHERE singleton=1')
    if not row:return {'ids':[],'revision':0,'updated_by':'','updated':''}
    return {**row,'ids':json.loads(row['ids'])}


def skill_order_save(ids, revision, updated_by):
    import json,re
    if (not isinstance(ids,list) or len(ids)>2000 or
        any(not isinstance(s,str) or not re.fullmatch(r'[A-Za-z0-9-]{1,120}',s) for s in ids) or
        len(set(ids))!=len(ids) or type(revision) is not int or revision<0):
        raise ValueError('排序数据无效')
    with _LOCK:
        old=skill_order_get()
        if old['revision']!=revision:return None
        # Keep absent upstream skills at the tail, so their saved position is
        # not erased when another administrator saves the current catalog.
        merged=ids+[s for s in old['ids'] if s not in set(ids)]
        x('INSERT INTO skill_order(singleton,ids,revision,updated_by,updated) VALUES(1,?,?,?,?) '
          'ON CONFLICT(singleton) DO UPDATE SET ids=excluded.ids,revision=excluded.revision, '
          'updated_by=excluded.updated_by,updated=excluded.updated',
          (json.dumps(merged),revision+1,updated_by,now()))
        return skill_order_get()


# ---------------------------------------------------------------- 任务

def task_add(tid, username, kind, title, params, admission_skill_id=None):
    import json
    # Final admission and local switch updates share the same lock: a closed
    # skill cannot slip through between request validation and task insertion.
    with _LOCK:
        if admission_skill_id:
            state=one('SELECT disabled FROM skill_state WHERE skill_id=?',(admission_skill_id,))
            if state and state['disabled']:raise ValueError('该技能已被管理员关闭，暂不能新建任务')
        return x("INSERT INTO tasks(id,username,kind,status,title,params,created) "
                 "VALUES(?,?,?,?,?,?,?)",
                 (tid, username, kind, "queued", title, json.dumps(params, ensure_ascii=False), now()))


def task_get(tid):
    return one("SELECT * FROM tasks WHERE id=?", (tid,))


def family_download_add(tid, parent, regions):
    """Reserve one immutable download per parent and region selection."""
    import json
    with _LOCK:
        existing=task_get(tid)
        if existing:
            params=json.loads(existing['params'])
            if (existing['kind']!='family' or existing['username']!=parent['username'] or
                params.get('family_parent')!=parent['id'] or params.get('regions')!=regions):
                raise ValueError('下载任务编号冲突')
            # 2026-11-25 修：原先只要记录存在就 return False，从不看状态——
            # 某地区组合下载失败/取消后，用户再点下载只会得到 ok:true/created:false，
            # 任务永远停在 failed，也没有 retry 路由可用（只能重跑整份分析换父 id）。
            # 现改为：已失败或已取消的同一组合，重置为 queued 并重新排队。
            if existing['status'] in ('failed','canceled'):
                x("UPDATE tasks SET status='queued', error='', started=NULL, finished=NULL, tokens=0, cost=0.0 "
                  "WHERE id=? AND status IN ('failed','canceled')", (tid,))
                return True
            return False
        source=json.loads(parent['params'])
        params={'family_phase':'download','family_parent':parent['id'],'regions':regions,
                'country':source['country'],'number':source['number']}
        task_add(tid,parent['username'],'family',parent['title']+' · 文书下载',params,admission_skill_id='patent-family-search')
        return True


# 列表排序：处理中（running/queued）最前，其次是等你回复的 paused，其余按提交时间倒序。
_TASK_ORDER = (" ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 "
               "WHEN 'paused' THEN 2 ELSE 3 END, created DESC ")


_HIDE_SUITE_CHILD = """ (params IS NULL OR params NOT LIKE '%"suite_parent"%') """


def task_list(username=None, limit=100):
    if username:
        return q("SELECT * FROM tasks WHERE username=? AND" + _HIDE_SUITE_CHILD + _TASK_ORDER + "LIMIT ?",
                 (username, limit))
    return q("SELECT * FROM tasks WHERE" + _HIDE_SUITE_CHILD + _TASK_ORDER + "LIMIT ?", (limit,))


TASK_STATUSES = frozenset(("queued", "running", "paused", "done", "failed", "canceled", "blocked"))


def task_list_admin(username=None, status=None, limit=200, offset=0):
    """管理员筛选任务；username 参数化，返回 (rows, total)。"""
    if status is not None and status not in TASK_STATUSES:
        raise ValueError("状态无效")
    where, args = [], []
    if username:
        where.append("username=?")
        args.append(username)
    if status:
        where.append("status=?")
        args.append(status)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = one("SELECT COUNT(*) AS n FROM tasks" + clause, tuple(args))
    rows = q("SELECT * FROM tasks" + clause +
             " ORDER BY created DESC, id DESC LIMIT ? OFFSET ?",
             tuple(args) + (int(limit), int(offset)))
    return rows, (total["n"] if total else 0)



def task_update(tid, **kw):
    cols = ", ".join("%s=?" % k for k in kw)
    return x("UPDATE tasks SET %s WHERE id=?" % cols, tuple(kw.values()) + (tid,))


def task_counts():
    return q("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")


def task_queue_pos(tid, kind):
    """同池中，排在该任务之前仍在等待的数量。"""
    row = one("SELECT created,status FROM tasks WHERE id=?", (tid,))
    if not row or row["status"] != "queued":
        return 0
    kinds = ('skill','oa') if kind in ('skill','oa') else ('proofread',) if kind=='proofread' else ('family',)
    marks = ",".join("?" * len(kinds))
    r = one("SELECT COUNT(*) AS n FROM tasks WHERE status='queued' AND kind IN (%s) "
            "AND created <= ?" % marks, tuple(kinds) + (row["created"],))
    return max(0, (r["n"] if r else 1) - 1)


def task_purge_before(ts):
    return x("DELETE FROM tasks WHERE created < ? AND status IN ('done','failed','canceled')", (ts,))


def task_transition(tid,old,new,**kw):
    # 2026-11-25 修：原实现无 rollback，写入失败直接抛给调用方。
    # jobs.py 的兜底分支在「runner 已抛异常」后再调一次本函数，二次抛异常会逃出
    # worker 的 while True、finally 只清 active —— 该 worker 线程永久退出，
    # 任务停在 running 直到重启。这里失败时回滚并返回 False，让调用方能继续。
    with _LOCK:
        cols=', '.join(k+'=?' for k in kw)
        sql='UPDATE tasks SET status=?'+(', '+cols if cols else '')+' WHERE id=? AND status=?'
        try:
            cur=_CONN.execute(sql,(new,*kw.values(),tid,old));_CONN.commit();return cur.rowcount==1
        except Exception:
            try:_CONN.rollback()
            except Exception:pass
            return False

# ---------------------------------------------------------------- 用量

def usage_add(username, task_id, kind, tokens_in, tokens_out, cost, note="", calls=0):
    return x("INSERT INTO usage(ts,username,task_id,kind,tokens_in,tokens_out,cost,note,calls) "
             "VALUES(?,?,?,?,?,?,?,?,?)",
             (now(), username, task_id, kind, int(tokens_in), int(tokens_out), float(cost), note, int(calls or 0)))


def usage_sum(day=None):
    if day:
        return one("SELECT COALESCE(SUM(tokens_in),0) AS ti, COALESCE(SUM(tokens_out),0) AS to_, "
                   "COALESCE(SUM(cost),0) AS cost, COUNT(*) AS n, COALESCE(SUM(calls),0) AS calls FROM usage WHERE ts LIKE ?",
                   (day + "%",))
    return one("SELECT COALESCE(SUM(tokens_in),0) AS ti, COALESCE(SUM(tokens_out),0) AS to_, "
               "COALESCE(SUM(cost),0) AS cost, COUNT(*) AS n, COALESCE(SUM(calls),0) AS calls FROM usage")


def usage_by_user(day=None):
    if day:
        return q("SELECT username, SUM(tokens_in) AS ti, SUM(tokens_out) AS to_, "
                 "SUM(cost) AS cost, COUNT(*) AS n, COALESCE(SUM(calls),0) AS calls FROM usage WHERE ts LIKE ? "
                 "GROUP BY username ORDER BY cost DESC", (day + "%",))
    return q("SELECT username, SUM(tokens_in) AS ti, SUM(tokens_out) AS to_, "
             "SUM(cost) AS cost, COUNT(*) AS n, COALESCE(SUM(calls),0) AS calls FROM usage GROUP BY username ORDER BY cost DESC")


def usage_daily(days=30):
    return q("SELECT substr(ts,1,10) AS d, SUM(tokens_in) AS ti, SUM(tokens_out) AS to_, "
             "SUM(cost) AS cost, COUNT(*) AS n, COALESCE(SUM(calls),0) AS calls FROM usage GROUP BY d ORDER BY d DESC LIMIT ?",
             (days,))
