#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受控、确定性的专利新申请套模板 worker（不执行模型）。

契约
----
stdin 只接受一个 JSON 对象::

    {
      "attempt": "...",
      "work": "/绝对/本task目录",
      "source": "file1.docx",
      "options": {
        "application_count": "unknown" | "single" | "multiple",
        "invention_name": "...",
        "notes": "..."
      },
      "resume": null | {"response": "...", "digest": "...", "interrupt_id": "..."}
    }

输出固定写入 ``work/state/outcome.json``::

    {"attempt":..., "status":"done|paused|failed|canceled",
     "files":[{"name":..., "size":...}], "error":"",
     "pending"?: {"interrupt_id":..., "question":...}}

设计约束（与需求逐条对应）
--------------------------
* 只读技能目录 ``/opt/skill-server/skills/patent-new-application-template``
  下的 fill_template.py / split_apps.py / 【模版】新申请.docx，先校验 sha256，
  再以 importlib spec 加载函数（不执行 __main__、不复制、不安装）。
* 任何模型/网络/子进程/安装行为都被审计 guard 拒绝；只允许写 work/out 与
  work/state（state/tmp 作为临时缓存），只允许读可信系统路径、本技能目录、
  work 目录和本脚本目录；拒绝读取 .secrets/.ssh/keys.json 及其他 task。
* ZIP 预检拒绝坏 zip、加密、重复 entry、路径穿越、宏、外部关系、DTD/实体、
  OLE、altChunk、修订、文本框、内容控件、域、脚注/尾注引用等无法保真的元素；
  不调用 extractall。
* 先 locate 边界；多件时只生成切分核对材料并 paused，用户精确回复
  「确认拆分」或「取消」后才拆。resume 重新校验源文件/边界/plan/中断号。
* 每件 parse -> fill -> 内容守恒核验；全部通过后才把 state/generated 中的
  草稿 rename 到 out，失败不登记任何 DOCX。
* 报告不含源稿正文，notes 只进入报告且 HTML 转义；不实质改写、不填附图。

运行环境：Linux 上由父进程以 nobody + no-new-privs 启动，stdin 输入 JSON，
资源上限 180s / 8 件 / 384MiB AS / 120s CPU。本地测试可用
``TEMPLATE_WORKER_TEST=1`` 加 ``--no-resource-limits`` 跳过资源限制；生产
环境不应设置该变量，worker 会拒绝在非测试模式下跳过限制。
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import importlib.util
import io
import json
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import unicodedata
import zipfile
import zlib
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.dont_write_bytecode = True

# ---------------------------------------------------------------------------
# 固定常量
# ---------------------------------------------------------------------------

SKILL_NAME = "patent-new-application-template"
SKILL_VERSION = "1.5.1"
DEFAULT_SKILL_DIR = "/opt/skill-server/skills/patent-new-application-template"
TEMPLATE_NAME = "【模版】新申请.docx"
TEST_ENV = "TEMPLATE_WORKER_TEST"
TEST_SKILL_ENV = "TEMPLATE_WORKER_SKILL_DIR"

EXPECTED_SHA256 = {
    "fill_template.py": "b7864786509ef025c03ccf6cb3db5bf33442afeb9d0b29b46660e7bbdc6ece79",
    "split_apps.py": "7f1f0687a34b04b7a3103e528b6eca48a6522d2006d14dca4337688be10c4b27",
    TEMPLATE_NAME: "21e7d66d0d2d2c2bf20fab960223d4c51bad3280db85ac914fdc42ac85045ac8",
}

LEVEL1_ORDER = ["技术领域", "背景技术", "发明内容", "附图说明", "具体实施方式"]

MAX_ITEMS = 8
WALL_SECONDS = 180
CPU_SECONDS = 120
AS_BYTES = 384 * 1024 * 1024
FSIZE_BYTES = 128 * 1024 * 1024
NOFILE_LIMIT = 128

ZIP_MAX_ENTRIES = 2000
ZIP_MAX_TOTAL = 80 * 1024 * 1024
ZIP_MAX_XML = 5 * 1024 * 1024
ZIP_MAX_RATIO = 200
ZIP_RATIO_MIN_SIZE = 1024 * 1024
MAX_STDIN = 256 * 1024

OUT_DOCX_PREFIX = "01_新申请.docx"
REPORT_HTML = "套模板核对报告.html"
REPORT_JSON = "套模板核对报告.json"
SPLIT_HTML = "申请切分核对.html"
SPLIT_JSON = "申请切分核对.json"

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"

# 与 fill_template.py / split_apps.py 保持一致的标记集合（仅用于独立审计）。
_BODY_MARK_KEYS = {"说明书"}
_CLAIM_MARK_KEYS = {"权利要求书", "权利要求", "权利请求书", "权利要求の範囲"}
_ABSTRACT_MARK_KEYS = {"摘要", "摘要书", "说明书摘要", "说明书摘要书"}
_FIG_MARK_KEYS = {"附图", "说明书附图"}

BODY_MARKERS = {
    "[文件名]说明书", "[文件名称]说明书", "说明书", "[说明书]", "文件名]说明书", "文件名称]说明书",
}
CLAIM_MARKERS = {
    "[文件名]权利要求书", "[文件名称]权利要求书", "权利要求书", "[权利要求书]", "文件名]权利要求书", "文件名称]权利要求书",
    "文件名]权利请求书", "文件名称]权利请求书", "权利请求书", "权利要求", "[权利要求]", "权利要求の範囲",
}
ABSTRACT_MARKERS = {
    "[文件名]摘要", "[文件名称]摘要", "[文件名]摘要书", "[文件名称]摘要书",
    "摘要", "摘要书", "说明书摘要", "说明书摘要书", "说  明  书  摘  要",
    "[摘要]", "[摘要书]", "文件名]摘要", "文件名称]摘要", "文件名]摘要书", "文件名称]摘要书",
}
FIG_MARKERS = {
    "[文件名]附图", "附图", "[附图]", "文件名]附图",
}
LEVEL1_ALL = {
    "技术领域", "[技术领域]", "背景技术", "[背景技术]", "发明内容", "[发明内容]",
    "附图说明", "[附图说明]", "具体实施方式", "[具体实施方式]",
    "概要", "[概要]", "详细的说明", "[详细的说明]", "实施方式", "[实施方式]",
    "発明の名称",
}
CLAIM_NO_RE = re.compile(r"^\[(?:权利要求|技术方案)\s*(\d+)\]$")
NUM_CLAIM_RE = re.compile(r"^\s*([0-9０-９]{1,3})\s*[、.．]\s*(\S.*)$")
MERGED_TITLE_RE = re.compile(r"^\s*[\[【]?\s*发明的名称\s*[:：]\s*(.+?)\s*[\]】]?\s*$")
ABSTRACT_LEAD = ("[解决方案]", "【解决方案】", "[解決手段]", "【解決手段】",
                 "[课题]", "【課題】", "[课题]", "【课题】")
SELECT_FIG_RE = re.compile(
    r"^\[?\s*选择图\s*[、,，:：]?\s*\]?\s*(?:图\s*)?([0-9０-９]+)\s*\]?$"
)

# 已知无法由本技能脚本保真的 DOCX 元素（local-name）。
UNSUPPORTED_LOCAL_NAMES = {
    "altChunk", "txbxContent", "txbx", "textbox", "textpath",
    "ins", "del", "delText", "moveFrom", "moveTo",
    "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
    "conflictIns", "conflictDel",
    "pPrChange", "rPrChange", "sectPrChange", "tblPrChange", "trPrChange",
    "tcPrChange", "numberingChange", "cellIns", "cellDel", "cellMerge",
    "commentReference", "commentRangeStart", "commentRangeEnd",
    "footnoteReference", "endnoteReference",
    "object", "OLEObject", "control", "activeX",
    "fldSimple", "fldChar", "instrText",
    "sdt", "customXml", "AlternateContent",
    "chart", "relIds", "wsp", "wgp", "graphicFrame",
    "movie", "audio", "videoFile", "audioFile",
    "sym", "cr", "noBreakHyphen", "softHyphen",
    "subDoc", "contentPart", "framePr",
}

STATUS_DONE = "done"
STATUS_PAUSED = "paused"
STATUS_FAILED = "failed"
STATUS_CANCELED = "canceled"


class WorkerError(Exception):
    """可预期的 worker 失败（不包含源稿正文）。"""


class VerificationError(WorkerError):
    """输出核验失败，附带已完成的检查项。"""

    def __init__(self, message: str, checks: Optional[Dict[str, str]] = None):
        super().__init__(message)
        self.checks = checks or {}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _is_within(path: str, root: str) -> bool:
    if not root:
        return False
    if path == root:
        return True
    return path.startswith(root.rstrip(os.sep) + os.sep)


def _norm_abs(path: str) -> str:
    try:
        return os.path.normpath(os.path.realpath(path))
    except Exception:
        return ""


def _fullwidth_digits_to_halfwidth(s: str) -> str:
    return s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))


def norm_select_fig(s: str) -> str:
    m = SELECT_FIG_RE.match(s.strip())
    if not m:
        return s
    return "[选择图]图" + _fullwidth_digits_to_halfwidth(m.group(1))


def norm_text(s: str, select_fig: bool = False) -> str:
    """内容守恒比较用标准化：全角兼容、去空白；可选选择图标记规范化。"""
    if select_fig:
        s = norm_select_fig(s)
    s = unicodedata.normalize("NFKC", s)
    return "".join(s.split())


def is_subsequence(needle: str, haystack: str) -> bool:
    if not needle:
        return True
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _lxml_etree():
    from lxml import etree  # 延迟导入：guard 安装后再加载第三方包
    return etree


def secure_parse(xml_bytes: bytes):
    """lxml 安全解析：不联网、不解析实体、不加载 DTD、禁止 huge_tree。"""
    etree = _lxml_etree()
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
        recover=False,
        remove_blank_text=False,
    )
    return etree.fromstring(xml_bytes, parser)


def _atomic_write_bytes(path: str, data: bytes) -> None:
    directory = os.path.dirname(path)
    if not directory:
        raise WorkerError("内部路径错误")
    os.makedirs(directory, exist_ok=True)
    if os.path.islink(path):
        raise WorkerError("拒绝写入符号链接")
    tmp = os.path.join(
        directory,
        ".%s.tmp.%d.%s" % (os.path.basename(path), os.getpid(), secrets.token_hex(4)),
    )
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _atomic_write_text(path: str, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_write_json(path: str, obj: Any) -> None:
    _atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def _file_entry(path: str) -> Dict[str, Any]:
    return {"name": os.path.basename(path), "size": os.path.getsize(path)}


# ---------------------------------------------------------------------------
# 输入校验
# ---------------------------------------------------------------------------

def _require_str(obj: Dict[str, Any], key: str, *, allow_empty: bool = False,
                 max_len: int = 200) -> str:
    value = obj.get(key)
    if not isinstance(value, str):
        raise WorkerError("输入字段 %s 必须是字符串" % key)
    if not allow_empty and not value:
        raise WorkerError("输入字段 %s 不能为空" % key)
    if len(value) > max_len:
        raise WorkerError("输入字段 %s 过长" % key)
    if "\x00" in value:
        raise WorkerError("输入字段 %s 含非法字符" % key)
    return value


def parse_input(raw: str) -> Dict[str, Any]:
    if not raw or len(raw.encode("utf-8")) > MAX_STDIN:
        raise WorkerError("stdin 为空或超过 256KiB")
    try:
        obj = json.loads(raw)
    except Exception as exc:
        raise WorkerError("stdin 不是合法 JSON: %s" % exc.__class__.__name__) from exc
    if not isinstance(obj, dict):
        raise WorkerError("stdin 必须是单个 JSON 对象")
    allowed = {"attempt", "work", "source", "options", "resume", "reference_names"}
    extra = set(obj) - allowed
    if extra:
        raise WorkerError("输入含未知字段: %s" % ",".join(sorted(extra)))

    attempt = _require_str(obj, "attempt", max_len=200)
    work = _require_str(obj, "work", max_len=4096)
    if not os.path.isabs(work):
        raise WorkerError("work 必须是绝对路径")
    source = _require_str(obj, "source", max_len=64)
    if source != "file1.docx":
        raise WorkerError("source 只允许 file1.docx")

    options = obj.get("options")
    if not isinstance(options, dict):
        raise WorkerError("options 必须是对象")
    opt_allowed = {"application_count", "invention_name", "notes"}
    opt_extra = set(options) - opt_allowed
    if opt_extra:
        raise WorkerError("options 含未知字段: %s" % ",".join(sorted(opt_extra)))
    count = options.get("application_count")
    if count not in ("unknown", "single", "multiple"):
        raise WorkerError("options.application_count 取值非法")
    invention_name = options.get("invention_name", "")
    notes = options.get("notes", "")
    if not isinstance(invention_name, str) or len(invention_name) > 200:
        raise WorkerError("options.invention_name 非法")
    if not isinstance(notes, str) or len(notes) > 10000:
        raise WorkerError("options.notes 非法")

    reference_names = obj.get('reference_names', [])
    if (not isinstance(reference_names,list) or len(reference_names)>7 or
        any(not isinstance(n,str) or not n or len(n)>160 or '/' in n or '\\' in n or '\x00' in n for n in reference_names)):
        raise WorkerError('补充材料名称格式无效')
    resume = obj.get("resume", None)
    if resume is not None:
        if not isinstance(resume, dict):
            raise WorkerError("resume 必须是 null 或对象")
        r_allowed = {"response", "digest", "interrupt_id"}
        if set(resume) != r_allowed:
            raise WorkerError("resume 字段必须恰好是 response/digest/interrupt_id")
        if not isinstance(resume.get("response"), str):
            raise WorkerError("resume.response 必须是字符串")
        if not isinstance(resume.get("digest"), str) or not resume.get("digest"):
            raise WorkerError("resume.digest 必须是非空字符串")
        if not isinstance(resume.get("interrupt_id"), str) or not resume.get("interrupt_id"):
            raise WorkerError("resume.interrupt_id 必须是非空字符串")

    return {
        "attempt": attempt,
        "work": work,
        "source": source,
        "options": {
            "application_count": count,
            "invention_name": invention_name,
            "notes": notes,
        },
        "resume": resume,
        "reference_names": list(reference_names),
    }


def _peek_work(raw: str) -> Optional[str]:
    try:
        obj = json.loads(raw)
        work = obj.get("work") if isinstance(obj, dict) else None
        if isinstance(work, str) and os.path.isabs(work):
            return work
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# 路径与预算
# ---------------------------------------------------------------------------

class Paths:
    def __init__(self, work: str):
        self.work = os.path.realpath(work)
        self.in_dir = os.path.join(self.work, "in")
        self.out = os.path.join(self.work, "out")
        self.state = os.path.join(self.work, "state")
        self.generated = os.path.join(self.state, "generated")
        self.split = os.path.join(self.state, "split")
        self.tmp = os.path.join(self.state, "tmp")
        self.source = os.path.join(self.in_dir, "file1.docx")
        self.outcome = os.path.join(self.state, "outcome.json")
        self.budget = os.path.join(self.state, "budget.json")
        self.plan = os.path.join(self.state, "template-plan.json")
        self.cancel = os.path.join(self.state, "cancel")
        self.failure = os.path.join(self.state, "failure.json")


def prepare_paths(work: str) -> Paths:
    if not os.path.isdir(work):
        raise WorkerError("work 目录不存在")
    paths = Paths(work)
    if not os.path.isdir(paths.in_dir):
        raise WorkerError("work/in 目录不存在")
    if os.path.islink(paths.in_dir):
        raise WorkerError("work/in 不允许是符号链接")
    for path, label in ((paths.out, "out"), (paths.state, "state"),
                        (paths.generated, "state/generated"), (paths.tmp, "state/tmp")):
        if os.path.islink(path):
            raise WorkerError("%s 不允许是符号链接" % label)
        os.makedirs(path, exist_ok=True)
        if not os.path.isdir(path):
            raise WorkerError("%s 不是目录" % label)
    return paths


def validate_source_path(paths: Paths) -> str:
    src = paths.source
    if os.path.islink(src):
        raise WorkerError("source 不允许是符号链接")
    if not os.path.isfile(src):
        raise WorkerError("work/in/file1.docx 不存在")
    in_real = os.path.realpath(paths.in_dir)
    src_real = os.path.realpath(src)
    if os.path.commonpath([in_real, src_real]) != in_real:
        raise WorkerError("source 解析后不在 work/in 内")
    size = os.path.getsize(src)
    if size <= 0 or size > ZIP_MAX_TOTAL:
        raise WorkerError("source 大小非法")
    return src_real


class Budget:
    def __init__(self, path: str):
        self.path = path
        self.models = 0
        self.tokens = 0
        self.tool_calls = 0

    def bump(self, n: int = 1) -> None:
        self.tool_calls += n

    def as_dict(self) -> Dict[str, int]:
        return {"models": self.models, "tokens": self.tokens, "tool_calls": self.tool_calls}

    def write(self) -> None:
        _atomic_write_json(self.path, self.as_dict())


# ---------------------------------------------------------------------------
# 审计 guard
# ---------------------------------------------------------------------------

class GuardPolicy:
    """白名单只读 + out/state 只写。审计 hook 与函数替换双保险。"""

    def __init__(self, paths: Paths, skill_dir: str):
        self.work = os.path.realpath(paths.work)
        self.out = os.path.realpath(paths.out)
        self.state = os.path.realpath(paths.state)
        self.skill_dir = os.path.realpath(skill_dir)
        self.script_dir = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
        self.read_roots = self._build_read_roots()
        self.write_roots = [self.out, self.state]

    def _build_read_roots(self) -> List[str]:
        roots: List[str] = [self.work, self.skill_dir, os.path.realpath(__file__)]
        for name in ("base_prefix", "prefix", "exec_prefix"):
            value = getattr(sys, name, "")
            if value:
                roots.append(os.path.realpath(value))
        for entry in list(sys.path):
            if entry and os.path.isabs(entry):
                real = os.path.realpath(entry)
                if not _is_within(self.script_dir, real) and real != os.path.dirname(self.work):
                    roots.append(real)
        roots.extend([
            "/usr/lib", "/usr/local/lib", "/lib", "/lib64",
            "/System/Library", "/Library/Frameworks",
            "/usr/share/zoneinfo", "/usr/share/locale",
            "/etc/localtime", "/etc/ld.so.cache",
            "/dev/urandom", "/dev/null",
        ])
        cleaned: List[str] = []
        seen = set()
        for root in roots:
            if not root:
                continue
            root = os.path.normpath(root)
            if root not in seen:
                seen.add(root)
                cleaned.append(root)
        return cleaned

    @staticmethod
    def _sensitive(path: str) -> bool:
        parts = [p for p in path.split(os.sep) if p]
        if ".secrets" in parts or ".ssh" in parts:
            return True
        base = os.path.basename(path).lower()
        return base in {"keys.json", "config.json", "agentweb.db", "agentweb.db-wal", "agentweb.db-shm", ".secrets.env", "id_rsa", "id_ed25519"}

    def is_read_allowed(self, path: str) -> bool:
        p = _norm_abs(path)
        if not p or self._sensitive(p):
            return False
        return any(_is_within(p, root) for root in self.read_roots)

    def is_write_allowed(self, path: str) -> bool:
        p = _norm_abs(path)
        if not p or self._sensitive(p):
            return False
        return any(_is_within(p, root) for root in self.write_roots)

    def _check_open(self, path: Any, mode: Any, flags: Any) -> None:
        if not isinstance(path, (str, bytes)):
            return  # stdin/stdout/stderr 等 fd
        p = os.fsdecode(path)
        writing = False
        if isinstance(mode, str):
            writing = any(ch in mode for ch in "wax+")
        elif isinstance(flags, int):
            writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT |
                                    os.O_TRUNC | os.O_APPEND))
        if writing:
            if not self.is_write_allowed(p):
                raise PermissionError("guard: 拒绝写入非 out/state 路径")
        else:
            if not self.is_read_allowed(p):
                raise PermissionError("guard: 拒绝读取未授权路径")

    def _check_write_path(self, path: Any) -> None:
        if isinstance(path, (str, bytes)):
            if not self.is_write_allowed(os.fsdecode(path)):
                raise PermissionError("guard: 拒绝写操作")

    def install(self) -> None:
        policy = self

        def hook(event: str, args: Tuple[Any, ...]) -> None:
            if event == "open":
                policy._check_open(args[0], args[1], args[2])
                return
            if event in ("os.system", "subprocess.Popen"):
                raise PermissionError("guard: 禁止子进程/ shell")
            if event.startswith("socket."):
                raise PermissionError("guard: 禁止网络")
            if event in ("os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty"):
                raise PermissionError("guard: 禁止执行/派生进程")
            if event in ("os.mkdir", "os.rmdir", "os.remove", "os.unlink",
                         "os.truncate", "os.chmod", "os.chown", "os.utime"):
                if args:
                    policy._check_write_path(args[0])
                return
            if event in ("os.rename", "os.link", "os.symlink"):
                if len(args) >= 2:
                    policy._check_write_path(args[0])
                    policy._check_write_path(args[1])
                return
            if event in ("shutil.copyfile", "shutil.copymode", "shutil.copystat"):
                if len(args) >= 2:
                    policy._check_write_path(args[1])
                return
            if event in ("shutil.move", "shutil.rmtree"):
                if args:
                    policy._check_write_path(args[0])
                return

        sys.addaudithook(hook)

        def blocked(*_args: Any, **_kwargs: Any):
            raise PermissionError("guard: 禁止网络/子进程/shell")

        try:
            import socket
            socket.socket = blocked  # type: ignore[assignment]
            socket.create_connection = blocked  # type: ignore[assignment]
            socket.getaddrinfo = blocked  # type: ignore[assignment]
            socket.gethostbyname = blocked  # type: ignore[assignment]
        except Exception:
            pass
        try:
            import subprocess
            for name in ("Popen", "run", "call", "check_call", "check_output",
                         "getoutput", "getstatusoutput"):
                if hasattr(subprocess, name):
                    setattr(subprocess, name, blocked)
        except Exception:
            pass
        for name in ("system", "popen", "execv", "execve", "execvp", "execvpe",
                     "spawnv", "spawnve", "spawnvp", "spawnvpe"):
            if hasattr(os, name):
                setattr(os, name, blocked)


# ---------------------------------------------------------------------------
# 资源限制
# ---------------------------------------------------------------------------

def resource_limits_enabled(argv: Sequence[str], env: Dict[str, str]) -> bool:
    skip = "--no-resource-limits" in argv
    if skip and env.get(TEST_ENV) != "1":
        raise WorkerError("非测试模式禁止跳过资源限制")
    return not skip


def apply_resource_limits(enable: bool) -> None:
    if not enable:
        return
    try:
        import resource
        for name, value in (
            ("RLIMIT_AS", AS_BYTES),
            ("RLIMIT_CPU", CPU_SECONDS),
            ("RLIMIT_FSIZE", FSIZE_BYTES),
            ("RLIMIT_NOFILE", NOFILE_LIMIT),
        ):
            if hasattr(resource, name):
                try:
                    resource.setrlimit(getattr(resource, name), (value, value))
                except (ValueError, OSError):
                    pass
    except Exception:
        pass

    def on_alarm(_signum: int, _frame: Any) -> None:
        raise WorkerError("执行超时（%ss）" % WALL_SECONDS)

    try:
        signal.signal(signal.SIGALRM, on_alarm)
        signal.alarm(WALL_SECONDS)
        if hasattr(signal, "SIGXCPU"):
            signal.signal(signal.SIGXCPU, on_alarm)
    except Exception:
        pass


def cancel_requested(paths: Paths) -> bool:
    return os.path.exists(paths.cancel)


# ---------------------------------------------------------------------------
# ZIP 预检
# ---------------------------------------------------------------------------

def _zip_name_ok(name: str) -> bool:
    if not name or "\x00" in name or "\\" in name:
        return False
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return False
    parts = name.split("/")
    if ".." in parts:
        return False
    return True


def _zip_normalized(name: str) -> str:
    parts = [p for p in name.split("/") if p not in ("", ".")]
    return "/".join(parts).lower()


def _check_document_elements(root: Any) -> None:
    bad = set()
    for el in root.iter():
        ln = _local(el.tag)
        if ln in UNSUPPORTED_LOCAL_NAMES:
            bad.add(ln)
        elif ln == "pict":
            if not any(_local(x.tag) == "imagedata" for x in el.iter()):
                bad.add("pict-without-image")
        elif ln == "tbl":
            parent = el.getparent()
            while parent is not None:
                if _local(parent.tag) == "tbl":
                    bad.add("nested-table")
                    break
                parent = parent.getparent()
    if bad:
        raise WorkerError("DOCX 含无法保真元素: %s" % ", ".join(sorted(bad)))


def _check_relationships(name: str, data: bytes) -> None:
    root = secure_parse(data)
    ids = set()
    for rel in root.iter():
        if _local(rel.tag) != "Relationship":
            continue
        rid = rel.get("Id")
        if rid:
            if rid in ids:
                raise WorkerError("%s 存在重复关系 Id" % name)
            ids.add(rid)
        if (rel.get("TargetMode") or "").lower() == "external":
            raise WorkerError("%s 含外部关系" % name)
        typ = (rel.get("Type") or "").lower()
        if any(typ.endswith(x) for x in ("/oleobject", "/package", "/externallink",
                                         "/attachedtemplate")):
            raise WorkerError("%s 含 OLE/外部链接关系" % name)
        target = rel.get("Target") or ""
        if not target:
            raise WorkerError("%s 含空关系目标" % name)
        if re.match(r"^(file|https?|ftp|mailto):", target, re.I):
            raise WorkerError("%s 含绝对/外部关系目标" % name)
        if target.startswith("/") or re.match(r"^[A-Za-z]:", target):
            raise WorkerError("%s 含绝对关系目标" % name)
        # 关系目标不得越出 OPC 包根（模板合法使用 ../customXml/...）。
        base_depth = max(0, len(name.split("/")) - 2)
        depth = base_depth
        for part in target.split("/"):
            if part == "..":
                depth -= 1
                if depth < 0:
                    raise WorkerError("%s 关系目标路径穿越" % name)
            elif part not in ("", "."):
                depth += 1


def inspect_zip(path: str) -> Dict[str, Any]:
    """流式检查 ZIP/OOXML，不 extractall。返回 document/styles/rels 字节。"""
    if not zipfile.is_zipfile(path):
        raise WorkerError("不是合法 ZIP/DOCX")
    try:
        zf = zipfile.ZipFile(path, "r", allowZip64=True)
    except Exception as exc:
        raise WorkerError("ZIP 打开失败: %s" % exc.__class__.__name__) from exc

    with zf:
        infos = zf.infolist()
        if not infos:
            raise WorkerError("ZIP 为空")
        if len(infos) > ZIP_MAX_ENTRIES:
            raise WorkerError("ZIP entry 数超过 %d" % ZIP_MAX_ENTRIES)

        names = []
        seen = set()
        total = 0
        for info in infos:
            name = info.filename
            if not _zip_name_ok(name):
                raise WorkerError("ZIP entry 路径非法")
            norm = _zip_normalized(name)
            if norm in seen:
                raise WorkerError("ZIP 含重复 entry")
            seen.add(norm)
            names.append(name)
            if info.flag_bits & 0x1:
                raise WorkerError("ZIP 含加密 entry")
            if info.is_dir():
                continue
            total += info.file_size
            if total > ZIP_MAX_TOTAL:
                raise WorkerError("ZIP 展开超过 80MiB")
            low = name.lower()
            if low.endswith((".xml", ".rels")) and info.file_size > ZIP_MAX_XML:
                raise WorkerError("单个 XML 超过 5MiB")
            if info.file_size > 0 and info.compress_size == 0:
                raise WorkerError("ZIP entry 压缩信息非法")
            if (info.file_size >= ZIP_RATIO_MIN_SIZE and info.compress_size > 0 and
                    info.file_size / info.compress_size > ZIP_MAX_RATIO):
                raise WorkerError("ZIP 压缩比异常")
            if any(x in low for x in ("vbaproject", "vbadata", "activex",
                                      "word/embeddings/", "oleobject")):
                raise WorkerError("ZIP 含宏/OLE 部件")

        required = {"[Content_Types].xml", "word/document.xml"}
        if not required.issubset(set(names)):
            raise WorkerError("DOCX 缺少必需部件")

        keep = {}
        rels = {}
        for info in infos:
            if info.is_dir():
                continue
            name = info.filename
            low = name.lower()
            is_xml = low.endswith((".xml", ".rels"))
            # 所有 XML 都读入内存做 DTD/实体扫描；单 entry 已限制 5MiB。
            keep_this = is_xml
            buf = bytearray()
            crc = 0
            got = 0
            try:
                with zf.open(info, "r") as f:
                    while True:
                        chunk = f.read(1024 * 1024)
                        if not chunk:
                            break
                        got += len(chunk)
                        if got > info.file_size:
                            raise WorkerError("ZIP entry 实际大小超过声明")
                        crc = _crc32(chunk, crc)
                        if keep_this:
                            buf.extend(chunk)
            except WorkerError:
                raise
            except Exception as exc:
                raise WorkerError("ZIP entry 读取失败: %s" % exc.__class__.__name__) from exc
            if got != info.file_size:
                raise WorkerError("ZIP entry 大小不一致")
            if crc != info.CRC:
                raise WorkerError("ZIP entry CRC 校验失败")
            if is_xml:
                data = bytes(buf)
                low_data = data.lower()
                if b"<!doctype" in low_data or b"<!entity" in low_data:
                    raise WorkerError("XML 含 DTD/实体声明")
                if name == "word/document.xml":
                    keep[name] = data
                elif name == "word/styles.xml":
                    keep[name] = data
                elif name == "[Content_Types].xml":
                    keep[name] = data
                    ct = data.lower()
                    if b"macroenabled" in ct or b"vbaproject" in ct:
                        raise WorkerError("Content_Types 声明宏")
                if low.endswith(".rels"):
                    _check_relationships(name, data)
                    rels[name] = data

        doc_xml = keep.get("word/document.xml")
        if not doc_xml:
            raise WorkerError("word/document.xml 读取失败")
        root = secure_parse(doc_xml)
        if _local(root.tag) != "document":
            raise WorkerError("word/document.xml 根元素异常")
        _check_document_elements(root)

        styles = keep.get("word/styles.xml")
        if not styles:
            raise WorkerError("缺少 word/styles.xml")
        secure_parse(styles)

        return {
            "entries": len(infos),
            "total_uncompressed": total,
            "document_xml": doc_xml,
            "styles_xml": styles,
            "rels": rels,
        }


def _crc32(chunk: bytes, crc: int) -> int:
    return zlib.crc32(chunk, crc) & 0xFFFFFFFF


def validate_structure(meta: Dict[str, Any],
                       require_firstline560: bool = True) -> Dict[str, str]:
    """检查 4 节 / A4 / afff 14pt / line460；输出额外要求 firstLine560。"""
    root = secure_parse(meta["document_xml"])
    sects = [el for el in root.iter() if _local(el.tag) == "sectPr"]
    if len(sects) != 4:
        raise WorkerError("模板/输出节数不是 4（实际 %d）" % len(sects))
    for sect in sects:
        pg = next((c for c in sect if _local(c.tag) == "pgSz"), None)
        if pg is None:
            raise WorkerError("缺少页面尺寸")
        w = pg.get("{%s}w" % W_NS)
        h = pg.get("{%s}h" % W_NS)
        if w != "11906" or h != "16838":
            raise WorkerError("页面不是 A4")

    styles = secure_parse(meta["styles_xml"])
    afff = None
    for el in styles.iter():
        if _local(el.tag) == "style" and el.get("{%s}styleId" % W_NS) == "afff":
            afff = el
            break
    if afff is None:
        raise WorkerError("缺少 afff 正文样式")
    sz = afff.find(".//{%s}sz" % W_NS)
    spacing = afff.find(".//{%s}spacing" % W_NS)
    ind = afff.find(".//{%s}ind" % W_NS)
    if sz is None or sz.get("{%s}val" % W_NS) != "28":
        raise WorkerError("afff 字号不是 14pt")
    if (spacing is None or spacing.get("{%s}line" % W_NS) != "460" or
            spacing.get("{%s}lineRule" % W_NS) != "exact"):
        raise WorkerError("afff 行距不是 460/exact")
    first_line = ind.get("{%s}firstLine" % W_NS) if ind is not None else None
    if require_firstline560:
        if first_line != "560":
            raise WorkerError("afff 首行缩进不是 560")
    else:
        # 模板原始值 200，fill_template 运行时改为 560；两者都接受。
        if first_line not in ("200", "560"):
            raise WorkerError("afff 首行缩进异常")
    return {"sections": "4", "page": "A4", "afff": "14pt/460/%s" % (first_line or "?")}


# ---------------------------------------------------------------------------
# 技能加载
# ---------------------------------------------------------------------------

def resolve_skill_dir(test_mode: bool) -> str:
    skill_dir = DEFAULT_SKILL_DIR
    if test_mode:
        override = os.environ.get(TEST_SKILL_ENV)
        if override:
            skill_dir = override
    if not os.path.isabs(skill_dir) or not os.path.isdir(skill_dir):
        raise WorkerError("技能目录不存在")
    if os.path.islink(skill_dir):
        raise WorkerError("技能目录不允许是符号链接")
    return os.path.realpath(skill_dir)


def verify_skill_files(skill_dir: str) -> Dict[str, str]:
    hashes = {}
    for name, expected in EXPECTED_SHA256.items():
        path = os.path.join(skill_dir, name)
        if not os.path.isfile(path):
            raise WorkerError("技能文件缺失: %s" % name)
        actual = sha256_file(path)
        if actual != expected:
            raise WorkerError("技能文件哈希不匹配: %s" % name)
        hashes[name] = actual
    return hashes


def load_skill_modules(skill_dir: str) -> Tuple[Any, Any]:
    skill_root = os.path.realpath(skill_dir)

    def load(name: str, filename: str):
        path = os.path.join(skill_dir, filename)
        real = os.path.realpath(path)
        if not _is_within(real, skill_root):
            raise WorkerError("技能模块路径越界")
        spec = importlib.util.spec_from_file_location("_tpl_worker_%s" % name, real)
        if spec is None or spec.loader is None:
            raise WorkerError("无法加载技能模块: %s" % filename)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        if os.path.realpath(getattr(module, "__file__", "")) != real:
            raise WorkerError("技能模块加载路径异常")
        return module

    split_mod = load("split_apps", "split_apps.py")
    fill_mod = load("fill_template", "fill_template.py")
    for name in ("locate_boundaries", "split_docx", "write_subset"):
        if not callable(getattr(split_mod, name, None)):
            raise WorkerError("split_apps 缺少 %s" % name)
    for name in ("parse_source", "fill_template"):
        if not callable(getattr(fill_mod, name, None)):
            raise WorkerError("fill_template 缺少 %s" % name)
    if getattr(fill_mod, "CLAIM_FIXES", None) != {}:
        raise WorkerError("fill_template.CLAIM_FIXES 非空，拒绝套用案件特定替换")
    if getattr(split_mod, "CLAIM_FIXES", {}) != {}:
        raise WorkerError("split_apps.CLAIM_FIXES 非空，拒绝套用案件特定替换")
    if list(getattr(fill_mod, "LEVEL1_ORDER", [])) != LEVEL1_ORDER:
        raise WorkerError("技能章节顺序与 worker 预期不一致")
    if getattr(fill_mod, "BODY_STYLE", "") != "afff":
        raise WorkerError("技能正文样式不是 afff")
    return split_mod, fill_mod


def docx_qn():
    from docx.oxml.ns import qn
    return qn


def docx_runtime_versions() -> Dict[str, str]:
    import docx
    import lxml
    return {
        "python": "%d.%d.%d" % sys.version_info[:3],
        "docx": getattr(docx, "__version__", "unknown"),
        "lxml": getattr(lxml, "__version__", "unknown"),
    }


def harden_docx_parser() -> None:
    """在 python-docx 的解析器上补 no_network（其自身已 resolve_entities=False）。"""
    try:
        from docx.oxml import parser as docx_parser
        parser = docx_parser.oxml_parser
        try:
            parser.no_network = True  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            parser.resolve_entities = False  # type: ignore[attr-defined]
        except Exception:
            pass
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 边界定位与计划
# ---------------------------------------------------------------------------

def canonical_section_marker(text: str) -> Optional[str]:
    """Recognize standalone structural labels only; never normalize body text."""
    compact = "".join(unicodedata.normalize("NFKC", text).split())
    compact = compact.replace("【", "[").replace("】", "]")
    groups = ((BODY_MARKERS, "说明书"), (CLAIM_MARKERS, "权利要求书"),
              (ABSTRACT_MARKERS, "摘要"), (FIG_MARKERS, "附图"))
    for markers, target in groups:
        if compact in {"".join(m.split()) for m in markers}:
            return target
    if compact in {"权利要求的范围", "[权利要求的范围]",
                   "[文件名]权利要求的范围", "[文件名][权利要求的范围]",
                   "文件名]权利要求的范围", "[文件名]权利要求书",
                   "[文件名][权利要求书]"}:
        return "权利要求书"
    for marker in LEVEL1_ALL:
        if compact == "".join(marker.split()):
            return marker
    return None


def _ascii_num(raw: str) -> int:
    return int("".join(unicodedata.normalize("NFKC", c) if c.isdigit() else c for c in raw))


def _paragraph_entries(body: Any, qn: Any) -> List[Tuple[Any, str]]:
    return [(child, _element_text(child, qn)) for child in body if child.tag == qn("w:p")]


def _section_present(body: Any, qn: Any, target: str) -> bool:
    return any(canonical_section_marker(text) == target
               for _elem, text in _paragraph_entries(body, qn))


def _insert_heading(body: Any, qn: Any, anchor: Any, text: str, after: bool = False) -> None:
    """Insert a plain heading paragraph next to anchor; only text runs, no styling copied."""
    from lxml import etree
    para = etree.SubElement(body, qn("w:p"))
    run = etree.SubElement(para, qn("w:r"))
    node = etree.SubElement(run, qn("w:t"))
    node.text = text
    if after:
        anchor.addnext(para)
    else:
        anchor.addprevious(para)


def _claim_run(entries: Sequence[Tuple[Any, str]]) -> Tuple[Any, Any]:
    """Locate a strict consecutive claim list (1、2、…) that follows the description.

    Returns (first_element, last_element) or (None, None). Requires a dependent claim
    or a long run of substantial paragraphs so ordinary numbered lists are not mistaken.
    """
    last_desc = None
    for idx, (_elem, text) in enumerate(entries):
        if re.match(r"^\s*[\[【][0-9０-９]{2,4}[\]】]\s*$", text.strip()):
            last_desc = idx
    for start in range(0 if last_desc is None else last_desc + 1, len(entries)):
        m = NUM_CLAIM_RE.match(entries[start][1])
        if not m or _ascii_num(m.group(1)) != 1:
            continue
        run = [start]
        expect = 2
        for pos in range(start + 1, len(entries)):
            nxt = NUM_CLAIM_RE.match(entries[pos][1])
            if nxt and _ascii_num(nxt.group(1)) == expect:
                run.append(pos)
                expect += 1
                continue
            break
        if len(run) < 2:
            continue
        texts = [entries[k][1].strip() for k in run]
        if len(texts[0]) < 15:
            continue
        dependent = any(("根据权利要求" in t or "如权利要求" in t or "根据前述" in t)
                        for t in texts[1:])
        substantial = len(run) >= 3 and all(len(t) >= 30 and t.endswith(("。", ".")) for t in texts)
        if not (dependent or substantial):
            continue
        return entries[run[0]][0], entries[run[-1]][0]
    return None, None


def _last_claim_element(body: Any, qn: Any) -> Any:
    seen = False
    last = None
    for elem, text in _paragraph_entries(body, qn):
        if not seen:
            seen = canonical_section_marker(text) == "权利要求书"
            continue
        if NUM_CLAIM_RE.match(text):
            last = elem
    return last


def _abstract_element(entries: Sequence[Tuple[Any, str]], after: Any) -> Any:
    """Find the abstract block that follows the claims and lacks its own heading."""
    tail: List[Tuple[Any, str]] = []
    started = False
    for elem, text in entries:
        if started:
            tail.append((elem, text))
        elif elem is after:
            started = True
    for idx, (elem, text) in enumerate(tail):
        if text.strip().startswith(ABSTRACT_LEAD):
            if idx and tail[idx - 1][1].strip().startswith(("[文件名]", "【文件名】")):
                return tail[idx - 1][0]
            return elem
    for elem, text in tail:
        if text.strip():
            return elem if re.match(r"^(本发明|本申请|本公开)", text.strip()) else None
    return None


def _merged_title(text: str) -> Optional[Tuple[str, Optional[str]]]:
    """'[发明的名称：X和技术领域]' -> ('X', '技术领域'); plain titles -> ('X', None)."""
    match = MERGED_TITLE_RE.match(text)
    if not match:
        return None
    inner = match.group(1).strip()
    for marker in sorted(LEVEL1_ALL, key=len, reverse=True):
        bare = "".join(marker.replace("[", "").replace("]", "").split())
        if bare and inner.endswith(bare) and len(inner) > len(bare):
            head = re.sub(r"[和及与、,，;；\s]+$", "", inner[: -len(bare)]).strip()
            if head:
                return head, bare
    return inner, None


def adapt_source_markers(src: str, destination: str) -> Tuple[str, int]:
    """Private parser copy: exact heading text only; every other package part stays byte-identical."""
    meta = inspect_zip(src)
    root = secure_parse(meta["document_xml"])
    qn = docx_qn()
    body = root.find(qn("w:body"))
    if body is None:
        raise WorkerError("源稿缺少文档正文")
    changed = 0
    for child in body:
        if child.tag != qn("w:p"):
            continue
        text_nodes = list(child.iter(qn("w:t")))
        text = "".join(n.text or "" for n in text_nodes)
        target = canonical_section_marker(text)
        if target is None:
            continue
        # Check ALL recognized headings, including already-canonical labels.
        # A heading sharing a paragraph with non-text content must not be erased.
        allowed = {"p", "pPr", "r", "rPr", "t"}
        for node in child.iter():
            if _local(node.tag) in allowed:
                continue
            if any(parent is not None and _local(parent.tag) in ("pPr", "rPr")
                   for parent in node.iterancestors()):
                continue
            raise WorkerError("章节标题混有非文本内容，请将标题单独成段")
        if target == text.strip():
            continue
        if not text_nodes:
            continue
        text_nodes[0].text = target
        for node in text_nodes[1:]:
            node.text = ""
        changed += 1

    # AI 译稿常把发明名称与首个章节标题并在同一段，且正文末尾缺「权利要求书」「摘要」标题。
    # 仅在此类结构明确可辨时补插标题段落，不改动任何原文文字。
    for elem, text in _paragraph_entries(body, qn):
        fixed = _merged_title(text)
        if fixed is None:
            continue
        name, trailing = fixed
        nodes = list(elem.iter(qn("w:t")))
        if not nodes or not name:
            break
        nodes[0].text = "[发明名称]" + name
        for node in nodes[1:]:
            node.text = ""
        changed += 1
        if trailing:
            _insert_heading(body, qn, elem, trailing, after=True)
            changed += 1
        break

    anchor = None
    if not _section_present(body, qn, "权利要求书"):
        start, end = _claim_run(_paragraph_entries(body, qn))
        if start is not None:
            _insert_heading(body, qn, start, "权利要求书")
            changed += 1
            anchor = end
    else:
        anchor = _last_claim_element(body, qn)
    if anchor is not None and not _section_present(body, qn, "摘要"):
        abstract = _abstract_element(_paragraph_entries(body, qn), anchor)
        if abstract is not None:
            _insert_heading(body, qn, abstract, "摘要")
            changed += 1
    if not changed:
        return src, 0
    from lxml import etree
    if os.path.islink(destination) or os.path.realpath(destination) == os.path.realpath(src):
        raise WorkerError("章节适配副本路径无效")
    document_xml = etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(destination, "w") as zout:
        for entry in zin.infolist():
            data = document_xml if entry.filename == "word/document.xml" else zin.read(entry.filename)
            zout.writestr(entry, data)
    inspect_zip(destination)
    return destination, changed


def reject_untranslated_source(src: str) -> None:
    """Reject a Japanese original, not an incidental Japanese reference in a translation."""
    root = secure_parse(inspect_zip(src)["document_xml"])
    qn = docx_qn()
    texts = [_element_text(p, qn) for p in root.iter(qn("w:p"))]
    structural = {"特許請求の範囲", "[特許請求の範囲]", "[書類名]特許請求の範囲"}
    has_japanese_claim_heading = any(
        "".join(unicodedata.normalize("NFKC", t).split()).replace("【", "[").replace("】", "]")
        in structural for t in texts)
    total = sum(len(t) for t in texts)
    kana = sum(len(re.findall(r"[ぁ-ゖァ-ヺ]", t)) for t in texts)
    if has_japanese_claim_heading and kana >= 50 and kana / max(total, 1) >= 0.05:
        raise WorkerError("源稿为日文原稿；新申请套模板不执行翻译，请上传中文译稿 DOCX 后重新提交")


def locate_document_boundaries(src: str, split_mod: Any) -> Dict[str, Any]:
    from docx import Document
    doc = Document(src)
    body = doc.element.body
    content = [c for c in body.iterchildren() if _local(c.tag) != "sectPr"]
    texts = []
    for child in content:
        if _local(child.tag) == "p":
            text = (split_mod.get_text(child) or "").strip()
            texts.append(canonical_section_marker(text) or text)
        else:
            texts.append("")
    starts, reasons = split_mod.locate_boundaries(content, texts)
    starts = sorted(set(int(x) for x in starts))
    # The packaged detector can treat a plain 附图 marker following 选择图 as a title.
    # Adapter excludes known structural markers; source skill bytes stay unchanged.
    structural=BODY_MARKERS | CLAIM_MARKERS | ABSTRACT_MARKERS | FIG_MARKERS | LEVEL1_ALL
    adapted=[]
    for s in starts:
        if s==0:
            adapted.append(s)
        elif 0<=s<len(texts) and texts[s] not in structural:
            adapted.append(s)
        elif 0<=s<len(texts) and texts[s] in BODY_MARKERS:
            # Repeated 说明书 after an abstract introduces a new item, not a figure.
            # Preserve that marker in the confirmed slice; validate a real title follows.
            j=next((i for i in range(s+1,len(texts)) if texts[i]),None)
            if j is not None and texts[j] not in structural and len(texts[j])<=160:
                adapted.append(s)
    starts=sorted(set(adapted))
    if not starts or starts[0] != 0:
        raise WorkerError("边界定位结果异常（首件不是 0）")
    if any(s < 0 or s >= len(content) for s in starts):
        raise WorkerError("边界索引越界")
    reason_map = {}
    for item in reasons or []:
        try:
            idx, title, why = item
        except Exception:
            continue
        reason_map[int(idx)] = (str(title), str(why))

    def first_title() -> Tuple[int, str]:
        for i, text in enumerate(texts):
            if not text:
                continue
            if (text in BODY_MARKERS or text in CLAIM_MARKERS or
                    text in ABSTRACT_MARKERS or text in FIG_MARKERS or
                    text in LEVEL1_ALL or CLAIM_NO_RE.match(text)):
                continue
            if text.startswith("[发明名称]"):
                return i, text.replace("[发明名称]", "", 1).strip()
            if text.startswith("发明的名称"):
                return i, re.sub(r"^发明的名称\s*[:：]\s*", "", text).strip()
            return i, text
        return 0, texts[0] if texts else ""

    first_idx, first_title_text = first_title()
    boundaries = []
    for n, idx in enumerate(starts):
        if n == 0:
            title, why = first_title_text, "首件"
            paragraph = first_idx + 1
        else:
            title, why = reason_map.get(idx, (texts[idx] if idx < len(texts) else "", "后续标题"))
            paragraph = idx + 1
            if texts[idx] in BODY_MARKERS:
                j=next((i for i in range(idx+1,len(texts)) if texts[i]),idx)
                title=texts[j].replace('[发明名称]','',1).strip()
                why='前件摘要结束后的说明书与发明名称'
                paragraph=j+1
        boundaries.append({
            "index": idx,
            "paragraph": paragraph,
            "title": title or "",
            "reason": why,
        })
    return {"count": len(starts), "boundaries": boundaries, "content_len": len(content)}


def boundaries_hash(boundaries: Sequence[Dict[str, Any]]) -> str:
    return sha256_bytes(canonical_json(list(boundaries)).encode("utf-8"))


def input_hash(attempt: str, work: str, source: str, options: Dict[str, Any]) -> str:
    # Attempt identifies this subprocess result, not the durable task plan.
    # Resume uses a new attempt; source/options/boundaries and interrupt_id remain bound.
    payload = {
        "work": os.path.realpath(work),
        "source": source,
        "options": options,
    }
    return sha256_bytes(canonical_json(payload).encode("utf-8"))


def make_plan(attempt: str, source_sha: str, template_sha: str,
              skill_hashes: Dict[str, str], boundaries: Sequence[Dict[str, Any]],
              count: int, in_sha: str, interrupt_id: str,
              options: Dict[str, Any], status: str) -> Dict[str, Any]:
    return {
        "schema": "patent-template-worker-plan/1",
        "attempt": attempt,
        "status": status,
        "source": "file1.docx",
        "source_sha256": source_sha,
        "template_sha256": template_sha,
        "skill": skill_hashes,
        "input_sha256": in_sha,
        "boundaries_sha256": boundaries_hash(boundaries),
        "boundaries": list(boundaries),
        "count": count,
        "interrupt_id": interrupt_id,
        "options": options,
    }


def read_plan(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            plan = json.load(f)
    except Exception as exc:
        raise WorkerError("template-plan.json 缺失或损坏") from exc
    if not isinstance(plan, dict):
        raise WorkerError("template-plan.json 格式异常")
    return plan


# ---------------------------------------------------------------------------
# 源稿独立审计（未解析文字/丢表/图片）
# ---------------------------------------------------------------------------


def _marker_key(text: str) -> str:
    """标题归一：去空白、去任意 [xxx] 前缀或包裹括号，用于审计侧与解析侧同口径。"""
    t = (text or "").replace("\u3000", " ")
    t = re.sub(r"\s+", "", t)
    m = re.fullmatch(r"\[([^\]]{1,16})\]", t)
    if m:
        return m.group(1)
    return re.sub(r"^\[[^\]]{1,16}\]", "", t)


def _element_text(el: Any, qn: Any) -> str:
    return "".join(t.text or "" for t in el.iter(qn("w:t")))


def _image_rids(el: Any, qn: Any) -> List[str]:
    rids = []
    for node in el.iter():
        ln = _local(node.tag)
        if ln == "blip":
            rid = node.get(qn("r:embed"))
        elif ln == "imagedata":
            rid = node.get(qn("r:id"))
        else:
            rid = None
        if rid:
            rids.append(rid)
    return rids


def _image_hashes_from_el(el: Any, img_map: Dict[str, bytes], qn: Any) -> List[str]:
    out = []
    for rid in _image_rids(el, qn):
        blob = img_map.get(rid)
        if blob is None:
            raise WorkerError("图片关系缺失")
        out.append(sha256_bytes(blob))
    return out


def _count_vertalign_el(el: Any, qn: Any) -> Dict[str, int]:
    counts = {"superscript": 0, "subscript": 0}
    for node in el.iter(qn("w:vertAlign")):
        val = node.get(qn("w:val"))
        if val in counts:
            counts[val] += 1
    return counts


def _table_matrix(tbl: Any, qn: Any) -> List[List[str]]:
    rows = []
    for tr in tbl.findall(qn("w:tr")):
        cells = []
        for tc in tr.findall(qn("w:tc")):
            cells.append(_element_text(tc, qn))
        rows.append(cells)
    return rows


def ordered_blocks(parsed: Tuple[Any, Any, Any, Any, Any, Any]) -> List[Any]:
    _title, sections, claims, abstract, _img_map, preamble = parsed
    blocks = list(preamble)
    for key in LEVEL1_ORDER:
        blocks.extend(list(sections.get(key, [])))
    blocks.extend(list(claims))
    blocks.extend(list(abstract))
    return blocks


def expected_content(parsed: Tuple[Any, Any, Any, Any, Any, Any], qn: Any) -> Dict[str, Any]:
    units: List[str] = []
    tables: List[List[List[str]]] = []
    image_hashes: List[str] = []
    va = {"superscript": 0, "subscript": 0}
    for block in ordered_blocks(parsed):
        kind = block[0]
        if kind == "para":
            text = "".join(t for k, t, _v in block[1] if k == "t" and t)
            units.append(text)
            for k, _t, v in block[1]:
                if k == "t" and v in va:
                    va[v] += 1
        elif kind == "copy":
            el = block[1]
            units.append(_element_text(el, qn))
            image_hashes.extend(_image_hashes_from_el(el, parsed[4], qn))
            sub = _count_vertalign_el(el, qn)
            va["superscript"] += sub["superscript"]
            va["subscript"] += sub["subscript"]
        elif kind == "tbl":
            el = block[1]
            matrix = _table_matrix(el, qn)
            tables.append(matrix)
            for row in matrix:
                units.extend(row)
            image_hashes.extend(_image_hashes_from_el(el, parsed[4], qn))
            sub = _count_vertalign_el(el, qn)
            va["superscript"] += sub["superscript"]
            va["subscript"] += sub["subscript"]
    normalized_units = [norm_text(u) for u in units if norm_text(u)]
    return {
        "units": normalized_units,
        "sequence": "".join(normalized_units),
        "tables": tables,
        "image_hashes": image_hashes,
        "vertalign": va,
    }


def scan_source_accounting(src: str, parsed: Tuple[Any, Any, Any, Any, Any, Any],
                           qn: Any) -> Dict[str, Any]:
    """独立扫描源稿，检测 parse_source 未解析的文字、丢表、丢图。"""
    from docx import Document
    doc = Document(src)
    body = doc.element.body
    accounted = set()

    def add_accounted(text: str) -> None:
        n = norm_text(text, select_fig=True)
        if n:
            accounted.add(n)

    def is_accounted(text: str) -> bool:
        n = norm_text(text, select_fig=True)
        if not n:
            return True
        return n in accounted

    for block in ordered_blocks(parsed):
        if block[0] == "para":
            add_accounted("".join(t for k, t, _v in block[1] if k == "t" and t))
        elif block[0] == "copy":
            add_accounted(_element_text(block[1], qn))
        elif block[0] == "tbl":
            for row in _table_matrix(block[1], qn):
                for cell in row:
                    add_accounted(cell)
    # parse_source 会给带 [权利要求N] 标记的权项加“N、”前缀；源段落本身不带前缀。
    for block in list(parsed[2]):
        if block[0] == "para":
            text = "".join(t for k, t, _v in block[1] if k == "t" and t)
            stripped = re.sub(r"^[0-9０-９]+\s*[、.．]", "", text, count=1)
            if stripped != text:
                add_accounted(stripped)
    add_accounted(str(parsed[0] or ""))

    zone = "body"
    unparsed: List[int] = []
    source_tables = 0
    source_images: List[str] = []
    figures_skipped = 0
    p_index = 0

    for child in body.iterchildren():
        tag = _local(child.tag)
        if tag == "tbl":
            if zone == "figures":
                continue
            source_tables += 1
            for tc in child.iter(qn("w:tc")):
                cell = _element_text(tc, qn)
                if cell.strip() and norm_text(cell, select_fig=True) not in accounted:
                    unparsed.append(p_index)
            for rid in _image_rids(child, qn):
                blob = parsed[4].get(rid)
                if blob is None:
                    raise WorkerError("源稿图片关系缺失")
                source_images.append(sha256_bytes(blob))
            continue
        if tag != "p":
            continue
        p_index += 1
        txt = _element_text(child, qn)
        ts = canonical_section_marker(txt) or txt.strip()
        if ts in FIG_MARKERS:
            zone = "figures"
            continue
        if zone == "figures":
            figures_skipped += 1
            continue
        # 图片先于空文本判断收集：纯图片段没有 w:t，不能被当作空段跳过。
        for rid in _image_rids(child, qn):
            blob = parsed[4].get(rid)
            if blob is None:
                raise WorkerError("源稿图片关系缺失")
            source_images.append(sha256_bytes(blob))
        _mk = _marker_key(ts)
        if _mk in _CLAIM_MARK_KEYS:
            zone = "claims"
            continue
        if _mk in _ABSTRACT_MARK_KEYS:
            zone = "abstract"
            continue
        if _mk in _BODY_MARK_KEYS:
            zone = "body"
            continue
        if ts.startswith("[发明名称]") or ts.startswith("发明的名称"):
            continue
        merged = _merged_title(ts)
        if merged is not None and merged[0] == str(parsed[0] or "").strip():
            continue  # 合并标题段：名称已作为发明名称取用，尾随章节标题已在适配副本补插
        if ts in LEVEL1_ALL:
            continue
        if CLAIM_NO_RE.match(ts) or re.match(r'^[0-9０-９]+\s*[.．]', ts):
            continue
        if not ts:
            continue
        if not is_accounted(ts):
            unparsed.append(p_index)

    return {
        "unparsed_paragraphs": unparsed,
        "source_tables": source_tables,
        "source_images": source_images,
        "figures_skipped": figures_skipped,
    }


# ---------------------------------------------------------------------------
# 输出核验
# ---------------------------------------------------------------------------

def _output_body_text(body: Any, qn: Any) -> Tuple[str, List[str]]:
    chunks = []
    paragraphs = []
    for child in body.iterchildren():
        tag = child.tag
        if tag == qn("w:p"):
            text = _element_text(child, qn)
            paragraphs.append(text)
            chunks.append(text)
        elif tag == qn("w:tbl"):
            chunks.append("".join(t.text or "" for t in child.iter(qn("w:t"))))
    return "".join(chunks), paragraphs


def _output_tables(body: Any, qn: Any) -> List[List[List[str]]]:
    return [_table_matrix(child, qn) for child in body.iterchildren()
            if child.tag == qn("w:tbl")]


def _output_images(doc: Any, qn: Any) -> List[str]:
    hashes = []
    rels = doc.part.rels
    for node in doc.element.body.iter():
        ln = _local(node.tag)
        if ln == "blip":
            rid = node.get(qn("r:embed"))
        elif ln == "imagedata":
            rid = node.get(qn("r:id"))
        else:
            rid = None
        if not rid:
            continue
        if rid not in rels:
            raise VerificationError("输出图片关系缺失")
        rel = rels[rid]
        if getattr(rel, "is_external", False) or getattr(rel, "target_part", None) is None:
            raise VerificationError("输出图片关系为外部/无效")
        hashes.append(sha256_bytes(rel.target_part.blob))
    return hashes


def _table_layout(tbl: Any, qn: Any) -> Any:
    # Row/cell text is checked separately; this binds grid widths and merge semantics.
    selected=('tblGrid','gridCol','gridSpan','vMerge','hMerge','gridBefore','gridAfter','tblLayout')
    return [(n.tag,tuple(sorted(n.attrib.items()))) for n in tbl.iter() if n.tag.split('}')[-1] in selected]


def _expected_filled_text(parsed: Any, template_path: str, title: str, qn: Any) -> str:
    from docx import Document
    def blocks_text(blocks):
        return ''.join(''.join(t or '' for kind,t,_va in b[1] if kind=='t') if b[0]=='para' else _element_text(b[1],qn) for b in blocks)
    result=[];current=None;title_replaced=False
    for el in Document(template_path).element.body:
        if el.tag!=qn('w:p'):
            result.append(_element_text(el,qn));continue
        text=_element_text(el,qn);trim=text.strip()
        label=trim.strip('[]')
        if label in LEVEL1_ORDER:
            current=label
            if current=='技术领域':result.append(blocks_text(parsed[5]))
        elif norm_text(trim)==norm_text('权利要求书'):current='claims'
        elif norm_text(trim)==norm_text('说明书摘要'):current='abstract'
        if trim in ('开始（删除）','开始(删除)'):
            blocks=parsed[2] if current=='claims' else parsed[3] if current=='abstract' else parsed[1].get(current,[])
            result.append(blocks_text(blocks));continue
        if trim in ('结束（删除）','结束(删除)') or trim.startswith('本申请以日本专利申请'):continue
        if trim=='半导体装置' and not title_replaced:text=title;title_replaced=True
        result.append(text)
    return norm_text(''.join(result))


def verify_output(item_path: str, parsed: Tuple[Any, Any, Any, Any, Any, Any],
                  out_path: str, title: str, qn: Any,
                  checks: Optional[Dict[str, str]] = None, template_path: Optional[str] = None) -> Dict[str, str]:
    checks = checks if checks is not None else {}

    meta = inspect_zip(out_path)
    checks["zip_output"] = "pass"

    struct = validate_structure(meta)
    checks["structure"] = "pass: 4节/A4"
    checks["style_afff"] = "pass: 14pt/line460/firstLine560"

    from docx import Document
    doc = Document(out_path)
    body = doc.element.body
    out_text, out_paras = _output_body_text(body, qn)

    placeholder = ("开始（删除）", "结束（删除）", "开始(删除)", "结束(删除)")
    if any(any(x in p for x in placeholder) for p in out_paras):
        raise VerificationError("输出残留红色开始/结束占位段", checks)
    checks["placeholders"] = "pass"

    expected = expected_content(parsed, qn)
    out_norm = norm_text(out_text)
    for idx, unit in enumerate(expected["units"]):
        if unit and unit not in out_norm:
            raise VerificationError("正文文字守恒失败：第 %d 个文本单元缺失" % (idx + 1), checks)
    if not is_subsequence(expected["sequence"], out_norm):
        raise VerificationError("正文顺序/完整性校验失败", checks)
    checks["text"] = "pass: %d parsed chars retained in order" % len(expected["sequence"])
    if template_path is not None:
        if out_norm != _expected_filled_text(parsed,template_path,title,qn):
            raise VerificationError('输出与模板骨架及已解析分章节内容不一致（多字、缺字或错章节）',checks)
        checks['full_text_layout']='pass: exact normalized template/body sequence'

    out_tables = _output_tables(body, qn)
    if len(out_tables) != len(expected["tables"]):
        raise VerificationError(
            "表格数量不一致：源 %d / 输出 %d" % (len(expected["tables"]), len(out_tables)), checks)
    for i, (src_tbl, out_tbl) in enumerate(zip(expected["tables"], out_tables), 1):
        if len(src_tbl) != len(out_tbl):
            raise VerificationError("第 %d 个表格行数不一致" % i, checks)
        for r, (src_row, out_row) in enumerate(zip(src_tbl, out_tbl), 1):
            if len(src_row) != len(out_row):
                raise VerificationError("第 %d 个表格第 %d 行列数不一致" % (i, r), checks)
            for c, (a, b) in enumerate(zip(src_row, out_row), 1):
                if norm_text(a) != norm_text(b):
                    raise VerificationError(
                        "第 %d 个表格第 %d 行第 %d 列文字不一致" % (i, r, c), checks)
    source_layout=[_table_layout(b[1],qn) for b in ordered_blocks(parsed) if b[0]=='tbl']
    target_layout=[_table_layout(el,qn) for el in body if el.tag==qn('w:tbl')]
    if source_layout!=target_layout:raise VerificationError('表格网格或合并单元格结构不一致',checks)
    checks["tables"] = "pass: %d incl. grid/merges" % len(out_tables)

    out_images = _output_images(doc, qn)
    if Counter(out_images) != Counter(expected["image_hashes"]):
        raise VerificationError(
            "图片数量/哈希不一致：源 %d / 输出 %d" %
            (len(expected["image_hashes"]), len(out_images)), checks)
    checks["images"] = "pass: %d" % len(out_images)

    out_va = {"superscript": 0, "subscript": 0}
    for node in body.iter(qn("w:vertAlign")):
        val = node.get(qn("w:val"))
        if val in out_va:
            out_va[val] += 1
    if out_va != expected["vertalign"]:
        raise VerificationError(
            "上下标统计不一致：源 %s / 输出 %s" % (expected["vertalign"], out_va), checks)
    checks["vertalign"] = "pass: sup=%d, sub=%d" % (
        out_va["superscript"], out_va["subscript"])

    title_norm = norm_text(title)
    if not title_norm or title_norm not in out_norm:
        raise VerificationError("输出未找到发明名称", checks)
    if title.strip() != "半导体装置" and any(p.strip() == "半导体装置" for p in out_paras):
        raise VerificationError("模板示例发明名称未替换", checks)
    checks["title"] = "pass"
    return checks


# ---------------------------------------------------------------------------
# 报告与切分核对材料
# ---------------------------------------------------------------------------

def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _download_name(name: str) -> str:
    base = os.path.basename(name)
    if not base or base != name or "\x00" in base:
        return "download"
    return base


def render_split_review(attempt: str, source_sha: str,
                        boundaries: Sequence[Dict[str, Any]]) -> Tuple[str, str]:
    data = {
        "schema": "patent-template-split-review/1",
        "attempt": attempt,
        "source": "file1.docx",
        "source_sha256": source_sha,
        "detected": len(boundaries),
        "boundaries": list(boundaries),
        "note": "尚未拆分、尚未套模板。确认后才会在私有 state/split 中拆分。",
    }
    rows = []
    for n, b in enumerate(boundaries, 1):
        rows.append(
            "<tr><td>%d</td><td>%s</td><td>%d</td><td>%s</td></tr>" % (
                n, _esc(b.get("title", "")), int(b.get("paragraph", 0)),
                _esc(b.get("reason", "")),
            )
        )
    html_doc = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>申请切分核对</title>
<style>
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;margin:24px;color:#1f2328;background:#fff}
h1{font-size:20px} table{border-collapse:collapse;width:100%%;margin-top:12px}
th,td{border:1px solid #d0d7de;padding:8px;text-align:left;font-size:14px;vertical-align:top}
th{background:#f6f8fa} .note{color:#57606a;font-size:13px;line-height:1.6}
</style></head><body>
<h1>申请切分核对</h1>
<p class="note">源文件：file1.docx ｜ 检测到 <strong>%d</strong> 件申请 ｜ attempt：%s</p>
<table><thead><tr><th>序号</th><th>发明名称（源稿段标题）</th><th>段号</th><th>依据</th></tr></thead>
<tbody>%s</tbody></table>
<p class="note">%s</p>
<p class="note">请回复精确文本「确认拆分」继续，或「取消」终止。本页不含源稿正文。</p>
</body></html>
""" % (len(boundaries), _esc(attempt), "".join(rows), _esc(data["note"]))
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n", html_doc


def render_report(report: Dict[str, Any]) -> Tuple[str, str]:
    json_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"

    item_rows = []
    check_rows = []
    for item in report.get("items", []):
        sec = item.get("sections", {})
        item_rows.append(
            "<tr><td>%d</td><td>%s</td><td>%s</td>%s<td>%d</td><td>%d</td><td>%d</td><td>%d</td></tr>" % (
                int(item.get("no", 0)),
                _esc(item.get("output", "")),
                _esc(item.get("title", "")),
                "".join("<td>%d</td>" % int(sec.get(k, 0)) for k in LEVEL1_ORDER),
                int(item.get("claims_blocks", 0)),
                int(item.get("abstract_blocks", 0)),
                int(item.get("tables", 0)),
                int(item.get("images", 0)),
            )
        )
        checks = item.get("checks", {})
        for key, value in checks.items():
            check_rows.append(
                "<tr><td>%d</td><td>%s</td><td>%s</td></tr>" % (
                    int(item.get("no", 0)), _esc(key), _esc(value))
            )

    boundary_rows = []
    for n, b in enumerate(report.get("boundaries", []), 1):
        boundary_rows.append(
            "<tr><td>%d</td><td>%s</td><td>%d</td><td>%s</td></tr>" % (
                n, _esc(b.get("title", "")), int(b.get("paragraph", 0)),
                _esc(b.get("reason", "")))
        )

    warning_items = "".join("<li>%s</li>" % _esc(w) for w in report.get("warnings", []))
    if not warning_items:
        warning_items = "<li>无</li>"

    download_items = []
    for item in report.get("items", []):
        name = _download_name(item.get("output", ""))
        download_items.append(
            '<li><a href="%s" download="%s">%s</a></li>' % (
                _esc(name), _esc(name), _esc(name))
        )

    skill = report.get("skill", {})
    runtime = report.get("runtime", {})
    source = report.get("source", {})
    template = report.get("template", {})
    budget = report.get("budget", {})

    html_doc = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>套模板核对报告</title>
<style>
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;margin:24px;color:#1f2328;background:#fff;line-height:1.55}
h1{font-size:22px;margin:0 0 8px} h2{font-size:16px;margin:24px 0 8px;border-bottom:1px solid #d8dee4;padding-bottom:6px}
table{border-collapse:collapse;width:100%%;margin-top:8px} th,td{border:1px solid #d0d7de;padding:7px;text-align:left;font-size:13px;vertical-align:top}
th{background:#f6f8fa} code{background:#f6f8fa;padding:1px 4px;border-radius:4px;font-size:12px}
.meta{color:#57606a;font-size:13px} .note{color:#57606a;font-size:13px;line-height:1.7}
pre{background:#f6f8fa;border:1px solid #d8dee4;border-radius:6px;padding:12px;white-space:pre-wrap;word-break:break-word;font-size:13px}
ul{margin:6px 0 6px 20px} li{margin:2px 0}
</style></head><body>
<h1>套模板核对报告</h1>
<p class="meta">attempt：%s ｜ 状态：%s ｜ 本报告包含案名、切分位置和核对统计，不展示全文</p>

<h2>技能与运行环境</h2>
<table><tbody>
<tr><th>技能</th><td>%s / %s</td></tr>
<tr><th>fill_template.py sha256</th><td><code>%s</code></td></tr>
<tr><th>split_apps.py sha256</th><td><code>%s</code></td></tr>
<tr><th>模板 sha256</th><td><code>%s</code></td></tr>
<tr><th>依赖</th><td>Python %s ｜ python-docx %s ｜ lxml %s</td></tr>
<tr><th>预算</th><td>模型 %d ｜ token %d ｜ tool_calls %d</td></tr>
</tbody></table>

<h2>源文件与模板</h2>
<table><tbody>
<tr><th>源文件</th><td>%s（%d bytes）</td></tr>
<tr><th>源文件 sha256</th><td><code>%s</code></td></tr>
<tr><th>模板</th><td>%s</td></tr>
<tr><th>拆分</th><td>%s</td></tr>
</tbody></table>

<h2>拆分边界</h2>
<table><thead><tr><th>序号</th><th>发明名称（源稿段标题）</th><th>段号</th><th>依据</th></tr></thead>
<tbody>%s</tbody></table>

<h2>每件结果</h2>
<table><thead><tr><th>件</th><th>输出</th><th>发明名称</th><th>技术领域</th><th>背景技术</th><th>发明内容</th><th>附图说明</th><th>具体实施方式</th><th>权项块</th><th>摘要块</th><th>表格</th><th>图片</th></tr></thead>
<tbody>%s</tbody></table>

<h2>核验明细</h2>
<table><thead><tr><th>件</th><th>检查项</th><th>结果</th></tr></thead>
<tbody>%s</tbody></table>

<h2>警告</h2>
<ul>%s</ul>

<h2>下载</h2>
<ul>%s</ul>

<h2>说明</h2>
<ul>
<li>不填附图：源稿附图区不套入成品，按技能既定规则处理。</li>
<li>不实质改写：仅执行技能既有确定性变换（段落号全半角、权项序号、选择图标记、软换行拆分、空白规范化）。</li>
<li>代理人复核：请代理人复核法律内容、权项引用、附图与版式后再提交。</li>
<li>本工具不调用模型，模型/token 费用为 0。</li>
</ul>
<p class="note">notes（原样记录，仅本报告可见）：</p>
<pre>%s</pre>
</body></html>
""" % (
        _esc(report.get("attempt", "")),
        _esc(report.get("status", "")),
        _esc(skill.get("name", "")), _esc(skill.get("version", "")),
        _esc(skill.get("fill_template_sha256", "")),
        _esc(skill.get("split_apps_sha256", "")),
        _esc(skill.get("template_sha256", "")),
        _esc(runtime.get("python", "")), _esc(runtime.get("docx", "")),
        _esc(runtime.get("lxml", "")),
        int(budget.get("models", 0)), int(budget.get("tokens", 0)),
        int(budget.get("tool_calls", 0)),
        _esc(source.get("name", "")), int(source.get("size", 0)),
        _esc(source.get("sha256", "")),
        _esc(template.get("name", "")),
        _esc(report.get("split", {}).get("summary", "")),
        "".join(boundary_rows),
        "".join(item_rows),
        "".join(check_rows),
        warning_items,
        "".join(download_items) or "<li>无</li>",
        _esc(report.get("notes", "")),
    )
    return json_text, html_doc


def write_split_review(paths: Paths, attempt: str, source_sha: str,
                       boundaries: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    json_text, html_doc = render_split_review(attempt, source_sha, boundaries)
    json_path = os.path.join(paths.out, SPLIT_JSON)
    html_path = os.path.join(paths.out, SPLIT_HTML)
    _atomic_write_text(json_path, json_text)
    _atomic_write_text(html_path, html_doc)
    return [_file_entry(html_path), _file_entry(json_path)]


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _write_outcome(paths: Paths, attempt: str, status: str,
                   files: Optional[List[Dict[str, Any]]] = None,
                   error: str = "",
                   pending: Optional[Dict[str, str]] = None) -> None:
    outcome: Dict[str, Any] = {
        "attempt": attempt,
        "status": status,
        "files": files or [],
        "error": error,
    }
    if pending is not None:
        outcome["pending"] = pending
    _atomic_write_json(paths.outcome, outcome)


def _cleanup_generated(paths: Paths) -> None:
    if os.path.isdir(paths.generated) and not os.path.islink(paths.generated):
        shutil.rmtree(paths.generated, ignore_errors=True)


def _cleanup_split_review(paths: Paths) -> None:
    """成品/失败/取消后移除暂停期的核对材料，避免 out 混入未登记文件。"""
    for name in (SPLIT_HTML, SPLIT_JSON):
        path = os.path.join(paths.out, name)
        if os.path.isfile(path) and not os.path.islink(path):
            try:
                os.remove(path)
            except OSError:
                pass


def _save_plan(paths: Paths, plan: Dict[str, Any]) -> None:
    _atomic_write_json(paths.plan, plan)


def _failed(paths: Paths, attempt: str, error: str,
            checks: Optional[Dict[str, str]] = None,
            budget: Optional[Budget] = None) -> None:
    _cleanup_generated(paths)
    _cleanup_split_review(paths)
    if budget is not None:
        try:
            budget.write()
        except Exception:
            pass
    payload = {
        "attempt": attempt,
        "status": STATUS_FAILED,
        "error": error,
        "checks": checks or {},
    }
    if budget is not None:
        payload["budget"] = budget.as_dict()
    try:
        _atomic_write_json(paths.failure, payload)
    except Exception:
        pass
    try:
        _write_outcome(paths, attempt, STATUS_FAILED, [], error)
    except Exception:
        pass


def _canceled(paths: Paths, attempt: str, budget: Optional[Budget] = None) -> None:
    _cleanup_generated(paths)
    _cleanup_split_review(paths)
    if budget is not None:
        try:
            budget.write()
        except Exception:
            pass
    try:
        _write_outcome(paths, attempt, STATUS_CANCELED, [], "")
    except Exception:
        pass


def _paused(paths: Paths, attempt: str, files: List[Dict[str, Any]],
            interrupt_id: str, question: str, error: str = "",
            budget: Optional[Budget] = None) -> None:
    if budget is not None:
        try:
            budget.write()
        except Exception:
            pass
    try:
        _write_outcome(paths, attempt, STATUS_PAUSED, files, error,
                       {"interrupt_id": interrupt_id, "question": question})
    except Exception:
        pass


def _question(count: int) -> str:
    return ("检测到 %d 件申请，未生成成品。请回复「确认拆分」继续拆分并套模板，"
            "或回复「取消」终止。" % count)


def _split_items(paths: Paths, src: str, count: int, split_mod: Any, boundaries: Sequence[Dict[str,Any]]) -> List[str]:
    if count > MAX_ITEMS:
        raise WorkerError("超过 8 件上限")
    if os.path.islink(paths.split):
        raise WorkerError("state/split 不允许是符号链接")
    if os.path.isdir(paths.split):
        shutil.rmtree(paths.split, ignore_errors=True)
    os.makedirs(paths.split, exist_ok=True)
    from docx import Document
    from lxml import etree
    source_doc=Document(src)
    body=source_doc.element.body
    content=[c for c in body if _local(c.tag)!='sectPr']
    sect_pr=next((c for c in body if _local(c.tag)=='sectPr'),None)
    starts=[int(b['index']) for b in boundaries]
    if len(starts)!=count or not starts or starts[0]!=0 or starts!=sorted(set(starts)):
        raise WorkerError('确认边界结构无效')
    outs=[]
    try:
        for i,start in enumerate(starts):
            end=starts[i+1] if i+1<len(starts) else len(content)
            if start<0 or end>len(content) or start>=end:raise WorkerError('确认边界越界')
            out=os.path.join(paths.split,'%02d_单件源稿.docx'%(i+1))
            # Use the packaged writer with the exact confirmed indices, not a second detector run.
            split_mod.write_subset(src,out,set(range(start,end)),sect_pr)
            actual=[c for c in Document(out).element.body if _local(c.tag)!='sectPr']
            if len(actual)!=end-start or any(etree.tostring(a)!=etree.tostring(b) for a,b in zip(content[start:end],actual)):
                raise WorkerError('拆分输出与用户确认的原始内容片段不一致')
            outs.append(out)
    except Exception as exc:
        raise WorkerError('拆分失败: '+str(exc)) from exc
    if len(outs) != count:
        raise WorkerError("拆分件数与边界数不一致")
    if len(outs) > MAX_ITEMS:
        raise WorkerError("拆分结果超过 8 件")
    split_root = os.path.realpath(paths.split)
    checked = []
    for out in outs:
        real = os.path.realpath(str(out))
        if not _is_within(real, split_root):
            raise WorkerError("拆分输出越界")
        if os.path.islink(str(out)) or not os.path.isfile(real):
            raise WorkerError("拆分输出非法")
        inspect_zip(real)
        checked.append(real)
    return checked


def _process_items(paths: Paths, item_paths: Sequence[str], title_hint: str,
                   tpl: str, fill_mod: Any, split_mod: Any,
                   plan: Dict[str, Any], budget: Budget) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    qn = docx_qn()
    items_report: List[Dict[str, Any]] = []
    staged: List[Tuple[str, str]] = []
    warnings: List[str] = []

    for idx, item_path in enumerate(item_paths, 1):
        if cancel_requested(paths):
            raise _Canceled()
        budget.bump()
        inspect_zip(item_path)

        budget.bump()
        reject_untranslated_source(item_path)
        parser_path, marker_count = adapt_source_markers(
            item_path, os.path.join(paths.tmp, "%02d_source-markers.docx" % idx))
        try:
            parsed = fill_mod.parse_source(parser_path)
        except Exception as exc:
            raise WorkerError("第 %d 件解析失败: %s" % (idx, exc.__class__.__name__)) from exc
        if not isinstance(parsed, tuple) or len(parsed) != 6:
            raise WorkerError("第 %d 件 parse_source 返回结构异常" % idx)

        parsed_title = str(parsed[0] or "").strip()
        title = parsed_title
        title_source = "source"
        item_warnings: List[str] = []
        if not title:
            raise WorkerError("第 %d 件发明名称为空，拒绝生成" % idx)
        if title_hint.strip() and parsed_title and \
                norm_text(title_hint) != norm_text(parsed_title):
            item_warnings.append("用户提供的发明名称与源稿解析不一致，已保留源稿名称。")

        sections = parsed[1] if isinstance(parsed[1], dict) else {}
        claims = parsed[2] if isinstance(parsed[2], list) else []
        abstract = parsed[3] if isinstance(parsed[3], list) else []
        preamble = parsed[5] if isinstance(parsed[5], list) else []

        if not claims:
            raise WorkerError("第 %d 件权利要求为空：未识别到完整权利要求区；请核对中文译稿，将权利要求书或权利要求的范围标题单独成段，并提供完整权项与摘要后重新提交；未生成成品" % idx)
        if not abstract:
            raise WorkerError("第 %d 件摘要为空，拒绝生成不完整成品" % idx)
        for key in LEVEL1_ORDER:
            if not sections.get(key):
                if key == "发明内容":
                    item_warnings.append("发明内容为空：模板对应区未插入正文，请代理人确认源稿是否缺失该章节。")
                else:
                    item_warnings.append("%s为空：模板对应区未插入正文。" % key)

        budget.bump()
        accounting = scan_source_accounting(item_path, parsed, qn)
        if accounting["unparsed_paragraphs"]:
            raise WorkerError(
                "第 %d 件存在未解析文字（段 %s），拒绝静默丢失" % (
                    idx, ",".join(str(x) for x in accounting["unparsed_paragraphs"][:10])))
        expected_tables = sum(1 for b in ordered_blocks(parsed) if b[0] == "tbl")
        if accounting["source_tables"] != expected_tables:
            raise WorkerError(
                "第 %d 件表格丢失：源 %d / 解析 %d" % (
                    idx, accounting["source_tables"], expected_tables))
        expected_imgs = expected_content(parsed, qn)["image_hashes"]
        if Counter(accounting["source_images"]) != Counter(expected_imgs):
            raise WorkerError(
                "第 %d 件图片丢失：源 %d / 解析 %d" % (
                    idx, len(accounting["source_images"]), len(expected_imgs)))

        budget.bump()
        out_name = "%02d_新申请.docx" % idx
        staged_path = os.path.join(paths.generated, out_name)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                fill_mod.fill_template(title, sections, claims, abstract, preamble,
                                       parsed[4], tpl, staged_path)
        except Exception as exc:
            raise WorkerError("第 %d 件套模板失败: %s" % (idx, exc.__class__.__name__)) from exc
        if not os.path.isfile(staged_path) or os.path.getsize(staged_path) <= 0:
            raise WorkerError("第 %d 件未生成 DOCX" % idx)

        budget.bump()
        checks: Dict[str, str] = {
            "marker_adapter": "pass: %d standalone heading labels adapted in private copy" % marker_count,
        }
        try:
            verify_output(item_path, parsed, staged_path, title, qn, checks, template_path=tpl)
        except VerificationError as exc:
            raise VerificationError("第 %d 件核验失败: %s" % (idx, exc), exc.checks) from exc

        expected = expected_content(parsed, qn)
        items_report.append({
            "no": idx,
            "output": out_name,
            "title": title,
            "title_source": title_source,
            "sections": {k: len(sections.get(k, [])) for k in LEVEL1_ORDER},
            "preamble_blocks": len(preamble),
            "claims_blocks": len(claims),
            "abstract_blocks": len(abstract),
            "tables": len(expected["tables"]),
            "images": len(expected["image_hashes"]),
            "text_chars": len(expected["sequence"]),
            "checks": checks,
            "warnings": item_warnings,
        })
        warnings.extend(item_warnings)
        staged.append((staged_path, os.path.join(paths.out, out_name)))

    return items_report, staged, warnings


class _Canceled(Exception):
    pass


def _rename_staged(paths: Paths, staged: Sequence[Tuple[str, str]],
                   attempt: str, budget: Budget) -> List[Dict[str, Any]]:
    done: List[str] = []
    try:
        for src, dst in staged:
            if cancel_requested(paths):
                raise _Canceled()
            if os.path.islink(dst):
                raise WorkerError("输出目标为符号链接")
            if os.path.isdir(dst):
                raise WorkerError("输出目标是目录")
            os.replace(src, dst)
            done.append(dst)
    except _Canceled:
        for path in done:
            try:
                os.remove(path)
            except OSError:
                pass
        raise
    except Exception:
        for path in done:
            try:
                os.remove(path)
            except OSError:
                pass
        raise
    return [_file_entry(p) for p in done]


def run(raw: str, argv: Optional[Sequence[str]] = None,
        env: Optional[Dict[str, str]] = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    env = dict(os.environ if env is None else env)
    test_mode = env.get(TEST_ENV) == "1"

    try:
        inp = parse_input(raw)
    except WorkerError as exc:
        work = _peek_work(raw)
        if work:
            try:
                paths = prepare_paths(work)
                _write_outcome(paths, "unknown", STATUS_FAILED, [], str(exc))
            except Exception:
                pass
        sys.stderr.write("[template-worker] %s\n" % exc)
        return 0 if work else 2

    attempt = inp["attempt"]
    paths: Optional[Paths] = None
    budget: Optional[Budget] = None
    try:
        paths = prepare_paths(inp["work"])
        budget = Budget(paths.budget)
        budget.write()
        # 第三方库若使用临时文件，只允许落在私有 state/tmp。
        try:
            tempfile.tempdir = paths.tmp
            os.environ["TMPDIR"] = paths.tmp
        except Exception:
            pass
        if os.path.isfile(paths.failure) and not os.path.islink(paths.failure):
            try:
                os.remove(paths.failure)
            except OSError:
                pass
        if cancel_requested(paths):
            _canceled(paths, attempt, budget)
            return 0

        enable_limits = resource_limits_enabled(argv, env)
        apply_resource_limits(enable_limits)

        skill_dir = resolve_skill_dir(test_mode)
        policy = GuardPolicy(paths, skill_dir)
        policy.install()
        budget.bump()

        skill_hashes = verify_skill_files(skill_dir)
        tpl = os.path.join(skill_dir, TEMPLATE_NAME)
        template_sha = skill_hashes[TEMPLATE_NAME]

        budget.bump()
        tpl_meta = inspect_zip(tpl)
        validate_structure(tpl_meta, require_firstline560=False)

        budget.bump()
        split_mod, fill_mod = load_skill_modules(skill_dir)
        harden_docx_parser()
        runtime = docx_runtime_versions()

        src = validate_source_path(paths)
        source_sha = sha256_file(src)
        budget.bump()
        inspect_zip(src)

        budget.bump()
        located = locate_document_boundaries(src, split_mod)
        count = int(located["count"])
        boundaries = located["boundaries"]
        in_sha = input_hash(attempt, paths.work, inp["source"], inp["options"])
        b_hash = boundaries_hash(boundaries)

        if count > MAX_ITEMS:
            raise WorkerError("检测到 %d 件，超过 8 件上限" % count)

        if inp["resume"] is not None:
            plan = read_plan(paths.plan)
            if plan.get("input_sha256") != in_sha:
                raise WorkerError("resume 输入摘要与 plan 不一致")
            plan['attempt'] = attempt
            if plan.get("source_sha256") != source_sha:
                raise WorkerError("源文件已变更，请重新发起")
            if plan.get("template_sha256") != template_sha:
                raise WorkerError("模板已变更，请重新发起")
            if plan.get("boundaries_sha256") != b_hash or int(plan.get("count", -1)) != count:
                raise WorkerError("切分边界已变更，请重新发起")
            if plan.get("interrupt_id") != inp["resume"]["interrupt_id"]:
                raise WorkerError("resume interrupt_id 与 plan 不一致")
            if plan.get("status") in (STATUS_DONE, STATUS_CANCELED):
                raise WorkerError("该 attempt 已结束，不能 resume")
            try:
                if os.path.isfile(paths.outcome):
                    with open(paths.outcome, "r", encoding="utf-8") as f:
                        old_outcome = json.load(f)
                    old_pending = old_outcome.get("pending") if isinstance(old_outcome, dict) else None
                    if isinstance(old_pending, dict) and old_pending.get("interrupt_id") != inp["resume"]["interrupt_id"]:
                        raise WorkerError("resume 中断号与 pending 不一致")
            except WorkerError:
                raise
            except Exception:
                pass

            response = inp["resume"]["response"]
            if response == "取消":
                plan["status"] = STATUS_CANCELED
                _save_plan(paths, plan)
                _canceled(paths, attempt, budget)
                return 0
            if response != "确认拆分":
                files = write_split_review(paths, attempt, source_sha, boundaries)
                _paused(paths, attempt, files, plan["interrupt_id"], _question(count),
                        "回复无效：仅接受精确文本「确认拆分」或「取消」，未执行拆分。", budget)
                return 0

            plan["status"] = "confirmed"
            _save_plan(paths, plan)
            if count <= 1:
                raise WorkerError("plan 记录为多件，但当前仅检测到 1 件")
            item_paths = _split_items(paths, src, count, split_mod, boundaries)
            split_summary = "已确认拆分：%d 件" % count
        else:
            if count > 1:
                interrupt_id = secrets.token_hex(16)
                plan = make_plan(attempt, source_sha, template_sha, skill_hashes,
                                 boundaries, count, in_sha, interrupt_id,
                                 inp["options"], STATUS_PAUSED)
                _save_plan(paths, plan)
                files = write_split_review(paths, attempt, source_sha, boundaries)
                _paused(paths, attempt, files, interrupt_id, _question(count), "", budget)
                return 0

            if inp["options"]["application_count"] == "multiple":
                raise WorkerError("用户声明多件，但仅检测到 1 件；请人工先拆分或核对源稿")
            plan = make_plan(attempt, source_sha, template_sha, skill_hashes,
                             boundaries, count, in_sha, secrets.token_hex(16),
                             inp["options"], "running")
            _save_plan(paths, plan)
            item_paths = [src]
            split_summary = "单件，未拆分"

        if cancel_requested(paths):
            _canceled(paths, attempt, budget)
            return 0

        _cleanup_generated(paths)
        os.makedirs(paths.generated, exist_ok=True)

        items_report, staged, item_warnings = _process_items(
            paths, item_paths,
            inp["options"]["invention_name"],
            tpl, fill_mod, split_mod, plan, budget)

        budget.bump()  # 报告生成
        report = {
            "schema": "patent-template-worker-report/1",
            "attempt": attempt,
            "status": STATUS_DONE,
            "skill": {
                "name": SKILL_NAME,
                "version": SKILL_VERSION,
                "dir": skill_dir,
                "fill_template_sha256": skill_hashes["fill_template.py"],
                "split_apps_sha256": skill_hashes["split_apps.py"],
                "template_sha256": template_sha,
                "claim_fixes_empty": True,
            },
            "runtime": runtime,
            "source": {
                "name": "file1.docx",
                "size": os.path.getsize(src),
                "sha256": source_sha,
            },
            "template": {"name": TEMPLATE_NAME, "sha256": template_sha},
            "options": inp["options"],
            "split": {"performed": len(item_paths) > 1, "count": len(item_paths),
                      "summary": split_summary},
            "boundaries": boundaries,
            "items": items_report,
            "warnings": list(dict.fromkeys(item_warnings)),
            "notes": inp["options"]["notes"],
            "reference_materials": {"names": inp['reference_names'], "used_for_content_edits": False},
            "no_figures_filled": True,
            "transformations": [
                "段落号全角数字转半角",
                "权利要求序号前缀（技能既有规则）",
                "选择图标记规范化（技能既有规则）",
                "软换行拆硬换行（技能既有规则）",
                "空白规范化（仅用于核验比较）",
            ],
            "disclaimer": "本工具仅做确定性套模板，不实质改写内容；不填附图；请代理人复核。",
            "budget": budget.as_dict(),
        }
        report_json, report_html = render_report(report)
        reference_info='、'.join(inp['reference_names']) if inp['reference_names'] else '无'
        reference_html='<h2>补充材料登记</h2><p>'+_esc(reference_info)+'</p><p>补充材料仅登记，不用于自动改写；补充要求见本报告记录。</p>'
        report_html=report_html.replace('</body>',reference_html+'</body>')
        if "<script" in report_html.lower():
            raise WorkerError("报告 HTML 含脚本，拒绝输出")
        json_path = os.path.join(paths.generated, REPORT_JSON)
        html_path = os.path.join(paths.generated, REPORT_HTML)
        _atomic_write_text(json_path, report_json)
        _atomic_write_text(html_path, report_html)
        staged = list(staged) + [(json_path, os.path.join(paths.out, REPORT_JSON)),
                                 (html_path, os.path.join(paths.out, REPORT_HTML))]

        files = _rename_staged(paths, staged, attempt, budget)
        _cleanup_split_review(paths)
        # 先落 outcome（关键契约），plan/budget 的更新失败不应把已成功的输出改判失败。
        try:
            budget.write()
        except Exception:
            pass
        try:
            _write_outcome(paths, attempt, STATUS_DONE, files, "")
        except Exception:
            pass
        try:
            plan["status"] = STATUS_DONE
            plan["outputs"] = [f["name"] for f in files]
            _save_plan(paths, plan)
        except Exception:
            pass
        return 0

    except _Canceled:
        if paths is not None:
            _canceled(paths, attempt, budget)
        return 0
    except VerificationError as exc:
        if paths is not None:
            _failed(paths, attempt, str(exc), exc.checks, budget)
            return 0
        sys.stderr.write("[template-worker] %s\n" % exc)
        return 2
    except WorkerError as exc:
        if paths is not None:
            _failed(paths, attempt, str(exc), None, budget)
            return 0
        sys.stderr.write("[template-worker] %s\n" % exc)
        return 2
    except Exception as exc:
        if paths is not None:
            _failed(paths, attempt, "内部错误: %s" % exc.__class__.__name__, None, budget)
            return 0
        sys.stderr.write("[template-worker] 内部错误: %s\n" % exc.__class__.__name__)
        return 2


def main() -> int:
    try:
        raw_bytes = sys.stdin.buffer.read(MAX_STDIN + 1)
    except Exception:
        return 2
    if len(raw_bytes) > MAX_STDIN:
        sys.stderr.write("[template-worker] stdin 超过 256KiB\n")
        return 2
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        sys.stderr.write("[template-worker] stdin 不是 UTF-8\n")
        return 2
    return run(raw, sys.argv[1:], dict(os.environ))


if __name__ == "__main__":
    sys.exit(main())
