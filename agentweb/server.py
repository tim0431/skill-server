#!/usr/bin/env python3
"""专利工作门户：只开放三个功能入口（校对 / 检索同族 / OA 答复）。

设计约束（1.6 GB / 2 vCPU）：
  · 仅标准库，无第三方依赖；单进程 ThreadingHTTPServer。
  · 重活交给上游 skill-server 的既有队列，本进程只做鉴权、排队与产物收纳。
  · 工具白名单：路由只映射三条固定管道，不存在任意命令/任意 URL 入口。
"""
import argparse
import base64
import gzip
import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import threading as _threading
SHUTTING_DOWN = _threading.Event()
from pathlib import Path
from urllib.parse import urlparse, unquote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import auth      # noqa: E402
import db        # noqa: E402
import jobs      # noqa: E402
import pipes     # noqa: E402
import skill_runtime
import feedback  # noqa: E402
import proofread_editor  # noqa: E402
import task_reports  # noqa: E402
import platform_issues  # noqa: E402
import user_notices  # noqa: E402
import memory_dream  # noqa: E402
import selfcheck  # noqa: E402
sys.dont_write_bytecode = True

CFG = {}
FB_ENV = None
DREAM = None
STATIC = HERE / "static"
JOBS = None
_TID_RE = re.compile(r"^[0-9a-f]{16}$")
_ZIP_REBUILD_LOCK = threading.Lock()  # 同族 zip 重建串行化（见 _family_country_zips）
_SAFE_NAME = re.compile(r"^[^/\\\x00]{1,160}$")
FOLLOW_EXTS = frozenset({'docx','doc','pdf','txt','md','csv','xlsx','xls','json','png','jpg','jpeg'})  # 追问附件白名单（带点，下方用 .suffix 比对）
FOLLOW_EXTS = frozenset('.' + x for x in FOLLOW_EXTS)
# Shared workbench page: exactly these seven skill ids, nothing else is served.
WORKBENCH_SIDS = frozenset((
    "patent-family-claim-translation",
    "patent-drawing-translate",
    "terminology-upload",
    "patent-formal-review",
    "patent-writing",
    "patent-drawing",
    "patent-oa-translation",
    "patent-search",
    "patent-oa-transfer-fill",
    "aat-qa-denoise",
))
_LOGIN_FAIL = {}
_LOGIN_LOCK = threading.Lock()
# 同一办公室出口 IP 常有数十人共用：IP 维度阈值放宽，账号维度单独限流，
# 避免个别输错导致整间办公室首次成功登录被误锁。
_LOGIN_FAIL_USER = 8
_LOGIN_FAIL_IP = 100
_LOGIN_WINDOW = 600



def log_line(msg):
    try:
        with open(HERE / "access.log", "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def load_cfg(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _fail_count(key):
    with _LOGIN_LOCK:
        cnt, ts = _LOGIN_FAIL.get(key, (0, 0))
        if time.time() - ts >= _LOGIN_WINDOW:
            _LOGIN_FAIL.pop(key, None)
            return 0
        return cnt


def _fail_hit(key):
    ts_now = time.time()
    with _LOGIN_LOCK:
        cnt, ts = _LOGIN_FAIL.get(key, (0, 0))
        _LOGIN_FAIL[key] = ((cnt + 1) if ts_now - ts < _LOGIN_WINDOW else 1, ts_now)
        if len(_LOGIN_FAIL) > 4000:
            for k, (_, t) in list(_LOGIN_FAIL.items()):
                if ts_now - t >= _LOGIN_WINDOW:
                    _LOGIN_FAIL.pop(k, None)


def _fail_clear(*keys):
    with _LOGIN_LOCK:
        for k in keys:
            _LOGIN_FAIL.pop(k, None)


# 仅在 static/password.html 缺失时使用的最小自助改密页；不引入外部资源。
_PASSWORD_FALLBACK = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>修改初始密码</title>
<style>body{font-family:system-ui,sans-serif;max-width:420px;margin:12vh auto;padding:0 20px}
h1{font-size:20px}label{display:block;margin:14px 0 6px;font-size:14px}
input{width:100%;padding:10px;box-sizing:border-box;font-size:15px}
button{margin-top:20px;width:100%;padding:11px;font-size:15px}
p{color:#666;font-size:13px;line-height:1.6}#msg{color:#b00020;min-height:20px}</style>
</head><body>
<h1>修改初始密码</h1>
<p>首次登录必须设置新密码。新密码至少 8 位，需同时包含字母和数字，且不能与用户名相同。</p>
<label for="old">当前密码</label><input id="old" type="password" autocomplete="current-password">
<label for="new">新密码</label><input id="new" type="password" autocomplete="new-password">
<div id="msg"></div>
<button id="go" type="button">保存并重新登录</button>
<script>
document.getElementById('go').onclick=async function(){
  var m=document.getElementById('msg');m.textContent='';
  var r=await fetch('/api/me/password',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF':'1'},
    body:JSON.stringify({old_password:document.getElementById('old').value,
                         new_password:document.getElementById('new').value})});
  var d=await r.json().catch(function(){return {};});
  if(r.ok&&d.ok){location.replace('/login');return;}
  m.textContent=d.error||'修改失败，请重试';
};
</script></body></html>"""



class Handler(BaseHTTPRequestHandler):
    server_version = "AgentWeb/1.0"
    protocol_version = "HTTP/1.1"

    # ---------------------------------------------------------- 基础工具
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        # Rejected POSTs with unread bodies must not poison a reused stream.
        if self.command == 'POST' and not getattr(self, '_body_consumed', False):
            if self.headers.get('Content-Length', '0') != '0' or self.headers.get('Transfer-Encoding'):
                self.close_connection = True
        self.send_response(code)
        if self.close_connection:
            self.send_header('Connection', 'close')
        _extra = list(extra or [])
        _has_enc = any(k.lower() == "content-encoding" for k, _ in _extra)
        if (not _has_enc and len(body) >= 1024
                and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
                and ctype.startswith(("text/", "application/json", "application/javascript", "image/svg+xml"))):
            body = gzip.compress(body, compresslevel=5)
            _extra.append(("Content-Encoding", "gzip"))
            _extra.append(("Vary", "Accept-Encoding"))
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        for k, v in _extra:
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, obj, code=200, extra=None):
        self._send(code, json.dumps(obj, ensure_ascii=False), extra=extra or [
            ("Cache-Control", "no-store")])

    def _err(self, code, msg):
        self._json({"ok": False, "error": msg}, code)

    def _read_json(self, limit=None):
        limit = limit or int(CFG.get("max_body_mb", 40)) * 1024 * 1024
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return None
        if n <= 0 or n > limit:
            # 不读超限的体，直接断开，避免 keep-alive 与后续请求串包
            self.close_connection = True
            return None
        try:
            raw = self.rfile.read(n)
            self._body_consumed = len(raw) == n
            return json.loads(raw.decode("utf-8"))
        except Exception:
            self.close_connection = True
            return None

    def _cookies(self):
        out = {}
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    def _session_user(self):
        tok = self._cookies().get("aw_sid")
        if not tok:
            return None
        s = db.sess_get(tok)
        if not s:
            return None
        if s["expires"] < db.now():
            db.sess_del(tok)
            return None
        u = db.user_get(s["username"])
        if not u or not u["active"]:
            return None
        return u

    def _same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True  # Existing non-browser clients still require X-CSRF on protected writes.
        parsed = urlparse(origin)
        return parsed.scheme in ("http", "https") and parsed.netloc.lower() == (self.headers.get("Host") or "").lower()

    def _csrf_ok(self):
        return (self.headers.get("X-CSRF") or "") == "1" and self._same_origin()

    def _must_change(self, u):
        return bool(int((u or {}).get("must_change") or 0))

    def _password_required(self):
        return self._json({"ok": False, "error": "请先修改初始密码",
                           "password_change_required": True}, 403)

    def _password_page(self):
        target = STATIC / "password.html"
        if target.is_file():
            return self._serve_static("password.html")
        return self._send(200, _PASSWORD_FALLBACK, ctype="text/html; charset=utf-8",
                          extra=[("Cache-Control", "no-store")])

    def _query(self):
        from urllib.parse import parse_qs
        return parse_qs(urlparse(self.path).query, keep_blank_values=True)

    def _query_int(self, qs, key, default, lo, hi):
        """严格整数参数；非法返回 None（由调用方回 400）。"""
        vals = qs.get(key)
        if not vals:
            return default
        raw = vals[0].strip()
        if not re.fullmatch(r"[0-9]{1,9}", raw):
            return None
        n = int(raw)
        if n < lo or n > hi:
            return None
        return n


    # ---------------------------------------------------------- 路由
    def do_GET(self):
        p = urlparse(self.path).path
        try:
            if p == "/api/internal/intranet/next":
                import intranet_bridge
                if not intranet_bridge.enabled():
                    return self._err(404, "未启用")
                if not intranet_bridge.verify_request(self.client_address[0], self.headers.get("X-Bridge-Token")):
                    return self._err(403, "拒绝访问")
                task = intranet_bridge.next_request(wait_s=20.0)
                return self._json({"ok": True, "task": task})
            if p == "/favicon.ico":
                return self._serve_static("favicon.svg", public=True)
            if p in ("/login", "/login/"):
                return self._serve_static("login.html", public=True)
            if p.startswith("/static/"):
                return self._serve_static(p[len("/static/"):], public=True)
            if p in ("/password", "/password/"):
                if not self._session_user():
                    return self._redirect("/login")
                return self._password_page()
            # 首次登录强制改密：除 /api/me 外的接口一律拒绝，业务页跳改密页。
            _u = self._session_user()
            if _u and self._must_change(_u) and p != "/api/me":
                if p.startswith("/api/"):
                    return self._password_required()
                return self._redirect("/password")
            if p in ("/", "/index.html"):
                if not self._session_user():
                    return self._redirect("/login")
                return self._serve_static("index.html")
            if p in ("/skills/patent-new-application-template", "/skills/patent-new-application-template/"):
                if not self._session_user():
                    return self._redirect("/login")
                return self._serve_static("new-application.html")
            if p in ("/skills/patent-proofreading", "/skills/patent-proofreading/"):
                if not self._session_user():
                    return self._redirect("/login")
                return self._serve_static("proofread.html")
            if p in ("/skills/patent-office-action", "/skills/patent-office-action/"):
                if not self._session_user():
                    return self._redirect("/login")
                return self._serve_static("office-action.html")
            if p in ("/skills/patent-wo-fulltext-export", "/skills/patent-wo-fulltext-export/"):
                if not self._session_user():
                    return self._redirect("/login")
                return self._serve_static("wo-export.html")
            if p in ("/skills/patent-cited-docs-patsnap", "/skills/patent-cited-docs-patsnap/"):
                if not self._session_user():return self._redirect("/login")
                return self._serve_static("cited-download.html")
            m_family = re.fullmatch(r'/tasks/family/([0-9a-f]{16})/?', p)
            if m_family:
                u=self._session_user()
                if not u:return self._redirect('/login')
                row=db.task_get(m_family[1])
                if not row or row['kind']!='family' or (row['username']!=u['username'] and u['role']!='admin'):
                    return self._err(404,'任务不存在')
                return self._serve_static("family-task.html")
            if p in ("/skills/oa-suite", "/skills/oa-suite/"):
                if not self._session_user():
                    return self._redirect("/login")
                return self._serve_static("oa-suite.html")
            if p in ("/skills/patent-family-search", "/skills/patent-family-search/"):
                if not self._session_user():
                    return self._redirect("/login")
                return self._serve_static("family-search.html")
            # One shared template for the seven configured skills; the id is
            # taken from the path and must be in the frozen whitelist above.
            if p.startswith("/skills/"):
                sid = p[len("/skills/"):].rstrip("/")
                if sid in WORKBENCH_SIDS:
                    if not self._session_user():
                        return self._redirect("/login")
                    return self._serve_static("skill-workbench.html")
            if p in ("/admin", "/admin/"):
                u = self._session_user()
                if not u:
                    return self._redirect("/login")
                if u["role"] != "admin":
                    return self._err(403, "需要管理员权限")
                return self._serve_static("admin.html")

            if p == "/api/terms":
                # 2026-12-09：个人术语（定稿学习 terms.json + 导入 terms.import.json），只读、分页检索
                _u = self._session_user()
                if not _u:
                    return self._err(401, "未登录")
                _mdir = Path(CFG.get("mem_root") or (Path(CFG["work_root"]).parent / "users")) / re.sub(r"[^0-9A-Za-z_-]", "", _u["username"])[:40]
                _qs = self._query()
                _q = (_qs.get("q") or [""])[0].strip()[:100]
                _og = (_qs.get("origin") or ["all"])[0]
                try: _off = max(0, int((_qs.get("offset") or ["0"])[0]))
                except ValueError: _off = 0
                try: _lim = min(200, max(1, int((_qs.get("limit") or ["50"])[0])))
                except ValueError: _lim = 50
                _learn = feedback.load_terms(_mdir / "terms.json")
                _imp = feedback.load_terms(_mdir / "terms.import.json")
                _rows = []
                if _og in ("all", "learned"):
                    _rows += [{"source": t["source"], "target": t["target"], "origin": "learned", "dir": t.get("dir") or "", "updated": t.get("updated", "")}
                              for t in sorted(_learn, key=lambda t: str(t.get("updated") or ""), reverse=True)]
                if _og in ("all", "import"):
                    _rows += [{"source": t["source"], "target": t["target"], "origin": "import", "dir": t.get("dir") or "",
                               "alt": [str(a) for a in (t.get("alt") or []) if a][:5]} for t in _imp]
                if _q:
                    _rows = [r for r in _rows if _q in str(r["source"]) or _q in str(r["target"]) or any(_q in a for a in r.get("alt") or [])]
                return self._json({"ok": True, "total": len(_rows), "learned": len(_learn), "imported": len(_imp),
                                   "offset": _off, "limit": _lim, "items": _rows[_off:_off + _lim]})

            if p == "/api/memory":
                # 个人记忆（users/{账号}/memory.md）：查看与编辑
                _u = self._session_user()
                if not _u:
                    return self._err(401, "未登录")
                _mdir = Path(CFG.get("mem_root") or (Path(CFG["work_root"]).parent / "users")) / re.sub(r"[^0-9A-Za-z_-]", "", _u["username"])[:40]
                _mp = _mdir / "memory.md"
                _txt = ""
                try:
                    if _mp.is_file():
                        _txt = _mp.read_text(encoding="utf-8")[-20000:]
                except OSError:
                    _txt = ""
                _entries = [ln for ln in _txt.splitlines() if ln.strip().startswith("- [")]
                _terms = [{"source": t["source"], "target": t["target"], "updated": t.get("updated", "")}
                          for t in feedback.load_terms(_mdir / "terms.json")]
                return self._json({"ok": True, "username": _u["username"], "text": _txt,
                                   "entries": _entries[-200:], "count": len(_entries), "terms": _terms,
                                   "digest": DREAM.status("user", _u["username"]) if DREAM else None})

            if p == "/api/admin/proofread-stats":
                u = self._require_admin()
                if not u:
                    return None
                return self._json(dict(feedback.proofread_stats(FB_ENV), ok=True))

            if p == "/api/feedback":
                _u = self._session_user()
                if not _u:
                    return self._err(401, "未登录")
                _t = (self._query().get("task") or [""])[0]
                if _t and not _TID_RE.fullmatch(_t):
                    return self._err(400, "任务号无效")
                if _t:
                    rows = db.q("SELECT * FROM feedbacks WHERE username=? AND task_id=? ORDER BY created DESC LIMIT 10",
                                (_u["username"], _t))
                else:
                    rows = db.q("SELECT * FROM feedbacks WHERE username=? ORDER BY created DESC LIMIT 20",
                                (_u["username"],))
                return self._json({"ok": True, "feedbacks": [feedback.view(r, include_result=False) for r in rows]})

            m = re.match(r"^/api/feedback/([0-9a-f]{16})(/report)?$", p)
            if m:
                _u = self._session_user()
                if not _u:
                    return self._err(401, "未登录")
                row = feedback.get(m.group(1))
                if not row or (row["username"] != _u["username"] and _u["role"] != "admin"):
                    return self._err(404, "反馈不存在")
                if not m.group(2):
                    return self._json({"ok": True, "feedback": feedback.view(row)})
                rp = FB_ENV.feedback_root / row["id"] / "report.html"
                if row["status"] != "done" or not rp.is_file():
                    return self._err(404, "差异报告尚未生成")
                return self._send(200, rp.read_bytes(), ctype="text/html; charset=utf-8", extra=[
                    ("Content-Disposition", "inline"), ("Cache-Control", "no-store, private"),
                    ("X-Robots-Tag", "noindex, nofollow"),
                    ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")])

            if p == "/api/me":
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                states=db.skill_states()
                return self._json({"ok": True, "user": u["username"], "role": u["role"],
                                   "display_name": u["display_name"] or "",
                                   "must_change": self._must_change(u),
                                   "notices": user_notices.unread(u["username"]),
                                   "kinds": [{"id": k, "label": v["label"], "desc": v["desc"],
                                              "fields": v["fields"], "heavy": v["heavy"]}
                                             for k, v in pipes.KINDS.items()
                                             if not states.get(skill_runtime.LEGACY_SKILLS.get(k),{}).get('disabled')],
                                   "queue": JOBS.depth() if JOBS else {}})

            if p == "/api/skills":
                if not self._session_user():return self._err(401, "未登录")
                try:return self._json({"ok":True,"skills":skill_runtime.catalog(CFG)})
                except Exception:return self._err(503,"技能目录暂时不可用")

            if p == "/api/tasks":
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                rows = db.task_list(u["username"], 60)
                return self._json({"ok": True, "tasks": [self._task_view(r) for r in rows]})

            m = re.match(r"^/api/tasks/([0-9a-f]{16})$", p)
            if m:
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                row = db.task_get(m.group(1))
                if not row or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                v = self._task_view(row)
                v["log"] = self._tail(row["id"], 40)
                if row['kind']=='family':self._family_detail(row,v)
                import oa_chat
                chat = oa_chat.conversation(row, CFG)
                if chat is not None:
                    v['conversation'] = chat
                return self._json({"ok": True, "task": v})

            if p == "/api/oa-suite/bridge-status":
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                import intranet_bridge
                return self._json({"ok": True, "enabled": intranet_bridge.enabled(), "online": intranet_bridge.is_online()})
            m = re.match(r"^/api/oa-suite/([0-9a-f]{16})/zip$", p)
            if m:
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                row = db.task_get(m.group(1))
                if not row or row['kind'] != 'oasuite' or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                import oasuite
                try:
                    from urllib.parse import parse_qs as _pqs, urlsplit as _us
                    _zqs = _pqs(_us(self.path).query)
                    sel_f = [x for x in (_zqs.get('f') or []) if x]
                    data = oasuite.bundle(row, CFG, _product_files, selected=sel_f or None)
                except ValueError as e:
                    return self._err(409, str(e))
                case = re.sub(r'[^0-9A-Za-z_-]', '', json.loads(row['params'] or '{}').get('case_no') or '') or row['id']
                return self._send(200, data, ctype='application/zip', extra=[
                    ("Content-Disposition", 'attachment; filename="oa-suite-%s.zip"' % case),
                    ("Cache-Control", "no-store, private")])

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/cited-items$", p)
            if m:
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                row = db.task_get(m.group(1))
                if not row or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                import cited_runtime
                try:
                    view = cited_runtime.items_view(row, CFG)
                except (cited_runtime.SafeError, OSError, ValueError):
                    view = {'list': False}
                return self._json({"ok": True, **view})

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/zip$", p)
            if m:
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                tid = m.group(1)
                row = db.task_get(tid)
                if not row or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                from urllib.parse import parse_qs as _pqs, urlsplit as _us
                import io as _io, zipfile as _zf
                _zqs = _pqs(_us(self.path).query)
                sel = [x for x in (_zqs.get("f") or []) if x]
                try:
                    declared = json.loads(row["result"] or "{}").get("files", [])
                except ValueError:
                    declared = []
                allowed_names = {f.get("name") for f in declared if f.get("name")}
                base = (Path(CFG["work_root"]) / tid / "out").resolve()
                want = sel if sel else [f.get("name") for f in declared if f.get("name")]
                buf = _io.BytesIO()
                added = 0
                seen_n = set()
                with _zf.ZipFile(buf, "w", _zf.ZIP_DEFLATED) as zf:
                    for name in want:
                        if name in seen_n or not _SAFE_NAME.match(name):
                            continue
                        if name not in allowed_names and not re.fullmatch(r"[A-Z]{2}\.zip", name):
                            continue
                        target = (base / name).resolve()
                        try:
                            target.relative_to(base)
                        except ValueError:
                            continue
                        if not target.is_file() or (base / name).is_symlink():
                            continue
                        zf.writestr(name, target.read_bytes())
                        seen_n.add(name)
                        added += 1
                if not added:
                    return self._err(404, "未找到可打包的交付文件")
                case_tag = re.sub(r"[^0-9A-Za-z_-]", "", (row.get("title") or "").strip())[:32] or tid[:8]
                return self._send(200, buf.getvalue(), ctype="application/zip", extra=[
                    ("Content-Disposition", f'attachment; filename="deliverables-{case_tag}.zip"'),
                    ("Cache-Control", "no-store, private"),
                ])

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/(file|view)/(.+)$", p)
            if m:
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                return self._serve_artifact(u, m.group(1), unquote(m.group(3)),
                                            inline=(m.group(2) == 'view'))

            if p == "/api/admin/skills":
                if not self._require_admin():return None
                try:
                    order=db.skill_order_get()
                    rows=skill_runtime.catalog(CFG,include_disabled=True,order_state=order)
                    chat=db.skill_chat_map()
                    for row in rows:row['chat']=chat.get(row['id'],True)
                    return self._json({'ok':True,'skills':rows,'order_revision':order['revision']})
                except Exception:return self._err(503,'技能目录暂时不可用')

            if p == "/api/admin/users":
                u = self._require_admin()
                if not u:
                    return None
                return self._json({"ok": True, "users": db.user_list()})

            if p == "/api/admin/key-balances":
                u = self._session_user()
                if not u or u["role"] != "admin":
                    return self._err(403, "需要管理员权限")
                import key_balance
                return self._json(key_balance.fetch_balances(record=False))
            if p == "/api/admin/key-balance-history":
                u = self._session_user()
                if not u or u["role"] != "admin":
                    return self._err(403, "需要管理员权限")
                import key_balance
                from urllib.parse import parse_qs as _pqs, urlsplit as _us
                try:
                    days = int((_pqs(_us(self.path).query).get("days") or ["7"])[0])
                except (TypeError, ValueError):
                    days = 7
                return self._json(key_balance.history(days=days))
            if p == "/api/admin/overview":
                u = self._require_admin()
                if not u:
                    return None
                day = time.strftime("%Y-%m-%d")
                mon = day[:7]
                return self._json({
                    "ok": True,
                    "queue": JOBS.depth() if JOBS else {},
                    "counts": db.task_counts(),
                    "users": len(db.user_list()),
                    "today": db.usage_sum(day),
                    "month": db.one("SELECT COALESCE(SUM(tokens_in),0) AS ti, "
                                    "COALESCE(SUM(tokens_out),0) AS to_, "
                                    "COALESCE(SUM(cost),0) AS cost, COUNT(*) AS n, COALESCE(SUM(calls),0) AS calls "
                                    "FROM usage WHERE ts LIKE ?", (mon + "%",)),
                    "by_user": db.usage_by_user(mon),
                    "daily": db.usage_daily(30),
                    "alert": float(CFG.get("soft_cost_alert_cny") or 0),
                    "selfcheck": selfcheck.warnings(HERE, CFG),
                })

            if p == "/api/admin/tasks":
                u = self._require_admin()
                if not u:
                    return None
                qs = self._query()
                username = (qs.get("username") or [""])[0].strip()
                status = (qs.get("status") or [""])[0].strip()
                limit = self._query_int(qs, "limit", 200, 1, 200)
                offset = self._query_int(qs, "offset", 0, 0, 100000)
                if limit is None or offset is None:
                    return self._err(400, "limit 须为1-200，offset 须为0-100000")
                if status and status not in db.TASK_STATUSES:
                    return self._err(400, "状态筛选无效")
                if username and not db.LEGACY_USERNAME_RE.fullmatch(username):
                    return self._err(400, "用户名筛选无效")
                try:
                    rows, total = db.task_list_admin(username or None, status or None,
                                                     limit, offset)
                except ValueError:
                    return self._err(400, "状态筛选无效")
                return self._json({"ok": True,
                                   "tasks": [self._task_view(r) for r in rows],
                                   "total": total, "limit": limit, "offset": offset})

            m_ed = re.match(r"^/api/tasks/([0-9a-f]{16})/edit-state$", p)
            if m_ed:
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                row = db.task_get(m_ed.group(1))
                if not row or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                wdir = Path(CFG["work_root"]) / row["id"]
                st = proofread_editor.load_edit_state(wdir)
                return self._json({"ok": True, "state": st})

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/reports$", p)
            if m:
                u = self._session_user()
                if not u:
                    return self._err(401, "未登录")
                row = db.task_get(m.group(1))
                if not row or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                return self._json({"ok": True, "reports": task_reports.for_task(
                    row["id"], None if u["role"] == "admin" else u["username"])})

            if p == "/api/admin/reports":
                if not self._require_admin():
                    return None
                st = (self._query().get("status") or [""])[0].strip()
                if st and st not in task_reports.STATUSES:
                    return self._err(400, "状态筛选无效")
                return self._json({"ok": True, "reports": task_reports.list_admin(st or None),
                                   "open": task_reports.open_count()})

            if p == "/api/admin/platform-issues":
                if not self._require_admin():
                    return None
                st = (self._query().get("status") or [""])[0].strip()
                if st and st not in platform_issues.STATUSES:
                    return self._err(400, "状态筛选无效")
                return self._json({"ok": True, "issues": platform_issues.list_admin(st or None),
                                   "open": platform_issues.open_count()})

            if p == "/api/admin/user-audit":
                if not self._require_admin():
                    return None
                limit = self._query_int(self._query(), "limit", 50, 1, 200)
                if limit is None:
                    return self._err(400, "limit 须为1-200")
                entries = db.audit_list(limit)
                return self._json({"ok": True, "limit": limit,
                                   "audit": entries, "entries": entries})

            return self._err(404, "not found")
        except Exception as e:                                   # noqa: BLE001
            log_line("GET-EXC %s %s" % (p, e))
            return self._err(500, "服务内部错误")

    def do_POST(self):
        self._body_consumed = False
        p = urlparse(self.path).path
        try:
            # Short release admission lock: installed checks finish before any
            # new mutation is accepted; GET/history remain available.
            if (Path(CFG['work_root']).parent / '.oa-chat-release-lock').exists():
                self.close_connection = True
                return self._err(503, '界面更新校验中，请稍后重试；本次操作尚未提交。')
            m_br = re.match(r"^/api/internal/intranet/([0-9a-f]{16})/result$", p)
            if m_br:
                import intranet_bridge
                if not intranet_bridge.enabled():
                    return self._err(404, "未启用")
                if not intranet_bridge.verify_request(self.client_address[0], self.headers.get("X-Bridge-Token")):
                    return self._err(403, "拒绝访问")
                body = self._read_json(45 * 1024 * 1024)
                ok = intranet_bridge.submit_result(m_br.group(1), body)
                return self._json({"ok": ok})
            if not self._same_origin():
                return self._err(403, "不允许跨站请求")
            if p == "/api/login":
                return self._login()
            if p == "/api/logout":
                tok = self._cookies().get("aw_sid")
                if tok:
                    db.sess_del(tok)
                return self._json({"ok": True}, extra=[
                    ("Set-Cookie", "aw_sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")])

            u = self._session_user()
            if not u:
                if p in ('/api/admin/skills','/api/admin/skills/order','/api/admin/skills/name'):self.close_connection=True
                return self._err(401, "未登录")
            # 首次改密唯一放行的写接口是自助改密；其余接口一律 403。
            if self._must_change(u) and p != "/api/me/password":
                return self._password_required()
            if not self._csrf_ok():
                if p in ('/api/admin/skills','/api/admin/skills/order','/api/admin/skills/name'):self.close_connection=True
                return self._err(403, "缺少 CSRF 标记")

            if p == "/api/me/password":
                return self._change_password(u)

            if p == "/api/me/notices/read":
                body = self._read_json()
                nid = str(body.get("id") or "") if isinstance(body, dict) else ""
                return self._json({"ok": user_notices.mark_read(u["username"], nid)})

            if p == "/api/tasks":
                return self._create_task(u)

            if p == "/api/family/oa-number":
                try:
                    return self._json(family_oa_number(self._read_json(28 * 1024 * 1024)))
                except ValueError as e:
                    return self._err(400, str(e))
            m_family = re.fullmatch(r'/api/tasks/([0-9a-f]{16})/family-download',p)
            if m_family:return self._family_download(u,m_family[1])
            if p == "/api/tasks/cancel-active":
                # 2026-11-25：一次取消本人所有进行中任务（queued/running/paused）
                _u2 = self._session_user()
                if not _u2:
                    return self._err(401, "未登录")
                _rows = db.q("SELECT id,kind,status FROM tasks WHERE username=? "
                             "AND status IN ('queued','running','paused')", (_u2["username"],))
                _n = 0
                for _r in _rows:
                    if db.task_transition(_r["id"], _r["status"], "canceled", finished=db.now()):
                        _n += 1
                        if _r["kind"] in ("skill", "oa", "family"):
                            try:
                                skill_runtime.cancel(Path(CFG["work_root"]) / _r["id"])
                            except Exception:
                                pass
                return self._json({"ok": True, "canceled": _n, "total": len(_rows)})

            m_eds = re.match(r"^/api/tasks/([0-9a-f]{16})/edit-state$", p)
            if m_eds:
                row = db.task_get(m_eds.group(1))
                if not row or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                body = self._read_json(4 * 1024 * 1024)
                st_in = body.get("state") if isinstance(body, dict) and isinstance(body.get("state"), dict) else {}
                wdir = Path(CFG["work_root"]) / row["id"]
                st = proofread_editor.save_edit_state(wdir, st_in)
                return self._json({"ok": True, "state": st})

            m_exp = re.match(r"^/api/tasks/([0-9a-f]{16})/export-template$", p)
            if m_exp:
                row = db.task_get(m_exp.group(1))
                if not row or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                body = self._read_json(4 * 1024 * 1024)
                st_in = body.get("state") if isinstance(body, dict) and isinstance(body.get("state"), dict) else None
                no_bg = bool(body.get("no_bg")) if isinstance(body, dict) else False
                wdir = Path(CFG["work_root"]) / row["id"]
                is_test_env = "agentweb-test" in str(CFG.get("work_root") or "") or HERE.name == "agentweb-test"
                tpl_dir = Path("/opt/skill-server/skills-test/patent-new-application-template") if is_test_env else Path("/opt/skill-server/skills/patent-new-application-template")
                if not tpl_dir.is_dir():
                    tpl_dir = Path("/opt/skill-server/skills/patent-new-application-template")
                try:
                    res = proofread_editor.export_edited_template_docx(
                        tid=row["id"],
                        task_row=dict(row),
                        work_dir=wdir,
                        state_payload=st_in,
                        template_skill_dir=tpl_dir,
                        python_bin=Path(sys.executable or "/usr/bin/python3"),
                        db_mod=db,
                        fb_env=FB_ENV,
                        feedback_mod=feedback,
                        no_bg=no_bg,
                    )
                    return self._json(res)
                except ValueError as e:
                    return self._err(400, str(e))
                except Exception:
                    return self._err(500, "生成定稿文档失败，请稍后重试")

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/report$", p)
            if m:
                row = db.task_get(m.group(1))
                if not row or (row['username'] != u['username'] and u['role'] != 'admin'):
                    return self._err(404, '任务不存在')
                body = self._read_json(64 * 1024)
                text = body.get('text') if isinstance(body, dict) else None
                text = text.strip() if isinstance(text, str) else ''
                if not text or len(text) > 2000:
                    return self._err(400, '反馈内容需为 1～2000 字')
                if task_reports.recent_count(u['username']) >= 30:
                    return self._err(429, '反馈太频繁，请稍后再试')
                rid = task_reports.add(row['id'], u['username'], text)
                log_line('TASK-REPORT user=%s task=%s id=%s' % (u['username'], row['id'], rid))
                return self._json({'ok': True, 'id': rid, 'reports': task_reports.for_task(
                    row['id'], None if u['role'] == 'admin' else u['username'])})

            m = re.match(r"^/api/admin/reports/([0-9]{1,9})/status$", p)
            if m:
                if not self._require_admin():
                    return None
                body = self._read_json(8 * 1024)
                st = body.get('status') if isinstance(body, dict) else None
                if st not in task_reports.STATUSES:
                    return self._err(400, '状态无效')
                if not task_reports.set_status(int(m.group(1)), st, u['username']):
                    return self._err(404, '反馈不存在')
                return self._json({'ok': True, 'open': task_reports.open_count()})

            m = re.match(r"^/api/admin/platform-issues/([0-9a-f]{16})/status$", p)
            if m:
                if not self._require_admin():
                    return None
                body = self._read_json(8 * 1024)
                st = body.get('status') if isinstance(body, dict) else None
                if st not in platform_issues.STATUSES:
                    return self._err(400, '状态无效')
                if not platform_issues.set_status(m.group(1), st, u['username']):
                    return self._err(404, '问题不存在')
                return self._json({'ok': True, 'open': platform_issues.open_count()})

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/title$", p)
            if m:
                row = db.task_get(m.group(1))
                if not row or (row['username'] != u['username'] and u['role'] != 'admin'):
                    return self._err(404, '任务不存在')
                if row['status'] not in ('done', 'failed', 'canceled', 'blocked'):
                    return self._err(400, '任务结束后才能修改名称')
                body = self._read_json() or {}
                title = body.get('title') if isinstance(body, dict) else None
                title = re.sub(r'\s+', ' ', title).strip() if isinstance(title, str) else ''
                if not title or len(title) > 80:
                    return self._err(400, '任务名称需为 1～80 字')
                db.task_update(row['id'], title=title)
                return self._json({'ok': True, 'title': title})

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/finish$", p)
            if m:
                # 2026-11-27：用户手动收尾。已出结果（paused）→ done；仍在跑 → canceled。
                row = db.task_get(m.group(1))
                if not row or (row['username'] != u['username'] and u['role'] != 'admin'):
                    return self._err(404, '任务不存在')
                if row['status'] not in ('paused', 'running', 'queued'):
                    return self._err(400, '任务当前无法结束')
                target = 'done' if row['status'] == 'paused' else 'canceled'
                if not db.task_transition(row['id'], row['status'], target, finished=db.now()):
                    return self._err(409, '状态已变化，请刷新后重试')
                if target == 'canceled':
                    try:
                        skill_runtime.cancel(Path(CFG["work_root"]) / row["id"])
                    except Exception:
                        pass
                return self._json({'ok': True, 'status': target})

            m = re.match(r"^/api/oa-suite/([0-9a-f]{16})/confirm$", p)
            if m:
                row = db.task_get(m.group(1))
                if not row or row['kind'] != 'oasuite' or row["username"] != u["username"]:
                    return self._err(404, "任务不存在")
                body = self._read_json(30 * 1024 * 1024)
                if not isinstance(body, dict):
                    return self._err(400, "请求须为JSON对象（具体意见文件最多20MB）")
                import oasuite
                try:
                    children, errors = oasuite.confirm(row, body, CFG, self._apply_chat_setting, JOBS.submit, log_line)
                except ValueError as e:
                    return self._err(400, str(e))
                log_line('OASUITE-CONFIRM user=%s id=%s children=%s' % (u['username'], row['id'], ','.join(children)))
                return self._json({'ok': True, 'children': children, 'errors': errors})

            m = re.match(r"^/api/oa-suite/([0-9a-f]{16})/start-step$", p)
            if m:
                row = db.task_get(m.group(1))
                if not row or row['kind'] != 'oasuite' or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                body = self._read_json(64 * 1024)
                step = str((body or {}).get('step') or '').strip() if isinstance(body, dict) else ''
                hint = str((body or {}).get('hint') or '').strip()[:600] if isinstance(body, dict) else ''
                opinion_text = str((body or {}).get('opinion_text') or '').strip()[:50000] if isinstance(body, dict) else None
                import oasuite
                try:
                    cid = oasuite.start_step(row, step, CFG, self._apply_chat_setting, JOBS.submit, log_line, hint=hint, opinion_text=opinion_text)
                except ValueError as e:
                    return self._err(400, str(e))
                log_line('OASUITE-STEP user=%s id=%s step=%s child=%s' % (u['username'], row['id'], step, cid))
                return self._json({'ok': True, 'step': step, 'id': cid})

            m = re.match(r"^/api/oa-suite/([0-9a-f]{16})/translate-s5-doc$", p)
            if m:
                row = db.task_get(m.group(1))
                if not row or row['kind'] != 'oasuite' or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                body = self._read_json(64 * 1024) or {}
                name = str(body.get("name") or "").strip()
                with_diff = bool(body.get("with_diff"))
                import oasuite
                try:
                    res = oasuite.translate_s5_doc(row, name, with_diff, CFG, username=u["username"])
                except ValueError as e:
                    return self._err(400, str(e))
                return self._json({"ok": True, **res})

            m = re.match(r"^/api/oa-suite/([0-9a-f]{16})/retry-compare$", p)
            if m:
                row = db.task_get(m.group(1))
                if not row or row['kind'] != 'oasuite' or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                s4_cid = (json.loads(row['params'] or '{}').get('children') or {}).get('S4') or ''
                if not s4_cid:
                    return self._err(400, "同族分析尚未完成")
                import oasuite_compare
                st_obj = oasuite_compare.ensure_started(row, s4_cid, CFG, force=True)
                return self._json({'ok': True, 'cite_compare': st_obj})

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/cancel$", p)
            if m:
                row = db.task_get(m.group(1))
                if not row or (row["username"] != u["username"] and u["role"] != "admin"):
                    return self._err(404, "任务不存在")
                if int(self.headers.get('Content-Length') or 0)>0:self.close_connection=True
                if row["status"] in ("queued","running","paused"):
                    if db.task_transition(row['id'],row['status'],'canceled',finished=db.now()):
                        if row['kind'] in ('skill','oa','family'):skill_runtime.cancel(Path(CFG['work_root'])/row['id'])
                        return self._json({"ok": True, "status": "canceled"})
                    # 2026-11-25 修：原先无论是否真的改成 canceled 都回 ok:true，
                    # 前端显示"已取消"而任务还在跑并继续烧 token。
                    fresh = db.task_get(row['id']) or {}
                    return self._json({"ok": True, "status": fresh.get('status'),
                                       "note": "任务状态已变更，未执行取消"})
                return self._json({"ok": True, "status": row["status"], "note": "任务已结束，无需取消"})

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/cited-item$", p)
            if m:
                row = db.task_get(m.group(1))
                if not row or (row['username'] != u['username'] and u['role'] != 'admin'):
                    return self._err(404, '任务不存在')
                body = self._read_json()
                if not isinstance(body, dict) or set(body) != {'label'}:
                    return self._err(400, '请求无效')
                import cited_runtime
                try:
                    cited_runtime.start_item(row, body['label'], CFG)
                except cited_runtime.SafeError as e:
                    return self._err(409, str(e))
                except (OSError, ValueError):
                    return self._err(500, '下载启动失败，请稍后重试')
                return self._json({'ok': True, **cited_runtime.items_view(db.task_get(row['id']), CFG)})

            m = re.match(r"^/api/tasks/([0-9a-f]{16})/resume$", p)
            if m:
                row=db.task_get(m.group(1))
                if not row or (row['username']!=u['username'] and u['role']!='admin'):return self._err(404,'任务不存在')
                if row['kind'] not in ('skill','oa','family'):return self._err(400,'任务不支持继续')
                # 2026-11-25：暂停待回复时也可附带文件（与追问同一套校验），落到 in/reply{n}_*。
                body=self._read_json()
                if not isinstance(body,dict):return self._err(400,'请求无效或附件合计超过上限')
                files=body.pop('files',None)
                try:decoded=decode_chat_files(files,'回复')
                except ValueError as e:return self._err(400,str(e))
                if decoded and row['kind']=='family':return self._err(400,'该任务的确认不支持附件')
                _wd=Path(CFG['work_root'])/row['id']/'in'
                _n=1
                while decoded and any(_wd.glob('reply%d_*'%_n)):_n+=1
                names=[('reply%d_%s%s'%(_n,s,suf),name) for s,name,suf,_ in decoded]
                if decoded and isinstance(body.get('response'),str) and not body['response'].strip():body['response']='（见本次补充的附件）'
                try:params=skill_runtime.resume_params(row,body,CFG,attached=names)
                except skill_runtime.AttachRejected as e:return self._err(400,str(e))
                except (ValueError,OSError):return self._err(400,'当前确认无效或任务不在等待确认')
                written=[]
                try:
                    if decoded:_wd.mkdir(parents=True,exist_ok=True)
                    for (dest,_),(_s,_name,_suf,raw) in zip(names,decoded):
                        (_wd/dest).write_bytes(raw);written.append(_wd/dest)
                except OSError:
                    for f in written:f.unlink(missing_ok=True)
                    return self._err(500,'附件保存失败')
                if not db.task_transition(row['id'],'paused','queued',params=json.dumps(params,ensure_ascii=False),error=''):
                    for f in written:f.unlink(missing_ok=True)
                    return self._err(409,'任务状态已变化')
                JOBS.submit(row['id'],row['kind']);return self._json({'ok':True,'id':row['id']})

            m2 = re.match(r"^/api/tasks/([0-9a-f]{16})/message$", p)
            if m2:
                row = db.task_get(m2.group(1))
                if not row or (row['username'] != u['username'] and u['role'] != 'admin'):
                    return self._err(404, '任务不存在')
                if row['kind'] not in ('skill', 'oa'):
                    return self._err(400, '该任务不支持继续对话')
                if row['status'] not in ('done', 'failed', 'blocked'):
                    # 2026-11-27：OA 任务跑完停在 paused（pending.kind=oa_finished，无 digest），
                    # 这种「待收尾」不是等确认，追问应放行；真正等确认的 paused 仍走 /resume。
                    _res = {}
                    try:
                        _res = json.loads(row['result'] or '{}')
                    except (ValueError, TypeError):
                        pass
                    _pend = _res.get('pending') if isinstance(_res, dict) else None
                    _is_finish_pending = (isinstance(_pend, dict)
                                          and (_pend.get('kind') == 'oa_finished' or not _pend.get('digest')))
                    if not (row['status'] == 'paused' and _is_finish_pending):
                        return self._err(409, '任务仍在进行，请等待完成后再继续对话')
                # 2026-11-25：追问支持附带文件（原先只收 64 KB 的纯文本）。
                # 上限：单份 20 MB、最多 5 份，合计不超过 max_body_mb（前端按原始大小 28 MB 预检）。
                body = self._read_json()
                if not isinstance(body, dict):
                    return self._err(400, '请求无效或附件合计超过上限')
                text = (body or {}).get('text') if isinstance(body, dict) else None
                files = (body or {}).get('files') if isinstance(body, dict) else None
                try:
                    decoded = decode_chat_files(files, '追问')
                except ValueError as e:
                    return self._err(400, str(e))
                if not isinstance(text, str):
                    text = ''
                if not text.strip() and not decoded:
                    return self._err(400, '请填写内容或添加附件')
                if len(text) > 12000:
                    return self._err(400, '内容须为 1 至 12000 字')
                _wd = Path(CFG['work_root']) / row['id'] / 'in'
                _wd.mkdir(parents=True, exist_ok=True)
                _saved = []
                for _slot, _name, _suffix, _raw in decoded:
                    _dest = _wd / ('follow_%s%s' % (_slot, _suffix))
                    _dest.write_bytes(_raw)
                    _saved.append(_dest.name)
                params = json.loads(row['params'])
                params.pop('resume', None)
                params['followup'] = {'text': text.strip(), 'at': time.strftime('%Y-%m-%d %H:%M:%S')}
                if _saved:
                    params['followup']['files'] = _saved
                if not db.task_transition(row['id'], row['status'], 'queued',
                                          params=json.dumps(params, ensure_ascii=False), error=''):
                    return self._err(409, '任务状态已变化')
                JOBS.submit(row['id'], row['kind'])
                return self._json({'ok': True, 'id': row['id']})

            if p == "/api/feedback":
                return self._feedback_create(u)
            m = re.match(r"^/api/feedback/([0-9a-f]{16})/(choose|undo)$", p)
            if m:
                return self._feedback_action(u, m.group(1), m.group(2))

            if p == "/api/terms":
                # 2026-12-09：个人术语编辑/删除（记忆 terms.json 按原文；导入 terms.import.json 按原文+方向）
                _b = self._read_json(4 * 1024 * 1024)
                if not isinstance(_b, dict):
                    return self._err(400, "参数无效")
                _act = str(_b.get("action") or "")
                _items = _b.get("items") if isinstance(_b.get("items"), list) else []
                _items = [i for i in _items if isinstance(i, dict) and i.get("origin") in ("learned", "import") and str(i.get("source") or "")][:5000]
                if _act not in ("update", "delete") or not _items:
                    return self._err(400, "参数无效")
                _mdir = Path(CFG.get("mem_root") or (Path(CFG["work_root"]).parent / "users")) / re.sub(r"[^0-9A-Za-z_-]", "", u["username"])[:40]
                _files = {"learned": _mdir / "terms.json", "import": _mdir / "terms.import.json"}
                _key = lambda og, t: (str(t.get("source") or ""),) if og == "learned" else (str(t.get("source") or ""), str(t.get("dir") or ""))
                if _act == "update":
                    _it = _items[0]
                    _ns = str(_b.get("source") or "").strip()
                    _nt = str(_b.get("target") or "").strip()
                    _na = [a.strip() for a in re.split(r"[／/;；|]", str(_b.get("alt") or "")) if a.strip() and a.strip() != _nt][:5]
                    if not _ns or not _nt or len(_ns) > 200 or len(_nt) > 300:
                        return self._err(400, "原文和译文均须填写（原文≤200字，译文≤300字）")
                _changed = 0
                with feedback._MEM_LOCK:
                    for _og in ("learned", "import"):
                        _mine = [i for i in _items if i["origin"] == _og]
                        _fp = _files[_og]
                        if not _mine or not _fp.exists():
                            continue
                        try:
                            _doc = json.loads(_fp.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            return self._err(500, "术语文件读取失败")
                        if not isinstance(_doc, dict) or not isinstance(_doc.get("terms"), list):
                            return self._err(500, "术语文件格式无效")
                        _tl = _doc["terms"]
                        _want = {_key(_og, i) for i in _mine}
                        if _act == "delete":
                            _keep = [t for t in _tl if not (isinstance(t, dict) and _key(_og, t) in _want)]
                            _changed += len(_tl) - len(_keep)
                            _doc["terms"] = _keep
                        else:
                            _cur = next((t for t in _tl if isinstance(t, dict) and _key(_og, t) in _want), None)
                            if _cur is None:
                                return self._err(404, "术语不存在或已被修改，请刷新")
                            _nk = _key(_og, dict(_cur, source=_ns))
                            if _nk != _key(_og, _cur) and any(isinstance(t, dict) and t is not _cur and _key(_og, t) == _nk for t in _tl):
                                return self._err(409, "已存在相同原文的术语")
                            _cur["source"], _cur["target"] = _ns, _nt
                            if _og == "import":
                                _cur["alt"] = _na
                            _cur["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            _cur["edited"] = True
                            _changed += 1
                        feedback._atomic_write(_fp, json.dumps(_doc, ensure_ascii=False, indent=1))
                return self._json({"ok": True, "changed": _changed})

            if p == "/api/memory":
                _b = self._read_json(4 * 1024 * 1024)
                if not isinstance(_b, dict):
                    return self._err(400, "参数无效")
                _act = str(_b.get("action") or "append").strip()
                if _act == "dream":
                    # 立即整理个人记忆（后台执行，前端轮询 GET /api/memory 的 digest.busy）
                    if not DREAM:
                        return self._err(503, "记忆整理未启用")
                    DREAM.schedule("user", u["username"], bill_user=u["username"], delay=0, force=True)
                    return self._json({"ok": True, "started": True})
                _mdir = Path(CFG.get("mem_root") or (Path(CFG["work_root"]).parent / "users")) / re.sub(r"[^0-9A-Za-z_-]", "", u["username"])[:40]
                _mp = _mdir / "memory.md"
                _added = 0
                try:
                    _mdir.mkdir(parents=True, exist_ok=True)
                    if _act == "replace":
                        _new = str(_b.get("text") or "")
                        if len(_new) > 200000:
                            return self._err(400, "记忆内容不得超过 20 万字")
                        _mp.write_text(_new, encoding="utf-8")
                    elif _act == "upload":
                        _files = _b.get("files") or {}
                        if not isinstance(_files, dict) or not _files:
                            return self._err(400, "请选择要上传的记忆文件")
                        _lines = []
                        for _k, _f in list(_files.items())[:3]:
                            if not isinstance(_f, dict):
                                continue
                            try:
                                _raw = base64_decode(_f.get("b64") or "")
                            except Exception:
                                return self._err(400, "文件编码无效")
                            if len(_raw) > 2 * 1024 * 1024:
                                return self._err(400, "单个记忆文件不得超过 2 兆字节")
                            for _ln in _raw.decode("utf-8", "replace").splitlines():
                                _ln = _ln.strip()
                                if not _ln:
                                    continue
                                _lines.append(_ln if _ln.startswith("- [") else "- [%s] %s" % (time.strftime("%Y-%m-%d"), _ln))
                                _added += 1
                        if _lines:
                            with _mp.open("a", encoding="utf-8") as _f2:
                                _f2.write("\n".join(_lines) + "\n")
                    else:
                        _note = str(_b.get("text") or "").strip()
                        if not _note:
                            return self._err(400, "内容不能为空")
                        if len(_note) > 600:
                            return self._err(400, "单条记忆不超过 600 字")
                        with _mp.open("a", encoding="utf-8") as _f3:
                            _f3.write("- [%s] %s\n" % (time.strftime("%Y-%m-%d"), _note.replace("\n", " ")))
                        _added = 1
                    try:
                        os.chmod(_mp, 0o644)
                    except OSError:
                        pass
                    # 技能工作进程以 nobody 运行，须仍能用 remember(scope='user') 追加
                    feedback._own(_mdir)
                    feedback._own(_mp)
                    if DREAM:
                        DREAM.schedule("user", u["username"], bill_user=u["username"])
                    _txt = _mp.read_text(encoding="utf-8")
                    _entries = [ln for ln in _txt.splitlines() if ln.strip().startswith("- [")]
                    return self._json({"ok": True, "added": _added, "count": len(_entries),
                                       "text": _txt[-20000:], "entries": _entries[-200:]})
                except OSError as _exc:
                    return self._err(500, "写入记忆失败：" + type(_exc).__name__)

            if p == '/api/admin/skills/chat':
                if not self._require_admin():
                    self.close_connection=True
                    return None
                if self.command!='POST':return self._err(405,'方法不允许')
                data=self._read_json(8*1024)
                if not isinstance(data,dict) or set(data)!={'skill_id','enabled'}:return self._err(400,'参数无效')
                if not isinstance(data['enabled'],bool):return self._err(400,'enabled 须为布尔值')
                try:db.skill_chat_set(str(data['skill_id']),data['enabled'],u['username'])
                except ValueError as e:return self._err(400,str(e))
                return self._json({'ok':True,'skill_id':data['skill_id'],'enabled':data['enabled']})

            if p == '/api/admin/skills/name':
                if not self._require_admin():
                    self.close_connection=True
                    return None
                return self._admin_skill_name_post(u)

            if p == '/api/admin/skills/order':
                if not self._require_admin():
                    self.close_connection=True
                    return None
                return self._admin_skill_order_post(u)

            if p == "/api/admin/skills":
                # This new route must close an unread unauthorized request body
                # rather than poison a reused HTTP/1.1 connection.
                if not self._require_admin():
                    self.close_connection=True
                    return None
                return self._admin_skills_post(u)

            if p == "/api/admin/users":
                if not self._require_admin():
                    return None
                return self._admin_users_post(u)

            return self._err(404, "not found")
        except Exception as e:                                   # noqa: BLE001
            log_line("POST-EXC %s %s" % (p, e))
            return self._err(500, "服务内部错误")

    # ---------------------------------------------------------- 鉴权
    def _require_admin(self):
        u = self._session_user()
        if not u:
            self._err(401, "未登录")
            return None
        if u["role"] != "admin":
            self._err(403, "需要管理员权限")
            return None
        return u

    def _login(self):
        body = self._read_json(64 * 1024)
        if not isinstance(body, dict):
            return self._err(400, "请求格式错误")
        raw_name = body.get("username")
        raw_pwd = body.get("password")
        if not isinstance(raw_name, str) or not isinstance(raw_pwd, str):
            return self._err(400, "请求格式错误")
        name = raw_name.strip()
        pwd = raw_pwd
        if not name or len(name) > 64 or len(pwd) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in raw_name):
            return self._err(400, "请求格式错误")
        ip = self.client_address[0]
        ukey = ("user", name.casefold())
        ikey = ("ip", ip)
        if _fail_count(ukey) >= _LOGIN_FAIL_USER or _fail_count(ikey) >= _LOGIN_FAIL_IP:
            return self._err(429, "失败次数过多，请 10 分钟后再试")
        u = db.user_resolve(name)
        ok = bool(u) and bool(int(u["active"] or 0)) and auth.verify_password(pwd, u["pwd"])
        if not ok:
            _fail_hit(ukey)
            _fail_hit(ikey)
            log_line("LOGIN-FAIL user=%s ip=%s" % (name[:40], ip))
            return self._err(401, "账号或密码错误")

        tok = auth.new_token()
        days = int(CFG.get("session_days", 7))
        # 重置/停用与登录竞争：会话创建与口令、启用状态复核在同一把锁内完成。
        row = db.login_session(u["username"], u["pwd"], tok, auth.expiry(days),
                               self.headers.get("User-Agent") or "")
        if not row:
            _fail_hit(ukey)
            log_line("LOGIN-RACE user=%s ip=%s" % (name[:40], ip))
            return self._err(401, "账号或密码错误")

        _fail_clear(ukey, ikey)
        log_line("LOGIN-OK user=%s ip=%s" % (row["username"], ip))
        return self._json({"ok": True, "user": row["username"], "role": row["role"],
                           "display_name": row["display_name"] or "",
                           "must_change": bool(int(row["must_change"] or 0))}, extra=[
            ("Set-Cookie", "aw_sid=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax"
             % (tok, days * 86400))])

    # ---------------------------------------------------------- 自助改密
    def _change_password(self, u):
        body = self._read_json(16 * 1024)
        if not isinstance(body, dict) or set(body) != {"old_password", "new_password"}:
            return self._err(400, "需要 old_password 与 new_password 两个字段")
        old = body["old_password"]
        new = body["new_password"]
        if not isinstance(old, str) or not isinstance(new, str):
            return self._err(400, "密码必须为文本")
        if len(old) > 200 or len(new) > 200:
            return self._err(400, "密码过长")
        if not auth.verify_password(old, u["pwd"]):
            return self._err(400, "当前密码不正确")
        if old == new:
            return self._err(400, "新密码不能与当前密码相同")
        err = auth.check_password_policy(new, u["username"])
        if err:
            return self._err(400, err)
        if not db.password_change(u["username"], u["pwd"], auth.hash_password(new)):
            return self._err(409, "密码状态已变化，请重新登录后再试")
        log_line("PASSWORD-CHANGE user=%s" % u["username"])
        return self._json({"ok": True, "relogin": True}, extra=[
            ("Set-Cookie", "aw_sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")])

    # ---------------------------------------------------------- 建任务
    def _create_task(self, u):
        body = self._read_json()
        if not body:
            return self._err(400, "请求体过大或格式错误")
        if not isinstance(body,dict):return self._err(400,'请求须为JSON对象')
        kind = str(body.get("kind") or "")
        # 2026-11-23：校对改走 SDK 技能本体（patent-proofreading），与本地执行一致；
        # 原 52741 固定流水线保留但不再作为默认路径。
        if kind=='proofread' and str(CFG.get('proofread_backend') or 'sdk')=='sdk':
            return self._create_sdk_proofread_task(u,body)
        if kind=='skill':return self._create_skill_task(u,body)
        if kind=='oasuite':return self._create_oasuite_task(u,body)
        if kind not in pipes.KINDS:
            return self._err(400, "不支持的功能")
        admission_skill_id=skill_runtime.LEGACY_SKILLS.get(kind)
        if admission_skill_id:
            try:skill_runtime.require_enabled(admission_skill_id,CFG)
            except ValueError as e:return self._err(400,str(e))
            except Exception:return self._err(503,'技能目录暂时不可用')

        proofread_files = None
        if kind == "proofread":
            try:
                proofread_files = validate_proofread_upload(body)
            except ValueError as e:
                return self._err(400, str(e))

        oa_files = None
        if kind == 'oa':
            try:
                oa_files, oa_note = validate_oa_upload(body)
            except ValueError as e:
                return self._err(400, str(e))

        if kind=='family':
            from family_portal import REGIONS
            country=body.get('country') or 'CN'
            number=body.get('number')
            if not isinstance(country,str) or country.upper() not in REGIONS:
                return self._err(400,'请选择有效受理地区')
            if not isinstance(number,str) or not number.strip():return self._err(400,'请填写公开号或申请号')
            if len(number)>60 or any(ord(c)<32 or ord(c)==127 for c in number):return self._err(400,'公开号或申请号最多60字，不能包含控制字符')
            if body.get('files') or set(body)-{'kind','country','number','case_no','files','source'}:
                return self._err(400,'同族分析仅接受受理地区、号码和来源，文书须在结果页确认后下载')
            source=body.get('source','')
            if source not in ('','patsnap'):
                return self._err(400,'同族检索来源无效')
        tid = uuid.uuid4().hex[:16]
        wd = Path(CFG["work_root"]) / tid
        (wd / "in").mkdir(parents=True, exist_ok=True)
        params = {"case_no": str(body.get("case_no") or "")[:60],
                  "country": str(body.get("country") or "")[:4].upper(),
                  "number": str(body.get("number") or "")[:60]}
        if kind=='family':
            params.update(country=country.upper(),number=number.strip(),family_phase='analysis')
            if source:params['patsnap_fallback']=True
        files = body.get("files") or {}
        saved = {}
        slots = {"proofread": ("src", "trans", "term"), "family": (),
                 "oa": ("oa", "claims", "ref1", "ref2", "ref3", "ref4", "ref5")}[kind]
        try:
            if proofread_files is not None:
                params['case_no'] = str(body.get('case_no') or '').strip()
                params['mode'] = body.get('mode', 'full')
                params['scope'] = body.get('scope', 'full')
            checked_files = proofread_files if proofread_files is not None else oa_files
            if oa_files is not None:
                params['case_no'] = body.get('case_no', '').strip()
                params['refs'] = []          # 由下方落盘循环填充（选填）
                if oa_note:
                    params['note'] = oa_note   # 用户的补充说明，随任务一起交给技能
            for slot in slots:
                if checked_files is not None:
                    if slot not in checked_files:
                        continue
                    suffix, raw = checked_files[slot]
                    dest = wd / 'in' / (slot + suffix)
                    dest.write_bytes(raw)
                    if suffix == '.doc':
                        # 2026-11-27：旧版 Word 二进制，按文本读会乱码，先转 docx。
                        dest = _convert_doc_to_docx(dest)
                    saved[slot] = dest.name
                    if str(slot).startswith('ref'):
                        params.setdefault('refs', []).append(dest.name)
                    continue
                f = files.get(slot)
                if not f:
                    continue
                name = str(f.get("name") or "")
                if not _SAFE_NAME.match(name):
                    raise ValueError("文件名非法")
                raw = base64_decode(f.get("b64") or "")
                if len(raw) > 20 * 1024 * 1024:
                    raise ValueError("单个文件不得超过 20 MB")
                suffix = Path(name).suffix.lower()
                dest = wd / "in" / (slot + suffix)
                dest.write_bytes(raw)
                saved[slot] = dest.name
                if str(slot).startswith('ref'):
                    params.setdefault('refs', []).append(dest.name)
        except Exception as e:                                   # noqa: BLE001
            import shutil
            shutil.rmtree(wd, ignore_errors=True)
            return self._err(400, str(e))

        if kind == "proofread":
            missing = [s for s in ("src", "trans") if s not in saved]
        elif kind == "oa":
            missing = [s for s in ("oa", "claims") if s not in saved]
        else:
            missing = []
        if missing:
            import shutil
            shutil.rmtree(wd, ignore_errors=True)
            return self._err(400, "缺少文件：%s" % "、".join(missing))
        if kind == "family" and not params.get("number"):
            import shutil
            shutil.rmtree(wd, ignore_errors=True)
            return self._err(400, "请填写公开号或申请号")

        params.update({"%s_file" % k: v for k, v in saved.items()})
        title = params.get("case_no") or params.get("number") or "未命名"
        try:db.task_add(tid, u["username"], kind, title, params, admission_skill_id=admission_skill_id)
        except ValueError as e:
            import shutil
            shutil.rmtree(wd)
            return self._err(400,str(e))
        JOBS.submit(tid, kind)
        log_line("TASK-NEW user=%s kind=%s id=%s" % (u["username"], kind, tid))
        self._purge_old()
        return self._json({"ok": True, "id": tid,
                           "queue_pos": db.task_queue_pos(tid, kind)})

    def _create_sdk_proofread_task(self,u,body):
        """把旧的校对请求转成技能任务：原文/译文/术语表 → file1/file2/file3。"""
        try:
            files=validate_proofread_upload(body)
        except ValueError as e:
            return self._err(400,str(e))
        case=str(body.get('case_no') or '').strip()
        mode=str(body.get('mode') or 'full')
        scope=str(body.get('scope') or 'full')
        names=(body.get('files') or {})
        mapped={}
        for src_slot,dst in (('src','file1'),('trans','file2'),('term','file3')):
            entry=files.get(src_slot)
            if not entry:continue
            suffix,raw=entry
            name=(names.get(src_slot) or {}).get('name') or (dst+suffix)
            if src_slot=='term' and suffix in ('.xlsx','.xls'):
                if suffix=='.xls':
                    return self._err(400,'旧版 Excel（.xls）请另存为 .xlsx 或 .csv 后上传')
                try:
                    md,md_name=xlsx_terms_to_md(raw, Path(name).stem or '术语表')
                except ValueError as e:
                    return self._err(400,str(e))
                name=md_name;raw=md.encode('utf-8')
            mapped[dst]={'name':name,'b64':base64.b64encode(raw).decode('ascii')}
        request=('按 /skills/patent-proofreading/SKILL.md 校对本次译文：file1 为原文，file2 为译文'
                 + ('，file3 为术语表' if 'file3' in mapped else '') + '。'
                 '案号 '+ (case or '（未提供，用日期临时号）') + '；'
                 '模式 '+ ('2 快速模式' if mode=='fast' else '1 完整模式') + '；'
                 '范围 '+ ('权利要求' if scope=='claim' else '全文') + '；无本申请中文既有文本。'
                 + ('按 SKILL.md 快速模式执行（预扫描→briefing→A2→B 交叉仲裁→C 抽样审计；不切 A1 批次、不跑 A1、M 和跨段汇总遍）；'
                    if mode=='fast' else
                    '按 SKILL.md 完整执行（对齐→分批 A1 逐对裁决→A2 briefing→M 单语通读→B 交叉仲裁→C 抽样审计）；'
                    'A1/A2/M 一律用 review_paths(action=start→collect) 按 _pair_batch_index_*.json 一次性并发跑完全部批次，B 用 review_b，不要用 parallel_subagents 或自行细分；') +
                 '最后生成自包含 HTML 报告到 out/。')
        newbody={'kind':'skill','skill_id':'patent-proofreading','case_no':case,'request':request,'files':mapped,
                 'proofread_options':{'mode':mode,'scope':scope,'repeat':int(body.get('repeat') or 1)},
                 **({'use_personal_terms':False} if body.get('use_personal_terms') is False else {})}
        return self._create_skill_task(u,newbody)

    def _apply_chat_setting(self,params):
        """按管理员对该技能的设置决定是否保留对话框；关闭时连确认点也自动应答。"""
        sid=params.get('skill_id') or ''
        if sid and sid!='terminology-upload' and not db.skill_chat_enabled(sid):params['auto_continue']=True  # 术语导入须由用户本人确认，不自动应答
        return params

    def _create_skill_task(self,u,body):
        try:
            params=self._apply_chat_setting(skill_runtime.validate_request(body,CFG))
            decoded=[];total=0
            for slot,f in (body.get('files') or {}).items():
                if not isinstance(f,dict):raise ValueError('附件格式错误')
                name=f.get('name','')
                if not isinstance(name,str) or not _SAFE_NAME.fullmatch(name) or name in ('.','..'):raise ValueError('文件名非法')
                suffix=Path(name).suffix.lower()
                if suffix not in ('.txt','.md','.json','.csv','.docx','.doc','.pdf','.xml','.png','.jpg','.jpeg','.tif','.tiff','.bmp') and not (suffix in ('.xlsx','.tsv') and body.get('skill_id')=='terminology-upload'):raise ValueError('支持txt/md/json/csv/docx/doc/pdf/xml及png/jpg/tif图片；扫描PDF与图片会自动OCR')
                raw=base64_decode(f.get('b64',''));total+=len(raw)
                if params.get('workflow')=='cited_download' and not raw:raise ValueError('不能上传空通知书')
                if len(raw)>20*1024*1024 or total>25*1024*1024:raise ValueError('单文件最多20MB，附件合计最多25MB')
                decoded.append((slot+suffix,name,raw))
            if len(db.q("SELECT id FROM tasks WHERE username=? AND status IN ('running','queued','paused')",(u['username'],)))>=int(CFG.get('max_user_tasks',4)):raise ValueError('每人最多%d个排队或运行任务'%int(CFG.get('max_user_tasks',4)))
        except ValueError as e:return self._err(400,str(e))
        except Exception:return self._err(503,'技能目录或上传暂时不可用')
        tid=uuid.uuid4().hex[:16];wd=Path(CFG['work_root'])/tid
        (wd/'in').mkdir(parents=True);params['attachments']=[]
        pre_existing={q.name for q in (wd/'in').iterdir()}
        for file,name,raw in decoded:
            (wd/'in'/file).write_bytes(raw)
            entry={'file':file,'name':name}
            if Path(file).suffix.lower()=='.xml':
                # 2026-12-01：技能侧只解析 docx（docx_to_text_subsup / claim_mark）。
                # XML 在此转成最小 DOCX 再交给技能，后续流程与上传 docx 完全一致。
                try:
                    _text=_xml_doc_text(wd/'in'/file)
                except ValueError as exc:
                    return self._err(400,str(exc))
                if not _text.strip():
                    return self._err(400,'%s：XML 中未找到正文文本，请确认导出的是带文字层的 XML' % name)
                target=(wd/'in'/file).with_suffix('.docx')
                target.write_bytes(_xml_build_docx(_text))
                file=target.name
                entry={'file':file,'name':name,'source_name':name,'converted':True}
            if Path(file).suffix.lower()=='.doc':
                # 转成 docx 后再交给技能：技能侧只解析 docx（修订与批注经实测可保留）
                try:
                    converted=_convert_doc_to_docx(wd/'in'/file)
                except ValueError as exc:
                    return self._err(400,str(exc))
                # 同名冲突：目录里原本就有同名 docx（同批上传 doc+docx）时改名，避免互相覆盖
                target=converted
                if converted.name in pre_existing:
                    target=converted.with_name(Path(converted.name).stem+'-converted.docx')
                    converted.replace(target)
                file=target.name
                entry={'file':file,'name':name,'source_name':name,'converted':True}
            params['attachments'].append(entry)
        params['case_no']=str(body.get('case_no') or '')[:60]
        try:db.task_add(tid,u['username'],'skill',params['case_no'] or params['skill_id'],params,admission_skill_id=params['skill_id'])
        except ValueError as e:
            import shutil
            shutil.rmtree(wd)
            return self._err(400,str(e))
        JOBS.submit(tid,'skill');log_line('TASK-NEW user=%s kind=skill id=%s' % (u['username'],tid))
        _qp = db.task_queue_pos(tid, 'skill')
        return self._json({'ok':True,'id':tid,'queue_pos':_qp,
                           'eta_minutes': self._eta_minutes('skill', _qp)})

    def _create_oasuite_task(self,u,body):
        """一站式 OA：保存上传件后排队 S1 解析；确认后由 oasuite.confirm 建子任务。"""
        exts={'oa':('.pdf','.docx'),'info':('.pdf','.docx','.txt'),'claims':('.pdf','.docx','.txt','.md'),'opinion':('.pdf','.docx','.txt','.md')}
        try:
            files=body.get('files') if isinstance(body.get('files'),dict) else {}
            decoded=[];total=0
            for slot,allowed in exts.items():
                f=files.get(slot)
                if not f:continue
                if not isinstance(f,dict):raise ValueError('附件格式错误')
                name=f.get('name','')
                if not isinstance(name,str) or not _SAFE_NAME.fullmatch(name) or name in ('.','..'):raise ValueError('文件名非法')
                suffix=Path(name).suffix.lower()
                if suffix not in allowed:raise ValueError('%s 只支持 %s' % ({'oa':'OA 通知书','info':'案件信息列表','claims':'权利要求','opinion':'具体意见'}[slot],'/'.join(allowed)))
                raw=base64_decode(f.get('b64',''));total+=len(raw)
                if not raw:raise ValueError('不能上传空文件：'+name)
                if len(raw)>20*1024*1024 or total>25*1024*1024:raise ValueError('单文件最多20MB，附件合计最多25MB')
                decoded.append((slot,slot+suffix,name,raw))
            got={d[0] for d in decoded}
            case_no=str(body.get('case_no') or '').strip()
            mode=str(body.get('mode') or '').strip()
            if 'oa' not in got and (mode=='intranet' or re.fullmatch(r'\d{6}',case_no)):
                if not re.fullmatch(r'\d{6}',case_no):raise ValueError('请输入 6 位数字案号')
                import intranet_bridge
                if not intranet_bridge.enabled() or not intranet_bridge.is_online():
                    raise ValueError('内网桥接未在线，请先在电脑上启动桥接脚本，或改用下方手动上传')
                mode='intranet'
            elif 'oa' not in got:
                raise ValueError('请上传 OA 通知书（或输入 6 位数字案号从内网自动获取）')
            else:
                mode='upload'
            opinion_text=str(body.get('opinion_text') or '').strip()
            if len(opinion_text)>20000:raise ValueError('具体意见最多 20000 字')
            if 'opinion' in got and opinion_text:raise ValueError('具体意见请二选一：上传文件或粘贴文本')
            agent=str(body.get('agent') or '').strip()[:40]
            if len(db.q("SELECT id FROM tasks WHERE username=? AND status IN ('running','queued','paused')",(u['username'],)))>=2:
                raise ValueError('一站式 OA 会另建最多 3 个子任务；请先结束部分排队/运行中的任务（需空出至少 2 个名额）')
        except ValueError as e:return self._err(400,str(e))
        tid=uuid.uuid4().hex[:16];wd=Path(CFG['work_root'])/tid
        (wd/'in').mkdir(parents=True)
        params={'files':{},'names':{},'opinion_text':opinion_text,'agent':agent,'case_no':case_no[:60],'mode':mode}
        for slot,file,name,raw in decoded:
            (wd/'in'/file).write_bytes(raw)
            params['files'][slot]=file;params['names'][slot]=name
        title=(params['case_no'] or params['names'].get('oa','') or '一站式 OA')[:60]
        db.task_add(tid,u['username'],'oasuite',title,params)
        JOBS.submit(tid,'oasuite');log_line('TASK-NEW user=%s kind=oasuite id=%s' % (u['username'],tid))
        return self._json({'ok':True,'id':tid})

    # ---------------------------------------------------------- 定稿反馈
    def _feedback_sources(self, u, task_id=None):
        """该账号本人已完成任务里可比对的交付件（与详情页下载列表同一口径）。"""
        if task_id:
            rows = db.q("SELECT * FROM tasks WHERE id=? AND username=? AND status='done'", (task_id, u["username"]))
        else:
            rows = db.q("SELECT * FROM tasks WHERE username=? AND status='done' AND kind IN ('skill','oa','proofread') "
                        "ORDER BY created DESC LIMIT 60", (u["username"],))
        out = []
        for r in rows:
            try:
                res = json.loads(r["result"] or "{}")
                params = json.loads(r["params"] or "{}")
            except ValueError:
                continue
            base = (Path(CFG["work_root"]) / r["id"] / "out").resolve()
            meta = {"task_id": r["id"], "title": r["title"] or "", "skill_id": params.get("skill_id") or r["kind"],
                    "case_no": params.get("case_no") or "", "finished": r["finished"] or ""}
            # 校对任务：定稿应与「校对前的译文」比，并对照校对报告判断哪些建议被采纳
            if r["kind"] == "proofread" or params.get("skill_id") in ("patent-proofreading", "patent-proofreading-aat"):
                src = self._proofread_baseline(r, params, res, base)
                if src:
                    out.append(dict(meta, **src))
            for f in _product_files(res.get("files") or [], r["kind"], params.get("skill_id") or ""):
                name = str(f.get("name") or "")
                if Path(name).suffix.lower() not in feedback.SOURCE_EXTS or not _SAFE_NAME.fullmatch(name):
                    continue
                path = (base / name)
                if path.is_symlink() or not path.is_file() or path.resolve().parent != base:
                    continue
                if path.stat().st_size > 30 * 1024 * 1024:
                    continue
                out.append(dict(meta, name=name, path=str(path)))
        return out[:150]

    def _proofread_baseline(self, r, params, res, outdir):
        """校对任务的输入译文（旧流程 trans_file；技能流程 file2.*）与带 REVIEW_DATA 的校对报告。"""
        indir = (Path(CFG["work_root"]) / r["id"] / "in").resolve()
        fname, shown = None, None
        if r["kind"] == "proofread":
            fname = params.get("trans_file")
        else:
            att = next((a for a in params.get("attachments") or [] if isinstance(a, dict)
                        and str(a.get("file") or "").startswith("file2.")), None)
            if att:
                fname, shown = att.get("file"), att.get("name")
        if not isinstance(fname, str) or Path(fname).suffix.lower() not in feedback.SOURCE_EXTS:
            return None
        path = indir / fname
        if path.is_symlink() or not path.is_file() or path.resolve().parent != indir:
            return None
        report = None
        for f in res.get("files") or []:
            n = str((f or {}).get("name") or "")
            rp = outdir / n
            if n.lower().endswith(".html") and _SAFE_NAME.fullmatch(n) and rp.is_file() and not rp.is_symlink():
                try:
                    with rp.open("rb") as fh:
                        head = fh.read(8 * 1024 * 1024)
                except OSError:
                    continue
                if b"REVIEW_DATA" in head:
                    report = str(rp)
                    break
        name = "校对前译文·" + re.sub(r"[/\\\x00-\x1f]", "_", str(shown or fname))[:120]
        return {"name": name, "path": str(path), "report": report}

    def _feedback_create(self, u):
        body = self._read_json()
        if not isinstance(body, dict):
            return self._err(400, "请求无效或文件超过上限")
        name = body.get("name")
        task_id = body.get("task_id") or None
        output = body.get("output") or None
        if (not isinstance(name, str) or not _SAFE_NAME.fullmatch(name) or name in (".", "..")
                or any(ord(c) < 32 or ord(c) == 127 for c in name)):
            return self._err(400, "文件名非法")
        if task_id is not None and (not isinstance(task_id, str) or not _TID_RE.fullmatch(task_id)):
            return self._err(400, "任务号无效")
        if output is not None and (not isinstance(output, str) or not task_id or not _SAFE_NAME.fullmatch(output)):
            return self._err(400, "产物名无效")
        if task_id:
            row = db.task_get(task_id)
            if not row or row["username"] != u["username"]:
                return self._err(404, "任务不存在（只能对自己的任务提交定稿）")
            if row["status"] != "done":
                return self._err(409, "任务完成后才能上传定稿")
        try:
            raw = base64_decode(body.get("b64") or "")
        except Exception:
            return self._err(400, "文件编码无效")
        try:
            row = feedback.create(FB_ENV, u["username"], name, raw, lambda t: self._feedback_sources(u, t),
                                  task_id=task_id, output_name=output)
        except ValueError as e:
            return self._err(400, str(e))
        log_line("FEEDBACK-NEW user=%s id=%s task=%s status=%s" % (u["username"], row["id"], row["task_id"], row["status"]))
        return self._json({"ok": True, "feedback": feedback.view(row)})

    def _feedback_action(self, u, fid, action):
        row = feedback.get(fid)
        if not row or row["username"] != u["username"]:
            return self._err(404, "反馈不存在")
        body = self._read_json(64 * 1024) if int(self.headers.get("Content-Length") or 0) > 0 else {}
        if not isinstance(body, dict):
            return self._err(400, "参数无效")
        try:
            if action == "choose":
                tid, out = body.get("task_id"), body.get("output")
                if not isinstance(tid, str) or not _TID_RE.fullmatch(tid) or not isinstance(out, str):
                    return self._err(400, "请选择候选产物")
                row = feedback.choose(FB_ENV, row, tid, out, lambda t: self._feedback_sources(u, t))
                return self._json({"ok": True, "feedback": feedback.view(row)})
            removed = feedback.undo(FB_ENV, row)
            log_line("FEEDBACK-UNDO user=%s id=%s removed=%d" % (u["username"], fid, removed))
            return self._json({"ok": True, "removed": removed, "feedback": feedback.view(feedback.get(fid))})
        except ValueError as e:
            return self._err(400, str(e))

    # ---------------------------------------------------------- 任务视图
    def _family_detail(self,row,view):
        from family_portal import download_id, DOWNLOAD
        params=json.loads(row['params'] or '{}');result=json.loads(row['result'] or '{}')
        phase=params.get('family_phase')
        view['family_phase']=phase or 'legacy'
        view['family_country']=params.get('country') or 'JP'
        if phase=='analysis':
            view['family_analysis']=result.get('family_analysis')
            view['family_downloads']=[]
            try:
                notice=json.loads((Path(CFG['work_root'])/row['id']/'state/family_notice.json').read_text(encoding='utf-8'))
                if isinstance(notice,dict) and notice.get('kind')=='jplatpat-maintenance':
                    view['family_notice']='jplatpat-maintenance'
            except (OSError,ValueError):
                pass
            if row['status']=='done' and isinstance(view['family_analysis'],dict):
                from itertools import combinations
                for i in range(1,len(DOWNLOAD)+1):
                    for regions in combinations(DOWNLOAD,i):
                        child=db.task_get(download_id(row['id'],regions))
                        if not child or child['kind']!='family' or child['username']!=row['username']:continue
                        cp=json.loads(child['params']);res=json.loads(child['result'] or '{}')
                        if cp.get('family_parent')!=row['id'] or cp.get('regions')!=list(regions):continue
                        view['family_downloads'].append({'id':child['id'],'regions':list(regions),'status':child['status'],
                            'files':res.get('files',[]) if child['status']=='done' else [],'missing':res.get('family_missing',[]),'error':child['error'] or ''})
        elif phase=='download':
            view['family_parent']=params.get('family_parent')
            view['family_regions']=params.get('regions',[])
            view['family_missing']=result.get('family_missing',[])

    def _family_download(self,u,tid):
        import family_portal as family
        body=self._read_json(4096)
        row=db.task_get(tid)
        if not row or row['kind']!='family' or (row['username']!=u['username'] and u['role']!='admin'):
            return self._err(404,'任务不存在')
        try:
            result=json.loads(row['result'] or '{}');params=json.loads(row['params'] or '{}')
            if row['status']!='done' or params.get('family_phase')!='analysis' or not isinstance(result.get('family_analysis'),dict):
                return self._err(409,'请等待同族分析完成后再下载')
            regions=family.requested_regions(body,result['family_analysis'])
            child=family.download_id(tid,regions)
            existing=db.task_get(child)
            if not existing:skill_runtime.require_enabled('patent-family-search',CFG)
            created=db.family_download_add(child,row,regions)
        except ValueError as exc:return self._err(400,str(exc))
        except (KeyError,TypeError):return self._err(409,'同族清单不可用，请重新分析')
        except Exception:return self._err(503,'暂时无法确认同族功能状态，请稍后再试')
        if created:JOBS.submit(child,'family')
        return self._json({'ok':True,'id':child,'created':created})

    def _eta_minutes(self, kind, qpos):
        """排队任务的预计等待（分钟）。粗估，只用于让用户知道要不要现在提交。

        并发取配置里的实际值；单任务时长按历史实测取整：
        技能/OA 约 25 分钟（190077 实测 21~27），校对 25，同族 5。
        估算偏保守（按「前面的任务各占满一轮」算），不做精确调度预测。
        """
        try:
            q = int(qpos or 0)
        except (TypeError, ValueError):
            q = 0
        if kind in ("skill", "oa"):
            conc = int(CFG.get("agent_workers") or 2); avg = 25
        elif kind == "proofread":
            conc = int(CFG.get("heavy_workers") or 2); avg = 25
        else:
            conc = int(CFG.get("light_workers") or 2); avg = 5
        rounds = max(1, -(-(q + 1) // max(1, conc)))       # ceil((qpos+1)/conc)
        return rounds * avg

    def _task_view(self, r):
        out = {"id": r["id"], "kind": r["kind"], "status": r["status"],
               "title": r["title"], "created": r["created"], "finished": r["finished"],
               "error": r["error"] or "", "tokens": r["tokens"], "cost": r["cost"],
               "owner": r["username"]}
        try:
            res = json.loads(r["result"] or "{}")
        except Exception:
            res = {}
        _params = json.loads(r["params"] or "{}") or {}
        out["files"] = _product_files(res.get("files") or [], r["kind"], _params.get("skill_id") or "")
        if r["kind"] == "oasuite":
            import oasuite
            out["suite"] = oasuite.view(r, CFG, _product_files, tail_fn=self._tail)
        if _params.get("suite_parent"):
            out["suite_parent"] = _params["suite_parent"]
            out["suite_step"] = _params.get("suite_step") or ""
        # 同族任务：审查文件按国家打 zip 交付，明细 pdf 不再单列（v4.6.3）
        if r["kind"] == "family" or _params.get("skill_id") == "patent-family-search":
            _sum = _family_summary_text(Path(CFG["work_root"]) / r["id"])
            if _sum:
                out["family_summary"] = _sum
            _q = _family_query_text(Path(CFG["work_root"]) / r["id"], _params)
            if _q:
                out["family_query"] = _q
            _opd = _family_opd_counts(Path(CFG["work_root"]) / r["id"])
            if _opd is not None:
                out["family_opd"] = _opd
            if r["status"] in ("done", "blocked", "failed"):
                zips = _family_country_zips(Path(CFG["work_root"]) / r["id"])
                if zips:
                    kept = [f for f in out["files"] if not str(f.get("name") or "").lower().endswith(".pdf")]
                    out["files"] = zips + kept
                    out["file_zips"] = [z["name"] for z in zips]
        if r['kind'] == 'proofread':
            params = json.loads(r['params'] or '{}')
            out['mode'] = params.get('mode', 'full')
            out['scope'] = params.get('scope', 'full')
        if r['kind'] in ('skill','oa'):
            params=json.loads(r['params'] or '{}');out['skill_id']=params.get('skill_id','patent-office-action' if r['kind']=='oa' else '')
            if params.get('auto_continue') and not (r['status']=='paused' and (res.get('pending') or {}).get('must_ask')):out['no_chat']=True
            if params.get('use_personal_terms') is False:out['use_personal_terms']=False
            for _k in ('skill_version','skill_sha256','model'):
                if res.get(_k):out[_k]=res.get(_k)[:120]
            _po=params.get('proofread_options')
            if isinstance(_po,dict):
                out.setdefault('mode',_po.get('mode') or 'full')
                out.setdefault('scope',_po.get('scope') or 'full')
                try: out.setdefault('repeat',max(1,int(_po.get('repeat') or 1)))
                except Exception: out.setdefault('repeat',1)
                out['origin_kind']='proofread'
            out['progress']=skill_runtime.progress(Path(CFG['work_root'])/r['id'])
            out['pending']=res.get('pending') if r['status']=='paused' else None
        if r['kind']=='family':
            params=json.loads(r['params'] or '{}')
            if params.get('_patsnap_stage') or params.get('patsnap_fallback'):
                out['pending']=res.get('pending') if r['status']=='paused' else None
                out['fallback_source']='patsnap'
        if r["status"] == "queued":
            out["queue_pos"] = db.task_queue_pos(r["id"], r["kind"])
            out["eta_minutes"] = self._eta_minutes(r["kind"], out["queue_pos"])
        # v4.6.17：交付一致性标记，与状态无关（done 的任务才需要提示）
        try:
            _res2 = json.loads(r["result"] or "{}")
            if isinstance(_res2, dict) and _res2.get("degraded"):
                out["degraded"] = str(_res2.get("degraded"))
                out["degraded_note"] = str(_res2.get("degraded_note") or "")
            # v4.6.18：过程信号（哪些关键步骤真的执行了）
            _proc = _res2.get("process") if isinstance(_res2, dict) else None
            if isinstance(_proc, dict) and _proc.get("steps"):
                out["process"] = _proc
        except (ValueError, TypeError):
            pass
        return out

    def _tail(self, tid, n=40):
        p = Path(CFG["work_root"]) / tid / "run.log"
        if not p.exists():
            return []
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            return lines[-n:]
        except Exception:
            return []

    def _serve_artifact(self, u, tid, name, inline=False):
        row = db.task_get(tid)
        if not row or (row["username"] != u["username"] and u["role"] != "admin"):
            return self._err(404, "任务不存在")
        if not _SAFE_NAME.match(name):
            return self._err(400, "文件名非法")
        base = (Path(CFG["work_root"]) / tid / "out").resolve()
        target = (base / name).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            return self._err(400, "文件名非法")
        try:declared=json.loads(row['result'] or '{}').get('files',[])
        except ValueError:declared=[]
        # 2026-11-25 修：_family_country_zips 在 GET 时动态打包 CC.zip 并只放进响应的 files，
        # 没有写回 result；原先这里按 result.files 校验 → 列表里点 CC.zip 直接 404。
        # 放宽为：除已登记产物外，也接受「两字母国家码.zip」这一形态（名字受正则约束）。
        if name not in {f.get('name') for f in declared} and not re.fullmatch(r'[A-Z]{2}\.zip', name):
            return self._err(404,'产物未登记')
        if not target.is_file() or (base/name).is_symlink():
            return self._err(404, "产物不存在或已清理")
        data = target.read_bytes()
        if row['kind'] == 'family' and target.suffix.lower() == '.zip':
            try:
                params = json.loads(row['params'] or '{}')
                if params.get('family_phase')=='download':
                    from hashlib import sha256
                    result=json.loads(row['result'] or '{}')
                    if result.get('family_archive_sha256')!=sha256(data).hexdigest():
                        raise ValueError('下载件校验失败')
                else:pipes._verify_jp_family_publication(
                    (params.get('country') or 'JP').strip().upper(),
                    (params.get('number') or '').strip(), data)
            except (pipes.UserError, ValueError, TypeError):
                return self._err(409, '同族资料的公开号与提交号码不一致或无法核验，已阻止下载；历史任务状态不变')
        # 内联预览只对 HTML 开放：附件型响应浏览器不会在 iframe 里渲染，
        # 且原 CSP 的 sandbox 会额外限制内联样式；预览用独立头部但仍禁脚本。
        if inline:
            if target.suffix.lower() == '.md':
                import md_preview
                data = md_preview.render(data.decode('utf-8', 'replace'), name).encode('utf-8')
            elif target.suffix.lower() != '.html':
                return self._err(400, '只有 HTML 或 Markdown 产物支持内联预览')
            # 报告靠一段内联脚本渲染表格与分页；预览必须放行内联脚本，否则只剩空模板。
            # 宽度由服务端注入样式修正（iframe 用独立源沙箱，父页面读不到它，改不了）。
            _params_inline = {}
            try:
                _params_inline = json.loads(row["params"] or "{}")
            except Exception:
                pass
            _is_pr = row["kind"] == "proofread" or _params_inline.get("skill_id") in ("patent-proofreading", "patent-proofreading-aat") or b"const REVIEW_DATA" in data
            _tid_meta = (f'<meta name="pr-task-id" content="{tid}">'.encode("utf-8")) if _is_pr else b""
            embed = (_tid_meta
                     + b'<style id="portal-embed">'
                     b'.main{max-width:none !important}'
                     b'html,body{height:auto !important;min-height:0 !important}'
                     b'.wrap,.layout,.sidebar,.main{max-width:none !important;min-height:0 !important}'
                     b'</style>')
            if b'<body' in data:
                idx = data.index(b'>', data.index(b'<body')) + 1
                data = data[:idx] + embed + data[idx:]
            else:
                data = embed + data
            if _is_pr:
                _ui_p = HERE / "proofread_edit_ui.html"
                if _ui_p.is_file():
                    _ui_bytes = _ui_p.read_bytes()
                    if b'id="pr-edit-script"' in data and b'id="pr-edit-style"' in data:
                        _s0 = data.find(b"<!-- ====== Proofread Edit Mode")
                        if _s0 < 0:
                            _s0 = data.find(b'<style id="pr-edit-style">')
                        _s1 = data.find(b"</script>", data.find(b'id="pr-edit-script"'))
                        if _s0 >= 0 and _s1 > _s0:
                            data = data[:_s0] + _ui_bytes + data[_s1 + len(b"</script>"):]
                    elif b"</body>" in data:
                        _bidx = data.rfind(b"</body>")
                        data = data[:_bidx] + _ui_bytes + b"\n" + data[_bidx:]
                    else:
                        data = data + b"\n" + _ui_bytes
            _csp = (
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "img-src data:; font-src data:"
                + ("; connect-src 'self'" if _is_pr else "")
            )
            return self._send(200, data, ctype='text/html; charset=utf-8', extra=[
                ("Content-Disposition", "inline"),
                ("Cache-Control", "no-store, private"),
                ("X-Robots-Tag", "noindex, nofollow"),
                ("Content-Security-Policy", _csp),
            ])
        ctype = "text/html; charset=utf-8" if target.suffix == ".html" else "application/octet-stream"
        return self._send(200, data, ctype=ctype, extra=[
            ("Content-Disposition", "attachment; filename*=UTF-8''%s" % quote_name(name)),
            ("Cache-Control", "no-store, private"),
            ("X-Robots-Tag", "noindex, nofollow"),
            ("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'"),
        ])

    def _serve_static(self, rel, public=False):
        if "\x00" in rel or ".." in Path(rel).parts:
            return self._err(400, "invalid path")
        target = (STATIC / rel).resolve()
        try:
            target.relative_to(STATIC.resolve())
        except ValueError:
            return self._err(400, "invalid path")
        if not target.is_file():
            return self._err(404, "not found")
        ctype = {".html": "text/html; charset=utf-8",
                 ".css": "text/css; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8",
                 ".svg": "image/svg+xml"}.get(target.suffix, "application/octet-stream")
        return self._send(200, target.read_bytes(), ctype=ctype, extra=[
            ("Cache-Control", "no-store" if not public else ("public, max-age=86400" if ("?v=" in self.path and target.suffix in (".css", ".js", ".svg")) else "public, max-age=300"))])

    def _redirect(self, where):
        return self._send(302, b"", ctype="text/plain", extra=[("Location", where)])

    # ---------------------------------------------------------- 管理动作
    def _admin_skill_name_post(self,u):
        body=self._read_json(16*1024)
        if not isinstance(body,dict) or set(body)!={'skill_id','name'}:
            return self._err(400,'需要skill_id与name两个字段；空名称恢复默认')
        sid=body['skill_id'];name=body['name']
        if not isinstance(sid,str) or not re.fullmatch(r'[A-Za-z0-9-]{1,120}',sid) or not isinstance(name,str):
            return self._err(400,'技能标识或显示名称格式无效')
        try:name=db.normalize_skill_name(name)
        except ValueError as e:return self._err(400,str(e))
        try:skill=next((r for r in skill_runtime.catalog(CFG,include_disabled=True) if r['id']==sid),None)
        except Exception:return self._err(503,'技能目录暂时不可用，未修改名称')
        if not skill:return self._err(404,'技能不存在')
        try:db.skill_name_set(sid,name,u['username'])
        except ValueError as e:return self._err(400,str(e))
        # Do not write user-provided names into the global audit log.
        log_line('SKILL-NAME user=%s skill=%s reset=%s' % (u['username'],sid,int(not name.strip())))
        return self._json({'ok':True,'skill_id':sid,'name':name.strip() or skill['default_name'],
                           'default_name':skill['default_name'],'custom_name':bool(name.strip())})

    def _admin_skill_order_post(self,u):
        body=self._read_json(256*1024)
        if not isinstance(body,dict) or set(body)!={'order','revision'}:
            return self._err(400,'需要完整order列表与revision版本')
        ids=body['order'];revision=body['revision']
        if (not isinstance(ids,list) or len(ids)>2000 or type(revision) is not int or revision<0 or
            any(not isinstance(s,str) or not re.fullmatch(r'[A-Za-z0-9-]{1,120}',s) for s in ids) or len(set(ids))!=len(ids)):
            return self._err(400,'技能排序必须为不重复的有效技能标识列表')
        try:current={s['id'] for s in skill_runtime.catalog(CFG,include_disabled=True)}
        except Exception:return self._err(503,'技能目录暂时不可用，未保存顺序')
        if set(ids)!=current:return self._err(409,'技能目录已变化或排序不完整，请刷新后重新排序')
        saved=db.skill_order_save(ids,revision,u['username'])
        if saved is None:return self._err(409,'其他管理员已更新顺序，请刷新后重新排序')
        log_line('SKILL-ORDER user=%s count=%s revision=%s' % (u['username'],len(ids),saved['revision']))
        return self._json({'ok':True,'order':ids,'order_revision':saved['revision']})

    def _admin_skills_post(self,u):
        body=self._read_json(16*1024)
        if not isinstance(body,dict) or set(body)!={'skill_id','disabled'}:
            return self._err(400,'需要skill_id与disabled两个字段')
        sid=body['skill_id'];disabled=body['disabled']
        if not isinstance(sid,str) or not re.fullmatch(r'[A-Za-z0-9-]{1,120}',sid) or not isinstance(disabled,bool):
            return self._err(400,'技能标识无效或disabled不是布尔值')
        try:skill=next((r for r in skill_runtime.catalog(CFG,include_disabled=True) if r['id']==sid),None)
        except Exception:return self._err(503,'技能目录暂时不可用，未修改状态')
        if not skill:return self._err(404,'技能不存在')
        if skill['upstream_disabled'] and not disabled:return self._err(409,'上游已停用，不能在门户强制启用')
        # Explicit desired state is idempotent, unlike a blind toggle.
        db.skill_set(sid,disabled,u['username'])
        log_line('SKILL-STATE user=%s skill=%s disabled=%s' % (u['username'],sid,int(disabled)))
        return self._json({'ok':True,'skill_id':sid,'disabled':disabled})

    def _admin_users_post(self, actor):
        body = self._read_json(64 * 1024)
        if not isinstance(body, dict):
            return self._err(400, "请求须为JSON对象")
        act = body.get("action")
        if not isinstance(act, str) or act not in (
                "create", "reset", "set_active", "toggle", "profile", "model_key"):
            return self._err(400, "未知动作")
        raw_name = body.get("username")
        if not isinstance(raw_name, str) or not raw_name.strip():
            return self._err(400, "请填写用户名")
        name = raw_name.strip()

        if act == "create":
            try:
                name = db.normalize_new_username(name)
            except ValueError as e:
                return self._err(400, str(e))
            pwd = body.get("password")
            if not isinstance(pwd, str):
                return self._err(400, "请填写初始密码")
            err = auth.check_password_policy(pwd, name)
            if err:
                return self._err(400, err)
            role = body.get("role", "user")
            if role is None:
                role = "user"
            if not isinstance(role, str) or role not in ("user", "admin"):
                return self._err(400, "角色无效")
            try:
                display_name = db.normalize_display_name(body.get("display_name", ""))
            except ValueError as e:
                return self._err(400, str(e))
            try:
                db.admin_create_user(actor["username"], name, auth.hash_password(pwd),
                                     role, display_name)
            except ValueError as e:
                return self._err(400, str(e))
            log_line("USER-ADD %s role=%s by=%s" % (name, role, actor["username"]))
            return self._json({"ok": True, "username": name, "role": role,
                               "display_name": display_name, "must_change": True})

        try:
            name = db.normalize_existing_username(name)
        except ValueError as e:
            return self._err(400, str(e))
        target = db.user_resolve(name)
        if not target:
            return self._err(404, "账号不存在")
        name = target["username"]

        if act == "model_key":
            key = body.get("api_key")
            if not isinstance(key, str):
                return self._err(400, "请填写模型 Key")
            key = key.strip()
            if key and not re.fullmatch(r"sk-[A-Za-z0-9_\-]{8,200}", key):
                return self._err(400, "Key 格式无效（应以 sk- 开头，仅字母数字与 -_）")
            base_url = body.get("base_url") or ""
            model = body.get("model") or ""
            if not isinstance(base_url, str) or not isinstance(model, str):
                return self._err(400, "参数格式错误")
            db.set_user_model_key(actor["username"], name, key, base_url.strip()[:200], model.strip()[:80])
            log_line("USER-MODELKEY %s set=%s by=%s" % (name, bool(key), actor["username"]))
            return self._json({"ok": True, "username": name, "has_model_key": bool(key)})

        if act == "reset":
            if name == actor["username"]:
                return self._err(400, "请通过自助改密修改自己的密码")
            pwd = body.get("password")
            if not isinstance(pwd, str):
                return self._err(400, "请填写新密码")
            err = auth.check_password_policy(pwd, name)
            if err:
                return self._err(400, err)
            if not db.admin_reset_password(actor["username"], name, auth.hash_password(pwd)):
                return self._err(404, "账号不存在")
            log_line("USER-RESET %s by=%s" % (name, actor["username"]))
            return self._json({"ok": True, "username": name, "must_change": True,
                               "sessions_revoked": True})

        if act == "set_active":
            active = body.get("active")
            if type(active) is not bool:
                return self._err(400, "active 须为布尔值")
            if name == actor["username"] and not active:
                return self._err(400, "不能停用自己的账号")
            result = db.admin_set_active(actor["username"], name, active)
            if result == "missing":
                return self._err(404, "账号不存在")
            if result == "last_admin":
                return self._err(400, "至少保留一个启用中的管理员")
            log_line("USER-STATE %s active=%d by=%s" % (name, int(active), actor["username"]))
            return self._json({"ok": True, "username": name, "active": active})

        if act == "toggle":
            # 兼容旧调用：显式取反后走同一套幂等启停与保护逻辑。
            active = not bool(int(target["active"] or 0))
            if name == actor["username"] and not active:
                return self._err(400, "不能停用自己的账号")
            result = db.admin_set_active(actor["username"], name, active)
            if result == "missing":
                return self._err(404, "账号不存在")
            if result == "last_admin":
                return self._err(400, "至少保留一个启用中的管理员")
            log_line("USER-TOGGLE %s -> %d by=%s" % (name, int(active), actor["username"]))
            return self._json({"ok": True, "username": name, "active": active})

        if act == "profile":
            if "display_name" not in body:
                return self._err(400, "需要 display_name 字段；空字符串恢复未设置")
            try:
                display_name = db.normalize_display_name(body["display_name"])
            except ValueError as e:
                return self._err(400, str(e))
            if not db.admin_set_profile(actor["username"], name, display_name):
                return self._err(404, "账号不存在")
            log_line("USER-PROFILE %s by=%s" % (name, actor["username"]))
            return self._json({"ok": True, "username": name, "display_name": display_name})

        return self._err(400, "未知动作")

    def _purge_old(self):
        days = int(CFG.get("retention_days", 7))
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - days * 86400))
        rows = db.q("SELECT id FROM tasks WHERE created < ? AND status IN "
                    "('done','failed','canceled')", (cutoff,))
        import shutil
        for r in rows:
            shutil.rmtree(Path(CFG["work_root"]) / r["id"], ignore_errors=True)
        if rows:
            db.task_purge_before(cutoff)
            log_line("PURGE %d tasks" % len(rows))
        try:
            n = feedback.purge(FB_ENV, int(CFG.get("feedback_retention_days", 90)))
            if n:
                log_line("PURGE %d feedbacks" % n)
        except Exception as e:                                   # noqa: BLE001
            log_line("PURGE-FEEDBACK-EXC %s" % type(e).__name__)


OA_DOCUMENT_EXTS = ('.docx', '.doc', '.pdf', '.txt', '.md')
_DOC_CONVERT_LOCK = threading.Lock()  # .doc→.docx 转换串行化（LibreOffice 不支持并发）
OA_MAX_FILE = 20 * 1024 * 1024
OA_MAX_TOTAL = 28 * 1024 * 1024


_OA_TEXT_SRC = r"""
import io, re, sys, zipfile
data = sys.stdin.buffer.read()
if sys.argv[1] == '.pdf':
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    with fitz.open(stream=data, filetype='pdf') as d:
        out = '\n'.join(d.load_page(i).get_text('text') for i in range(min(d.page_count, 3)))
else:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if z.getinfo('word/document.xml').file_size > 50 * 1024 * 1024:
            raise SystemExit(2)
        xml = z.read('word/document.xml').decode('utf-8', 'replace')
    out = re.sub(r'<[^>]+>', '', re.sub(r'</w:p>', '\n', xml))
sys.stdout.write(out[:300000])
"""


def family_oa_number(body):
    """同族检索页「上传审查意见通知书」：只读文字层识别申请号，不调模型、不保存文件。"""
    import subprocess
    if not isinstance(body, dict) or set(body) != {'name', 'data'}:
        raise ValueError('请求无效（通知书需小于 20 MB）')
    name, data = body.get('name'), body.get('data')
    if not isinstance(name, str) or not _SAFE_NAME.fullmatch(name):
        raise ValueError('文件名非法')
    suffix = Path(name).suffix.lower()
    if suffix not in ('.pdf', '.docx'):
        raise ValueError('仅支持 PDF 或 Word（.docx）格式的通知书')
    try:
        raw = base64.b64decode(data if isinstance(data, str) else '', validate=True)
    except Exception:
        raise ValueError('文件内容无法读取')
    if not raw or len(raw) > 20 * 1024 * 1024:
        raise ValueError('通知书需小于 20 MB')
    try:
        proc = subprocess.run(
            ['/usr/bin/setpriv', '--reuid=65534', '--regid=65534', '--clear-groups', '--no-new-privs',
             '/usr/bin/python3', '-I', '-B', '-c', _OA_TEXT_SRC, suffix],
            input=raw, capture_output=True, timeout=30, cwd='/tmp',
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': '/tmp'})
    except subprocess.TimeoutExpired:
        raise ValueError('读取通知书超时，请手工填写号码')
    text = proc.stdout.decode('utf-8', 'replace') if proc.returncode == 0 else ''
    flat = re.sub(r'\s', '', text)
    m = re.search(r'申请号(?:或专利号)?[：:](?:CN)?((?:19|20)\d{6,10})(?:\.([\dX]))?', flat)
    if not m:
        if len(flat) < 200:
            raise ValueError('通知书里读不到文字（可能是扫描件），请手工填写申请号')
        raise ValueError('通知书里没有找到「申请号：」，请手工填写号码')
    t = re.search(r'发明创造名称[：:](.{1,160}?)(?=申请人|复审请求人|专利权人|无效宣告请求人|第[一二三四五六七八九十\d]+次|审查意见通知书|复审通知书|$)', flat)
    return {'ok': True, 'country': 'CN', 'app_no': m.group(1),
            'app_full': m.group(1) + ('.' + m.group(2) if m.group(2) else ''),
            'title': t.group(1)[:80] if t else ''}


def validate_oa_upload(body):
    """Check the existing two-file OA bridge without changing its workflow."""
    if set(body) - {'kind', 'case_no', 'files', 'note'}:
        raise ValueError('答复辅助入口仅接受案件编号、通知书、当前权利要求和补充说明')
    _note = body.get('note') or ''
    if not isinstance(_note, str):
        raise ValueError('补充说明格式错误')
    _note = _note.strip()
    if len(_note) > 2000:
        raise ValueError('补充说明最多 2000 字')
    case = body.get('case_no', '')
    if (not isinstance(case, str) or len(case) > 60 or
            any(ord(c) < 32 or ord(c) == 127 for c in case)):
        raise ValueError('案件编号最多60字，不能包含控制字符')
    files = body.get('files')
    _ref_slots = {'ref%d' % i for i in range(1, 6)}
    # 2026-11-25：允许附带「相关资料」（对比文件、审查指南摘录、客户指示等），最多 4 份。
    # 原先要求 set(files) 恰好 == {'oa','claims'}，多传任何一份都会被整单拒绝。
    if (not isinstance(files, dict) or not {'oa', 'claims'} <= set(files)
            or not set(files) <= ({'oa', 'claims'} | _ref_slots)):
        raise ValueError('请分别上传一份审查意见通知书和一份当前权利要求（相关资料为选填）')
    decoded = {}
    total = 0
    for slot, f in files.items():
        if not isinstance(f, dict):
            raise ValueError('附件格式错误')
        name = f.get('name')
        if (not isinstance(name, str) or not _SAFE_NAME.fullmatch(name) or
                name in ('.', '..') or any(ord(c) < 32 or ord(c) == 127 for c in name)):
            raise ValueError('文件名非法')
        suffix = Path(name).suffix.lower()
        if suffix not in OA_DOCUMENT_EXTS:
            raise ValueError('材料仅支持新版文字处理文档、文本型便携文档、纯文本和标记文本')
        encoded = f.get('b64')
        if not isinstance(encoded, str):
            raise ValueError('附件编码无效')
        if len(encoded) > 4 * ((OA_MAX_FILE + 2) // 3):
            raise ValueError('单文件最多20兆字节')
        try:
            raw = base64_decode(encoded)
        except (ValueError, TypeError):
            raise ValueError('附件编码无效') from None
        if not raw:
            raise ValueError('不能上传空文件')
        if len(raw) > OA_MAX_FILE:
            raise ValueError('单文件最多20兆字节')
        total += len(raw)
        if total > OA_MAX_TOTAL:
            raise ValueError('附件合计最多28兆字节')
        decoded[slot] = (suffix, raw)
    return decoded, _note


PROOFREAD_TERM_EXTS = ('.csv', '.tsv', '.txt', '.md', '.json', '.xlsx', '.docx')
PROOFREAD_MAX_TOTAL = 28 * 1024 * 1024



_PRODUCT_EXT = {'.docx', '.doc', '.pdf', '.xlsx', '.xls', '.pptx', '.ppt', '.html', '.htm',
                '.md', '.txt', '.csv', '.zip', '.png', '.jpg', '.jpeg', '.svg'}
_PROCESS_NAMES = {'result.html', 'result.md'}
_PROCESS_HINTS = ('parsed', '-text.md', '_text.md', 'trace', '_issues', '-full-review')
# v4.6.2：用户只应看到最终交付件。以下为「输入/中间产物」的识别规则——
# 实测 233078 的产物列表里混着 原文_claims.txt / 译文_claims.txt / 译文_full_norm.txt，
# 这些是流程中间件，展示给用户只会造成误解（以为要下载）。
_INPUT_PREFIX = ('原文_', '译文_', '附件', 'file1', 'file2', 'file3')
_PROCESS_TOKENS = ('_raw', '_norm', '.ocr.', '_pair_', '_briefing', '_alignment', '_sentence',
                   '_coverage', '_src_verify', '_det_', '_c_sample', '_risk_segments',
                   '_path_verdicts', '_dedup', 'merged_issues',
                   # v4.6.2：实测漏出的中间件（候选清单、解析产物、检索中间表）
                   'parsed', 'ledger', 'candidates', 'cand-', '-text', 'family-expand',
                   'family-seed', 'subagents', 'trace',
                   # v4.6.7：同族脚本的中间件（用户界面反复出现这些，已明确不要展示）
                   'document_list', 'family_query', 'family_req', '_query.txt',
                   'download_report', 'patsnap_resolve', 'patsnap_family')
# 校对任务的最终交付：修订清单（html/md/docx）、译文更新稿、全案复核、打包 zip
# v4.6.8：所有功能统一口径——只展示最终交付件。过程文件（排序表、内部术语表、校对说明、
# 页面截图、裁切图、原文抽出、检索定位表等）一律不展示；校对类只放行修订清单 html / 更新稿 docx / 打包。
_PROCESS_TOKENS = _PROCESS_TOKENS + ('internal_', 'ranking', 'translation-rules', 'pending-verification',
                                     '校对说明', '交付说明', '校对报告', '原文抽出', 'statements',
                                     'relevant_paras', 'l定位', '_段序')
_PROCESS_IMAGE_RE = re.compile(r'^(pg|page|crop|tmp)[\w\-]*\.(png|jpe?g)$', re.I)
_PROOFREAD_DELIVERABLE_RE = re.compile(
    r'(-revisions?\.(html|docx)|-report\.html|-translation-updated\.docx|\.zip)$', re.I)
# 附图翻译只交付对照表（docx/xlsx/pdf/zip）；裁切图、逐页截图、OCR 文本都是过程件
_DRAWING_DELIVERABLE_EXT = ('.docx', '.xlsx', '.pdf', '.zip')
# OA：只交付带中文/日文名称的文书与分析（docx/md/pdf/xlsx/zip）；英文名的中间稿、引例全文抽取、
# 截图、txt、核验记录与备份都是过程件
_OA_DELIVERABLE_EXT = ('.docx', '.doc', '.md', '.pdf', '.xlsx', '.zip')
_OA_NAME_RE = re.compile(r'[぀-ヿ一-鿿]')
_OA_PROCESS_RE = re.compile(r'((权利要求|说明书|译文|_spec)\.md$|核验记录|\.bak\.)', re.I)
_OA_SCRATCH_RE = re.compile(r'^(punct|stmt|statement_audit|reviewer_|src_test|user_claims|current_|claims[-_]|in-claims|'
                            r'spec_clean|oa[-_]?(clean|segs|text)|audit|paragraph_map|independent_eval)', re.I)
_VERSION_RE = re.compile(r'^(.*?)[_-]v(\d+)(\.[^.]+)$', re.I)

_DELIVERABLE_RE = re.compile(
    r'(-revisions?\.(html|md|docx)|-full-review\.md|-translation-updated\.(md|docx)|-同族[^/]*\.md|\.zip)$',
    re.I)


def _xml_doc_text(path: Path) -> str:
    """从 XML 提取正文（复用校对模块的解析器）。"""
    import proofread_input as _pi
    return _pi._xml_to_text(path.read_bytes(), path.name)


def _xml_build_docx(text: str) -> bytes:
    """把纯文本封装成最小 DOCX（复用校对模块的构造器）。"""
    import proofread_input as _pi
    return _pi.build_docx(text)


def _convert_doc_to_docx(target):
    """老式 .doc → .docx（LibreOffice headless；若为 Word 2003 XML 则按 w:t 抽正文构造 docx）。返回 docx 路径，失败抛 ValueError（v4.6.9）。

    校对链路只认 docx 结构（段落、run、上下标），.doc 必须先转，不能按纯文本处理。
    """
    import subprocess
    target = Path(target)
    head = target.read_bytes()[:4096]
    if b'<?mso-application' in head or b'<pkg:package' in head or b'<w:wordDocument' in head:
        _text = _xml_doc_text(target)
        if not _text.strip():
            raise ValueError('%s：XML 中未找到正文文本' % target.name)
        converted = target.with_suffix('.docx')
        converted.write_bytes(_xml_build_docx(_text))
        return converted
    outdir = target.parent
    env = {'HOME': '/tmp', 'PATH': '/usr/bin:/bin:/usr/local/bin', 'LANG': 'C.UTF-8'}
    try:
        run = subprocess.run(['soffice', '--headless', '--norestore',
                              '--convert-to', 'docx', '--outdir', str(outdir), str(target)],
                             shell=False, capture_output=True, text=True, timeout=180, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('doc 转换失败：%s' % type(exc).__name__)
    converted = target.with_suffix('.docx')
    if not converted.is_file() or converted.stat().st_size < 1024:
        detail = (run.stderr or run.stdout or '').strip().splitlines()
        raise ValueError('doc 转换失败' + ('：' + detail[-1][:120] if detail else '（未生成 docx）'))
    return converted


def _family_query_text(workdir, params):
    """同族任务的检索对象（用户提交的号码），结果页显示，便于发现输错号。"""
    m = re.search(r'检索对象：([^\n]+)', str((params or {}).get('request') or ''))
    line = m.group(1) if m else ''
    if not line:
        q = Path(workdir) / 'out' / 'query.txt'
        try:
            line = (q.read_text(encoding='utf-8', errors='replace').strip().splitlines() or [''])[0] if q.is_file() else ''
        except OSError:
            line = ''
    line = re.sub(r'^([A-Z]{2})\s+\1(?=[A-Z0-9])', r'\1', line.strip())
    return line[:200]


def _family_summary_text(workdir):
    """从 out/同族一覧.md 的「## 0. 同族状態小結」段取小结原文（v4.6.8）。

    门户直接展示这段，不再依赖对话记录（auto_continue 模式下对话里可能根本没有小结）。
    """
    md = Path(workdir) / 'out' / '同族一覧.md'
    if not md.is_file():
        return ''
    try:
        text = md.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''
    m = re.search(r'##\s*0\.\s*同族状態小結\s*\n+(.+?)(?:\n##\s|\Z)', text, re.S)
    if not m:
        return ''
    lines = [ln.strip() for ln in m.group(1).splitlines() if ln.strip().startswith('本願の対応')]
    # 结果页的地区选项要显示「n 件候选」：同族表与「候选文件数」行在技能回复 out/result.md 里，一并带上。
    res = Path(workdir) / 'out' / 'result.md'
    if lines and res.is_file():
        try:
            extra = [ln.strip() for ln in res.read_text(encoding='utf-8', errors='replace').splitlines()
                     if ln.strip().startswith('|') or ln.strip().startswith('候选文件数')]
        except OSError:
            extra = []
        lines += extra[:60]
    return '\n'.join(lines)


def _family_opd_counts(workdir):
    """按地区统计 out/download_report.json 里的候选文书件数（照会了但 OPD 无数据时为 0）。

    只统计本次照会指定的地区；没有报告或照会失败时返回 None。
    """
    rep = Path(workdir) / 'out' / 'download_report.json'
    if not rep.is_file():
        return None
    try:
        data = json.loads(rep.read_text(encoding='utf-8', errors='replace'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get('success'):
        return None
    fams = data.get('families') or []
    if isinstance(fams, str):
        fams = fams.split(',')
    counts = {str(f).strip().upper(): 0 for f in fams if str(f).strip()}
    for d in data.get('documents') or []:
        if isinstance(d, dict) and d.get('candidate') and d.get('family'):
            k = str(d['family']).upper()
            counts[k] = counts.get(k, 0) + 1
    unavailable = [str(f).upper() for f in (data.get('unavailableFamilies') or []) if str(f).strip()]
    return {'counts': counts, 'total': sum(counts.values()), 'unavailable': unavailable}


def _family_country_zips(workdir):
    """把同族下载的审查文件按国家打成 zip（v4.6.4）。

    国的确定：pdf 文件名以国别前缀开头（JP_/US_/EP_/CN_）。
    申请归组：读 out/download_report.json 的 filename→appNo 映射；同一国家出现 2 个以上
    申请时，zip 内按申请号建子目录（母案/分案各一层），只有 1 个申请时保持平铺（不制造无意义目录）。
    幂等：zip 比组内最新 pdf 还新就复用，避免每次刷新都重压。
    """
    import zipfile
    from collections import defaultdict
    out = Path(workdir) / 'out'
    if not out.is_dir():
        return []
    # filename → appNo
    app_of = {}
    rp = out / 'download_report.json'
    if rp.exists():
        try:
            data = json.loads(rp.read_text(encoding='utf-8', errors='replace'))
            for d in (data.get('documents') or []):
                if not isinstance(d, dict):
                    continue
                fn, ap = d.get('filename') or '', d.get('appNo') or ''
                if fn and ap:
                    app_of[fn] = ap
        except (OSError, ValueError):
            app_of = {}
    groups = defaultdict(list)
    for pdf in sorted(out.glob('*.pdf')):
        m = re.match(r'([A-Z]{2})[_-]', pdf.name)
        groups[m.group(1) if m else 'OTHER'].append(pdf)
    result = []
    for cc in sorted(groups):
        files = groups[cc]
        apps = {app_of[f.name] for f in files if app_of.get(f.name)}
        by_app = len(apps) >= 2
        target = out / (cc + '.zip')
        try:
            newest = max(f.stat().st_mtime for f in files)
            # 2026-11-25 修：GET 轮询会并发进入这里，原先直接 ZipFile(target,'w') 覆盖正式产物，
            # 两个写者互相截断 → 用户下载到损坏的交付件（法律文书）。
            # 改为「进程内锁 + 临时文件 + 原子 rename」，重建过程对读取方不可见。
            if not target.exists() or target.stat().st_mtime < newest:
                with _ZIP_REBUILD_LOCK:
                    if not target.exists() or target.stat().st_mtime < newest:
                        tmp = out / (cc + '.zip.tmp')
                        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zf:
                            for f in files:
                                arc = (app_of.get(f.name, '') + '/' + f.name) if by_app and app_of.get(f.name) else f.name
                                zf.write(f, arcname=arc)
                        tmp.replace(target)
            result.append({'name': target.name, 'size': target.stat().st_size,
                           'count': len(files), 'apps': len(apps) if by_app else 1})
        except OSError:
            continue
    return result


# 同族权利要求翻译：只交付译稿、术语对照与一致性报告（term_mapping.csv、外文权项抽取等过程件不展示）
_FCT_DELIVERABLE_RE = re.compile(r'(claims-CN\.(txt|docx|md)|term-mapping\.csv|consistency-report\.(md|html|docx)|\.docx|\.zip)$', re.I)


def _product_files(items, kind='', skill_id=''):
    """只展示最终交付件：剔除输入件、解析缓存、中间 JSON/CSV 与临时文件。"""
    out = []
    for item in items or []:
        name = str((item or {}).get('name') or '')
        if not name or name.startswith(('_', '.')):
            continue
        if name in _PROCESS_NAMES:
            continue
        low = name.lower()
        if name.startswith(_INPUT_PREFIX):
            continue
        if any(tok in low for tok in _PROCESS_TOKENS):
            continue
        if any(hint in low for hint in _PROCESS_HINTS):
            continue
        if skill_id == 'aat-qa-denoise':
            if low.endswith('_denoised.json') or low.endswith('_qa_report.html'):
                out.append(item)
            continue
        if Path(name).suffix.lower() not in _PRODUCT_EXT:
            continue
        if _PROCESS_IMAGE_RE.match(name):
            continue
        # 校对类：只放行修订清单 html、更新稿 docx 与打包（md 不再交付）
        if kind == 'proofread' or skill_id in ('patent-proofreading', 'patent-proofreading-aat'):
            if not _PROOFREAD_DELIVERABLE_RE.search(name):
                continue
        elif skill_id == 'patent-family-claim-translation':
            if not _FCT_DELIVERABLE_RE.search(name):
                continue
        elif skill_id == 'patent-office-action' and re.search(r'_(权利要求|说明书)(_[^/]*)?\.md$', name):
            continue
        elif skill_id == 'patent-oa-transfer-fill':
            if Path(name).suffix.lower() != '.docx':
                continue
        elif skill_id == 'patent-drawing-translate':
            if Path(name).suffix.lower() not in _DRAWING_DELIVERABLE_EXT:
                continue
        elif skill_id == 'patent-drawing':
            if Path(name).suffix.lower() not in ('.html', '.png', '.svg', '.zip', '.docx'):
                continue
        elif kind == 'oa':
            if Path(name).suffix.lower() not in _OA_DELIVERABLE_EXT or not _OA_NAME_RE.search(name)                     or _OA_PROCESS_RE.search(name):
                continue
        # 同族类：只放行文书与打包（pdf/zip）及最终报告 md
        elif kind == 'family':
            if Path(name).suffix.lower() not in ('.pdf', '.zip', '.md', '.docx'):
                continue
        # 同族技能（skill 形态）：同样只放行成品扩展名，杜绝 document_list*.txt 之类混入
        elif skill_id == 'patent-family-search':
            if Path(name).suffix.lower() not in ('.pdf', '.zip', '.md', '.docx'):
                continue
        out.append(item)
    # OA：同名多版（_v2/_v3…）只留最新；同名 docx 已有时不再列 md 草稿
    if kind == 'oa' and out:
        def _base(n):
            m = _VERSION_RE.match(n)
            return ((m.group(1) + m.group(3)) if m else n, int(m.group(2)) if m else 0)
        newest = {}
        for i in out:
            b0, v = _base(str(i.get('name') or ''))
            newest[b0] = max(newest.get(b0, -1), v)
        out = [i for i in out if _base(str(i.get('name') or ''))[1] == newest[_base(str(i.get('name') or ''))[0]]]
        docx_stems = {Path(str(i.get('name') or '')).stem for i in out if str(i.get('name') or '').lower().endswith('.docx')}
        out = [i for i in out if not (str(i.get('name') or '').lower().endswith('.md')
                                      and Path(str(i.get('name') or '')).stem in docx_stems)]
    # 已有正式交付件（docx/html/md/zip…）时，纯 txt 一律视为草稿/中间版
    if skill_id != 'patent-family-claim-translation' and \
            any(Path(str(i.get('name') or '')).suffix.lower() != '.txt' for i in out):
        out = [i for i in out if Path(str(i.get('name') or '')).suffix.lower() != '.txt']
    # 兜底：若上面的规则把全部文件都排掉了，只保留「强交付件」扩展名（docx/pdf/html/md/zip…）；
    # 一个都没有就返回空——宁可显示"没有产物文件"，也不把 txt/json 中间件当成成果给用户。
    if not out:
        strong = ('.docx', '.doc', '.pdf', '.html', '.htm', '.md', '.zip', '.xlsx', '.pptx')
        for item in items or []:
            name = str((item or {}).get('name') or '')
            if not name or name in _PROCESS_NAMES or name.startswith(('_', '.')):
                continue
            if kind == 'oa' and (_OA_PROCESS_RE.search(name) or _OA_SCRATCH_RE.match(name)):
                continue
            if Path(name).suffix.lower() in strong and not any(t in name.lower() for t in _PROCESS_TOKENS) \
                    and not _PROCESS_IMAGE_RE.match(name):
                out.append(item)
    return out



def xlsx_terms_to_md(raw, stem):
    """把 Excel 术语表转成 Markdown 表格，供技能直接读取（技能侧只认文本术语表）。"""
    import io
    try:
        import openpyxl
    except Exception:
        raise ValueError('服务器未安装 Excel 解析库，请把术语表另存为 .csv 后上传')
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception:
        raise ValueError('Excel 术语表无法解析（文件可能损坏或带密码）')
    ws = wb[wb.sheetnames[0]]
    rows = []
    for row in ws.iter_rows(values_only=True):
        cells = [('' if v is None else str(v).replace('|', '／')).strip() for v in row]
        while cells and not cells[-1]:
            cells.pop()
        if any(cells):
            rows.append(cells)
    if not rows:
        raise ValueError('Excel 术语表是空的')
    width = max(len(r) for r in rows)
    rows = [r + [''] * (width - len(r)) for r in rows]
    head, body = rows[0], rows[1:]
    lines = ['# 术语表（Excel 转换）', '', '| ' + ' | '.join(head) + ' |', '|' + '---|' * width]
    for r in body:
        lines.append('| ' + ' | '.join(r) + ' |')
    return '\n'.join(lines) + '\n', stem + '.md'

def validate_proofread_upload(body):
    """Validate proofreading choices and attachments before creating a task."""
    if body.get('mode', 'full') not in ('full', 'fast'):
        raise ValueError('校对模式仅支持完整模式和快速模式')
    if body.get('scope', 'full') not in ('full', 'claim'):
        raise ValueError('校对范围仅支持全文和权利要求')
    if str(body.get('repeat', 1)) not in ('1', '2', '3', '5'):
        raise ValueError('运行倍数仅支持 1、2、3、5')
    case = body.get('case_no', '')
    if case is None:
        case = ''
    if not isinstance(case, str) or len(case) > 60 or any(ord(c) < 32 or ord(c) == 127 for c in case):
        raise ValueError('案件编号最多60字，不能包含控制字符')
    files = body.get('files')
    if not isinstance(files, dict) or not set(files).issubset({'src', 'trans', 'term'}):
        raise ValueError('仅接受原文、译文和可选术语表三个附件字段')
    if any(slot not in files for slot in ('src', 'trans')):
        raise ValueError('请同时上传原文和译文')
    decoded = {}
    total = 0
    for slot, f in files.items():
        if not isinstance(f, dict):
            raise ValueError('附件格式错误')
        name = f.get('name')
        if (not isinstance(name, str) or not _SAFE_NAME.fullmatch(name) or
                name in ('.', '..') or any(ord(c) < 32 or ord(c) == 127 for c in name)):
            raise ValueError('文件名非法')
        suffix = Path(name).suffix.lower()
        allowed = PROOFREAD_TERM_EXTS if slot == 'term' else ('.docx', '.doc', '.pdf', '.xml')
        if suffix not in allowed:
            raise ValueError('术语表文件类型不支持' if slot == 'term' else '原文和译文支持 DOCX、DOC、PDF 和 XML')
        limit = (5 if slot == 'term' else 15) * 1024 * 1024
        encoded = f.get('b64')
        if not isinstance(encoded, str) or len(encoded) > 4 * ((limit + 2) // 3):
            raise ValueError('术语表最多5兆字节' if slot == 'term' else '原文和译文各最多15兆字节')
        try:
            raw = base64_decode(encoded)
        except (ValueError, TypeError):
            raise ValueError('附件编码无效') from None
        if not raw:
            raise ValueError('不能上传空文件')
        if len(raw) > limit:
            raise ValueError('术语表最多5兆字节' if slot == 'term' else '原文和译文各最多15兆字节')
        total += len(raw)
        if total > PROOFREAD_MAX_TOTAL:
            raise ValueError('附件合计最多28兆字节')
        decoded[slot] = (suffix, raw)
    return decoded


def base64_decode(s):
    import base64
    return base64.b64decode(s, validate=True)


def decode_chat_files(files, label):
    """追问 / 暂停回复的附件：全部校验、解码后再落盘。返回 [(slot, 原文件名, 后缀, 字节)]，不合法抛 ValueError。"""
    if files is None:
        files = {}
    if not isinstance(files, dict) or len(files) > 5:
        raise ValueError(label + '附件最多 5 份')
    out = []
    for slot, f in files.items():
        if not isinstance(f, dict):
            raise ValueError('附件格式错误')
        name = str(f.get('name') or '')
        if (not _SAFE_NAME.fullmatch(name) or name in ('.', '..')
                or any(ord(c) < 32 or ord(c) == 127 for c in name)):
            raise ValueError('文件名非法')
        suffix = Path(name).suffix.lower()
        if suffix not in FOLLOW_EXTS:
            raise ValueError(label + '附件仅支持 docx、doc、pdf、txt、md、csv、xlsx、图片')
        try:
            raw = base64_decode(f.get('b64') or '')
        except Exception:
            raise ValueError('附件编码无效')
        if len(raw) > 20 * 1024 * 1024:
            raise ValueError('单个附件不得超过 20 兆字节')
        out.append((re.sub(r'[^0-9A-Za-z]', '', str(slot)) or 'f', name, suffix, raw))
    return out


def _feedback_chat(messages):
    root = "/opt/skill-server"
    if root not in sys.path:
        sys.path.insert(0, root)
    import llm
    return llm.chat(messages, json_mode=True, max_tokens=16000, temperature=0.1, timeout=300)


def quote_name(name):
    from urllib.parse import quote
    return quote(name, safe="")


def bootstrap_admin():
    if db.user_list():
        return
    pwd = os.environ.get("AGENTWEB_ADMIN_PWD") or ""
    if not pwd:
        # 不生成、不打印任何临时口令：空库必须由部署方显式配置初始管理员口令。
        raise SystemExit("首次启动需设置 AGENTWEB_ADMIN_PWD 环境变量后重新启动"
                         "（不会显示或生成口令）")
    err = auth.check_password_policy(pwd, "admin")
    if err:
        raise SystemExit("AGENTWEB_ADMIN_PWD 不符合口令策略：%s" % err)
    db.user_add("admin", auth.hash_password(pwd), "admin", must_change=True)
    print("=" * 62)
    print("初次启动：已创建管理员账号  admin")
    print("首次登录必须修改初始密码；口令不在此处显示。")
    print("=" * 62, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()

    cfg = load_cfg(args.config)
    selfcheck.apply_local(HERE, cfg)
    if args.port:
        cfg["port"] = args.port
    selfcheck.run(HERE, cfg, log_line)
    CFG.update(cfg)
    pipes.configure(cfg)

    db.init(str(HERE / "agentweb.db"))
    db.sess_purge()
    bootstrap_admin()
    feedback.init_db()
    platform_issues.init()
    import key_balance; key_balance.start_scheduler()
    global FB_ENV
    FB_ENV = feedback.Env(Path(cfg["work_root"]).parent, price=cfg.get("price") or {},
                          chat=_feedback_chat, convert_doc=_convert_doc_to_docx)
    global DREAM
    if cfg.get("memory_dream", True):
        DREAM = memory_dream.Dreamer(Path(cfg["work_root"]).parent, chat=_feedback_chat,
                                     price=cfg.get("price") or {}, log=log_line)
        FB_ENV.on_change = DREAM.touch
        DREAM.start()

    global JOBS
    JOBS = jobs.Jobs(cfg)
    Path(cfg["work_root"]).mkdir(parents=True, exist_ok=True)

    host = cfg.get("bind", "0.0.0.0")
    port = int(cfg["port"])
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True

    # 2026-12-01：优雅停机。原实现收到 SIGTERM 直接退出，systemd（KillMode=control-group）
    # 会把正在跑的 worker 子进程一起杀掉，任务被标「服务重启中断」——已踩两次
    # （28d5f197 孟莉、36c88ea4 zhouxin）。
    # 现改为：收到 SIGTERM 后先置 SHUTTING_DOWN（拒新任务），等 running/queued 归零再退出。
    # 需配合 unit 的 KillMode=mixed + TimeoutStopSec>=150，否则 systemd 会提前 SIGKILL 整个 cgroup。
    import signal as _signal
    import threading as _th
    import time as _time

    def _running_count():
        try:
            return len(db.q("SELECT id FROM tasks WHERE status IN ('running','queued')"))
        except Exception:
            return 0

    def _graceful(signum, frame):
        if SHUTTING_DOWN.is_set():
            return
        SHUTTING_DOWN.set()
        log_line("SIGTERM: 优雅停机，等待运行中任务完成（当前 %d 个）" % _running_count())

        def _drain():
            deadline = _time.time() + 120
            while _time.time() < deadline:
                if _running_count() == 0:
                    break
                _time.sleep(2)
            left = _running_count()
            log_line("SIGTERM: 停机（剩余 %d 个任务未完成）" % left)
            try:
                srv.shutdown()
            except Exception:
                pass

        _th.Thread(target=_drain, daemon=True).start()

    try:
        _signal.signal(_signal.SIGTERM, _graceful)
        _signal.signal(_signal.SIGINT, _graceful)
    except Exception:
        pass

    print("agentweb listening on %s:%d" % (host, port), flush=True)
    log_line("START %s:%d" % (host, port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        JOBS.stop()
        srv.server_close()


if __name__ == "__main__":
    main()
