#!/bin/bash
# 转OA模板填写启动器（macOS / Linux）
# 用法：
#   第1次（仅提取字段）: ./run.sh OA通知书.pdf 案件信息列表.pdf
#   第2次（生成 docx） : ./run.sh OA通知书.pdf 案件信息列表.pdf 输出.docx body.md [opinion.md]
cd "$(dirname "$0")"

if [ $# -lt 2 ]; then
    echo "用法: ./run.sh OA通知书.pdf 案件信息列表.pdf [输出.docx] [body.md]"
    echo "  第1次（提取字段）: ./run.sh OA通知书.pdf 案件信息列表.pdf"
    echo "  第2次（生成docx）: ./run.sh OA通知书.pdf 案件信息列表.pdf 输出.docx body.md"
    exit 1
fi

OA_PDF="$1"
INFO_PDF="$2"
OUT_DOCX="${3:-}"
BODY_MD="${4:-}"
OPINION_MD="${5:-}"

# 查找 python 解释器
PY=python3
command -v python3 >/dev/null 2>&1 || PY=python

# 字段 JSON 默认写在当前目录
if [ -n "$OUT_DOCX" ]; then
    FIELDS_JSON="${OUT_DOCX%.docx}_fields.json"
else
    FIELDS_JSON="_oa_fields.json"
fi

echo "[1/2] 提取字段..."
"$PY" extract_fields.py "$OA_PDF" "$INFO_PDF" "$FIELDS_JSON" || exit 1

if [ -z "$BODY_MD" ]; then
    echo ""
    echo "[提示] 字段已保存到: $FIELDS_JSON"
    echo "       请撰写正文 body.md（「弊社の見解及び提案」之后的内容，Markdown），然后运行："
    echo "       ./run.sh \"$OA_PDF\" \"$INFO_PDF\" 输出.docx body.md"
    exit 0
fi

echo "[2/2] 生成 docx..."
OPINION_ARGS=()
[ -n "$OPINION_MD" ] && OPINION_ARGS=(--opinion "$OPINION_MD")
"$PY" build_docx.py --fields "$FIELDS_JSON" --body "$BODY_MD" --config config.json "${OPINION_ARGS[@]}" --out "$OUT_DOCX" || exit 1
echo "[完成] $OUT_DOCX"
