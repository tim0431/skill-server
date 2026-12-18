"""Markdown 报告的只读网页预览：只认标题、表格、列表、引用、代码块与行内强调，全部先转义。"""
import html
import re

_CSS = ("body{font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;"
        "color:#2c2c2a;line-height:1.7;margin:0;padding:20px 26px;font-size:14px}"
        "h1,h2,h3,h4{line-height:1.4;margin:1.2em 0 .5em}h1{font-size:22px}h2{font-size:18px;border-bottom:1px solid #e6e6e0;padding-bottom:4px}"
        "h3{font-size:16px}table{border-collapse:collapse;margin:10px 0;width:100%;font-size:13px}"
        "th,td{border:1px solid #d8d8d2;padding:5px 8px;text-align:left;vertical-align:top}th{background:#f4f4ef}"
        "code{background:#f4f4ef;padding:1px 4px;border-radius:3px}pre{background:#f4f4ef;padding:10px;overflow:auto}"
        "blockquote{margin:8px 0;padding:4px 12px;border-left:3px solid #d8d8d2;color:#5f5e5a}hr{border:0;border-top:1px solid #e6e6e0}")


def _inline(text):
    s = html.escape(text, quote=False)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\*\w])\*(?!\s)(.+?)(?<!\s)\*(?![\*\w])", r"<em>\1</em>", s)
    return s


def _cells(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in line.split("|")]


def render(text, title=""):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, i, para = [], 0, []

    def flush():
        if para:
            out.append("<p>" + "<br>".join(_inline(x) for x in para) + "</p>")
            para.clear()

    sep = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
    while i < len(lines):
        ln = lines[i]
        st = ln.strip()
        if st.startswith("```"):
            flush()
            i += 1
            buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            out.append("<pre><code>" + html.escape("\n".join(buf), quote=False) + "</code></pre>")
            i += 1
            continue
        if "|" in st and i + 1 < len(lines) and sep.match(lines[i + 1]):
            flush()
            head = _cells(st)
            out.append("<table><thead><tr>" + "".join("<th>%s</th>" % _inline(c) for c in head) + "</tr></thead><tbody>")
            i += 2
            while i < len(lines) and "|" in lines[i].strip() and lines[i].strip():
                out.append("<tr>" + "".join("<td>%s</td>" % _inline(c) for c in _cells(lines[i])) + "</tr>")
                i += 1
            out.append("</tbody></table>")
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", st)
        if m:
            flush()
            n = len(m.group(1))
            out.append("<h%d>%s</h%d>" % (n, _inline(m.group(2)), n))
            i += 1
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", st):
            flush()
            out.append("<hr>")
            i += 1
            continue
        if re.match(r"^([-*+]|\d+[.)])\s+", st):
            flush()
            ordered = bool(re.match(r"^\d", st))
            tag = "ol" if ordered else "ul"
            out.append("<%s>" % tag)
            while i < len(lines) and re.match(r"^\s*([-*+]|\d+[.)])\s+", lines[i]):
                out.append("<li>%s</li>" % _inline(re.sub(r"^\s*([-*+]|\d+[.)])\s+", "", lines[i])))
                i += 1
            out.append("</%s>" % tag)
            continue
        if st.startswith(">"):
            flush()
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(_inline(lines[i].strip()[1:].strip()))
                i += 1
            out.append("<blockquote>" + "<br>".join(buf) + "</blockquote>")
            continue
        if not st:
            flush()
        else:
            para.append(st)
        i += 1
    flush()
    return ("<!doctype html><html><head><meta charset=\"utf-8\"><title>%s</title><style>%s</style></head><body>%s</body></html>"
            % (html.escape(title), _CSS, "\n".join(out)))
