#!/usr/bin/env python3
"""从国际公开 PDF 中恢复智慧芽 description 接口剥离的小标题、文献前缀与附图说明图号。

只增补结构（小标题行、特許文献N：、[図N]），绝不改写智慧芽原文正文、上下标与表格。
"""
import difflib
import html
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

try:
    import pymupdf as fitz
except ImportError:
    try:
        import fitz
    except ImportError:
        fitz = None

JP_HEADINGS = [
    "技術分野",
    "背景技術",
    "先行技術文献",
    "特許文献",
    "非特許文献",
    "発明の概要",
    "発明が解決しようとする課題",
    "課題を解決するための手段",
    "発明の効果",
    "図面の簡単な説明",
    "発明を実施するための形態",
    "発明の実施形態",
    "実施例",
    "産業上の利用可能性",
    "符号の説明",
    "配列表フリーテキスト",
    "受託番号",
]

CN_HEADINGS = [
    "技术领域", "背景技术", "现有技术文献", "专利文献", "非专利文献",
    "发明内容", "发明概要", "发明所要解决的课题", "用于解决课题的手段",
    "发明效果", "发明的有益效果", "附图说明", "附图的简单说明",
    "具体实施方式", "用于实施发明的方式", "实施例",
    "工业实用性", "附图标记说明", "符号说明",
]

EN_HEADINGS = [
    "TECHNICAL FIELD", "BACKGROUND ART", "BACKGROUND OF THE INVENTION",
    "CITATION LIST", "PATENT LITERATURE", "NON PATENT LITERATURE",
    "SUMMARY OF INVENTION", "SUMMARY OF THE INVENTION",
    "TECHNICAL PROBLEM", "SOLUTION TO PROBLEM", "ADVANTAGEOUS EFFECTS OF INVENTION",
    "BRIEF DESCRIPTION OF DRAWINGS", "BRIEF DESCRIPTION OF THE DRAWINGS",
    "DESCRIPTION OF EMBODIMENTS", "DETAILED DESCRIPTION OF THE EMBODIMENTS",
    "EXAMPLES", "INDUSTRIAL APPLICABILITY", "REFERENCE SIGNS LIST",
]

_NORM_TRANS = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ：；，．（）［］一－−―",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz:;,.()[]----",
)

_FULLWIDTH_DIGITS = str.maketrans("0123456789", "０１２３４５６７８９")
_PARA_LINE_RE = re.compile(r"^\s*(?:<[^>]+>\s*)*[【\[]([0-9０-９]{4})[】\]](.*)$")
_CUSTOM_SUBHEAD_RE = re.compile(
    r"^(?:＜[^＞]{2,25}＞|〈[^〉]{2,25}〉|≪[^≫]{2,25}≫"
    r"|（(?:第[0-9０-９一二三四五六七八九十]+(?:実施形態|実施例|変形例)|変形例\s*[0-9０-９]*|実施例\s*[0-9０-９]*)）"
    r"|(?:第[0-9０-９一二三四五六七八九十]+(?:の)?(?:実施形態|実施例|変形例)|実施例\s*[0-9０-９]+|変形例\s*[0-9０-９]+))$",
)


def _norm(s):
    s = (s or "").translate(_NORM_TRANS)
    return re.sub(r"[\s\u3000]+", "", s)


def _clean_heading(txt, lang="jpn"):
    t = txt.strip()
    nt_clean = _norm(t).strip(".:：・ ")
    if not nt_clean:
        return None
    pool = JP_HEADINGS if lang == "jpn" else (CN_HEADINGS if lang == "chi_sim" else EN_HEADINGS)
    for h in pool:
        if _norm(h) == nt_clean:
            return h
    if len(nt_clean) >= 3:
        m = difflib.get_close_matches(nt_clean, [_norm(h) for h in pool], n=1, cutoff=0.72)
        if m:
            for h in pool:
                if _norm(h) == m[0]:
                    return h
    if _CUSTOM_SUBHEAD_RE.match(t):
        return t
    return None


def _text_overlap(ocr_str, body_str):
    a = re.sub(r"[^0-9A-Za-z\u3040-\u30ff\u4e00-\u9fff]", "", _norm(ocr_str))
    b = re.sub(r"[^0-9A-Za-z\u3040-\u30ff\u4e00-\u9fff]", "", _norm(body_str))
    if not a or not b:
        return 0.0
    if a in b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b[:max(len(a) * 2, 48)]).ratio()


def _extract_page_lines(doc, pno, dpi=180, lang="jpn"):
    page = doc[pno]
    raw_txt = page.get_text().strip()
    if len(raw_txt) >= 80:
        d = page.get_text("dict")
        h = float(d.get("height") or page.rect.height or 842)
        w = float(d.get("width") or page.rect.width or 595)
        out = []
        for blk in d.get("blocks", []):
            for ln in blk.get("lines", []):
                bbox = ln.get("bbox", (0, 0, 0, 0))
                txt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
                if txt and 0.08 * h < bbox[1] < 0.93 * h:
                    out.append((bbox[1], bbox[0], txt, w, h))
        out.sort()
        return out, False

    if not shutil.which("tesseract"):
        return [], True

    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    pix = page.get_pixmap(dpi=dpi)
    w, h = pix.width, pix.height
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        img_path = tf.name
    try:
        pix.save(img_path)
        r = subprocess.run(
            ["tesseract", img_path, "stdout", "-l", lang, "--psm", "6", "tsv"],
            capture_output=True, text=True, env=env, timeout=30
        )
    finally:
        if os.path.exists(img_path):
            os.unlink(img_path)
    lines = {}
    for row in r.stdout.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) >= 12 and cols[11].strip():
            key = (cols[2], cols[3], cols[4])
            x, y = int(cols[6]), int(cols[7])
            lines.setdefault(key, []).append((x, y, cols[11]))
    out = []
    for ws in lines.values():
        ws.sort()
        avg_y = sum(item[1] for item in ws) / len(ws)
        min_x = ws[0][0]
        txt = "".join(item[2] for item in ws).strip()
        if txt and 0.08 * h < avg_y < 0.93 * h:
            out.append((avg_y, min_x, txt, w, h))
    out.sort()
    return out, True


def _is_claims_page(lines):
    joined = _norm("".join(t for _, _, t, _, _ in lines[:12]))
    if any(k in joined for k in ("請求の範囲", "特許請求の範囲", "权利要求书", "CLAIMS")):
        return True
    return bool(re.search(r"(?:請求項|Claim)\s*\d+", joined, re.I))


def _is_drawing_page(lines):
    if len(lines) <= 3:
        return True
    prose = sum(
        1 for _, _, t, _, _ in lines
        if len(t) >= 18 and any(ch in t for ch in ("。", "、", "・・・", "…", ", ", ". "))
    )
    has_head = any(
        _clean_heading(t, "jpn") or _clean_heading(t, "chi_sim") or _clean_heading(t, "eng")
        for _, _, t, _, _ in lines
    )
    return prose < 2 and not has_head


def _is_spec_start(lines):
    joined = _norm("".join(t for _, _, t, _, _ in lines[:10]))
    return any(k in joined for k in ("明細書", "技術分野", "背景技術", "DESCRIPTION", "TECHNICALFIELD", "说明书"))


def _parse_desc_paras(desc_html):
    raw_lines = [ln for ln in str(desc_html or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    paras = []
    for ln in raw_lines:
        plain = re.sub(r"<[^>]+>", "", html.unescape(ln)).strip()
        m = re.match(r"^[【\[]([0-9０-９]{4})[】\]]\s*(.*)$", plain)
        if m:
            num = m.group(1).translate(_NORM_TRANS)
            paras.append((num, ln, m.group(2).strip()))
        else:
            paras.append((None, ln, plain))
    return paras


def _already_has_headings(paras):
    hits = 0
    for num, _, plain in paras[:30]:
        if num is None and (_clean_heading(plain, "jpn") or _clean_heading(plain, "chi_sim") or _clean_heading(plain, "eng")):
            hits += 1
    return hits >= 2


def _split_fig_html(raw_line, ocr_figs):
    """把【0008】类合并的附图说明拆回每图一行并补 [図N]。"""
    m = re.match(r"^(\s*(?:<[^>]+>\s*)*[【\[][0-9０-９]{4}[】\]](?:\s*</[^>]+>)*)\s*(.*)$", raw_line, re.S)
    if not m:
        return raw_line, 0
    head_tag, body_html = m.group(1), m.group(2).strip()
    if re.search(r"[\[【]\s*図\s*\d+", body_html):
        return raw_line, 0
    # 按句号切分（避开标签内部）
    sents = [s for s in re.split(r"(?<=。)\s*", body_html) if s.strip()]
    if len(sents) < 2 or len(ocr_figs) < 2:
        return raw_line, 0

    labels = []
    if len(sents) == len(ocr_figs):
        for idx, (lbl, _) in enumerate(ocr_figs):
            if re.fullmatch(r"\d+", lbl):
                labels.append(str(idx + 1))
            else:
                labels.append(lbl)
        new_body = "\n".join(f"[図{lbl}]{s}" for lbl, s in zip(labels, sents))
        return f"{head_tag}\n{new_body}", len(sents)

    # 句数与 OCR 行数不等时，按文本重叠把 [図N] 贴到对应句子开头
    sent_plain = [re.sub(r"<[^>]+>", "", html.unescape(s)) for s in sents]
    assigned = {}
    s_pos = 0
    for idx, (lbl, obody) in enumerate(ocr_figs):
        best_j, best_sc = None, 0.0
        for j in range(s_pos, len(sents)):
            sc = _text_overlap(obody[:20], sent_plain[j][:35])
            if sc > best_sc:
                best_sc, best_j = sc, j
        if best_j is not None and best_sc >= 0.45:
            clean_lbl = str(idx + 1) if re.fullmatch(r"\d+", lbl) else lbl
            assigned[best_j] = clean_lbl
            s_pos = best_j + 1

    if len(assigned) < 2:
        return raw_line, 0
    out_lines = []
    for j, s in enumerate(sents):
        if j in assigned:
            out_lines.append(f"[図{assigned[j]}]{s}")
        elif out_lines:
            out_lines[-1] += s
        else:
            out_lines.append(s)
    return f"{head_tag}\n" + "\n".join(out_lines), len(assigned)


def _add_lit_prefix(raw_line, prefix):
    m = re.match(r"^(\s*(?:<[^>]+>\s*)*[【\[][0-9０-９]{4}[】\]](?:\s*</[^>]+>)*)\s*(.*)$", raw_line, re.S)
    if not m:
        return raw_line
    return f"{m.group(1)}{prefix}{m.group(2).lstrip()}"


def _plain_index_map(html_text):
    """把去除 HTML 标签与空白后的字符序列映射回原 HTML 索引。"""
    norm_chars = []
    raw_idx = []
    i = 0
    n = len(html_text)
    while i < n:
        if html_text[i] == "<":
            j = html_text.find(">", i + 1)
            if j != -1:
                i = j + 1
                continue
        if html_text[i] == "&":
            m_ent = re.match(r"&[^;]{1,10};", html_text[i:])
            if m_ent:
                decoded = html.unescape(m_ent.group(0))
                for ch in decoded:
                    nc = _norm(ch)
                    if nc and not nc.isspace():
                        norm_chars.append(nc)
                        raw_idx.append(i)
                i += len(m_ent.group(0))
                continue
        nc = _norm(html_text[i])
        if nc and not nc.isspace():
            norm_chars.append(nc)
            raw_idx.append(i)
        i += 1
    return "".join(norm_chars), raw_idx


def _apply_lit_prefixes(raw_line, entries):
    """支持同一段内合并了多条特許/非特許文献时逐条拆行并补回前缀。"""
    if not entries:
        return raw_line, []
    if len(entries) == 1:
        return _add_lit_prefix(raw_line, entries[0][0]), [entries[0][0]]
    m = re.match(r"^(\s*(?:<[^>]+>\s*)*[【\[][0-9０-９]{4}[】\]](?:\s*</[^>]+>)*)\s*(.*)$", raw_line, re.S)
    if not m:
        return raw_line, []
    head_tag, body_html = m.group(1), m.group(2).lstrip()
    norm_body, idx_map = _plain_index_map(body_html)
    # 逐条锚定后续文献起点（严格递增）
    anchors = [(0, entries[0][0])]
    pos = 1
    for pref, rest in entries[1:]:
        n_rest = re.sub(r"\s+", "", _norm(rest))
        if not n_rest:
            continue
        found = -1
        for k in (14, 10, 7):
            key = n_rest[:k]
            if len(key) < 5:
                continue
            j = norm_body.find(key, pos)
            if j != -1:
                found = j
                break
        if found == -1:
            # 退回仅补首条前缀，避免误切正文
            return f"{head_tag}{entries[0][0]}{body_html}", [entries[0][0]]
        anchors.append((idx_map[found], pref))
        pos = found + 1
    if len(anchors) < 2:
        return f"{head_tag}{entries[0][0]}{body_html}", [entries[0][0]]
    parts = []
    used = []
    for a_i, (start_raw, pref) in enumerate(anchors):
        end_raw = anchors[a_i + 1][0] if a_i + 1 < len(anchors) else len(body_html)
        seg = body_html[start_raw:end_raw].strip()
        parts.append(f"{pref}{seg}")
        used.append(pref)
    return head_tag + "\n".join(parts), used


def enrich_description(desc_html, pdf_path, title=""):
    """对照国际公开 PDF 恢复缺失的小标题、文献编号前缀与 [図N]。返回 (new_desc, info)。"""
    info = {"used_pdf": False, "headings": [], "prefixes": [], "fig_splits": 0, "pages_scanned": []}
    if not desc_html or not pdf_path or not os.path.isfile(pdf_path) or fitz is None:
        return desc_html, info

    paras = _parse_desc_paras(desc_html)
    if not paras or _already_has_headings(paras):
        return desc_html, info

    plain_len = sum(len(p[2]) for p in paras)
    has_kana = bool(re.search(r"[\u3040-\u30ff]", desc_html))
    lang = "jpn" if has_kana else ("chi_sim" if re.search(r"[\u4e00-\u9fff]", desc_html) else "eng")

    doc = fitz.open(pdf_path)
    total = len(doc)
    if total == 0:
        return desc_html, info

    page_cache = {}

    def get_page(pno):
        if pno not in page_cache:
            lines, _ = _extract_page_lines(doc, pno, dpi=180, lang=lang)
            page_cache[pno] = lines
        return page_cache[pno]

    # 1. 找说明书起点
    spec_start = None
    for pno in range(min(6, total)):
        if _is_spec_start(get_page(pno)):
            spec_start = pno
            break
    if spec_start is None:
        spec_start = 2 if total > 2 else 0

    # 2. 找说明书终点（在权利要求/附图前止步）
    est_end = min(total - 1, spec_start + max(1, plain_len // 1000))
    lns_est = get_page(est_end)
    if _is_claims_page(lns_est) or _is_drawing_page(lns_est):
        p = est_end
        while p > spec_start and (_is_claims_page(get_page(p)) or _is_drawing_page(get_page(p))):
            p -= 2
        p = max(spec_start, p)
        while p + 1 < total and not (_is_claims_page(get_page(p + 1)) or _is_drawing_page(get_page(p + 1))):
            p += 1
        spec_end = p
    else:
        p = est_end
        while p + 1 < total and not (_is_claims_page(get_page(p + 1)) or _is_drawing_page(get_page(p + 1))):
            p += 2
        p = min(total - 1, p)
        while p > spec_start and (_is_claims_page(get_page(p)) or _is_drawing_page(get_page(p))):
            p -= 1
        spec_end = p

    # 3. 决定扫描页集合：文本型全扫；扫描型 <=20 页全扫，>20 页扫前部+尾部 5 页
    is_text_pdf = any(len(doc[p].get_text().strip()) >= 80 for p in range(spec_start, min(spec_end + 1, spec_start + 3)))
    spec_count = spec_end - spec_start + 1
    if is_text_pdf or spec_count <= 20:
        target_pages = list(range(spec_start, spec_end + 1))
    else:
        target_pages = []
        for pno in range(spec_start, min(spec_end + 1, spec_start + 6)):
            lns = get_page(pno)
            target_pages.append(pno)
            if any(_clean_heading(t, lang) in ("発明を実施するための形態", "発明の実施形態", "具体实施方式", "DESCRIPTION OF EMBODIMENTS")
                   for _, _, t, _, _ in lns):
                break
        for pno in range(max(spec_start, spec_end - 4), spec_end + 1):
            if pno not in target_pages:
                target_pages.append(pno)

    missing = [p for p in target_pages if p not in page_cache]
    if missing:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for pno, res in zip(missing, ex.map(lambda p: _extract_page_lines(doc, p, dpi=180, lang=lang)[0], missing)):
                page_cache[pno] = res

    info["used_pdf"] = True
    info["pages_scanned"] = [p + 1 for p in sorted(target_pages)]

    all_lines = []
    for pno in sorted(target_pages):
        for y, x, txt, w, h in page_cache[pno]:
            all_lines.append((pno + 1, x, w, txt))

    cur_idx = 0
    pending_headings = []
    insert_before = {}
    prefix_fixes = {}
    ocr_figs_by_para = {}
    title_prefixed = False

    for pno, x, w, txt in all_lines:
        nt = _norm(txt)
        if nt in ("明細書", "说明书", "DESCRIPTION"):
            continue
        if (nt.startswith("発明の名称:") or nt.startswith("発明の名称：")) and not title_prefixed:
            if paras and paras[0][0] is None and _text_overlap(nt.split(":", 1)[-1], paras[0][2]) >= 0.5:
                title_prefixed = True
                pending_headings.clear()
                continue

        # 段落标记行（左栏 [NNNN]）或无编号文本对齐
        m_para = re.match(r"^[【\[]([^\]】]{3,5})[】\]]\s*(.*)$", txt)
        if m_para and x < 0.20 * w and not re.match(r"^[【\[][図國較表化数]", txt):
            rest = m_para.group(2).strip()
            best_i, best_sc = None, 0.0

            def _score_cand(cand):
                sc = _text_overlap(rest[:18], paras[cand][2][:40])
                m_lit = re.match(r"^((?:特許|非特許)文献\s*[0-9０-９]+)\s*[:：]\s*(.*)$", rest)
                if m_lit:
                    sc = max(sc, _text_overlap(m_lit.group(2)[:18], paras[cand][2][:40]))
                m_fig = re.match(r"^[【\[][図國較]\s*([0-9０-９A-Za-z]+)[】\]]\s*(.*)$", rest)
                if m_fig:
                    sc = max(sc, _text_overlap(m_fig.group(2)[:18], paras[cand][2][:40]))
                return sc

            for cand in range(cur_idx, min(len(paras), cur_idx + 8)):
                if paras[cand][0] is None:
                    continue
                sc = _score_cand(cand)
                if sc > best_sc:
                    best_sc, best_i = sc, cand
            if best_sc < 0.55:
                for cand in range(cur_idx, len(paras)):
                    if paras[cand][0] is None:
                        continue
                    sc = _score_cand(cand)
                    if sc > best_sc:
                        best_sc, best_i = sc, cand

            if best_i is not None and best_sc >= 0.45:
                cur_idx = best_i
                if pending_headings:
                    insert_before.setdefault(cur_idx, []).extend(pending_headings)
                    pending_headings.clear()
                m_lit = re.match(r"^((?:特許|非特許)文献)\s*([0-9０-９]+)\s*[:：]\s*(.*)$", rest)
                if m_lit and not paras[cur_idx][2].startswith(("特許文献", "非特許文献")):
                    d = m_lit.group(2)
                    if re.search(r"[０-９]", paras[cur_idx][2]):
                        d = d.translate(_FULLWIDTH_DIGITS)
                    pref = f"{m_lit.group(1)}{d}："
                    lst = prefix_fixes.setdefault(cur_idx, [])
                    if not any(p == pref for p, _ in lst):
                        lst.append((pref, m_lit.group(3).strip()))
                m_fig = re.match(r"^[【\[][図國較]\s*([0-9０-９A-Za-z]+)[】\]]\s*(.*)$", rest)
                if m_fig:
                    ocr_figs_by_para.setdefault(cur_idx, []).append((m_fig.group(1), m_fig.group(2).strip()))
            continue

        m_lit_cont = re.match(r"^((?:特許|非特許)文献)\s*([0-9０-９]+)\s*[:：]\s*(.*)$", txt)
        if m_lit_cont and cur_idx in prefix_fixes and not paras[cur_idx][2].startswith(("特許文献", "非特許文献")):
            d = m_lit_cont.group(2)
            if re.search(r"[０-９]", paras[cur_idx][2]):
                d = d.translate(_FULLWIDTH_DIGITS)
            pref = f"{m_lit_cont.group(1)}{d}："
            lst = prefix_fixes[cur_idx]
            if not any(p == pref for p, _ in lst):
                lst.append((pref, m_lit_cont.group(3).strip()))
            continue

        m_fig_cont = re.match(r"^[【\[][図國較]\s*([0-9０-９A-Za-z]+)[】\]]\s*(.*)$", txt)
        if m_fig_cont and cur_idx < len(paras):
            ocr_figs_by_para.setdefault(cur_idx, []).append((m_fig_cont.group(1), m_fig_cont.group(2).strip()))
            continue

        std_h = _clean_heading(txt, lang)
        if std_h:
            if std_h not in pending_headings:
                pending_headings.append(std_h)
            continue

        if pending_headings:
            matched_unnum = None
            start_cand = cur_idx + (1 if any(x[0] for x in paras) and cur_idx < len(paras) - 1 else 0)
            for cand in range(start_cand, min(len(paras), cur_idx + 8)):
                if paras[cand][0] is None and _text_overlap(txt, paras[cand][2]) >= 0.55:
                    matched_unnum = cand
                    break
            if matched_unnum is not None:
                cur_idx = matched_unnum
                insert_before.setdefault(cur_idx, []).extend(pending_headings)
                pending_headings.clear()
                continue
        if cur_idx < len(paras) and _text_overlap(txt, paras[cur_idx][2]) >= 0.45:
            pending_headings.clear()
            continue

    # 组装恢复后的 description HTML
    fig_para_idxs = {
        idx for idx, hs in insert_before.items()
        if any(h in ("図面の簡単な説明", "附图说明", "附图的简单说明", "BRIEF DESCRIPTION OF DRAWINGS", "BRIEF DESCRIPTION OF THE DRAWINGS") for h in hs)
    }

    out_lines = []
    for idx, (num, raw_ln, plain) in enumerate(paras):
        if idx == 0 and title_prefixed:
            raw_ln = f'<h3 class="wo-sec">発明の名称：{html.escape(title or plain)}</h3>'
            info["headings"].append("発明の名称")
        for h in insert_before.get(idx, []):
            out_lines.append(f'<h3 class="wo-sec">{html.escape(h)}</h3>')
            info["headings"].append(h)
        if idx in prefix_fixes:
            raw_ln, used_prefs = _apply_lit_prefixes(raw_ln, prefix_fixes[idx])
            for up in used_prefs:
                info["prefixes"].append(f"{num}:{up}")
        if idx in fig_para_idxs and idx in ocr_figs_by_para:
            raw_ln, cnt = _split_fig_html(raw_ln, ocr_figs_by_para[idx])
            info["fig_splits"] += cnt
        out_lines.append(raw_ln)

    return "\n".join(out_lines), info
