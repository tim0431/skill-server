#!/bin/bash
# run.sh — macOS 自适应启动器
# 自动定位 Python 环境、补装依赖、调用 oa_cited_download.py
# 用法与主脚本完全一致：./run.sh --oa OA.pdf [--dry-run] ...
set -e

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MAIN="$SKILL_DIR/scripts/oa_cited_download.py"
VENV="$SKILL_DIR/.venv"

# ---- 1. 选基础 Python：managed 优先，系统 python3 兜底
find_base_python() {
    # WorkBuddy managed 环境（已装好 requests/pdfplumber 则直接用）
    local wb="$HOME/.workbuddy/binaries/python/envs/default/bin/python"
    [ -x "$wb" ] && { echo "$wb"; return; }
    # managed 版本目录（取最高版本）
    local latest
    latest=$(ls -d "$HOME"/.workbuddy/binaries/python/versions/*/bin/python3 2>/dev/null | sort -V | tail -1)
    [ -n "$latest" ] && { echo "$latest"; return; }
    # 系统 python3
    command -v python3 >/dev/null 2>&1 && { command -v python3; return; }
    echo ""
}

BASE_PY="$(find_base_python)"
if [ -z "$BASE_PY" ]; then
    echo "错误：未找到 python3。请先安装 Xcode CLT（xcode-select --install）或 python.org 安装包。" >&2
    exit 1
fi

# ---- 2. 决定运行环境：WorkBuddy default venv 直接用；否则用 skill 本地 .venv
if [ "$BASE_PY" = "$HOME/.workbuddy/binaries/python/envs/default/bin/python" ]; then
    PY="$BASE_PY"
else
    if [ ! -x "$VENV/bin/python" ]; then
        echo "首次运行，创建虚拟环境：$VENV" >&2
        "$BASE_PY" -m venv "$VENV"
    fi
    PY="$VENV/bin/python"
fi

# ---- 3. 依赖自检（缺什么装什么）
need_install=()
"$PY" -c "import requests"  2>/dev/null || need_install+=(requests)
"$PY" -c "import pdfplumber" 2>/dev/null || need_install+=(pdfplumber)
"$PY" -c "import docx"      2>/dev/null || need_install+=(python-docx)
if [ ${#need_install[@]} -gt 0 ]; then
    echo "安装依赖：${need_install[*]}" >&2
    "$PY" -m pip install --quiet "${need_install[@]}"
fi

# ---- 4. 转发全部参数给主脚本
exec "$PY" "$MAIN" "$@"
