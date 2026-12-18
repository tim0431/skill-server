# -*- coding: utf-8 -*-
"""译文校对输入适配器（父进程侧）。

背景
----
上游 ``patent-proofreading`` 技能只接受 DOCX（见 ``server.validate_proofread_upload``：
原文/译文后缀必须为 ``.docx``）。本模块把用户可能提供的 ``.doc`` / ``.pdf`` 统一转成
等价的纯文本再封装成简洁 DOCX；原文/译文若本来就是 DOCX 且为全文校对，则**按字节原样
透传**，不做任何解析或改写。权利要求（claim）范围下，即使是 DOCX 也要在隔离进程里用
技能的 ``claim_mark`` / ``docx_to_text_subsup`` 只抽取权项区，再重新封装 DOCX。

对外接口
--------
``prepare_pair(src: Path, trans: Path, scope: str) -> (src_bytes, trans_bytes)``

* ``scope`` 取 ``'full'`` / ``'spec'``（全文，DOCX 原样）或 ``'claim'`` / ``'claims'``
  （仅权项）。其它值抛中文 ``ValueError``。
* 所有可控错误都以中文 ``ValueError`` 抛出；异常信息**不含**原始异常路径、文件名或案文。
* 原文件只读，绝不改写；所有中间产物在私有临时目录中，返回前立即清理。

隔离契约（Linux 生产，父进程以 root 运行）
-------------------------------------------
子进程固定为 ``unshare --net`` + ``setpriv``（独立低权限 UID、禁止提权）+ ``python3 -I -B``，
不传 shell、不继承密钥环境变量，标准输出和错误丢弃。临时根目录由父进程拥有，仅对应
子进程可穿越；输入只读，结果与状态仅该子进程可写。父校验大小、文件类型和本次标识。

本地测试
--------
``prepare_pair`` 的 ``worker`` 关键字仅用于本地测试注入一个**等价**的 mock：
``worker(payload: dict, work: Path) -> None``，按与真实 worker 相同的协议在
``work`` 下写 ``state/outcome.json`` 与 ``result/<role>.txt``。生产路径绝不传入该
参数，也绝不提供「无隔离」回退：缺少隔离组件或非 Linux 时直接拒绝。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

sys.dont_write_bytecode = True

# ── 固定路径与上限 ────────────────────────────────────────────
HERE = Path(__file__).resolve().parent
WORKER_PATH = HERE / "proofread_input_worker.py"

SCRIPTS_DIR = Path("/opt/skill-server/proofread/scripts")
ANTIWORD_BIN = Path(
    "/opt/skill-server/agentweb/vendor/proofread-antiword/usr/bin/antiword"
)
ANTIWORD_HOME = Path(
    "/opt/skill-server/agentweb/vendor/proofread-antiword/usr/share/antiword"
)

OCR_ROOT = Path('/opt/skill-server/agentweb/vendor/proofread-ocr')

MAX_INPUT_BYTES = 15 * 1024 * 1024      # 与上游单附件上限一致
MAX_RESULT_BYTES = 8 * 1024 * 1024      # 单个提取文本上限（防御性）
MAX_OUTCOME_BYTES = 256 * 1024
WALL_TIMEOUT = 630                        # 子进程墙钟超时（秒）
CANCEL_POLL = 0.25                        # 带取消检查时的单次 communicate 轮询步长（秒）

# 内部取消信号：对外统一转换为不含路径/案文的安全 ValueError。
class _Cancelled(Exception):
    pass

_SCOPE_FULL = frozenset(("full", "spec", "all", "whole"))
_SCOPE_CLAIM = frozenset(("claim", "claims"))
_NEEDS_WORKER_EXT = frozenset((".doc", ".pdf"))

# XML 1.0 允许的字符（过滤掉其余控制字符 / 代理项）
def _xml_char_ok(cp: int) -> bool:
    return (
        cp in (0x09, 0x0A, 0x0D)
        or 0x20 <= cp <= 0xD7FF
        or 0xE000 <= cp <= 0xFFFD
        or 0x10000 <= cp <= 0x10FFFF
    )


def _sanitize_text(text: str) -> str:
    """过滤无效控制字符；保留文本、空格、制表、换行与段号本身。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(ch for ch in text if _xml_char_ok(ord(ch)))


def build_docx(text: str) -> bytes:
    """用标准库把纯文本封装成简洁 DOCX（python-docx 可读取）。

    * 每个非空文本行一个 ``<w:p>``，段号（如 ``【0001】``）作为普通文本原样保留；
    * ``xml:space="preserve"`` 保留行首/行尾空格；
    * 不依赖 python-docx / lxml 等本地安装，只产出最小合法包。
    """
    sanitized = _sanitize_text(text)
    lines = sanitized.split("\n")
    while lines and lines[-1] == "":
        lines.pop()

    def para(line: str) -> str:
        return (
            '<w:p><w:r><w:t xml:space="preserve">'
            + _xml_escape(line)
            + "</w:t></w:r></w:p>"
        )

    body = "".join(para(line) for line in lines)
    if not body:
        body = para("")
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>" + body +
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>'
        "</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


def _scope_kind(scope: str) -> str:
    if not isinstance(scope, str):
        raise ValueError("校对范围参数无效")
    s = scope.strip().lower()
    if s in _SCOPE_FULL:
        return "full"
    if s in _SCOPE_CLAIM:
        return "claim"
    raise ValueError("校对范围参数无效，仅支持全文或权利要求")


def _read_input(path: Path, role: str) -> bytes:
    """以只读、拒绝符号链接的方式读取一个输入文件；不改写原文件。"""
    try:
        p = Path(path)
        if p.is_symlink() or not p.is_file():
            raise ValueError("原文或译文不是有效文件")
        fd = os.open(str(p), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            meta = os.fstat(f.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_size == 0:
                raise ValueError("原文或译文为空或无效")
            if meta.st_size > MAX_INPUT_BYTES:
                raise ValueError("原文或译文超过大小上限")
            return f.read(MAX_INPUT_BYTES + 1)
    except ValueError:
        raise
    except OSError:
        raise ValueError("无法读取原文或译文") from None


def _assert_docx(raw: bytes, role: str) -> None:
    """对「原样透传」的 DOCX 做最小结构校验（不修改字节）。"""
    if raw[:4] != b"PK\x03\x04" or not zipfile.is_zipfile(io.BytesIO(raw)):
        raise ValueError("文档不是有效的 DOCX")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("文档不是有效的 DOCX")
    except zipfile.BadZipFile:
        raise ValueError("文档不是有效的 DOCX") from None


def _is_docx(name: str) -> bool:
    return Path(name).suffix.lower() == ".docx"


def _needs_worker(name: str, kind: str) -> bool:
    suffix = Path(name).suffix.lower()
    if suffix in _NEEDS_WORKER_EXT:
        return True
    if suffix == ".docx":
        return kind == "claim"
    return False


# ── 工作目录准备 ──────────────────────────────────────────────
def _setup_workspace(work: Path, jobs: list, raws: dict, uid: int) -> None:
    """建立 root 拥有不可写、输入只读、结果受限的目录骨架。

    * ``work`` 由 root 拥有，转换进程所属组仅可穿越（0710）。
    * ``work/in`` 只读；结果和状态目录归独立转换身份（0700）。
    在非 root（本地 mock）环境跳过 chown，仅做权限收紧。
    """
    root = os.geteuid() == 0
    if root:
        os.chown(work, 0, uid)
        work.chmod(0o710)
    inbox = work / "in"
    inbox.mkdir(mode=0o700)
    for job in jobs:
        target = inbox / (job["role"] + job["ext"])
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raws[job["role"]])
        if root:
            os.chmod(str(target), 0o444)
        else:
            os.chmod(str(target), 0o400)
    inbox.chmod(0o555)
    for folder in ("result", "state"):
        p = work / folder
        p.mkdir(mode=0o700)
        if root:
            os.chown(str(p), uid, uid)
        p.chmod(0o700)


def _read_result(path: Path) -> str:
    """安全读取 worker 输出的文本（拒绝符号链接、限制大小）。"""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            meta = os.fstat(f.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > MAX_RESULT_BYTES:
                raise ValueError("输入转换结果无效或过大")
            return f.read(MAX_RESULT_BYTES + 1)
    except UnicodeDecodeError:
        raise ValueError("输入转换结果编码无效") from None


def _read_outcome(work: Path, attempt: str) -> dict:
    target = work / "state" / "outcome.json"
    try:
        fd = os.open(str(target), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            meta = os.fstat(f.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > MAX_OUTCOME_BYTES:
                raise ValueError()
            outcome = json.load(f)
        if not isinstance(outcome, dict):
            raise ValueError()
    except (OSError, ValueError):
        raise ValueError("输入转换未生成本次结果（依赖缺失、超时或进程异常）") from None
    if outcome.get("attempt") != attempt:
        raise ValueError("输入转换未生成本次结果（结果不属于本次请求）")
    if outcome.get("status") != "done":
        # worker 的 error 已是可安全展示的中文短语，不含原始路径或案文。
        error = outcome.get("error")
        raise ValueError(error if isinstance(error, str) and error else "输入转换失败")
    return outcome


# ── 真实隔离执行（生产唯一路径，绝无无隔离回退）──────────────
def _kill_group(proc) -> None:
    """SIGKILL 整个进程组并回收；进程组已消失属正常，其余异常照常抛出。"""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def _communicate_poll(proc, payload_json: str, cancelled) -> None:
    """带取消检查的通信：首次写入 payload，其后以短超时逐次轮询到总 deadline。

    每次 communicate 最多阻塞 CANCEL_POLL 秒（非忙等），每轮先查取消回调；
    首次调用传 payload JSON，超时后再次调用必须传 None（Popen 契约）。
    """
    deadline = time.monotonic() + WALL_TIMEOUT
    first = True
    while True:
        if cancelled():
            raise _Cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(proc.args, WALL_TIMEOUT)
        try:
            proc.communicate(payload_json if first else None,
                             timeout=min(CANCEL_POLL, remaining))
            return
        except subprocess.TimeoutExpired:
            first = False


def _run_isolated(payload: dict, attempt: str, cancelled=None) -> None:
    if sys.platform != "linux":
        raise ValueError("输入转换需要受支持的隔离运行环境")
    for binary in ("/usr/bin/unshare", "/usr/bin/setpriv", "/usr/bin/python3", str(WORKER_PATH)):
        if not os.path.exists(binary):
            raise ValueError("输入转换隔离组件缺失，已拒绝执行而不降级")
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": payload["work"],
        "TMPDIR": str(Path(payload["work"]) / "state"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    argv = [
        "/usr/bin/unshare", "--net",
        '/usr/bin/setpriv', f'--reuid={payload["uid"]}', f'--regid={payload["uid"]}',
        "--clear-groups", "--no-new-privs",
        "/usr/bin/python3", "-I", "-B", str(WORKER_PATH),
    ]
    proc = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, cwd=payload["work"], env=env,
        start_new_session=True, text=True,
    )
    payload_json = json.dumps(payload, ensure_ascii=False)
    try:
        if cancelled is None:
            # 真机 target 兼容：无回调时保持原样单次 communicate(timeout=630)。
            proc.communicate(payload_json, timeout=WALL_TIMEOUT)
        else:
            _communicate_poll(proc, payload_json, cancelled)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        raise ValueError('输入转换超时，未完成的结果不交付') from None
    except _Cancelled:
        _kill_group(proc)
        raise ValueError('任务已取消，未完成的结果不交付') from None
    else:
        # 主进程退出后同组可能残留孤儿（如 antiword/OCR 子进程），一并清理。
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def prepare_pair(src: Path, trans: Path, scope: str, *, worker=None, cancelled=None, direction=None, extracted=None):
    """准备校对输入，返回 ``(src_bytes, trans_bytes)``。

    ``worker`` 仅供本地测试注入（签名 ``worker(payload, work) -> None``）。生产调用
    不得传入；隔离组件缺失时本模块直接拒绝，绝不退回进程内无隔离执行。

    ``cancelled`` 为可选无参回调，返回真值时中止隔离子进程并抛安全 ``ValueError``；
    不传时保持单次 ``communicate(timeout=630)`` 的原有行为。
    """
    if worker is not None and not callable(worker):
        raise ValueError("输入转换测试注入无效")
    if direction is not None and (not isinstance(direction,dict) or direction):
        raise ValueError('语言检测结果容器无效')
    if extracted is not None and (not isinstance(extracted, dict) or extracted or direction is None):
        raise ValueError('校对文本容器无效')
    detect = direction is not None
    kind = _scope_kind(scope)

    paths = {"src": Path(src), "trans": Path(trans)}
    if any(p.suffix.lower() not in ('.doc', '.docx', '.pdf') for p in paths.values()):
        raise ValueError('校对文件格式无效')
    raws = {role: _read_input(paths[role], role) for role in ("src", "trans")}

    # DOCX 全文：最小结构校验后按字节原样透传，不读盘改写、不进子进程。
    for role in ("src", "trans"):
        name = paths[role].name
        if _is_docx(name) and not _needs_worker(name, kind):
            _assert_docx(raws[role], role)

    jobs = []
    for role in ("src", "trans"):
        name = paths[role].name
        if _needs_worker(name, kind) or detect:
            jobs.append({
                "role": role,
                "name": name,
                "ext": Path(name).suffix.lower(),
            })
    if not jobs:
        return raws["src"], raws["trans"]

    import secrets
    attempt = secrets.token_hex(12)
    # Separate concurrent conversions from each other and from workers running as nobody.
    uid = 1_000_000_000 + secrets.randbelow(1_000_000_000)
    work = Path(tempfile.mkdtemp(prefix='proofread-input-'))
    try:
        _setup_workspace(work, jobs, raws, uid)
        payload = {
            "attempt": attempt,
            "work": str(work),
            "scope": kind,
            "detect_direction": detect,
            "detect_scope": extracted is not None,
            "jobs": jobs,
            "uid": uid,
            "paths": {
                "scripts": str(SCRIPTS_DIR.resolve(strict=True)),
                "antiword_bin": str(ANTIWORD_BIN),
                "antiword_home": str(ANTIWORD_HOME),
                "ocr_root": str(OCR_ROOT),
            },
        }
        if worker is None:
            _run_isolated(payload, attempt, cancelled=cancelled)
        else:
            worker(payload, work)
        outcome = _read_outcome(work, attempt)
        if detect:
            info=outcome.get('direction')
            if (not isinstance(info,dict) or set(info)!={'src','tgt'} or
                    any(info[k] not in ('ja','en','zh','de','') for k in info)):
                raise ValueError('语言方向检测未生成有效结果')

        effective = outcome.get('scope', kind)
        if effective not in (kind, 'claim') or (not detect and effective != kind):
            raise ValueError('校对范围检测未生成有效结果')
        converted, texts = {}, {}
        for job in jobs:
            role = job["role"]
            text_path = work / "result" / (role + ".txt")
            text = _read_result(text_path)
            if extracted is not None:
                texts[role] = text
            # Detection alone must not reserialize an existing full-text DOCX.
            if not (effective=='full' and paths[role].suffix.lower()=='.docx'):
                converted[role] = build_docx(text)
        if detect:
            direction.update(info)
        if extracted is not None:
            extracted.update(texts, scope=effective)
        return converted.get("src", raws["src"]), converted.get("trans", raws["trans"])
    finally:
        shutil.rmtree(str(work), ignore_errors=True)
