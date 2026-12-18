#!/usr/bin/env python3
"""给 skill-server 加「专利同族检索」异步任务 API 与前端站点。

设计要点
--------
· 前端页面挂在 /family/，与 /examiner/ 同级，**不并入 /dashboard**
· 访问控制由 `FAMILY_REQUIRE_AUTH` 开关决定：
     False（默认，用户 2026-09-23 明确选择「完全不鉴权」）→ 数据接口公开
     True  → 走标准 Bearer 鉴权（改一个常量 + 重启即可切回）
  故所有 family 路由都**放在 `_authenticate()` 之前**，由 `_family_guard()` 自行决定要不要校验。
· 任务是异步的：POST 建任务返回 task_id，GET 轮询进度
· 执行交给 family_tasks.py 的串行队列（J-PlatPat 反爬要求同一时刻只跑一个实例）
· **不修改 skill 本体**：subprocess 调用其脚本，本地与服务器共用同一套

逐处 assert 命中数，命中数不符即中止（避免静默改错）。
用法：python3 patch_family.py <server.py 路径>
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

TARGET = Path(sys.argv[1] if len(sys.argv) > 1 else "server.py")
SRC = TARGET.read_text(encoding="utf-8")
N = 0


def sub(old, new, n=1):
    """带命中数断言的替换"""
    global SRC, N
    got = SRC.count(old)
    assert got == n, "命中 %d 处，期望 %d 处：\n%s" % (got, n, old[:200])
    SRC = SRC.replace(old, new)
    N += n
    return n


# ── 1. 导入 sys ──
sub(
    """import secrets
import shutil
import time
""",
    """import secrets
import shutil
import sys
import time
""")

# ── 2. 常量 + 任务管理器单例 ──
sub(
    """GZIP_MIN_BYTES = 1024
""",
    """GZIP_MIN_BYTES = 1024

# ---- 专利同族检索（异步任务）----
# 前端页面 /family/ 与数据接口 /api/family/* 。
# ⚠ 访问控制开关：用户 2026-09-23 明确选择「完全不鉴权」，故默认 False。
#   置 True 即恢复为标准的 Authorization: Bearer <key> 校验（改完重启服务）。
FAMILY_REQUIRE_AUTH = False
FAMILY_SITE_DIR = BASE_DIR / "family"
FAMILY_WORK_DIR = Path(os.environ.get("FAMILY_WORK_DIR", "/var/lib/skill-server/family"))
FAMILY_SKILL_DIR = Path(os.environ.get(
    "FAMILY_SKILL_DIR", "/opt/skill-server/skills/patent-family-search"))

# 队列初始化失败时降级（不影响 server 的其他功能）
try:
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))
    import family_tasks as _family_tasks
    FAMILY_MGR = _family_tasks.FamilyTaskManager(FAMILY_WORK_DIR, FAMILY_SKILL_DIR)
    FAMILY_IMPORT_ERROR = ""
except Exception as _e:                     # noqa: BLE001
    _family_tasks = None
    FAMILY_MGR = None
    FAMILY_IMPORT_ERROR = str(_e)
    print("[warn] family task manager unavailable: %s" % _e)
""")

# ── 3. 方法与静态站点服务 ──
sub(
    """    # ---- 工具方法 ----
    def _log(self, msg):
""",
    '''    # ---- 专利同族检索 ----

    def _serve_family_site(self, path):
        """服务 /family/ 下的静态前端（公开；是否为敏感数据由数据接口把关）。"""
        rel = unquote(path[len("/family"):]).strip("/")
        if not rel:
            rel = "index.html"
        if "\\x00" in rel or rel.startswith("/") or ".." in Path(rel).parts:
            self._send_error_json(400, "invalid path")
            return
        if not FAMILY_SITE_DIR.is_dir():
            self._send_error_json(503, "family site not deployed")
            return
        target = (FAMILY_SITE_DIR / rel).resolve()
        try:
            target.relative_to(FAMILY_SITE_DIR.resolve())
        except ValueError:
            self._send_error_json(400, "invalid path")
            return
        if not target.is_file():
            self._send_error_json(404, "not found")
            return

        st = target.stat()
        mtime = int(st.st_mtime)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "application/javascript"):
            ctype += "; charset=utf-8"

        ims = self.headers.get("If-Modified-Since")
        if ims:
            try:
                if int(parsedate_to_datetime(ims).timestamp()) >= mtime:
                    self.send_response(304)
                    self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
                    self.end_headers()
                    return
            except Exception:
                pass

        data = target.read_bytes()
        body, encoding = data, None
        if len(data) >= GZIP_MIN_BYTES and "gzip" in self.headers.get("Accept-Encoding", "").lower():
            key = str(target)
            cached = _GZIP_CACHE.get(key)
            if cached and cached[0] == (mtime, st.st_size):
                body = cached[1]
            else:
                body = gzip.compress(data, compresslevel=1)
                _GZIP_CACHE[key] = ((mtime, st.st_size), body)
            encoding = "gzip"

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
        self.send_header("Cache-Control", "public, max-age=0, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(body)
        self._log("FAMILY-SITE path=%s bytes=%d gzip=%s" % (path, len(body), bool(encoding)))

    def _family_guard(self):
        """同族接口的访问控制。返回 (放行?, 用户名)。

        FAMILY_REQUIRE_AUTH 为 False 时不校验（用户明确选择完全不鉴权）。
        为 True 时沿用标准 Bearer 鉴权，鉴权失败已由此处回 401。
        """
        if not FAMILY_REQUIRE_AUTH:
            return True, "-"
        ok, entry, _key = self._authenticate()
        if not ok:
            return False, ""
        return True, entry.get("user", "unknown")

    def _family_ready(self):
        """队列不可用时统一回 503。"""
        if FAMILY_MGR is None:
            self._send_error_json(503, "同族检索服务未就绪：%s" % (FAMILY_IMPORT_ERROR or "未知原因"))
            return False
        return True

    def _read_json_body(self, limit=64 * 1024):
        length = int(self.headers.get("Content-Length", 0))
        if length <= 0 or length > limit:
            self._send_error_json(400, "invalid body size")
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_error_json(400, "invalid JSON")
            return None

    def _family_send_file(self, task_id, filename, user):
        """发送产物文件（含路径穿越防护，由 FAMILY_MGR.artifact 兜住）。"""
        f = FAMILY_MGR.artifact(task_id, filename)
        if not f:
            self._send_error_json(404, "artifact not found")
            return
        data = f.read_bytes()
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("+json"):
            ctype += "; charset=utf-8"
        self._log("FAMILY-FILE user=%s task=%s file=%s bytes=%d"
                  % (user, task_id, f.name, len(data)))
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _family_handle_get(self, path):
        """处理 /api/family/* 的 GET。已处理的路径返回 True。"""
        if not (path == "/api/family/status" or path.startswith("/api/family/task")
                or path.startswith("/api/family/file/") or path.startswith("/api/family/zip/")
                or path == "/api/family/tasks"):
            return False
        ok, user = self._family_guard()
        if not ok:
            return True
        if not self._family_ready():
            return True

        if path == "/api/family/status":
            self._send_json({"ready": True, "error": "",
                             "auth_required": FAMILY_REQUIRE_AUTH,
                             "skill_dir": str(FAMILY_SKILL_DIR)})
            return True

        if path == "/api/family/tasks":
            self._send_json({"tasks": FAMILY_MGR.list(owner=None, limit=30)})
            return True

        if path.startswith("/api/family/zip/"):
            tid = unquote(path[len("/api/family/zip/"):]).strip("/")
            z, err = FAMILY_MGR.make_zip(tid)
            if not z:
                self._send_error_json(404, err or "打包失败")
                return True
            data = z.read_bytes()
            self._log("FAMILY-ZIP user=%s task=%s bytes=%d" % (user, tid, len(data)))
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition",
                             'attachment; filename="%s.zip"' % tid)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return True

        if path.startswith("/api/family/task/"):
            tid = unquote(path[len("/api/family/task/"):]).strip("/")
            t = FAMILY_MGR.get(tid)
            if not t:
                self._send_error_json(404, "task not found")
                return True
            self._send_json(t)
            return True

        if path.startswith("/api/family/file/"):
            rest = unquote(path[len("/api/family/file/"):])
            parts = [p for p in rest.split("/") if p]
            if len(parts) < 2:
                self._send_error_json(400, "invalid path")
                return True
            self._family_send_file(parts[0], "/".join(parts[1:]), user)
            return True
        return True

    def _family_handle_post(self, path):
        """处理 /api/family/task 与 /api/family/cancel 的 POST。已处理返回 True。"""
        if path not in ("/api/family/task", "/api/family/cancel"):
            return False
        ok, user = self._family_guard()
        if not ok:
            return True
        if not self._family_ready():
            return True

        if path == "/api/family/cancel":
            body = self._read_json_body()
            if body is None:
                return True
            ok2, msg2 = FAMILY_MGR.cancel(str(body.get("task_id") or ""))
            if not ok2:
                self._send_error_json(400, msg2)
                return True
            self._log("FAMILY-CANCEL user=%s task=%s" % (user, body.get("task_id")))
            self._send_json({"ok": True})
            return True

        body = self._read_json_body()
        if body is None:
            return True

        country = (body.get("country") or "").strip().upper()
        if country not in _family_tasks.SUPPORTED_COUNTRIES:
            self._send_error_json(400, "不支持的国家代码：%s" % (country or "(空)"))
            return True

        ok2, number, _kind, msg = _family_tasks.normalize_input(
            country, body.get("number") or "", force=bool(body.get("force")))
        if not ok2:
            self._send_error_json(400, msg)
            return True

        fams = []
        for x in str(body.get("families") or "").replace(" ", "").split(","):
            u = x.upper()
            if u and u in _family_tasks.MAX_FAMILIES and u not in fams:
                fams.append(u)

        try:
            max_docs = int(body.get("max_docs") or 30)
        except (TypeError, ValueError):
            max_docs = 30
        max_docs = max(1, min(max_docs, 50))

        params = {"country": country, "number": number,
                  "families": ",".join(fams), "max_docs": max_docs,
                  "dry_run": bool(body.get("dry_run"))}
        task, err = FAMILY_MGR.create(params, owner=user)
        if not task:
            self._send_error_json(429, err)
            return True
        self._log("FAMILY-CREATE user=%s task=%s %s%s%s dry=%s"
                  % (user, task["id"], country, number,
                     ("/" + params["families"]) if fams else "", params["dry_run"]))
        self._send_json({"ok": True, "task_id": task["id"], "task": task})
        return True

    def _family_handle_delete(self, path):
        """处理 DELETE /api/family/task/<id>。已处理返回 True。"""
        if not path.startswith("/api/family/task/"):
            return False
        ok, user = self._family_guard()
        if not ok:
            return True
        if not self._family_ready():
            return True
        tid = unquote(path[len("/api/family/task/"):]).strip("/")
        ok2, msg2 = FAMILY_MGR.delete(tid)
        if not ok2:
            self._send_error_json(400, msg2)
            return True
        self._log("FAMILY-DELETE user=%s task=%s" % (user, tid))
        self._send_json({"ok": True})
        return True

    # ---- 工具方法 ----
    def _log(self, msg):
''')

# ── 4. do_GET：静态站点 + 数据接口，全部放在鉴权之前 ──
sub(
    """        if path == "/examiner" or path.startswith("/examiner/"):
            self._serve_site(path)
            return
""",
    """        if path == "/examiner" or path.startswith("/examiner/"):
            self._serve_site(path)
            return

        # ---- 独立站点：专利同族检索 ----
        # 放在鉴权之前：页面与数据接口的访问控制由 FAMILY_REQUIRE_AUTH / _family_guard 决定
        if path == "/family" or path.startswith("/family/"):
            self._serve_family_site(path)
            return
        if self._family_handle_get(path):
            return
""")

# ── 5. do_POST：family 路由放在 /api/login 之后、_authenticate 之前 ──
sub(
    """            self._log("LOGIN user=%s" % username)
            self._send_json({"ok": True, "user": username, "key": acct.get("key", "")})
            return

        ok, entry, _key = self._authenticate()
""",
    """            self._log("LOGIN user=%s" % username)
            self._send_json({"ok": True, "user": username, "key": acct.get("key", "")})
            return

        # ---- 专利同族检索：建任务 / 取消（访问控制见 FAMILY_REQUIRE_AUTH）----
        if self._family_handle_post(path):
            return

        ok, entry, _key = self._authenticate()
""")

# ── 6. do_DELETE：family 路由放在鉴权之前 ──
sub(
    """    def do_DELETE(self):
        \"\"\"DELETE /api/glossary —— 清空当前用户的个人术语表\"\"\"
        parsed = urlparse(self.path)
        path = parsed.path
        ok, entry, _key = self._authenticate()
""",
    """    def do_DELETE(self):
        \"\"\"DELETE /api/glossary —— 清空当前用户的个人术语表；DELETE /api/family/task/<id>\"\"\"
        parsed = urlparse(self.path)
        path = parsed.path

        # ---- 专利同族检索：删除任务与产物（访问控制见 FAMILY_REQUIRE_AUTH）----
        if self._family_handle_delete(path):
            return

        ok, entry, _key = self._authenticate()
""")

# ── 7. 文档 ──
sub(
    """    GET /examiner/<file>        静态文件；支持 gzip 与 Last-Modified/304
""",
    """    GET /examiner/<file>        静态文件；支持 gzip 与 Last-Modified/304

专利同族检索（访问控制由 FAMILY_REQUIRE_AUTH 决定，默认不鉴权）:
    GET    /family/                     前端页面（静态）
    GET    /api/family/status           队列可用性
    GET    /api/family/tasks            最近任务列表
    GET    /api/family/task/<id>        任务状态与结果（前端轮询用）
    GET    /api/family/file/<id>/<name> 下载产物（PDF / 同族一覧.md / json）
    GET    /api/family/zip/<id>         把该任务全部产物打包下载
    POST   /api/family/task             建任务 {country,number,families,max_docs,dry_run,force}
    POST   /api/family/cancel           取消任务 {task_id}
    DELETE /api/family/task/<id>        删除任务与产物
""")

# ── 备份 + 写入 + 语法校验 ──
bak = TARGET.with_name(TARGET.name + ".bak-family-" + time.strftime("%Y%m%d_%H%M%S"))
shutil.copy2(TARGET, bak)
TARGET.write_text(SRC, encoding="utf-8")

r = subprocess.run([sys.executable, "-m", "py_compile", str(TARGET)],
                   capture_output=True, text=True)
print("替换处数:", N)
print("备份  :", bak)
print("语法  :", "OK" if r.returncode == 0 else "失败\n" + r.stderr)
print("大小  : %d → %d 字节" % (bak.stat().st_size, TARGET.stat().st_size))
sys.exit(r.returncode)
