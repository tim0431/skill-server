"""永新内网只读桥接队列（仅在存在 state/bridge_token.txt 时启用，生产默认关闭）。

安全边界：
  - 仅允许本机回环地址 (127.0.0.1 / ::1，经 SSH 隧道转发) 调用；
  - 必须携带与 state/bridge_token.txt 一致的 X-Bridge-Token（常时间比对）；
  - 仅传递 6 位数字案号，不存储或转发任何内网账号密码。
"""
import base64
import hmac
import json
import re
import threading
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCAL_CFG = HERE / "config.local.json"
CASE_RE = re.compile(r"^\d{6}$")
OA_EXTS = (".pdf", ".docx")
CLAIMS_EXTS = (".pdf", ".docx", ".txt", ".md")
MAX_FILE_BYTES = 20 * 1024 * 1024

_LOCK = threading.Lock()
_COND = threading.Condition(_LOCK)
_QUEUE = []
_PENDING = {}
_LAST_SEEN = 0.0


def _read_token():
    try:
        d = json.loads(LOCAL_CFG.read_text(encoding="utf-8"))
        return str(d.get("intranet_bridge_token") or "").strip()
    except (OSError, ValueError):
        return ""


def enabled():
    return len(_read_token()) >= 16


def verify_request(client_ip, header_token):
    if client_ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        return False
    expected = _read_token()
    if len(expected) < 16 or not header_token:
        return False
    return hmac.compare_digest(expected, str(header_token).strip())


def is_online(max_age=35.0):
    with _LOCK:
        return (time.monotonic() - _LAST_SEEN) <= max_age and _LAST_SEEN > 0


def next_request(wait_s=20.0):
    global _LAST_SEEN
    deadline = time.monotonic() + max(0.0, min(wait_s, 25.0))
    with _COND:
        _LAST_SEEN = time.monotonic()
        while not _QUEUE:
            rem = deadline - time.monotonic()
            if rem <= 0:
                _LAST_SEEN = time.monotonic()
                return None
            _COND.wait(timeout=rem)
            _LAST_SEEN = time.monotonic()
        item = _QUEUE.pop(0)
        return item


def _decode_file(obj, allowed_exts, label):
    if not isinstance(obj, dict):
        raise ValueError(f"{label} 格式错误")
    name = str(obj.get("name") or "").strip()
    if not name or "/" in name or "\\" in name or len(name) > 180:
        raise ValueError(f"{label} 文件名非法")
    suffix = Path(name).suffix.lower()
    if suffix not in allowed_exts:
        raise ValueError(f"{label} 文件格式不支持: {suffix}")
    raw = base64.b64decode(str(obj.get("b64") or ""), validate=True)
    if not raw:
        raise ValueError(f"{label} 文件为空")
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"{label} 超过 20MB 上限")
    return {
        "name": name,
        "suffix": suffix,
        "raw": raw,
        "desc": str(obj.get("desc") or "")[:120],
        "category": str(obj.get("category") or "")[:60],
        "date": str(obj.get("date") or "")[:20],
    }


def submit_result(req_id, payload):
    with _COND:
        slot = _PENDING.get(req_id)
        if slot is None:
            return False
        slot["result"] = payload if isinstance(payload, dict) else {"ok": False, "error": "桥接返回格式错误"}
        slot["done"] = True
        _COND.notify_all()
        return True


def fetch_case(case_no, log=None, timeout=90.0):
    case_no = str(case_no or "").strip()
    if not CASE_RE.fullmatch(case_no):
        return {"ok": False, "error": "案号必须是 6 位数字"}
    if not enabled():
        return {"ok": False, "error": "当前环境未开启内网桥接"}
    if not is_online():
        return {"ok": False, "error": "内网桥接未在线，请确认你电脑上的桥接脚本正在运行"}
    req_id = uuid.uuid4().hex[:16]
    slot = {"done": False, "result": None}
    with _COND:
        _PENDING[req_id] = slot
        _QUEUE.append({"id": req_id, "case_no": case_no})
        _COND.notify_all()
    if log:
        log(f"已向内网桥接派发案号 {case_no}，等待拉取最新 OA 通知书与权利要求…")
    deadline = time.monotonic() + timeout
    with _COND:
        while not slot["done"]:
            rem = deadline - time.monotonic()
            if rem <= 0:
                _PENDING.pop(req_id, None)
                return {"ok": False, "error": "等待内网桥接响应超时，请检查 VPN 连接与桥接脚本"}
            _COND.wait(timeout=min(rem, 2.0))
        _PENDING.pop(req_id, None)
        res = slot["result"] or {}
    if not res.get("ok"):
        return {"ok": False, "error": str(res.get("error") or "内网拉取失败")[:300]}
    try:
        oa_f = _decode_file(res.get("oa"), OA_EXTS, "OA 通知书")
        cl_f = _decode_file(res.get("claims"), CLAIMS_EXTS, "权利要求") if res.get("claims") else None
    except Exception as e:
        return {"ok": False, "error": f"桥接文件校验失败：{e}"}
    raw_meta = res.get("case_meta") if isinstance(res.get("case_meta"), dict) else {}
    meta = {}
    for k in ("我方案号", "对方案号", "申请人案号", "中文发明名称", "客户名称", "申请号", "代理人", "事务所名称", "案件状态"):
        v = str(raw_meta.get(k) or "").strip()[:200]
        if v:
            meta[k] = v
    return {
        "ok": True,
        "oa": oa_f,
        "claims": cl_f,
        "case_meta": meta,
        "total_files": int(res.get("total_files") or 0),
        "warnings": [str(w)[:200] for w in (res.get("warnings") or [])[:5]],
    }
