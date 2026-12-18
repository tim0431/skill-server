"""平台问题：技能任务里模型用 report_platform_issue 上报的脚本/工具/平台缺陷。

只给管理员看，不进记忆、不对用户展示。worker（nobody）只追加 issues.jsonl；处理状态由门户写 status.json。
"""
import hashlib
import json
import os
import re
import threading
from pathlib import Path

import db

DIR = Path(__file__).resolve().parent / 'platform_issues'
LOG = DIR / 'issues.jsonl'
STATE = DIR / 'status.json'
NOTES = DIR / 'notes.json'   # 管理员整理的标题/组件/修复情况（按 id），可选
STATUSES = ('open', 'done')
MAX_BYTES = 4 * 1024 * 1024
_LOCK = threading.Lock()


def init():
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DIR, 0o777)            # worker 以 nobody 运行，须能在此创建/追加 issues.jsonl
    except OSError:
        pass


def _state():
    try:
        d = json.loads(STATE.read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _rows():
    try:
        with LOG.open('rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - MAX_BYTES))
            raw = f.read().decode('utf-8', 'replace')
    except OSError:
        return []
    out = []
    for ln in raw.splitlines():
        ln = ln.strip()
        try:
            r = json.loads(ln) if ln else None
        except ValueError:
            continue
        if isinstance(r, dict) and r.get('text'):
            r['id'] = hashlib.sha256(ln.encode('utf-8')).hexdigest()[:16]
            out.append(r)
    return out


_CODE = re.compile(r'[A-Za-z_][\w\-]*\.(?:py|js|json|jsonl|md|txt|csv|html|docx)\b|\b(?:review_paths|review_cross|review_b|review_c|run_shell|write_file|parallel_subagents|term_semantic_audit|task)\b')
_HOW = re.compile(r'绕过|规避|改用|手工|手动|须先|需先|先把|monkeypatch|另建|另存|补写|回填|再跑|改名')
_FIX = re.compile(r'^建议|应改|应当|最好')


def _split(t):
    """把一段长文字切成要点：按 ①②…、句号、分号分开。"""
    t = re.sub(r'\s+', ' ', str(t or '')).strip()
    t = re.sub(r'([①②③④⑤⑥⑦⑧⑨⑩])', r'\n\1', t)
    parts = []
    for seg in t.split('\n'):
        parts += [x.strip() for x in re.split(r'(?<=[。；;])\s*', seg) if x.strip()]
    return [x.rstrip('；;') for x in parts if len(x.strip('。；; ')) > 1]


def _view(r):
    """给列表和详情用的可读字段：title 一句话、sections 分段、refs 涉及的脚本/文件。"""
    raw = str(r.get('text') or '')
    if r.get('symptom'):
        secs = [(k, v) for k, v in (('现象', r.get('symptom')), ('影响', r.get('impact')),
                                     ('模型的绕过办法', r.get('workaround')), ('修复建议', r.get('suggestion')))
                if str(v or '').strip()]
        title = str(r['title'])
        sections = [{'label': k, 'items': _split(v)} for k, v in secs] or [{'label': '现象', 'items': _split(raw)}]
    else:
        body = re.sub(r'^-\s*\[\d{4}-\d{2}-\d{2}\]\s*', '', raw).strip()
        m = re.match(r'^[^：:。；]{0,40}?(?:流程坑|踩坑|经验|注意事项?|平台坑位|平台限制|备忘|教训|要点|收尾)[^：:]{0,12}[：:]\s*', body)
        if m:
            body = body[m.end():]
        body = re.sub(r'^——+', '', body).strip()
        items = _split(body)
        how = [x for x in items if _HOW.search(x)]
        fix = [x for x in items if _FIX.search(x) and x not in how]
        what = [x for x in items if x not in how and x not in fix]
        first = (what or items or [body])[0]
        title = r.get('title') or (re.split(r'[，,：:（(]', first, 1)[0] if len(first) > 60 else first)
        if len(title) < 8 and not r.get('title'):
            title = first
        title = title.rstrip('。；; ')
        if len(title) > 60:
            title = title[:58] + '…'
        sections = [{'label': k, 'items': v} for k, v in (('现象', what), ('模型的绕过办法', how), ('修复建议', fix)) if v]
    refs = []
    for x in _CODE.findall(raw):
        if x not in refs:
            refs.append(x)
    r['title'] = title
    r['sections'] = sections
    r['refs'] = refs[:8]
    r['origin_label'] = '历史记忆迁移' if str(r.get('origin') or '').startswith('memory:') else '任务上报'
    if r.get('component') in ('', '历史记忆迁移'):
        r['component'] = ' / '.join(refs[:2])
    return r


def _notes():
    try:
        d = json.loads(NOTES.read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def list_admin(status=None, limit=500):
    st = _state()
    notes = _notes()
    rows = []
    for r in _rows():
        s = st.get(r['id']) or {}
        r['status'] = s.get('status') or 'open'
        r['handled_by'], r['handled'] = s.get('by') or '', s.get('at') or ''
        if status and r['status'] != status:
            continue
        rows.append(r)
    rows.sort(key=lambda r: str(r.get('ts') or ''), reverse=True)
    rows = rows[:limit]
    tids = sorted({str(r.get('task') or '') for r in rows if r.get('task')})
    users = sorted({str(r.get('user') or '') for r in rows if r.get('user')})
    tmap, umap = {}, {}
    if tids:
        for t in db.q('SELECT id,title,kind,status FROM tasks WHERE id IN (%s)' % ','.join('?' * len(tids)), tuple(tids)):
            tmap[t['id']] = t
    if users:
        for u in db.q('SELECT username,display_name FROM users WHERE username IN (%s)' % ','.join('?' * len(users)), tuple(users)):
            umap[u['username']] = u['display_name'] or ''
    for r in rows:
        t = tmap.get(r.get('task')) or {}
        r['task_title'], r['task_kind'], r['task_status'] = t.get('title') or '', t.get('kind') or '', t.get('status') or ''
        r['display_name'] = umap.get(r.get('user'), '')
        n = notes.get(r['id']) or {}
        for k in ('title', 'component', 'fixed'):
            if n.get(k):
                r[k] = n[k]
        _view(r)
    return rows


def open_count():
    st = _state()
    return sum(1 for r in _rows() if (st.get(r['id']) or {}).get('status', 'open') == 'open')


def set_status(iid, status, actor):
    if status not in STATUSES:
        raise ValueError('状态无效')
    if not any(r['id'] == iid for r in _rows()):
        return False
    with _LOCK:
        st = _state()
        if status == 'done':
            st[iid] = {'status': 'done', 'by': actor, 'at': db.now()}
        else:
            st.pop(iid, None)
        tmp = STATE.with_name('.status.%d.tmp' % os.getpid())
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(tmp, STATE)
    return True
