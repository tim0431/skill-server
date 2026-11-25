"""无密钥本地模型传输适配器：严禁读取环境变量或外部密钥文件，仅接收受控进程内存注入配置。"""
import json
import re
import socket
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
MAX_OUT_CAP = 65536
HTTP_TIMEOUT = 300
RETRIES = 0
_KEY_RE = re.compile(r"(?:sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+)", re.I)


class LLMError(RuntimeError):
    """模型调用失败。"""


class LLMUnavailable(LLMError):
    """未注入授权模型配置。"""


def config() -> dict:
    return {"key": "", "base": DEFAULT_BASE, "model": DEFAULT_MODEL, "source": "unconfigured"}


def available() -> bool:
    return bool((config() or {}).get("key"))


def masked_key(key: str) -> str:
    if not key:
        return "(未配置)"
    return "***" if len(key) <= 12 else f"{key[:6]}…{key[-4:]}"


def _scrub(text: str) -> str:
    return _KEY_RE.sub("***", str(text))


def chat(messages, model=None, max_tokens=8192, temperature=None, json_mode=False,
         timeout=HTTP_TIMEOUT, retries=RETRIES, extra=None) -> dict:
    cfg = config() or {}
    key = (cfg.get("key") or "").strip()
    if not key:
        raise LLMUnavailable("overlay 未注入运行期模型密钥")
    target_model = model or cfg.get("model") or DEFAULT_MODEL
    base = (cfg.get("base") or DEFAULT_BASE).rstrip("/")
    body = {"model": target_model, "messages": messages,
            "max_tokens": max(1, min(int(max_tokens), MAX_OUT_CAP)), "stream": False}
    if temperature is not None:
        body["temperature"] = float(temperature)
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if extra:
        body.update(extra)
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    url = base + "/chat/completions"
    t0 = time.time()
    try:
        req = urllib.request.Request(url, data=payload, method="POST", headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        return {
            "content": msg.get("content") or "",
            "reasoning": msg.get("reasoning_content") or "",
            "usage": data.get("usage") or {},
            "model": data.get("model") or target_model,
            "finish_reason": choice.get("finish_reason") or "",
            "elapsed": round(time.time() - t0, 2),
        }
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:240]
        except Exception:
            pass
        raise LLMError(f"HTTP {exc.code} {_scrub(detail)}") from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, ValueError) as exc:
        raise LLMError(f"模型请求异常：{_scrub(repr(exc))}") from None


def chat_json(messages, schema_hint: str = "", **kw) -> tuple:
    msgs = list(messages)
    if schema_hint:
        msgs = msgs + [{"role": "user", "content": schema_hint}]
    kw.setdefault("json_mode", True)
    res = chat(msgs, **kw)
    text = (res["content"] or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        return json.loads(text), res
    except ValueError as exc:
        raise LLMError(f"模型未返回合法 JSON：{exc}") from None


def health() -> dict:
    cfg = config() or {}
    key = cfg.get("key") or ""
    return {
        "configured": bool(key),
        "key": masked_key(key),
        "base": cfg.get("base") or DEFAULT_BASE,
        "model": cfg.get("model") or DEFAULT_MODEL,
        "source": cfg.get("source") or "unconfigured",
    }
