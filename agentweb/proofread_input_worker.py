#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""译文校对输入隔离 worker（只读提取，不产模型调用，不写案卷日志）。

契约
----
stdin 单个 JSON 对象::

    {"attempt":"<hex>", "work":"/绝对/私有临时目录", "scope":"full"|"claim",
     "jobs":[{"role":"src"|"trans","name":"...","ext":".doc"|".pdf"|".docx"}],
     "paths":{"scripts":"/opt/skill-server/proofread/scripts",
              "antiword_bin":".../usr/bin/antiword",
              "antiword_home":".../usr/share/antiword"}}

按固定角色路径读取 ``work/in/<role><ext>``（父以只读提供），逐项提取纯文本写到
``work/result/<role>.txt``，最后写 ``work/state/outcome.json``::

    {"attempt":"...","status":"done"|"failed","error":"<安全中文>","results":{...}}

安全约束
--------
* 由父以 ``unshare --net`` + ``setpriv nobody --no-new-privs`` + ``python3 -I -B``
  启动；本模块再收紧 RLIMIT 与 SIGALRM，并安装审计钩子禁网络、禁越权写入、
  禁读取敏感文件（.secrets/.ssh/密钥/配置/数据库）。
* 复用只读技能脚本 ``claim_mark.py`` / ``docx_to_text_subsup.py``：以 importlib
  从固定路径加载函数，不执行 ``__main__``、不复制、不写字节码、不改原技能。
* 错误信息一律是可安全展示的中文短语，**不含**原始异常路径、堆栈或案文。
* 旧 DOC 仅接受真实 OLE 复合文档；PDF 逐页文字层优先，扫描页离线识别，限页/限输出/限时。

本地直跑（仅测试）::

    PROOFREAD_INPUT_WORKER_TEST=1 python3 -I -B proofread_input_worker.py \
        --no-resource-limits < payload.json
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import signal
import sys
from pathlib import Path

sys.dont_write_bytecode = True

# ── 固定上限 ──────────────────────────────────────────────────
MAX_STDIN = 256 * 1024
MAX_TEXT = 6_000_000           # 单个提取文本字符上限
MAX_PAGES = 200                # PDF 最大页数
MAX_TOOL_OUTPUT = 8 * 1024 * 1024   # antiword 原始输出字节上限
MAX_CONVERT_SECONDS = 45
WALL_SECONDS = 600
CPU_SECONDS = 540
AS_BYTES = 768 * 1024 * 1024
MAX_OCR_PIXELS = 12_000_000
OCR_DPI = 240
OCR_PAGE_SECONDS = 45
OCR_LANGUAGES = 'jpn+chi_sim+eng+deu'
FSIZE_BYTES = 16 * 1024 * 1024
NOFILE_LIMIT = 64

TEST_ENV = "PROOFREAD_INPUT_WORKER_TEST"
NO_LIMITS_FLAG = "--no-resource-limits"

# 真实 OLE 复合文档魔数（.doc）；RTF/纯文本伪装一概拒绝。
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# 第一部分：可用于禁用网络/越权写入的敏感文件判定
_SENSITIVE_NAMES = frozenset({
    "keys.json", "config.json", "agentweb.db", "agentweb.db-wal",
    "agentweb.db-shm", ".secrets.env", "id_rsa", "id_ed25519",
    "credentials.json", "token.json",
})


class WorkerError(Exception):
    """可安全对外展示的中文错误（不含原始路径/案文/堆栈）。"""


# ── 审计 guard ────────────────────────────────────────────────
def _norm(path) -> str:
    try:
        return os.path.realpath(os.fsdecode(path))
    except Exception:
        return ""


def _within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except (ValueError, OSError):
        return False


def _sensitive(path: str) -> bool:
    parts = [p for p in path.split(os.sep) if p]
    if ".secrets" in parts or ".ssh" in parts:
        return True
    return os.path.basename(path).lower() in _SENSITIVE_NAMES


def install_guard(work: str, scripts: str, antiword_bin: str, antiword_home: str, ocr_root: str = '') -> None:
    """安装审计钩子与 socket 兜底：禁网络、禁越权写、禁敏感读。

    这里不禁用 exec/subprocess：worker 自身代码固定且只以固定 argv 调用 antiword，
    执行面已由父进程的 nobody + no-new-privs + 断网 + 只读输入 + 受限输出约束。
    """
    work_real = _norm(work)
    write_roots = [_norm(os.path.join(work_real, "result")), _norm(os.path.join(work_real, "state"))]
    read_roots = [work_real, _norm(scripts), _norm(antiword_bin), _norm(antiword_home)]
    if ocr_root:
        read_roots.append(_norm(ocr_root))
    for base in (os.path.dirname(os.path.realpath(__file__)), sys.base_prefix, sys.prefix):
        if base:
            read_roots.append(_norm(base))
    read_roots.extend([
        "/usr/lib", "/usr/local/lib", "/lib", "/lib64", "/usr/share",
        "/etc/localtime", "/etc/ld.so.cache", "/dev/urandom", "/dev/null",
    ])
    read_roots = [r for r in read_roots if r]

    def writing(mode, flags) -> bool:
        if isinstance(mode, str):
            return any(ch in mode for ch in "wax+")
        if isinstance(flags, int):
            return bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT |
                                 os.O_TRUNC | os.O_APPEND))
        return False

    def hook(event: str, args) -> None:
        if event == "open":
            path = args[0]
            if not isinstance(path, (str, bytes)):
                return  # stdin/stdout/stderr 等 fd
            p = _norm(path)
            if writing(args[1] if len(args) > 1 else None,
                       args[2] if len(args) > 2 else None):
                if p != '/dev/null' and not any(_within(p, root) for root in write_roots):
                    raise PermissionError("guard: 拒绝写入受限结果目录之外")
            else:
                if _sensitive(p) or not any(_within(p, root) for root in read_roots):
                    raise PermissionError("guard: 拒绝读取未授权路径")
            return
        if event.startswith("socket.") or event in (
            "os.system", "os.exec", "os.posix_spawn", "os.spawn",
            "os.fork", "os.forkpty",
        ):
            raise PermissionError("guard: 禁止网络或派生进程")
        if event in ("os.mkdir", "os.rmdir", "os.remove", "os.unlink",
                     "os.truncate", "os.chmod", "os.chown", "os.utime"):
            if args and isinstance(args[0], (str, bytes)):
                p = _norm(args[0])
                if not any(_within(p, root) for root in write_roots):
                    raise PermissionError("guard: 拒绝写操作")
        if event in ("os.rename", "os.link", "os.symlink") and len(args) >= 2:
            for target in args[:2]:
                if isinstance(target, (str, bytes)):
                    p = _norm(target)
                    if not any(_within(p, root) for root in write_roots):
                        raise PermissionError("guard: 拒绝写操作")

    try:
        sys.addaudithook(hook)
    except Exception:
        pass

    def blocked(*_a, **_k):
        raise PermissionError("guard: 禁止网络")

    try:
        import socket
        socket.socket = blocked
        socket.create_connection = blocked
        socket.getaddrinfo = blocked
        socket.gethostbyname = blocked
    except Exception:
        pass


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

    def on_alarm(_signum, _frame):
        raise WorkerError("输入转换超时")

    try:
        signal.signal(signal.SIGALRM, on_alarm)
        signal.alarm(WALL_SECONDS)
        if hasattr(signal, "SIGXCPU"):
            signal.signal(signal.SIGXCPU, on_alarm)
    except Exception:
        pass


# ── 只读技能模块加载（不写字节码、不改原技能）───────────────
def _load_module(path: Path, alias: str):
    if path.is_symlink() or not path.is_file():
        raise WorkerError("输入转换组件不可用")
    spec = importlib.util.spec_from_file_location(alias, str(path))
    if spec is None or spec.loader is None:
        raise WorkerError("输入转换组件不可用")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        raise WorkerError("输入转换组件加载失败") from None
    return module


def _docx_to_text(src: Path, scripts: Path) -> str:
    """Use the same numbering and superscript handling as the upstream runner."""
    mod = _load_module(scripts / 'docx_to_text_subsup.py', '_proofread_docx_to_text')
    try:
        return mod.convert(str(src))
    except Exception:
        raise WorkerError('无法读取 DOCX 文本（文件损坏或格式不支持）') from None


def _doc_to_text(src: Path, paths: dict) -> str:
    """旧版 DOC：仅真实 OLE 复合文档，走固定 argv 的 antiword。"""
    try:
        with open(str(src), "rb") as f:
            head = f.read(8)
    except OSError:
        raise WorkerError("无法读取旧版 DOC 文件") from None
    if head != _OLE_MAGIC:
        raise WorkerError("旧版 DOC 仅支持真正的 OLE 文档，已拒绝其它格式")

    antiword = paths["antiword_bin"]
    home = paths["antiword_home"]
    bin_path = Path(antiword)
    if bin_path.is_symlink() or not bin_path.is_file() or not os.access(str(bin_path), os.X_OK):
        raise WorkerError("旧版 DOC 转换组件不可用")
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": str(src.parent.parent),
        "ANTIWORDHOME": home,
    }
    import subprocess
    try:
        proc = subprocess.run(
            [str(bin_path), '-w', '0', '-m', 'UTF-8.txt', str(src)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, timeout=MAX_CONVERT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired:
        raise WorkerError("旧版 DOC 转换超时") from None
    except Exception:
        raise WorkerError("旧版 DOC 转换失败") from None
    if proc.returncode != 0:
        raise WorkerError("旧版 DOC 内容无法提取")
    if len(proc.stdout) > MAX_TOOL_OUTPUT:
        raise WorkerError("旧版 DOC 输出超过上限")
    try:
        return proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise WorkerError("旧版 DOC 文本编码无效") from None


def _scan_page(page, text: str) -> bool:
    """A near-full-page raster with only a footer/header is still a scan."""
    if not text.strip():
        return True
    if len(re.sub(r'\s', '', text)) >= 300:
        return False
    try:
        area = page.rect.width * page.rect.height
        return area > 0 and any(
            info['bbox'][2] > info['bbox'][0] and
            (info['bbox'][2] - info['bbox'][0]) * (info['bbox'][3] - info['bbox'][1]) >= area * .6
            for info in page.get_image_info()
        )
    except Exception:
        return False


def _ocr_page(page, src: Path, paths: dict, index: int) -> str:
    """Render one bounded page and run the fixed offline OCR executable."""
    import math
    import subprocess
    import fitz
    root = Path(paths.get('ocr_root', ''))
    binary = root / 'usr/bin/tesseract'
    data = root / 'usr/share/tesseract-ocr/5/tessdata'
    if (not root.is_absolute() or root.is_symlink() or binary.is_symlink() or
            not binary.is_file() or not os.access(binary, os.X_OK) or
            any(not (data / (lang + '.traineddata')).is_file() for lang in OCR_LANGUAGES.split('+'))):
        raise WorkerError('扫描件后台识别组件不可用')
    area = page.rect.width * page.rect.height
    if not math.isfinite(area) or area <= 0:
        raise WorkerError('PDF 页面尺寸无效')
    scale = min(OCR_DPI / 72, math.sqrt((MAX_OCR_PIXELS - 20000) / area))
    try:
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
        if pix.width * pix.height > MAX_OCR_PIXELS:
            raise WorkerError('PDF 页面识别图像超过上限')
        samples = pix.samples
        # A truly white page has no material to transcribe. Do not invent text.
        if samples and min(samples) >= 250:
            return ''
        png = pix.tobytes('png')
        del samples, pix
    except WorkerError:
        raise
    except Exception:
        raise WorkerError('PDF 页面无法渲染，请检查文件') from None
    state = src.parent.parent / 'state'
    target = state / (src.stem + '-ocr-' + str(index) + '.txt')
    env = {
        'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
        'HOME': str(src.parent.parent), 'TMPDIR': str(state),
        'LD_LIBRARY_PATH': str(root / 'usr/lib/x86_64-linux-gnu'),
        'OMP_THREAD_LIMIT': '1', 'TESSDATA_PREFIX': str(data),
    }
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as output:
            proc = subprocess.run(
                [str(binary), 'stdin', 'stdout', '--tessdata-dir', str(data),
                 '-l', OCR_LANGUAGES, '--oem', '1', '--psm', '3', '--dpi', str(OCR_DPI)],
                input=png, stdout=output, stderr=subprocess.DEVNULL, env=env,
                timeout=OCR_PAGE_SECONDS, check=False,
            )
        if proc.returncode:
            raise WorkerError('扫描件后台识别失败，请检查扫描清晰度')
        if target.stat().st_size > MAX_TOOL_OUTPUT:
            raise WorkerError('扫描件识别文字超过上限')
        text = target.read_text(encoding='utf-8').strip()
        # Never silently drop an unreadable raster page from the comparison.
        if not text or len(re.sub(r'\W', '', text)) < 3:
            raise WorkerError('扫描页未识别到可靠文字，请提供更清晰的扫描件')
        return text
    except subprocess.TimeoutExpired:
        raise WorkerError('扫描页识别超时，请缩小材料或检查扫描清晰度') from None
    except WorkerError:
        raise
    except Exception:
        raise WorkerError('扫描件后台识别失败') from None
    finally:
        if target.exists():
            target.unlink()


def _pdf_to_text(src: Path, paths: dict | None = None) -> str:
    """Native text where available, offline OCR for scans, preserving page order."""
    try:
        import fitz
    except Exception:
        raise WorkerError('PDF 文字提取组件不可用') from None
    try:
        doc = fitz.open(str(src))
    except Exception:
        raise WorkerError('无法打开 PDF（文件损坏或加密）') from None
    pages = []
    total = 0
    try:
        if not doc.is_pdf or doc.needs_pass or doc.is_repaired:
            raise WorkerError('PDF 格式无效、损坏或加密，无法校对')
        count = doc.page_count
        if count > MAX_PAGES:
            raise WorkerError('PDF 页数超过上限')
        for index in range(count):
            page = doc.load_page(index)
            try:
                text = page.get_text('text') or ''
            except Exception:
                raise WorkerError('PDF 文字层无法读取') from None
            if _scan_page(page, text):
                # Empty vector-only and image pages are rendered too, not only JPEG scans.
                text = _ocr_page(page, src, paths or {}, index)
            if not text.strip():
                continue
            total += len(text)
            if total > MAX_TEXT:
                raise WorkerError('PDF 提取文字超过上限')
            pages.append(text.rstrip('\n'))
    finally:
        doc.close()
    if not pages:
        raise WorkerError('PDF 无可提取文字，后台识别也未发现可校对内容')
    return '\n\n'.join(pages)


def _language_tools():
    return _load_module(Path(__file__).resolve().with_name('proofread_languages.py'), '_portal_languages')


def _claim_text(text: str, scripts: Path, *, standalone=False) -> str:
    """定位独立权项或完整文件的权项区；不能确定时不拿全文充当权项。"""
    claim_mark = _load_module(scripts / "claim_mark.py", "_proofread_claim_mark")
    languages = _language_tools()
    claim_mark.CLAIM_SECTION_TITLES |= languages.CLAIM_KEYS
    claim_mark.SECTION_END_TITLES |= languages.END_KEYS
    claim_mark.SPEC_BODY_TITLES |= languages.BODY_KEYS
    claim_mark._norm_title = languages.title
    claim_mark.CLAIM_PATTERNS = claim_mark.CLAIM_PATTERNS[:5] + (
        (re.compile(r'^(?i:anspruch|patentanspruch|claim)\s+([0-9]{1,4})(?:\s*[:.)](?![0-9])\s*|\s+|$)'), True),
        (re.compile(r'^([0-9]{1,3})\s*[、.．)](?![0-9])\s*'), False),
    )
    section = claim_mark.find_claims_section(text)
    if isinstance(section, str) and section.strip():
        claims = claim_mark.split_claims_list(section)
        if not claims or not all(body.strip() for _, body in claims):
            raise WorkerError('已找到权利要求书标题，但未识别到完整的编号权项')
        if sum(claim_mark.is_claim_section_title(line) for line in text.splitlines()) != 1:
            raise WorkerError('检测到多个权利要求书标题，请先整理为一份权利要求书')
        numbers=[no for no,_ in claims]
        if numbers!=sorted(set(numbers)):
            raise WorkerError('权项编号重复或顺序不明确，请检查文件')
        return section

    lines = text.splitlines()
    prefaces = frozenset(map(languages.title, languages.CLAIM_PREFACES))
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None:
        raise WorkerError('未识别到权利要求区，已拒绝提取')
    if languages.title(lines[first]) in prefaces:
        first = next((i for i in range(first + 1, len(lines)) if lines[i].strip()), len(lines))
    if first == len(lines) or claim_mark.match_claim(lines[first]) is None:
        raise WorkerError('找不到明确的权利要求区。请上传带权项标题或从编号权项开始的文件。')
    if any(claim_mark.is_section_end_title(line) or languages.title(line) in prefaces for line in lines[first+1:]):
        raise WorkerError('发现其他章节或多份补正稿，无法确定权项范围。请先整理为一份权利要求书。')
    section = '\n'.join(lines[first:]).rstrip()
    pairs = claim_mark.split_claims_list(section)
    if not pairs or not all(body.strip() for _,body in pairs):
        raise WorkerError('存在空权项或无法识别的权项正文，已停止校对。')
    numbers = [no for no, _ in pairs]
    if numbers != list(range(1, len(numbers)+1)):
        raise WorkerError('权项编号不连续或重复，已拒绝提取')
    strong = claim_mark.CLAIM_PATTERNS[claim_mark.match_claim(lines[first])[2]][1]
    references = r'根据\s*(?:权利要求|權利要求)\s*\d|請求項\s*\d+.{0,12}記載|\b(?:of|according to)\s+claim\s+\d|\bnach\s+(?:einem\s+der\s+)?(?:patent)?anspr[uü]ch\w*\s+\d'
    if standalone and not strong and not re.search(references, section, re.I):
        # In default full mode, a generic numbered list is not enough to infer scope.
        raise WorkerError('没有足够的独立权项结构证据')
    return '权利要求书\n' + section


def _extract(job: dict, work: Path, payload: dict) -> str:
    role = job["role"]
    ext = job["ext"]
    if role not in ("src", "trans") or ext not in (".doc", ".docx", ".pdf"):
        raise WorkerError("输入项定义无效")
    src = work / "in" / (role + ext)
    if src.is_symlink() or not src.is_file():
        raise WorkerError("输入文件不可用")

    scripts = Path(payload["paths"]["scripts"])
    if scripts.is_symlink() or not scripts.is_dir():
        raise WorkerError("输入转换组件目录不可用")

    if ext == ".docx":
        text = _docx_to_text(src, scripts)
    elif ext == ".doc":
        text = _doc_to_text(src, payload["paths"])
    else:
        text = _pdf_to_text(src, payload['paths'])

    if payload["scope"] == "claim":
        text = _claim_text(text, scripts)
    if not text.strip():
        raise WorkerError('文档未提取到可校对的文字')
    if len(text) > MAX_TEXT or len(text.encode('utf-8')) > MAX_TOOL_OUTPUT:
        raise WorkerError("提取文本超过上限")
    return text


def _atomic_write(path: Path, content: str) -> None:
    import secrets
    tmp = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(str(tmp), str(path))


def _outcome(work: Path, attempt: str, status: str, error: str, direction=None, scope=None) -> None:
    payload = {"attempt": attempt, "status": status, "error": error, "results": {}}
    if direction is not None:payload['direction']=direction
    if scope is not None:payload['scope']=scope
    try:
        _atomic_write(work / "state" / "outcome.json", json.dumps(payload, ensure_ascii=False))
    except Exception:
        pass


def run(raw: str, argv: list, env: dict) -> int:
    work = None
    attempt = ""
    try:
        if len(raw.encode("utf-8")) > MAX_STDIN:
            raise WorkerError("请求过大")
        try:
            payload = json.loads(raw)
        except Exception:
            raise WorkerError("请求格式无效") from None
        if not isinstance(payload, dict):
            raise WorkerError("请求格式无效")
        attempt = payload.get("attempt")
        if not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f]{16,64}", attempt):
            raise WorkerError("请求标识无效")
        work_str = payload.get("work")
        if not isinstance(work_str, str) or not os.path.isabs(work_str):
            raise WorkerError("工作目录无效")
        work = Path(work_str)
        if work.is_symlink() or not work.is_dir():
            raise WorkerError("工作目录无效")
        if payload.get("scope") not in ("full", "claim"):
            raise WorkerError("校对范围无效")
        jobs = payload.get("jobs")
        if not isinstance(jobs, list) or not jobs:
            raise WorkerError("输入项无效")

        skip_limits = NO_LIMITS_FLAG in argv
        if skip_limits and env.get(TEST_ENV) != "1":
            raise WorkerError("非测试模式禁止跳过资源限制")
        apply_resource_limits(not skip_limits)
        p = payload["paths"]
        install_guard(work_str, p["scripts"], p["antiword_bin"], p["antiword_home"], p.get('ocr_root', ''))

        direction=None
        effective_scope=payload['scope']
        if payload.get('detect_direction'):
            if {j.get('role') for j in jobs if isinstance(j,dict)}!={'src','trans'}:
                raise WorkerError('语言检测需要原文和译文')
            direction={}
            detector = _language_tools()
        texts={}
        scripts=Path(p['scripts'])
        for job in jobs:
            if not isinstance(job, dict):
                raise WorkerError('输入项无效')
            role=job['role']
            side='原文' if role=='src' else '译文'
            try:
                text=_extract(job,work,{**payload,'scope':'full'})
                texts[role]=_claim_text(text,scripts) if effective_scope=='claim' else text
            except WorkerError as exc:
                raise WorkerError(side+'：'+str(exc)) from None
        if direction is not None and effective_scope=='full' and payload.get('detect_scope'):
            # A standalone claims document implies a claims-only task only when
            # both sides have a recoverable claim block. Never substitute an arbitrary full text.
            claims={}
            prefaces=frozenset(map(detector.title, detector.CLAIM_PREFACES))
            for role,text in texts.items():
                first=next((line for line in text.splitlines() if line.strip()),'')
                front=detector.title(first)
                titled=front in detector.CLAIM_KEYS
                marker=bool(re.match(r'^\s*(?:[【\[［](?:請求項|権利要求|权利要求|權利要求)\s*\d+[】\]］]|(?:Claim|(?:Patent)?anspruch)\s+\d+(?:\s|[.:)]|$))',first,re.I))
                weak=bool(re.match(r'^\s*(?:【\d{1,3}】|\d{1,3}[、.．)](?!\d))', first))
                prefaced=front in prefaces
                if titled or marker or prefaced or weak:
                    try:
                        candidate=_claim_text(text,scripts,standalone=not titled)
                        if titled and candidate.strip()!=text.strip():
                            continue # A following specification/abstract makes this a full document.
                        claims[role]=candidate
                    except WorkerError:
                        if marker or prefaced:
                            side='原文' if role=='src' else '译文'
                            raise WorkerError(side+'：疑似独立权利要求稿，但权项范围或编号不明确。请检查文件。') from None
            if claims:
                for role,text in texts.items():
                    if role not in claims:
                        try:claims[role]=_claim_text(text,scripts)
                        except WorkerError:
                            side='原文' if role=='src' else '译文'
                            raise WorkerError(side+'：另一份文件只有权利要求，但本文件未能定位对应权项。') from None
                texts=claims
                effective_scope='claim'
        for role,text in texts.items():
            if direction is not None:
                evidence='\n'.join(line for line in text.splitlines()
                                   if detector.title(line) not in detector.CLAIM_KEYS | detector.END_KEYS)
                direction['src' if role=='src' else 'tgt']=detector.detect(evidence)
            _atomic_write(work/'result'/(role+'.txt'),text)
        _outcome(work, attempt, 'done', '', direction=direction, scope=effective_scope)
        return 0
    except WorkerError as exc:
        if work is not None and attempt:
            _outcome(work, attempt, "failed", str(exc))
        return 0
    except Exception:
        # 未知异常：只写安全短语，不泄露异常字符串 / 路径 / 案文。
        if work is not None and attempt:
            _outcome(work, attempt, "failed", "输入转换内部错误")
        return 0


def main() -> int:
    try:
        raw_bytes = sys.stdin.buffer.read(MAX_STDIN + 1)
    except Exception:
        return 2
    if len(raw_bytes) > MAX_STDIN:
        return 2
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return 2
    return run(raw, sys.argv[1:], dict(os.environ))


if __name__ == "__main__":
    sys.exit(main())
