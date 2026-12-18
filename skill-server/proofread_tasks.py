#!/usr/bin/env python3
"""
校对任务管理器（服务器端，串行队列）

与 family_tasks.py 的差别（刻意为之）：
- **状态只存内存，不写 state.json**。校对产物含客户案卷正文，落盘就是留存。
  服务重启后任务列表清空——反正报告本身 2 小时后也销毁，可接受。
- 上传的 docx 由 runner 解析后立即删除；工作目录里最终只剩 report.html。
- 报告保留 TTL（DEFAULT_TTL，48 小时），到点自动销毁，也支持手动立即销毁。
  ⚠️ TTL 只用于内部回收：**不通过 status()/stats() 外发**，前端也不显示倒计时
  （产品侧只提示「本页不保存任何案卷内容」）。要改保留期只动这个常量。
- 并发固定 1：14 次脚本调用本身已是 4 线程并行，再叠并发会打满这台 2 vCPU 机器。
- runner 的 stdout 用 Popen 逐行读，`@@STAGE` 标记实时转成阶段文案（AI 层耗时较长，
  没有进度反馈页面就不可用）。
"""

import base64
import os
import queue
import re
import shutil
import string
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

DEFAULT_TTL = 172800        # 报告保留 48 小时（2026-11-22 由 2 小时延长；对外不提示时限）
MAX_QUEUE = 6
MAX_FILE_BYTES = 15 * 1024 * 1024      # 单个 docx 上限
MAX_TERM_BYTES = 5 * 1024 * 1024
TERM_EXTS = (".csv", ".tsv", ".txt", ".md", ".json", ".xlsx", ".docx")
RUN_TIMEOUT = 3600         # 单任务硬超时 60 分钟（完整模式 6 路 agent + B + C 是分钟级，
                           # 但单路 agent 自身就有 20 分钟 HTTP 超时，留足余量别误杀）

# 三种校对模式（对应 skill 的三种模式）
MODES = ("full", "fast", "oa")
MODE_CN = {"full": "完整模式", "fast": "快速模式", "oa": "OA 模式"}

_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _new_id():
    return uuid.uuid4().hex[:16]


class ProofreadManager:
    def __init__(self, work_root: Path, runner: Path, python: str | None = None,
                 ttl: int = DEFAULT_TTL):
        self.root = Path(work_root)
        self.runner = Path(runner)
        self.python = python or sys.executable
        self.ttl = ttl
        self.tasks: dict[str, dict] = {}
        self.q: "queue.Queue[str]" = queue.Queue()
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self.root.mkdir(parents=True, exist_ok=True)
        self._sweep_orphans()                       # 清掉上次崩溃残留
        self.worker = threading.Thread(target=self._loop, name="proofread-worker", daemon=True)
        self.worker.start()

    # ── 启动清理 ──
    def _sweep_orphans(self):
        try:
            for d in self.root.iterdir():
                if d.is_dir():
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass

    # ── 提交 ──
    def submit(self, src_b64, trans_b64, src_name, trans_name,
               term_b64=None, term_name=None, case_no="未命名", mode="full"):
        if mode not in MODES:
            mode = "full"
        err = self._validate(src_b64, trans_b64, src_name, trans_name, term_b64, term_name)
        if err:
            return None, err

        with self.lock:
            if self.q.qsize() >= MAX_QUEUE:
                return None, f"队列已满（最多 {MAX_QUEUE} 个待处理任务）"
            tid = _new_id()
            wd = self.root / tid
            wd.mkdir(parents=True, exist_ok=True)

            src = wd / "src.docx"
            trans = wd / "trans.docx"
            try:
                src.write_bytes(base64.b64decode(src_b64, validate=True))
                trans.write_bytes(base64.b64decode(trans_b64, validate=True))
                term = None
                if term_b64:
                    # 必须保留原扩展名：runner 侧按 suffix 分派解析器（xlsx/docx/json…）
                    ext = Path(term_name or "").suffix.lower()
                    if ext not in TERM_EXTS:
                        ext = ".csv"
                    term = wd / ("term" + ext)
                    term.write_bytes(base64.b64decode(term_b64, validate=True))
            except Exception:
                shutil.rmtree(wd, ignore_errors=True)
                return None, "文件内容解码失败"

            self.tasks[tid] = {
                "id": tid, "state": "queued", "stage": "排队中",
                "created": _now(), "created_ts": time.time(),
                "case_no": (case_no or "未命名")[:40], "mode": mode,
                "src_name": src_name, "trans_name": trans_name,
                "term_name": term_name or "", "stats": None, "error": "",
                "wd": wd, "src": src, "trans": trans, "term": term,
                "purged": False, "started_ts": None, "done_ts": None,
            }
            self.q.put(tid)
        return tid, None

    def _validate(self, src_b64, trans_b64, src_name, trans_name, term_b64, term_name):
        if not src_b64 or not trans_b64:
            return "必须同时提供原文与译文"
        for name, b64, what, cap in (
            (src_name, src_b64, "原文", MAX_FILE_BYTES),
            (trans_name, trans_b64, "译文", MAX_FILE_BYTES),
            (term_name, term_b64, "术语表", MAX_TERM_BYTES),
        ):
            if b64 is None:
                continue
            raw = len(b64) * 3 // 4
            if raw > cap:
                return (f"{what}文件过大（{raw / 1024 / 1024:.1f} MB，"
                        f"上限 {cap // 1024 // 1024} MB）")
            low = (name or "").lower()
            if what in ("原文", "译文") and not low.endswith((".docx", ".doc")):
                return f"{what}必须是 .docx（当前 {name}）"
            if what == "术语表" and not low.endswith(TERM_EXTS):
                return f"术语表格式不支持（当前 {name}），可用：{'/'.join(TERM_EXTS)}"
        return None

    # ── 工作线程 ──
    def _loop(self):
        while not self._stop.is_set():
            try:
                tid = self.q.get(timeout=1.0)
            except queue.Empty:
                self._gc()
                continue
            t = self.tasks.get(tid)
            if not t or t["purged"]:
                continue
            self._run(t)

    def _run(self, t):
        mode = t.get("mode", "full")
        if t.get("canceled"):
            return
        t["state"], t["started_ts"] = "running", time.time()
        t["stage"] = f"{MODE_CN.get(mode, mode)} · 解析文档…"
        cmd = [self.python, str(self.runner),
               "--src", str(t["src"]), "--trans", str(t["trans"]),
               "--work", str(t["wd"]), "--case-no", t["case_no"],
               "--mode", mode]
        if t["term"]:
            cmd += ["--terminology", str(t["term"])]

        # 用 Popen 逐行读 stdout：runner 会打印 @@STAGE 标记，实时映射为前端可见的阶段。
        # 接了 AI 层以后单次任务可能跑数分钟，没有进度反馈这个页面就没法用。
        # stderr 在主线程读、stdout 由子线程读，两边同时被消费，不会互相阻塞。
        out_lines, err_box = [], [""]

        def pump(proc):
            try:
                for raw in proc.stdout:
                    line = raw.rstrip("\n")
                    if line.startswith("@@STAGE "):
                        s = line[8:].strip()
                        if s:
                            t["stage"] = s[:60]
                    else:
                        out_lines.append(line)
            except Exception:
                pass

        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    bufsize=1)
            t["proc"] = proc  # 供 cancel() 终止
            th = threading.Thread(target=pump, args=(proc,), daemon=True)
            th.start()
            err_box[0] = proc.stderr.read() or ""
            try:
                rc = proc.wait(timeout=RUN_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
                th.join(timeout=3)
                raise
            th.join(timeout=5)
            stdout = "\n".join(out_lines)

            if rc == 0 and (t["wd"] / "report.html").exists():
                t["state"], t["stage"], t["done_ts"] = "done", "报告已生成", time.time()
                t["stats"] = self._parse_stats(stdout)
            else:
                t["state"] = "failed"
                t["error"] = ((err_box[0] or stdout or "").strip().splitlines()
                              or ["运行失败"])[-1][:300]
                t["stage"] = "失败"
                t["done_ts"] = time.time()
        except subprocess.TimeoutExpired:
            t["state"], t["stage"] = "failed", "超时"
            t["error"] = f"超过 {RUN_TIMEOUT}s 未完成"
            t["done_ts"] = time.time()
        except Exception as e:                                   # 兜底，不让线程死掉
            t["state"], t["stage"] = "failed", "异常"
            t["error"] = str(e)[:300]
            t["done_ts"] = time.time()

        # 失败/阻断时**立即清盘**。
        # 原先清理只发生在显式 purge / 2h GC：run_task 正常返回时会自己删掉
        # 工作目录与上传的 docx，但**异常或前置校验阻断**时直接跳过，于是
        # src.docx / trans.docx / _src.txt（含案卷全文）会一直留在服务器上，
        # 最长 2 小时。「跑完即删」是用户明确选择（2026-09-23），失败路径不能例外。
        if t["state"] == "failed":
            shutil.rmtree(t["wd"], ignore_errors=True)
            t["purged"] = True

        # 术语表用完即删（docx 与中间产物由 runner 自己删）
        try:
            if t["term"]:
                t["term"].unlink()
        except OSError:
            pass

    @staticmethod
    def _parse_stats(stdout):
        import json
        i = stdout.find("{")
        if i < 0:
            return None
        try:
            return json.loads(stdout[i:stdout.rindex("}") + 1])
        except Exception:
            return None

    # ── 查询 / 产物 ──
    def status(self, tid):
        t = self.tasks.get(tid)
        if not t:
            return None
        return {
            "id": t["id"], "state": t["state"], "stage": t["stage"],
            "case_no": t["case_no"], "created": t["created"],
            "mode": t.get("mode", "full"),
            "mode_cn": MODE_CN.get(t.get("mode", "full"), ""),
            "pipeline": (t["stats"] or {}).get("pipeline", ""),
            "grades": (t["stats"] or {}).get("grades") or {},
            "error": t["error"], "purged": t["purged"],
            # 刻意不返回 expires_in：保留期不对外暴露（前端只提示「本页不保存任何案卷内容」）
            "runs": [{"key": r["key"], "rows": r["rows"], "ok": r["ok"]} for r in (t["stats"] or {}).get("runs", [])],
            "failed": (t["stats"] or {}).get("failed", []),
            "sections": (t["stats"] or {}).get("sections", []),
            "ai": (t["stats"] or {}).get("ai"),
            # 前置校验结果（方向 + 段号来源）：前端要显示，否则用户不知道自己
            # 的输入被判成了什么方向、报告里的段号是不是原文自带。
            "preflight": (t["stats"] or {}).get("preflight"),
            "report_ok": bool(t["stats"] and t["stats"].get("report_ok")),
        }

    def report(self, tid):
        t = self.tasks.get(tid)
        if not t or t["state"] != "done" or t["purged"]:
            return None
        f = t["wd"] / "report.html"
        return f if f.exists() else None

    def cancel(self, tid):
        """终止该任务的上游进程并释放产物；幂等。"""
        t = self.tasks.get(tid)
        if not t:
            return False
        t["canceled"] = True
        proc = t.get("proc")
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        t["state"] = "canceled"
        t["stage"] = "已取消"
        self.purge(tid)
        return True

    def purge(self, tid):
        t = self.tasks.get(tid)
        if not t:
            return False
        t["purged"] = True
        t["state"] = "purged"
        shutil.rmtree(t["wd"], ignore_errors=True)
        t["stats"] = None
        t["error"] = ""
        return True

    def purge_all(self):
        for tid in list(self.tasks):
            self.purge(tid)

    def _gc(self):
        now = time.time()
        for tid, t in list(self.tasks.items()):
            ts = t["done_ts"] or t["created_ts"]
            if t["state"] in ("done", "failed") and (now - ts) > self.ttl:
                self.purge(tid)
        # 任务表本身也清，避免内存无界增长
        for tid, t in list(self.tasks.items()):
            if t["purged"] and (now - (t["done_ts"] or t["created_ts"])) > self.ttl:
                self.tasks.pop(tid, None)

    def stats(self):
        with self.lock:
            # 同样刻意不返回 ttl_seconds：保留期不对外暴露
            return {
                "queued": self.q.qsize(),
                "running": sum(1 for t in self.tasks.values() if t["state"] == "running"),
                "done": sum(1 for t in self.tasks.values() if t["state"] == "done"),
                "kept_on_disk": sum(1 for t in self.tasks.values()
                                    if t["state"] == "done" and not t["purged"]),
            }
