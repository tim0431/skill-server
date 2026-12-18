#!/usr/bin/env python3
"""专利同族检索 —— 服务端异步任务队列

背景与设计约束
--------------
`jplatpat_opd.py` 是**同步阻塞**脚本，单次运行 30 秒 ~ 数分钟，且 J-PlatPat 有反爬
限制（同 IP 请求间隔 ≥3 秒、同一时刻只允许一个实例）。因此本模块解决三件事：

1. **串行队列**：全局同时只跑一个任务（反爬硬性要求，不是性能取捨）
2. **异步任务**：HTTP 立即返回 task_id，前端轮询进度，避免长连接超时
3. **完成判据**：以 `download_report.json` 落盘且稳定为准

关于完成判据为什么必须是产物而非进程退出
----------------------------------------
`download_opd_docs.js` 在 `browser.close()` **之前**写入 `download_report.json`
（见该文件 dry-run 分支：writeFileSync(report) → await browser.close()）。
即：脚本即便卡在 close 上不退出，产物也已经完整。反之若只等进程退出，
遇到 close 挂起就会假死。故以「产物落盘 + mtime 稳定」为信号，随后主动回收进程组。

本模块**不修改 skill 本体**，只以 subprocess 调用其脚本 —— 本地与服务器共用同一套
脚本，避免版本分叉。解析逻辑直接 import skill 的 `build_family_report`，不重复实现。

同族审查过程中的对比文件（引例对应表）
--------------------------------------
`_finalize` 收尾时额外调用 `family_refs.build()`，产出 `result["citedRefs"]`：
各国（当前仅 JP，US/EP 文书实测为扫描件）审查员引用的对比文件一览，
以及「CN 引例 ↔ 外国引用文献」的三级判定（同一文献／同一ファミリー／別の文献）。

⚠ **保密**：CN OA 是可选的，且**只用于当场解析，读完立即删除**（`family_refs.build()`
内 `unlink`）。任务目录与 `state.json` 里**只留文件名与扩展名，不留内容**，
因为 `/api/family/tasks` 是无鉴权可读的。产出物只含公开书目号。
"""

import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

# 引例对应表（仅服务网页层，不是 skill 功能；见 family_refs.py 顶部说明）
try:
    import family_refs
    FAMILY_REFS_ERROR = ""
except Exception as _fre:                      # noqa: BLE001
    family_refs = None
    FAMILY_REFS_ERROR = str(_fre)

# ── 可调参数 ────────────────────────────────────────────────────────────────
TASK_TIMEOUT = 20 * 60      # 单任务硬超时（秒）
POLL_INTERVAL = 2           # 监控轮询间隔（秒）
STABLE_SECONDS = 5          # 产物 mtime 稳定多久才算完成（秒）
RETENTION_HOURS = 72        # 产物保留时长（小时）
MAX_QUEUE = 20              # 队列积压上限（超过则拒绝新任务）
MAX_FAMILIES = ("JP", "US", "EP")   # 允许下载的同族白名单

SUPPORTED_COUNTRIES = ("JP", "US", "EP", "WO", "CN", "KR", "AU", "CA", "IN", "NZ", "TW", "IL")

# 号码解析规则：国别 -> (公开号数字位数, 申请号数字位数)
# 依据 SKILL.md「第A-0步」的判定表；不在表内的国别不做申请号/公开号区分。
_NUM_RULES = {
    "CN": (9, 12),
    "US": (11, 8),
    "EP": (7, 8),
}


# ── 号码预校验 ──────────────────────────────────────────────────────────────
def normalize_input(country, raw, force=False):
    """归一化用户输入的专利号，判断是否可作为查询号码。

    返回 (ok, number, kind, message)。kind 为 'publication' / 'application' / 'unknown'。

    注意：文献种类代码（A/A1/B2…）的数字**不能并进号码本体** ——
    `US20230090527A1` 的正确号码是 `20230090527`（11 位），不是 `202300905271`。
    故先剥离种类代码，再对号码本体取数字。

    `force=True` 时跳过「像申请号」的拦截，仍返回归一化号（前端给「仍要查询」用）。
    存在的固有歧义：US 授权号（8 位，如 US12439676B2）与 US 申请号同为 8 位，
    仅凭号本身无法区分，故默认按申请号拦截，由用户显式覆盖。
    """
    c = (country or "").strip().upper()
    if c not in SUPPORTED_COUNTRIES:
        return False, "", "unknown", "不支持的国家代码：%s" % (country or "(空)")

    s = (raw or "").strip().upper()
    s = re.sub(r"[\s,\-/]", "", s)
    if s.startswith(c):
        s = s[len(c):]
    if not s:
        return False, "", "unknown", "号码为空"

    # CN 申请号的校验位（如 201110012018.X）不是文献种类代码
    cn_checkdigit = bool(re.search(r"\.\w{1,2}$", s))
    core = re.sub(r"\.\w{1,2}$", "", s) if cn_checkdigit else s

    # 剥离末尾文献种类代码：A / A1 / B2 / U / T5 / S …
    kind = ""
    m = re.match(r"^(.*?)([A-Z]\d{0,2})$", core)
    if m and re.search(r"\d", m.group(1)):
        core, kind = m.group(1), m.group(2)

    digits = re.sub(r"[^0-9]", "", core)
    if not digits:
        return False, "", "unknown", "号码中未找到数字"

    if c == "JP":
        # JP 申请号与公开号同为「年份4位+流水号6位」，无法从号本身区分
        if kind:
            return True, digits, "publication", ""
        if force:
            return True, digits, "unknown", ""
        return False, digits, "unknown", (
            "JP 号码为纯数字，无法区分申请号与公开号。"
            "请补全末尾文献种类代码（如 2023045254A）后重新输入。")

    if c not in _NUM_RULES:
        return True, digits, "unknown", ""

    pub_len, app_len = _NUM_RULES[c]
    if len(digits) == pub_len:
        return True, digits, "publication", ""
    if cn_checkdigit or len(digits) == app_len:
        if force:
            return True, digits, "application", ""
        return False, digits, "application", (
            "检测到您输入的是「申请号」：%s。本功能查同族需要「公开号」，"
            "请提供该专利的公开号后重试。（若确为授权号等同长号码，可选择强制查询）" % raw)
    return True, digits, "unknown", ""


def jp_publication_identifier(raw):
    """仅识别格式明确的日本公开文本号（JP + 10 位数字 + A/A1）。"""
    s = re.sub(r"[\s,./-]", "", (raw or "").strip().upper())
    if s.startswith("JP"):
        s = s[2:]
    m = re.fullmatch(r"(\d{10})(A1?)", s)
    return "JP" + m.group(1) + m.group(2) if m else ""


# ── 任务管理器 ──────────────────────────────────────────────────────────────
class FamilyTaskManager(object):
    """串行执行的同族检索任务队列。线程安全。"""

    #: 可选上传件（CN OA）的允许扩展名 → 引例解析能吃的格式
    UPLOAD_EXTS = ('.pdf', '.docx')
    #: 单个上传件上限。CN OA 通常 <1 MB；给到 12 MB 足够容纳扫描件。
    UPLOAD_MAX_BYTES = 12 * 1024 * 1024

    def __init__(self, work_root, skill_dir, publication_resolver=None):
        self.work_root = Path(work_root)
        self.skill_dir = Path(skill_dir)
        self.publication_resolver = publication_resolver
        self.script = self.skill_dir / "scripts" / "jplatpat_opd.py"
        self.report_script = self.skill_dir / "scripts" / "build_family_report.py"
        self.work_root.mkdir(parents=True, exist_ok=True)
        # 上传的 CN OA 暂存区。**刻意不进任务目录** —— 任务目录开头会被 rmtree，
        # 且整体可经 /api/family/file 下载；上传件是客户案卷，不该出现在可下载路径下。
        # 解析完由 family_refs.build() 就地 unlink。
        self._uploads = self.work_root / "_uploads"
        self._uploads.mkdir(parents=True, exist_ok=True)
        # 不启用 --profile-dir（默认关闭）。
        # 实测：复用持久化 Chromium profile 可把 /p0000 从冷加载 16~36 秒降到约 2~4 秒，
        # 但第二次复用该 profile 即被 J-PlatPat 下发图形验证码（キャプチャ認証），
        # 而全新上下文同一时刻正常。该标记会随 profile 持久保存，
        # 一旦中招会持续静默失败 —— 稳定性优先，故不默认启用。
        self.profile_dir = None

        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._queue = []
        self._tasks = {}
        self._state_file = self.work_root / "state.json"
        self._load_state()

        self._worker = threading.Thread(target=self._worker_loop, name="family-worker",
                                        daemon=True)
        self._worker.start()

    # ---- 持久化 ----
    def _load_state(self):
        try:
            raw = json.loads(self._state_file.read_text(encoding="utf-8"))
            for t in raw.get("tasks", []):
                # 重启后残留的 running 一律标记为中断（进程已随服务重启消失）
                if t.get("status") in ("queued", "running"):
                    t["status"] = "failed"
                    t["error"] = "服务重启，任务中断"
                    t["finished"] = time.time()
                self._tasks[t["id"]] = t
        except Exception:
            pass
        self._prune()

    def _save_state(self):
        try:
            data = {"tasks": sorted(self._tasks.values(), key=lambda x: x.get("created", 0),
                                    reverse=True)[:200]}
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._state_file)
        except Exception:
            pass

    def _prune(self):
        """过期任务：删目录 + 清记录；顺带清掉无主的上传件。"""
        cutoff = time.time() - RETENTION_HOURS * 3600
        dead = [tid for tid, t in self._tasks.items()
                if t.get("finished") and t["finished"] < cutoff]
        for tid in dead:
            self._tasks.pop(tid, None)
            shutil.rmtree(self.work_root / tid, ignore_errors=True)
            self._drop_upload(tid)
        # 上传件按 mtime 兜底清理：任务失败/取消后 build() 没机会 unlink 的那些，
        # 以及服务重启后 state.json 已丢掉记录的孤儿件。
        known = set(self._tasks)
        try:
            for f in self._uploads.iterdir():
                if not f.is_file():
                    continue
                tid = f.name.rsplit(".", 1)[0]
                try:
                    stale = f.stat().st_mtime < cutoff
                except OSError:
                    stale = True
                if stale or tid not in known:
                    f.unlink(missing_ok=True)
        except Exception:
            pass

    # ---- 对外的任务操作 ----
    def create(self, params, owner="", upload=None):
        """建任务并（可选）接收一个上传件。

        `upload` 为 `(原始文件名, bytes)` 或 None。**上传在校验后、入队前、
        同一把锁内完成** —— 若先 create 再另行写文件，worker 有窗口会在文件
        落盘前就把任务领走，跑出来的引例对应表会静默缺数据。
        """
        if upload is not None:
            name, raw = upload
            ext = Path(name or "").suffix.lower()
            if ext not in self.UPLOAD_EXTS:
                return None, "不支持的文件类型 %s（只收 %s）" % (
                    ext or "(无扩展名)", "／".join(self.UPLOAD_EXTS))
            if not raw:
                return None, "上传文件为空"
            if len(raw) > self.UPLOAD_MAX_BYTES:
                return None, "上传文件过大（%.1f MB，上限 %d MB）" % (
                    len(raw) / 1048576.0, self.UPLOAD_MAX_BYTES // 1048576)
        else:
            ext = ""

        with self._cv:
            pending = sum(1 for t in self._tasks.values()
                          if t.get("status") in ("queued", "running"))
            if pending >= MAX_QUEUE:
                return None, "队列已满（%d 个任务在等待），请稍后再试" % pending

            tid = "fam_%s_%s" % (datetime.now().strftime("%Y%m%d_%H%M%S"),
                                 os.urandom(3).hex())
            if upload is not None:
                try:
                    self._drop_upload(tid)
                    (self._uploads / (tid + ext)).write_bytes(raw)
                except Exception as e:          # noqa: BLE001
                    return None, "上传文件写入暂存区失败：%s" % e
                params["cn_oa_ext"] = ext       # 只记扩展名，不记文件名与内容
            task = {
                "id": tid,
                "status": "queued",
                "stage": "排队中",
                "progress": 0,
                "created": time.time(),
                "started": None,
                "finished": None,
                "owner": owner or "",
                "params": params,
                "message": "已加入队列，前面还有 %d 个任务" % pending,
                "error": "",
                "result": None,
            }
            self._tasks[tid] = task
            self._queue.append(tid)
            self._cv.notify()
            self._save_state()
            return task, ""

    def get(self, task_id):
        with self._lock:
            t = self._tasks.get(task_id)
            return dict(t) if t else None

    # ---- 上传件（可选 CN OA）----
    def upload_path(self, task_id):
        """返回该任务上传件的路径（没有则 None）。"""
        for f in sorted(self._uploads.glob("%s.*" % task_id)):
            if f.suffix.lower() in self.UPLOAD_EXTS and f.is_file():
                return f
        return None

    def _drop_upload(self, task_id):
        """删除该任务的上传件。**客户案卷，任何一条结束路径都要调它。**"""
        for f in self._uploads.glob("%s.*" % task_id):
            try:
                f.unlink()
            except Exception:
                pass

    def list(self, owner=None, limit=30):
        with self._lock:
            items = [t for t in self._tasks.values()
                     if owner is None or t.get("owner") == owner]
            items.sort(key=lambda x: x.get("created", 0), reverse=True)
            return [self._public(t) for t in items[:limit]]

    def cancel(self, task_id):
        with self._cv:
            t = self._tasks.get(task_id)
            if not t:
                return False, "任务不存在"
            if t["status"] in ("done", "failed", "cancelled"):
                return False, "任务已结束，无法取消"
            if t["status"] == "queued":
                t["status"] = "cancelled"
                t["stage"] = "已取消"
                t["finished"] = time.time()
                self._queue = [x for x in self._queue if x != task_id]
                self._drop_upload(task_id)      # 未跑就跑不成解析，上传件立刻删
                self._save_state()
                return True, ""
            # running：置标记，由监控循环回收
            t["_cancel"] = True
            return True, ""

    def delete(self, task_id):
        with self._cv:
            t = self._tasks.get(task_id)
            if not t:
                return False, "任务不存在"
            if t["status"] == "running":
                return False, "任务运行中，请先取消"
            self._tasks.pop(task_id, None)
            self._queue = [x for x in self._queue if x != task_id]
            self._save_state()
        shutil.rmtree(self.work_root / task_id, ignore_errors=True)
        self._drop_upload(task_id)
        return True, ""

    def artifact(self, task_id, filename):
        """安全解析产物路径（防路径穿越）。返回 Path 或 None。"""
        # work_root 下除任务目录外还有 chromium-profile，必须限定为已知任务
        if task_id not in self._tasks:
            return None
        base = (self.work_root / task_id).resolve()
        if not base.is_dir():
            return None
        name = (filename or "").replace("\\", "/").split("/")[-1]
        if not name or name.startswith(".") or name.startswith("_"):
            return None
        target = (base / name).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            return None
        return target if target.is_file() else None

    def make_zip(self, task_id):
        """把任务产物打包成 zip（缓存在任务目录内，文件更旧则复用）。

        返回 (Path, None) 或 (None, 原因)。
        """
        if task_id not in self._tasks:
            return None, "任务不存在"
        base = (self.work_root / task_id).resolve()
        if not base.is_dir():
            return None, "任务不存在"
        target = base / "_download.zip"
        srcs = [f for f in sorted(base.iterdir())
                if f.is_file() and not f.name.startswith("_")]
        if not srcs:
            return None, "该任务暂无产物"
        try:
            if target.is_file() and target.stat().st_mtime >= max(f.stat().st_mtime for f in srcs):
                return target, None
        except OSError:
            pass
        import zipfile
        tmp = base / "_download.zip.tmp"
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                for f in srcs:
                    z.write(f, arcname="%s/%s" % (task_id, f.name))
            tmp.replace(target)
        except Exception as e:              # noqa: BLE001
            tmp.unlink(missing_ok=True)
            return None, "打包失败：%s" % e
        return target, None

    # ---- 内部：对外视图 ----
    @staticmethod
    def _public(t):
        d = {k: v for k, v in t.items() if not k.startswith("_")}
        return d

    # ---- 内部：工作线程 ----
    def _worker_loop(self):
        while True:
            with self._cv:
                while not self._queue:
                    self._cv.wait(timeout=300)
                    self._prune()
                tid = self._queue.pop(0)
                t = self._tasks.get(tid)
                if not t or t["status"] != "queued":
                    continue
                t["status"] = "running"
                t["started"] = time.time()
                t["stage"] = "启动中"
                t["progress"] = 3
                t["message"] = "正在启动浏览器"
                self._save_state()
            try:
                self._run_task(t)
            except Exception as e:      # noqa: BLE001 — 兜底，绝不让 worker 线程死掉
                self._fail(t, "内部错误：%s" % e)
            finally:
                self._save_state()

    def _fail(self, t, msg):
        t["status"] = "failed"
        t["stage"] = "失败"
        t["error"] = msg
        t["finished"] = time.time()
        t["message"] = msg
        # 任务不会再走到解析那一步，上传件（客户案卷）立刻删除，不占着不删
        self._drop_upload(t["id"])

    def _run_task(self, t):
        out = self.work_root / t["id"]
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True, exist_ok=True)
        log_path = out / "run.log"
        p = t["params"]

        opd_number = p["number"]
        publication_number = p.get("publication_number") or ""
        if publication_number:
            t["stage"] = "核对日本公开号"
            t["progress"] = 5
            t["message"] = "正在将公开号精确解析为 OPD 可查询的申请号"
            self._save_state()
            if self.publication_resolver is None:
                self._fail(t, "日本公开号解析不可用，已拒绝按纯数字继续查询")
                return
            try:
                resolved = self.publication_resolver(
                    publication_number, country_hint="JP", skill_dir=str(self.skill_dir))
            except Exception as e:  # noqa: BLE001
                self._fail(t, "日本公开号解析失败，已拒绝继续查询：%s" % str(e)[:240])
                return
            if not isinstance(resolved, dict) or not resolved.get("ok"):
                message = resolved.get("error") if isinstance(resolved, dict) else "解析器返回格式无效"
                self._fail(t, "日本公开号解析失败，已拒绝继续查询：%s" % (message or "未命中"))
                return
            opd_number = str(resolved.get("opd_number") or "")
            if not re.fullmatch(r"\d{10}", opd_number):
                self._fail(t, "日本公开号解析结果中的申请号格式无效，已拒绝继续查询")
                return
            if resolved.get("pn") and jp_publication_identifier(resolved["pn"]) != publication_number:
                self._fail(t, "日本公开号解析结果与提交号码不一致，已拒绝继续查询")
                return
            p["resolved_application_number"] = opd_number
            p["resolved_publication_number"] = publication_number
            t["message"] = "已完成公开号解析，正在以对应申请号查询 OPD"
            self._save_state()

        cmd = [sys.executable, str(self.script),
               "--country", p["country"],
               "--number", opd_number,
               "--output", str(out)]
        if p.get("families"):
            cmd += ["--families", p["families"]]
        if p.get("max_docs"):
            cmd += ["--max-docs", str(p["max_docs"])]
        if p.get("dry_run"):
            cmd += ["--dry-run"]
        if self.profile_dir:
            cmd += ["--profile-dir", str(self.profile_dir)]

        env = dict(os.environ)
        # skill 是单源分发目录，任务执行不得写入 __pycache__。
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        # systemd 下 HOME 可能缺失；显式指定，保证 playwright 找得到浏览器
        env.setdefault("HOME", "/root")
        env["PLAYWRIGHT_BROWSERS_PATH"] = env.get(
            "PLAYWRIGHT_BROWSERS_PATH", "/root/.cache/ms-playwright")

        with open(log_path, "wb") as logf:
            proc = subprocess.Popen(
                cmd, stdout=logf, stderr=subprocess.STDOUT,
                cwd=str(self.skill_dir), env=env,
                stdin=subprocess.DEVNULL, start_new_session=True)

        deadline = time.time() + TASK_TIMEOUT
        report = out / "download_report.json"
        stable_since = None
        last_sig = None

        while True:
            # 1) 取消
            if t.get("_cancel"):
                self._kill(proc)
                t["status"] = "cancelled"
                t["stage"] = "已取消"
                t["finished"] = time.time()
                self._drop_upload(t["id"])
                return

            # 2) 超时
            if time.time() > deadline:
                self._kill(proc)
                self._fail(t, "超时（超过 %d 分钟）" % (TASK_TIMEOUT // 60))
                return

            # 3) 产物稳定 → 完成
            if report.is_file():
                try:
                    sig = (report.stat().st_mtime, report.stat().st_size)
                    json.loads(report.read_text(encoding="utf-8"))
                except Exception:
                    sig = None
                if sig and sig == last_sig:
                    if stable_since is None:
                        stable_since = time.time()
                    elif time.time() - stable_since >= STABLE_SECONDS:
                        self._kill(proc)          # 脚本可能卡在 close，主动回收
                        self._finalize(t, out, log_path)
                        return
                else:
                    stable_since = None
                last_sig = sig

            # 4) 进程自然退出且无产物 → 失败
            if proc.poll() is not None and not report.is_file():
                self._fail(t, "脚本异常退出（exit=%s），未生成结果。详见 run.log" % proc.returncode)
                return

            self._tick(t, out, log_path)
            time.sleep(POLL_INTERVAL)

    def _tick(self, t, out, log_path):
        """按产物与日志推进进度。"""
        p = t["params"]
        if (out / "document_list_expanded.txt").is_file():
            if p.get("dry_run"):
                t["stage"], t["progress"] = "已解析文档列表", 80
            else:
                t["stage"] = "下载中"
                expected = self._expected_count(log_path)
                got = len(list(out.glob("*.pdf")))
                if expected:
                    ratio = min(1.0, float(got) / max(1, expected))
                    t["progress"] = int(60 + 35 * ratio)
                    t["message"] = "已下载 %d / %d 件" % (got, expected)
                else:
                    t["progress"] = 70
                    t["message"] = "已下载 %d 件" % got
        elif (out / "document_list.txt").is_file():
            t["stage"], t["progress"], t["message"] = "已获取结果页", 40, "正在展开文档列表"
        elif "Opening J-PlatPat OPD" in self._tail(log_path, 4000):
            t["stage"], t["progress"], t["message"] = "照会中", 15, "正在查询 J-PlatPat OPD"

    @staticmethod
    def _expected_count(log_path):
        m = None
        try:
            txt = log_path.read_text(encoding="utf-8", errors="ignore")
            found = re.findall(r"Will download (\d+) documents", txt)
            if found:
                m = int(found[-1])
        except Exception:
            pass
        return m

    @staticmethod
    def _tail(path, n):
        try:
            with open(path, "rb") as f:
                return f.read()[-n:].decode("utf-8", errors="ignore")
        except Exception:
            return ""

    @staticmethod
    def _kill(proc):
        """回收整个进程组（node 子进程不被漏掉）。"""
        if proc.poll() is not None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                pass

    # ---- 内部：收尾 ----
    def _finalize(self, t, out, log_path):
        report = out / "download_report.json"
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except Exception as e:
            self._fail(t, "结果文件无法解析：%s" % e)
            return

        # 反爬限流：区分「被验证码拦下」和「真的查不到」——两者的处置完全不同，
        # 前者等一段时间重试即可，后者要核对号码。
        if data.get("blocked"):
            errs = data.get("errors") or []
            self._fail(t, errs[-1] if errs else "J-PlatPat 返回图形验证码，本次被反爬限流")
            t["stage"] = "被限流"
            t["blocked"] = True
            return

        if not data.get("success"):
            errs = data.get("errors") or []
            self._fail(t, errs[-1] if errs else "J-PlatPat 未查到数据，请确认号码是否为公开号")
            return

        publication_number = (t.get("params") or {}).get("publication_number") or ""
        if publication_number:
            info = self._families_table(out)
            publications = set()
            for row in info.get("rows") or []:
                if str(row.get("cc") or "").upper() != "JP":
                    continue
                for value in [row.get("pub_no")] + list(row.get("extra_pubs") or []):
                    normalized = jp_publication_identifier(value)
                    if normalized:
                        publications.add(normalized)
            if publication_number not in publications:
                for artifact in out.iterdir():
                    if artifact.name == log_path.name:
                        continue
                    if artifact.is_dir():
                        shutil.rmtree(artifact, ignore_errors=True)
                    else:
                        try:
                            artifact.unlink()
                        except OSError:
                            pass
                self._fail(t, "OPD 同族表未核验到提交的日本公开号，已清除本次下载产物并拒绝交付")
                return

            # 对外报告以原公开号标识查询，同时记录经精确解析出的申请号。
            data["number"] = publication_number[2:]
            data["query_application_number"] = (
                (t.get("params") or {}).get("resolved_application_number") or "")
            data["number_resolution"] = "exact_publication_number_to_application_number"
            tmp_report = report.with_name(report.name + ".resolved.tmp")
            tmp_report.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_report.replace(report)

        # 生成同族一覧.md（下载模式才做，干跑没 PDF 意义不大）
        if not t["params"].get("dry_run"):
            t["stage"], t["progress"], t["message"] = "生成同族一覧", 97, "正在整理同族一覧"
            self._save_state()
            self._build_report(out)

        t["result"] = self._build_result(out, data)
        t["result"]["citedRefs"] = self._build_cited_refs(t, out)
        t["status"] = "done"
        t["stage"] = "完成"
        t["progress"] = 100
        t["finished"] = time.time()
        t["message"] = "完成：下载 %d 件" % t["result"]["stats"]["downloaded"]

    def _build_cited_refs(self, t, out):
        """同族审查过程中的对比文件（引例对应表）。

        **附加信息**：任何一步失败都只降级成 notes，绝不让整次同族检索失败 ——
        主产物（PDF + 同族一覧.md）与它无关。
        """
        if family_refs is None:
            return {"ok": False, "notes": ["引例模块不可用：%s" % FAMILY_REFS_ERROR]}
        up = self.upload_path(t["id"])
        try:
            t["stage"], t["message"] = "整理对比文件", "正在解析引用文献与引例对应"
            return family_refs.build(str(out), str(up) if up else "",
                                     str(self.skill_dir))
        except Exception as e:                  # noqa: BLE001
            self._drop_upload(t["id"])
            return {"ok": False, "notes": ["对比文件整理失败：%s" % e]}
        finally:
            self._drop_upload(t["id"])          # 双保险：build() 内部已 unlink

    def _build_report(self, out):
        """调用 skill 的 build_family_report.py 生成 同族一覧.md。"""
        if not self.report_script.is_file():
            return
        target = out / "同族一覧.md"
        try:
            subprocess.run(
                [sys.executable, str(self.report_script),
                 "--report", str(out / "download_report.json"),
                 "--docs-dir", str(out),
                 "--output", str(target)],
                cwd=str(self.skill_dir), timeout=120,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    def _build_result(self, out, data):
        # ⚠ skill 的 report.documents 里混着两种记录形状：
        #   ① 扫描记录  {family,name,date,downloaded,skipped,...}
        #   ② 下载成功记录 {success,type,filename,size}  ← **无 family 字段**
        # 直接按 family 分组会把②算成 "?"，故这里先分流。
        raw_docs = data.get("documents", [])
        docs = [d for d in raw_docs if d.get("family")]

        by_family = {}
        for d in docs:
            fam = d["family"]
            by_family[fam] = by_family.get(fam, 0) + 1

        # 各国「可下载件数」直接用 skill 自己判定的 wanted。
        # 前端若另写一套过滤规则，会出现「清单说能下 5 件、实际只下 3 件」的漂移。
        wanted_by_family = {}
        for d in docs:
            if d.get("wanted"):
                fam = d["family"]
                wanted_by_family[fam] = wanted_by_family.get(fam, 0) + 1

        downloaded = []
        for d in raw_docs:
            fn = d.get("filename")
            if d.get("success") and fn:
                m = re.match(r"^([A-Z]{2})_", fn)
                downloaded.append({
                    "name": fn,
                    "size": d.get("size", 0),
                    "family": m.group(1) if m else "",
                })

        files = []
        for f in sorted(out.iterdir()):
            if f.is_file() and not f.name.startswith("_"):
                files.append({
                    "name": f.name,
                    "size": f.stat().st_size,
                    "kind": ("pdf" if f.suffix.lower() == ".pdf"
                             else "md" if f.suffix.lower() == ".md"
                             else "json" if f.suffix.lower() == ".json"
                             else "text"),
                })

        return {
            "familiesTable": self._families_table(out),
            "documentsByFamily": self._document_lists(out, docs),
            "wantedByFamily": wanted_by_family,
            "documents": docs,
            "downloadedFiles": downloaded,
            "finalOutcomes": data.get("finalOutcomes", {}),
            "costCalls": data.get("cost_calls"),
            "stats": {
                "totalDocs": len(docs),
                "downloaded": len(downloaded) or sum(1 for x in files if x["kind"] == "pdf"),
                "totalBytes": sum(x["size"] for x in files),
                "byFamily": by_family,
            },
            "files": files,
        }

    def _families_table(self, out):
        """同族構成表。

        `build_family_report.parse_family_table` 返回的是 dict：
        `{'count': n, 'queried': 'CN.117897278.A', 'rows': [{'cc','app_no','app_date','pub_no','reg_no'}]}`
        —— **不是 list**，按 list 处理会静默拿到空表。
        """
        empty = {"count": 0, "queried": "", "rows": []}
        src = out / "document_list_expanded.txt"
        if not src.is_file():
            return empty
        try:
            mod = self._load_report_module()
            if mod is None:
                return empty
            info = mod.parse_family_table(src.read_text(encoding="utf-8", errors="ignore"))
            if not isinstance(info, dict):
                return empty
            rows = []
            for r in (info.get("rows") or []):
                if isinstance(r, dict):
                    rows.append({k: ("" if v is None else str(v)) for k, v in r.items()})
            return {
                "count": info.get("count") or len(rows),
                "queried": info.get("queried") or "",
                "rows": rows,
            }
        except Exception:
            return empty

    def _document_lists(self, out, docs=None):
        """各国书类时间线：{国别: [{date, name, group, cat, wanted}]}。

        数据源优先取 `report.documents`：它就是 skill 用来判定「该不该下载」的那份数据，
        用它画时间线，才能保证「清单里显示能下 N 件」与「点下载实际拿到 N 件」一致。

        早期实现是解析 `document_list_expanded.txt` 后再按名称把分类合并进来，
        但两套解析器对同一批书类的切分并不一致（同一案件 JP 侧一边 34 条、一边 26 条），
        且最关键的拒絶理由通知書/意見書/手続補正書恰好落在匹配不上的那一侧。
        故改为单一数据源；文本解析仅作为报告缺失时的回落。
        """
        if docs:
            grouped = {}
            for d in docs:
                fam = d.get("family")
                if not fam:
                    continue
                grouped.setdefault(str(fam), []).append({
                    "date": str(d.get("date") or ""),
                    "name": str(d.get("name") or ""),
                    "group": str(d.get("group") or ""),
                    "cat": d.get("category") or "",
                    "wanted": bool(d.get("wanted")),
                })
            for rows in grouped.values():
                rows.sort(key=lambda x: x["date"] or "9999")
            return grouped

        # ── 回落：报告缺失时按展开文本重建（此路径拿不到分类与 wanted）──
        src = out / "document_list_expanded.txt"
        if not src.is_file():
            return {}
        try:
            mod = self._load_report_module()
            if mod is None:
                return {}
            data = mod.parse_document_lists(src.read_text(encoding="utf-8", errors="ignore"))
            if not isinstance(data, dict):
                return {}
            result = {}
            for cc, items in data.items():
                if not isinstance(items, list):
                    continue
                rows = []
                for it in items:
                    if isinstance(it, dict):
                        nm = str(it.get("name", ""))
                        grp = str(it.get("group", ""))
                        dt = str(it.get("date", ""))
                    else:
                        nm, grp, dt = str(it), "", ""
                    rows.append({"date": dt, "name": nm, "group": grp,
                                 "cat": "", "wanted": None})
                result[str(cc)] = rows
            return result
        except Exception:
            return {}

    def _load_report_module(self):
        if getattr(self, "_bfr", None) is not None:
            return self._bfr
        try:
            spec = importlib.util.spec_from_file_location("bfr", str(self.report_script))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self._bfr = mod
        except Exception:
            self._bfr = False
        return self._bfr or None
