"""站内提醒：管理员发给指定用户的一次性提醒；用户点「知道了」或「查看任务」后不再弹出。"""
import json
import os
import threading
import uuid
from pathlib import Path

import db

FILE = Path(__file__).resolve().parent / 'user_notices' / 'notices.json'
_LOCK = threading.Lock()


def _load():
    try:
        rows = json.loads(FILE.read_text(encoding='utf-8'))
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(rows):
    FILE.parent.mkdir(exist_ok=True)
    tmp = FILE.with_name('.notices.%d.tmp' % os.getpid())
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(tmp, FILE)


def add(username, title, body, task_id='', actor='admin'):
    n = {'id': uuid.uuid4().hex[:12], 'user': username, 'title': title, 'body': body,
         'task_id': task_id, 'by': actor, 'created': db.now(), 'read': ''}
    with _LOCK:
        rows = _load()
        rows.append(n)
        _save(rows)
    return n


def unread(username):
    return [{k: n.get(k, '') for k in ('id', 'title', 'body', 'task_id', 'created')}
            for n in _load() if n.get('user') == username and not n.get('read')]


def mark_read(username, nid):
    with _LOCK:
        rows = _load()
        hit = False
        for n in rows:
            if n.get('id') == nid and n.get('user') == username and not n.get('read'):
                n['read'] = db.now()
                hit = True
        if hit:
            _save(rows)
    return hit
