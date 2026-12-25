#!/bin/bash
# 专利新申请套模板启动器（macOS / Linux）
cd "$(dirname "$0")"

if [ $# -lt 1 ]; then
    echo "用法: ./run.sh 源文件.docx [模板.docx] [输出.docx] [--no-bg]"
    echo "      模板可选：不传时使用 skill 内置的「【模版】新申请.docx」"
    echo "      --no-bg：去除页面底色，成品背景无色（默认保留模板底色）"
    exit 1
fi

# 检查依赖
python3 -c "import docx" >/dev/null 2>&1
if [ $? -ne 0 ]; then
    echo "[提示] 未检测到 python-docx，正在安装..."
    python3 -m pip install python-docx
fi

python3 fill_template.py "$@"
