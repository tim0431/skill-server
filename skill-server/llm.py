#!/usr/bin/env python3
"""
模型调用封装（服务器端，纯标准库，不引入任何第三方依赖）

用途：让服务器上的工具（当前为「译文校对」的 AI 复核层）能调用 DeepSeek。

配置来源（按优先级）：
  1. 进程环境变量 DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL
     —— 由 systemd EnvironmentFile=/opt/skill-server/.secrets.env 注入
  2. 兜底：直接读 /opt/skill-server/.secrets.env
  密钥文件权限 600 root，不进代码库、不进备份、不写日志。

安全约定：
  - 任何情况下不返回、不打印完整密钥（只给 sk-xxxxxx…xxxx 掩码）
  - 异常信息里剥离 Authorization 头
  - 调用审计只记 model / tokens / 耗时，不记正文

可用模型（2026-09-23 实测 /models）：
  deepseek-flash    DeepSeek-V4.1-Flash  ctx 1,048,576  max_out 393,216
  deepseek-v4-pro   DeepSeek-V4-Pro      ctx 1,048,576  max_out 393,216
"""

import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

ENV_FILE = Path("/opt/skill-server/.secrets.env")

DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"

# 单次请求上限；DeepSeek 对超长 max_tokens 会报错，故做软上限
MAX_OUT_CAP = 65536
HTTP_TIMEOUT = 300
RETRIES = 2
RETRY_BACKOFF = (2, 5)          # 秒，逐次退避

_KEY_RE = re.compile(r"sk-[A-Za-z0-9]{10,}")


class LLMError(RuntimeError):
    """模型调用失败（网络/服务端错误）。"""


class LLMUnavailable(LLMError):
    """未配置密钥，AI 层不可用。"""


# ── 配置 ──────────────────────────────────────────────────

def _read_env_file(path: Path = ENV_FILE) -> dict:
    out = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def config() -> dict:
    """返回 {'key','base','model','source'}；key 为空表示未配置。"""
    file_env = _read_env_file()
    key = os.environ.get("DEEPSEEK_API_KEY") or file_env.get("DEEPSEEK_API_KEY", "")
    base = (os.environ.get("DEEPSEEK_BASE_URL")
            or file_env.get("DEEPSEEK_BASE_URL")
            or DEFAULT_BASE).rstrip("/")
    model = (os.environ.get("DEEPSEEK_MODEL")
             or file_env.get("DEEPSEEK_MODEL")
             or DEFAULT_MODEL)
    src = "env" if os.environ.get("DEEPSEEK_API_KEY") else ("file" if key else "none")
    return {"key": key.strip(), "base": base, "model": model, "source": src}


def available() -> bool:
    return bool(config()["key"])


def masked_key(key: str) -> str:
    if not key:
        return "(未配置)"
    if len(key) <= 12:
        return "***"
    return f"{key[:6]}…{key[-4:]}"


def _scrub(text: str) -> str:
    """从任意输出中抹掉疑似密钥。"""
    return _KEY_RE.sub("sk-***", str(text))


# ── 调用 ──────────────────────────────────────────────────

def chat(messages,
         model: str | None = None,
         max_tokens: int = 8192,
         temperature: float | None = None,
         json_mode: bool = False,
         timeout: int = HTTP_TIMEOUT,
         retries: int = RETRIES,
         extra: dict | None = None,
         key: str | None = None,
         base: str | None = None) -> dict:
    """调一次 /chat/completions。

    messages: [{"role":"system|user|assistant","content":"..."}]
    返回 {"content","reasoning","usage","model","elapsed","finish_reason"}
    失败抛 LLMError / LLMUnavailable。
    """
    cfg = config()
    # 显式传入时优先（供按人计费的流水线使用），否则回落服务器默认配置。
    if key:
        cfg = dict(cfg, key=key, base=(base or cfg["base"]).rstrip("/"))
    if not cfg["key"]:
        raise LLMUnavailable("未配置 DEEPSEEK_API_KEY（见 /opt/skill-server/.secrets.env）")

    model = model or cfg["model"]
    body = {
        "model": model,
        "messages": messages,
        "max_tokens": max(1, min(int(max_tokens), MAX_OUT_CAP)),
        "stream": False,
    }
    if temperature is not None:
        body["temperature"] = float(temperature)
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if extra:
        body.update(extra)

    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    url = cfg["base"] + "/chat/completions"

    last_err = None
    for attempt in range(retries + 1):
        t0 = time.time()
        try:
            req = urllib.request.Request(
                url, data=payload, method="POST",
                headers={
                    "Authorization": "Bearer " + cfg["key"],
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            data = json.loads(raw)
            elapsed = round(time.time() - t0, 2)
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            return {
                "content": msg.get("content") or "",
                "reasoning": msg.get("reasoning_content") or "",
                "usage": data.get("usage") or {},
                "model": data.get("model") or model,
                "finish_reason": choice.get("finish_reason") or "",
                "elapsed": elapsed,
            }
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            # 4xx（除 429）一般重试无益
            if e.code not in (429, 500, 502, 503, 504) or attempt >= retries:
                raise LLMError(f"HTTP {e.code} {e.reason} {_scrub(detail)}") from None
            last_err = f"HTTP {e.code} {e.reason}"
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as e:
            if attempt >= retries:
                raise LLMError(f"网络失败：{_scrub(repr(e))}") from None
            last_err = _scrub(repr(e))
        except json.JSONDecodeError as e:
            raise LLMError(f"响应不是合法 JSON：{_scrub(repr(e))}") from None

        time.sleep(RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF) - 1)])

    raise LLMError(f"重试 {retries} 次仍失败：{last_err}")


def chat_json(messages, schema_hint: str = "", **kw) -> tuple:
    """要求模型输出 JSON 对象，返回 (obj, meta)；解析失败抛 LLMError。

    schema_hint 会追加到末尾，用来说明期望的字段结构。
    """
    msgs = list(messages)
    if schema_hint:
        msgs = msgs + [{"role": "user", "content": schema_hint}]
    kw.setdefault("json_mode", True)
    r = chat(msgs, **kw)
    text = (r["content"] or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMError(f"模型未返回合法 JSON：{e}；开头：{text[:200]}") from None
    return obj, r


def health() -> dict:
    """不消耗额度：只报告配置状态。"""
    cfg = config()
    return {
        "configured": bool(cfg["key"]),
        "key": masked_key(cfg["key"]),
        "base": cfg["base"],
        "model": cfg["model"],
        "source": cfg["source"],
    }


def _selftest(real: bool = False) -> int:
    h = health()
    print("配置：", json.dumps(h, ensure_ascii=False))
    if not h["configured"]:
        print("结果：未配置密钥，AI 层不可用")
        return 2
    print("密钥来源：", h["source"])
    if not real:
        print("（加 --real 可发一次最小真实请求）")
        return 0
    try:
        r = chat([{"role": "user", "content": "回复两个字：可用"}], max_tokens=32)
    except LLMError as e:
        print("调用失败：", e)
        return 1
    print(f"模型：{r['model']}  耗时：{r['elapsed']}s  finish={r['finish_reason']}")
    print("用量：", json.dumps(r["usage"], ensure_ascii=False))
    print("正文长度：", len(r["content"]), "推理长度：", len(r["reasoning"]))
    print("结果：连通")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_selftest("--real" in sys.argv))
