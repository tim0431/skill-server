#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared helpers for the patent-drawing skill scripts.

Standard library only; Pillow is only required when rendering PNG outputs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

FIGURE_NO_RE = re.compile(r"图\s*(\d+)")
STEP_ID_RE = re.compile(r"\bS\d{2,4}\b")


def read_json(path: Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8-sig") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("Drawing spec JSON must be an object.")
    return data


def write_json(path: Path, data: dict[str, Any]) -> None:
    with Path(path).open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def eprint(*args: Any) -> None:
    print(*args, file=sys.stderr)


def flatten_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(flatten_text(v) for v in value)
    if isinstance(value, dict):
        return "\n".join(flatten_text(v) for v in value.values())
    return str(value)


def normalize_node(node: Any, index: int) -> dict[str, Any]:
    if isinstance(node, str):
        return {"id": f"N{index}", "label": node.strip(), "shape": "process"}
    result = dict(node)
    result["id"] = str(result.get("id") or f"N{index}")
    result["label"] = str(result.get("label") or "").strip()
    result["shape"] = str(result.get("shape") or "process").lower()
    if result.get("ref") is not None and str(result["ref"]).strip():
        result["ref"] = str(result["ref"]).strip()
    else:
        result.pop("ref", None)
    if result.get("group") is not None and str(result["group"]).strip():
        result["group"] = str(result["group"]).strip()
    return result


def normalize_edge(edge: Any) -> dict[str, Any] | None:
    if isinstance(edge, (list, tuple)) and len(edge) >= 2:
        result: dict[str, Any] = {"from": str(edge[0]), "to": str(edge[1])}
        if len(edge) >= 3 and edge[2]:
            result["label"] = str(edge[2]).strip()
        return result
    if isinstance(edge, dict):
        src = edge.get("from") or edge.get("source")
        dst = edge.get("to") or edge.get("target")
        if not src or not dst:
            return None
        result = {"from": str(src), "to": str(dst)}
        if edge.get("label"):
            result["label"] = str(edge["label"]).strip()
        if edge.get("both") or edge.get("bidirectional"):
            result["both"] = True
        if edge.get("dashed") or edge.get("style") == "dashed":
            result["dashed"] = True
        return result
    return None


def normalize_figures(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize a spec dict containing `drawings` (list of figures) or a single figure dict."""
    raw_list = data.get("drawings")
    if raw_list is None:
        if any(k in data for k in ("nodes", "participants", "groups")):
            raw_list = [data]
        else:
            return []
    if not isinstance(raw_list, list):
        raise ValueError("`drawings` must be a list of figure objects.")

    figures: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_list, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Figure #{idx} must be a JSON object.")
        fig = dict(raw)
        fig["figure_no"] = int(fig.get("figure_no", idx))
        fig["type"] = str(fig.get("type") or "flowchart").lower().strip()
        fig["title"] = str(fig.get("title") or "").strip()
        if fig["type"] == "sequence":
            participants = []
            for p_idx, p in enumerate(fig.get("participants") or [], start=1):
                if isinstance(p, str):
                    participants.append({"id": f"P{p_idx}", "label": p.strip()})
                else:
                    pd = dict(p)
                    pd["id"] = str(pd.get("id") or f"P{p_idx}")
                    pd["label"] = str(pd.get("label") or "").strip()
                    if pd.get("ref") is not None and str(pd["ref"]).strip():
                        pd["ref"] = str(pd["ref"]).strip()
                    else:
                        pd.pop("ref", None)
                    participants.append(pd)
            fig["participants"] = participants
            fig["messages"] = list(fig.get("messages") or [])
        else:
            fig["nodes"] = [normalize_node(n, i) for i, n in enumerate(fig.get("nodes") or [], start=1)]
            edges = [normalize_edge(e) for e in (fig.get("edges") or [])]
            fig["edges"] = [e for e in edges if e]
        figures.append(fig)
    figures.sort(key=lambda f: f["figure_no"])
    return figures


# ---------------------------------------------------------------------------
# CJK Fonts & Text Wrapping
# ---------------------------------------------------------------------------

CJK_FONT_CANDIDATES = [
    # macOS
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/Library/Fonts/Songti.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    # Windows
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\simsunb.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
]

_FONT_CACHE: list[str | None] = []


def find_cjk_font_path() -> str | None:
    if _FONT_CACHE:
        return _FONT_CACHE[0]
    found: str | None = None
    env = os.environ.get("PATENT_CJK_FONT")
    if env and Path(env).exists():
        found = env
    if not found:
        for cand in CJK_FONT_CANDIDATES:
            if Path(cand).exists():
                found = cand
                break
    if not found and shutil.which("fc-match"):
        try:
            out = subprocess.run(
                ["fc-match", "-f", "%{file}", ":lang=zh-cn"],
                capture_output=True, text=True, timeout=10,
            ).stdout.strip()
            if out and Path(out).exists():
                found = out
        except (OSError, subprocess.SubprocessError):
            found = None
    _FONT_CACHE.append(found)
    return found


def load_cjk_font(size: int):
    try:
        from PIL import ImageFont
    except ImportError as exc:
        raise RuntimeError("Pillow is required for PNG rendering (pip install pillow).") from exc
    path = find_cjk_font_path()
    if not path:
        raise RuntimeError(
            "No Chinese font found. Install Songti/SimSun/Noto CJK or set PATENT_CJK_FONT."
        )
    return ImageFont.truetype(path, size=size)


def text_units(text: str) -> float:
    units = 0.0
    for ch in text:
        if ord(ch) < 0x2E80:
            units += 0.62 if not ch.isspace() else 0.35
        else:
            units += 1.0
    return units


def wrap_text(text: str, max_units: float) -> list[str]:
    text = re.sub(r"\s+", " ", text.strip())
    if not text:
        return [""]
    tokens = re.findall(r"[A-Za-z0-9_.+\-/%()]+|\s|.", text)
    lines: list[str] = []
    current = ""
    for token in tokens:
        candidate = current + token
        if current and text_units(candidate) > max_units:
            if token.isspace():
                lines.append(current.rstrip())
                current = ""
                continue
            if token in "，。；：、）」』,.;:)" and len(current) > 1:
                lines.append(current[:-1])
                current = current[-1] + token
                continue
            lines.append(current.rstrip())
            current = token.lstrip()
        else:
            current = candidate
    if current.strip():
        lines.append(current.rstrip())
    return lines or [""]
