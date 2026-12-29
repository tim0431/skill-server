"""一站式 OA · 同族对比文件比较（CN / JP / US / EP，两阶段异步自动执行）。

设计原则：
  - 不阻塞第一阶段：S4 同族照会完成后立刻出小结与同族表，本模块随后自动在后台跑。
  - 只比较 CN、JP、US、EP（不含 WO）；第一列固定为 CN。
  - 数据全部来自真实审查意见：
      CN：S1 确认的对比文件 D1/D2/...
      JP/US/EP：经 J-PlatPat OPD（--only-office，只下审查意见/检索报告 PDF）抽取引用文献号
                （JP 文本层直接解析 + 全角数字归一化；US/EP 扫描件经 /opt/ocr-venv RapidOCR 定向识别关键页）
      跨国同族归组：智慧芽 P014 同族接口 + ref_match（识别同一文献 / 同族文献 / 独有文献）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from pathlib import Path

TARGET_COUNTRIES = ("JP", "US", "EP")
OCR_PYTHON = "/opt/ocr-venv/bin/python3"
_LOCK = threading.Lock()
_RUNNING: set[str] = set()
_SEM = threading.Semaphore(1)


def _skills_dir(cfg: dict) -> Path:
    return Path(cfg.get("skills_dir") or "/opt/skill-server/skills")


def _scripts_dir(cfg: dict) -> Path:
    return _skills_dir(cfg) / "patent-family-search" / "scripts"


def _status_path(parent_wd: Path) -> Path:
    return parent_wd / "out" / "cite-compare.json"


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def read_status(parent_wd: Path) -> dict | None:
    p = _status_path(parent_wd)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _oa_tag(doc_name: str, country: str, oa_idx: int) -> str:
    low = (doc_name or "").lower()
    if country == "EP" and ("search report" in low or "search opinion" in low):
        return "ESR"
    if "final rejection" in low and "non-final" not in low:
        return "Final OA"
    return f"OA{oa_idx}"


def _find_node() -> str:
    for cand in ("/opt/node20/bin/node", "/usr/local/bin/node", "/usr/bin/node"):
        if os.path.isfile(cand):
            return cand
    return "node"


def _extract_jp_refs_from_text(text: str) -> list[str]:
    """从 JP 拒絶理由通知書正文抽取＜引用文献等一覧＞里的文献（不含先行技術文献調査結果）。"""
    nt = unicodedata.normalize("NFKC", text or "")
    # 截取引用文献一覧到先行技術文献調査結果之间
    m_start = re.search(r"<\s*引用文献等一覧\s*>|【引用文献】|引用文献等一覧", nt)
    section = nt[m_start.end():] if m_start else nt
    m_end = re.search(r"<\s*先行技術文献調査結果|-{6,}|─{6,}", section)
    if m_end:
        section = section[:m_end.start()]
    found = []
    # 特開2015-49137 -> JP2015049137A；特表2018-501234 -> JP2018501234A
    for m in re.finditer(r"(?:特開|特表|特公|再公表)\s*(\d{4})\s*[-−–/]\s*(\d{1,6})", section):
        found.append(f"JP{m.group(1)}{int(m.group(2)):06d}A")
    # 国際公開第2010/064487号 -> WO2010064487A1
    for m in re.finditer(r"国際公開第?\s*(\d{4})\s*/\s*(\d{5,6})", section):
        found.append(f"WO{m.group(1)}{int(m.group(2)):06d}A1")
    # 米国特許出願公開第2013/0015871号 / 米国特許第8598902号
    for m in re.finditer(r"米国特許出願公開第?\s*(\d{4})\s*/\s*(\d{6,7})", section):
        found.append(f"US{m.group(1)}{int(m.group(2)):07d}A1")
    for m in re.finditer(r"米国特許第?\s*(\d{7,8})", section):
        found.append(f"US{m.group(1)}B2")
    # 标准字母国别号（US/EP/WO/JP/CN/KR/DE）
    found.extend(_extract_std_refs(section))
    return list(dict.fromkeys(found))


def _extract_std_refs(text: str) -> list[str]:
    """从英文/多语种 OA 或 OCR 文本中提取标准专利文献号（过滤法条/表单号）。"""
    nt = unicodedata.normalize("NFKC", text or "")
    # 合并跨行被拆开的 "US\n20010042901" -> "US 20010042901"
    nt = re.sub(r"\b(US|EP|WO|JP|CN|KR|DE)\s*\n\s*(\d)", r"\1 \2", nt, flags=re.I)
    out = []
    # US 2013/015871 A1 或 US 2013/0015871 A1 或 US20150219688
    for m in re.finditer(r"\bUS\s*([12]\d{3})\s*/\s*(\d{6,7})\s*([AB]\d?)?\b", nt, re.I):
        kind = (m.group(3) or "A1").upper()
        out.append(f"US{m.group(1)}{int(m.group(2)):07d}{kind}")
    for m in re.finditer(r"\bUS\s*([12]\d{3})(\d{6,7})\s*([AB]\d?)?\b", nt, re.I):
        kind = (m.group(3) or "A1").upper()
        out.append(f"US{m.group(1)}{m.group(2)}{kind}")
    # US 7+ digit grant number (e.g. US 8,598,902 B2)
    for m in re.finditer(r"\bUS\s*(\d{1,2}[,\s]\d{3}[,\s]\d{3})\s*([AB]\d?)?\b", nt, re.I):
        num = re.sub(r"[^0-9]", "", m.group(1))
        if len(num) in (7, 8) and not num.startswith(("19", "20")):
            out.append(f"US{num}{(m.group(2) or 'B2').upper()}")
    # WO 2013/015871 A1
    for m in re.finditer(r"\bWO\s*([12]\d{3})\s*/\s*(\d{5,6})\s*([AB]\d?)?\b", nt, re.I):
        out.append(f"WO{m.group(1)}{int(m.group(2)):06d}{(m.group(3) or 'A1').upper()}")
    # EP / CN / JP / KR / DE
    for m in re.finditer(r"\b(EP|CN|JP|KR|DE)\s*([0-9][0-9\s-]{5,12})\s*([ABUT]\d?)\b", nt, re.I):
        cc = m.group(1).upper()
        num = re.sub(r"[^0-9]", "", m.group(2))
        kind = m.group(3).upper()
        if len(num) >= 6:
            out.append(f"{cc}{num}{kind}")
    return list(dict.fromkeys(out))


def _ocr_pdf_pages_batch(tasks: list[tuple[str, int, int]]) -> dict[str, str]:
    """用 /opt/ocr-venv 单进程批量 OCR 扫描版 OA 的关键页（只加载一次 RapidOCR 模型）。
    tasks: [(pdf_path, first_page_1idx, last_page_1idx), ...]
    """
    if not tasks or not os.path.isfile(OCR_PYTHON):
        return {}
    helper = (
        'import json, re, subprocess, sys, tempfile\n'
        'from pathlib import Path\n'
        'from rapidocr_onnxruntime import RapidOCR\n'
        'REF_HIT = re.compile(r"\\b(?:US|EP|WO|JP|CN)\\s*(?:[12]\\d{3}\\s*/?\\s*\\d{5,7}|\\d{6,8})", re.I)\n'
        'tasks = json.loads(sys.stdin.read())\n'
        'ocr = RapidOCR()\n'
        'out = {}\n'
        'with tempfile.TemporaryDirectory(prefix="citeocr_") as td:\n'
        '    for idx, (pdf_path, fp, lp) in enumerate(tasks):\n'
        '        pref = str(Path(td) / f"p{idx}")\n'
        '        subprocess.run(["pdftoppm", "-r", "110", "-png", "-f", str(fp), "-l", str(lp), pdf_path, pref], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)\n'
        '        chunks = []\n'
        '        for img in sorted(Path(td).glob(f"p{idx}*.png")):\n'
        '            res, _ = ocr(str(img))\n'
        '            if res:\n'
        '                txt = "\\n".join(item[1] for item in res)\n'
        '                chunks.append(txt)\n'
        '                if REF_HIT.search(txt):\n'
        '                    break\n'
        '        out[pdf_path] = "\\n\\n".join(chunks)\n'
        'print(json.dumps(out, ensure_ascii=False))\n'
    )

    done = subprocess.run(
        [OCR_PYTHON, "-c", helper],
        input=json.dumps(tasks), capture_output=True, text=True, timeout=240,
    )
    if done.returncode != 0 or not done.stdout.strip():
        return {}
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except ValueError:
        return {}


def _norm_str(raw: str, ref_match) -> str:
    res = ref_match.normalize_ref(raw)
    if isinstance(res, tuple) and len(res) >= 2 and res[0] and res[1]:
        return f"{res[0]}{res[1]}"
    if isinstance(res, str) and res:
        return res
    return re.sub(r"\s+", "", str(raw or "")).upper()


def _extract_foreign_refs(cmp_dir: Path, dl_rep: dict, own_numbers: set[str], ref_match) -> tuple[dict[str, list[dict]], dict[str, str]]:
    """从已下载的 JP / US / EP 审查意见 PDF 中抽取引用文献（文本层优先，扫描件定向 OCR）。"""
    import pymupdf
    by_cty_docs: dict[str, list[dict]] = {c: [] for c in TARGET_COUNTRIES}
    for d in (dl_rep.get("documents") or []):
        cty = str(d.get("family") or "").upper()
        if cty not in by_cty_docs:
            continue
        if not (d.get("downloaded") or d.get("success")):
            continue
        fn = d.get("filename") or ""
        if not fn or not (cmp_dir / fn).is_file():
            continue
        by_cty_docs[cty].append(d)

    # 先读文本层，记录需要 OCR 的扫描 PDF（跳过 EP 纯转寄通知封面信）
    pdf_texts: dict[str, str] = {}
    ocr_queue: list[tuple[str, int, int]] = []
    selected_docs: dict[str, list[dict]] = {c: [] for c in TARGET_COUNTRIES}

    for cty, docs in by_cty_docs.items():
        docs_sorted = sorted(docs, key=lambda x: x.get("date") or "9999-99-99")
        # EP 若同时有 Supplementary European search report 与 European search opinion，优先取检索报告，跳过纯转寄封面信
        has_ep_sr = cty == "EP" and any("search report" in (d.get("name") or "").lower() and "transmission" not in (d.get("name") or "").lower() for d in docs_sorted)
        for d in docs_sorted:
            nm_low = (d.get("name") or "").lower()
            if cty == "EP" and "transmission" in nm_low:
                continue
            if cty == "EP" and has_ep_sr and "search opinion" in nm_low:
                continue
            selected_docs[cty].append(d)
            pdf_p = str(cmp_dir / d["filename"])
            try:
                doc = pymupdf.open(pdf_p)
                n_pages = len(doc)
                text = "\n".join(pg.get_text("text") or "" for pg in doc)
                doc.close()
            except Exception:
                text, n_pages = "", 0
            if len(text.strip()) >= 80:
                pdf_texts[pdf_p] = text
            elif n_pages > 0:
                if cty == "EP":
                    ocr_queue.append((pdf_p, 1, min(2, n_pages)))
                elif cty == "US":
                    # US OA 第 1-2 页固定为封面与答复期限页，引用文献从第 3 页开始
                    fp = 3 if n_pages >= 3 else 1
                    lp = min(fp + 2, n_pages)
                    ocr_queue.append((pdf_p, fp, lp))
                else:
                    ocr_queue.append((pdf_p, 1, min(3, n_pages)))

    if ocr_queue:
        cache_p = cmp_dir / "_ocr_cache.json"
        cache = {}
        if cache_p.is_file():
            try:
                cache = json.loads(cache_p.read_text(encoding="utf-8"))
            except ValueError:
                cache = {}
        todo = [item for item in ocr_queue if item[0] not in cache]
        for item in ocr_queue:
            if item[0] in cache:
                pdf_texts[item[0]] = cache[item[0]]
        if todo:
            fresh = _ocr_pdf_pages_batch(todo)
            pdf_texts.update(fresh)
            cache.update(fresh)
            try:
                _write_json(cache_p, cache)
            except OSError:
                pass

    foreign_refs: dict[str, list[dict]] = {c: [] for c in TARGET_COUNTRIES}
    cty_status: dict[str, str] = {}
    for cty in TARGET_COUNTRIES:
        docs = selected_docs[cty]
        if not docs:
            continue
        cty_status[cty] = f"已分析 {len(docs)} 份审查意见"
        by_norm: dict[str, dict] = {}
        for idx_e, d in enumerate(docs, 1):
            tag = _oa_tag(d.get("name") or "", cty, idx_e)
            pdf_p = str(cmp_dir / d["filename"])
            txt = pdf_texts.get(pdf_p, "")
            raw_refs = _extract_jp_refs_from_text(txt) if cty == "JP" else _extract_std_refs(txt)
            for r in raw_refs:
                norm = _norm_str(r, ref_match) or r
                if not norm or len(norm) < 6:
                    continue
                digits = re.sub(r"[^0-9]", "", norm)
                if any(o and o in digits for o in own_numbers):
                    continue
                rec = by_norm.setdefault(norm, {"ref": norm, "tags": []})
                if tag not in rec["tags"]:
                    rec["tags"].append(tag)
        foreign_refs[cty] = list(by_norm.values())
    return foreign_refs, cty_status


def _load_patsnap_client(s4_cid: str, cfg: dict):
    cands = [
        Path(cfg["work_root"]).parent / "patsnap-private" / f"{s4_cid}.json",
        _skills_dir(cfg) / "patsnap-search" / "config.json",
        Path("/opt/skill-server/skills/patsnap-search/config.json"),
    ]
    pdir = Path(cfg["work_root"]).parent / "patsnap-private"
    if pdir.is_dir():
        cands.extend(sorted(pdir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:3])
    key = ""
    for cp in cands:
        if not cp.is_file():
            continue
        try:
            d = json.loads(cp.read_text(encoding="utf-8"))
            k = str(d.get("api_key") or d.get("apikey") or (d.get("patsnap") or {}).get("api_key") or "").strip()
            if k:
                key = k
                break
        except Exception:
            continue
    if not key:
        return None
    try:
        sc_dir = str(_scripts_dir(cfg))
        if sc_dir not in sys.path:
            sys.path.insert(0, sc_dir)
        import patsnap_fallback as pf
        return pf.PatsnapClient(key)
    except BaseException:
        return None


def _build_family_map_via_patsnap(refs: list[str], client, ref_match) -> dict:
    groups = []
    if not client:
        return {"version": 1, "groups": groups}
    seen_norm = set()
    for idx, raw_ref in enumerate(refs):
        norm = _norm_str(raw_ref, ref_match)
        if not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        if len(seen_norm) > 14:
            break
        try:
            fams = client.family(norm) or []
        except Exception:
            fams = []
        members = {norm}
        for fm in fams:
            c = str(fm.get("country") or "").strip().upper()
            n = str(fm.get("doc_number") or fm.get("number") or "").strip().upper()
            k = str(fm.get("kind") or "").strip().upper()
            if c and n:
                pn = n if n.startswith(c) else f"{c}{n}"
                if k and not pn.endswith(k):
                    pn = pn + k
                members.add(_norm_str(pn, ref_match) or pn)
        if len(members) >= 2:
            groups.append({"id": f"G{idx+1:03d}", "source": "PatSnap-P014", "members": sorted(members)})
    by_ref = {}
    for g in groups:
        gid = g["id"]
        # Merge into existing group id if any member already mapped
        existing = {by_ref[ref_match.family_key(m)] for m in g["members"] if ref_match.family_key(m) in by_ref}
        target_gid = sorted(existing)[0] if existing else gid
        if len(existing) > 1:
            for k, v in list(by_ref.items()):
                if v in existing:
                    by_ref[k] = target_gid
        for m in g["members"]:
            fk = ref_match.family_key(m)
            if fk:
                by_ref[fk] = target_gid
    return {"version": 1, "groups": groups, "by_ref": by_ref}


def _run_compare(parent_id: str, s4_cid: str, cfg: dict) -> None:
    with _SEM:
        _run_compare_body(parent_id, s4_cid, cfg)


def _run_compare_body(parent_id: str, s4_cid: str, cfg: dict) -> None:
    work_root = Path(cfg["work_root"])
    parent_wd = work_root / parent_id
    s4_wd = work_root / s4_cid
    st_file = _status_path(parent_wd)
    sc_dir = _scripts_dir(cfg)
    if str(sc_dir) not in sys.path:
        sys.path.insert(0, str(sc_dir))
    import ref_match

    try:
        _write_json(st_file, {
            "status": "running",
            "s4_id": s4_cid,
            "message": "正在获取 JP / US / EP 审查意见并比对对比文件…",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })

        suite_p = parent_wd / "out" / "suite.json"
        suite = json.loads(suite_p.read_text(encoding="utf-8")) if suite_p.is_file() else {}
        fields = suite.get("fields") or {}
        cn_oa_order = int(fields.get("oa_order") or 1)
        cn_oa_tag = f"OA{cn_oa_order}" if cn_oa_order > 0 else "OA"
        cn_refs = []
        for idx, c in enumerate(fields.get("对比文件") or [], 1):
            doc = str(c.get("文件号") or "").strip().upper()
            if doc:
                cn_refs.append({
                    "label": f"D{c.get('编号') or idx}",
                    "ref": _norm_str(doc, ref_match) or doc,
                    "raw": doc,
                })

        s4_rep_p = s4_wd / "out" / "download_report.json"
        if not s4_rep_p.is_file():
            raise RuntimeError("未找到同族照会结果文件，无法拉取外局审查意见")
        s4_rep = json.loads(s4_rep_p.read_text(encoding="utf-8"))
        q_country = str(s4_rep.get("country") or "").strip().upper()
        q_number = str(s4_rep.get("number") or "").strip()
        if not q_country or not q_number:
            raise RuntimeError("同族照会报告缺少查询号码")

        docs_all = s4_rep.get("documents") or []
        present_fams = {str(d.get("family") or "").upper() for d in docs_all if d.get("family")}
        country_status: dict[str, str] = {}
        need_download: list[str] = []
        for cty in TARGET_COUNTRIES:
            if cty not in present_fams:
                country_status[cty] = "无同族"
                continue
            off_docs = [d for d in docs_all if str(d.get("family") or "").upper() == cty and d.get("wanted") and d.get("category") == "office"]
            if not off_docs:
                country_status[cty] = "暂无 OA"
            else:
                need_download.append(cty)

        # 收集本案自身数字号，避免把本案 EP/US/CN 号误当成对比文件
        own_numbers = {re.sub(r"[^0-9]", "", q_number)}
        if fields.get("申请号"):
            own_numbers.add(re.sub(r"[^0-9]", "", str(fields["申请号"]))[:12])
        for d in docs_all:
            if d.get("appNo"):
                dn = re.sub(r"[^0-9]", "", str(d["appNo"]))
                if len(dn) >= 7:
                    own_numbers.add(dn)

        foreign_refs: dict[str, list[dict]] = {cty: [] for cty in TARGET_COUNTRIES}
        if need_download:
            cmp_dir = parent_wd / "out" / "_cite_opd"
            cmp_dir.mkdir(parents=True, exist_ok=True)
            rep_p = cmp_dir / "download_report.json"
            dl_rep = None
            # 若已下载过完整 PDF，直接复用（避免重试时重复打 OPD）
            if rep_p.is_file():
                try:
                    cached = json.loads(rep_p.read_text(encoding="utf-8"))
                    if cached.get("success") and any((cmp_dir / (d.get("filename") or "___")).is_file() for d in (cached.get("documents") or [])):
                        dl_rep = cached
                except ValueError:
                    dl_rep = None
            if dl_rep is None:
                _write_json(st_file, {
                    "status": "running",
                    "s4_id": s4_cid,
                    "message": f"正在下载 {' / '.join(need_download)} 审查意见…",
                    "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
                cmd = [
                    _find_node(),
                    str(sc_dir / "download_opd_docs.js"),
                    "--country", q_country,
                    "--number", q_number,
                    "--families", ",".join(need_download),
                    "--only-office",
                    "--max-docs", "15",
                    "--output", str(cmp_dir),
                ]
                node_env = dict(os.environ)
                node_env.setdefault("NODE_PATH", "/opt/skill-server/node-deps/node_modules")
                node_env.setdefault("PLAYWRIGHT_BROWSERS_PATH", "/opt/skill-server/ms-playwright")
                done = subprocess.run(cmd, capture_output=True, text=True, timeout=300, cwd=str(sc_dir), env=node_env)
                if not rep_p.is_file():
                    err_tail = (done.stderr or done.stdout or "").strip()[-200:]
                    raise RuntimeError(f"外局审查意见下载失败（{err_tail or '未生成报告'}）")
                dl_rep = json.loads(rep_p.read_text(encoding="utf-8"))
                if not dl_rep.get("success"):
                    errs = dl_rep.get("errors") or []
                    raise RuntimeError("外局审查意见获取失败：" + ("；".join(errs)[:200] if errs else "OPD 返回异常"))

            _write_json(st_file, {
                "status": "running",
                "s4_id": s4_cid,
                "message": "正在识别审查意见中的对比文件…",
                "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            foreign_refs, extracted_st = _extract_foreign_refs(cmp_dir, dl_rep, own_numbers, ref_match)
            for cty in need_download:
                country_status[cty] = extracted_st.get(cty) or "未取到审查文件"

        _write_json(st_file, {
            "status": "running",
            "s4_id": s4_cid,
            "message": "正在做跨国同族文献归组比对…",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        all_for_map = [c["ref"] for c in cn_refs]
        for cty in TARGET_COUNTRIES:
            for fr in foreign_refs[cty]:
                all_for_map.append(fr["ref"])
        ps_client = _load_patsnap_client(s4_cid, cfg)
        fmap = _build_family_map_via_patsnap(all_for_map, ps_client, ref_match)

        rows = []
        used_foreign: dict[str, set[str]] = {cty: set() for cty in TARGET_COUNTRIES}
        shared_summary = []

        for c in cn_refs:
            row = {
                "cn": f"{c['label']} {c['raw']}（{cn_oa_tag}）",
                "jp": "", "us": "", "ep": "",
                "note": "",
            }
            hit_countries = ["CN"]
            for cty in TARGET_COUNTRIES:
                key = cty.lower()
                if country_status.get(cty) in ("无同族", "暂无 OA", "未取到审查文件"):
                    row[key] = country_status[cty]
                    continue
                matches = []
                for fr in foreign_refs[cty]:
                    res = ref_match.classify(c["ref"], fr["ref"], fmap)
                    rel = res.get("verdict") if isinstance(res, dict) else res
                    if rel in ("same", "family"):
                        used_foreign[cty].add(fr["ref"])
                        tags_s = "/".join(fr["tags"])
                        prefix = "同一文献" if rel == "same" else f"同族 {fr['ref']}"
                        matches.append(f"{prefix}（{tags_s}）")
                if matches:
                    row[key] = "；".join(matches)
                    hit_countries.append(cty)
                else:
                    row[key] = "未引"
            if len(hit_countries) >= 2:
                row["note"] = f"{'/'.join(hit_countries)} 共用"
                shared_summary.append(f"{c['label']}（{c['raw']}）在 {'/'.join(hit_countries[1:])} 均被引用")
            else:
                row["note"] = "仅 CN 引用"
            rows.append(row)

        unmatched_groups: list[dict] = []
        for cty in TARGET_COUNTRIES:
            if country_status.get(cty) in ("无同族", "暂无 OA", "未取到审查文件"):
                continue
            for fr in foreign_refs[cty]:
                if fr["ref"] in used_foreign[cty]:
                    continue
                placed = False
                for grp in unmatched_groups:
                    res = ref_match.classify(grp["anchor"], fr["ref"], fmap)
                    rel = res.get("verdict") if isinstance(res, dict) else res
                    if rel in ("same", "family"):
                        grp["by_cty"].setdefault(cty, []).append((fr, rel))
                        placed = True
                        break
                if not placed:
                    unmatched_groups.append({"anchor": fr["ref"], "by_cty": {cty: [(fr, "same")]}})

        foreign_only_counts: dict[str, int] = {cty: 0 for cty in TARGET_COUNTRIES}
        for grp in unmatched_groups:
            row = {"cn": "—", "jp": "", "us": "", "ep": "", "note": ""}
            hit_c = []
            for cty in TARGET_COUNTRIES:
                key = cty.lower()
                if country_status.get(cty) in ("无同族", "暂无 OA", "未取到审查文件"):
                    row[key] = country_status[cty]
                    continue
                entries = grp["by_cty"].get(cty) or []
                if entries:
                    hit_c.append(cty)
                    foreign_only_counts[cty] += 1
                    row[key] = "；".join(f"{fr['ref']}（{'/'.join(fr['tags'])}）" for fr, _ in entries)
                else:
                    row[key] = "未引"
            row["note"] = f"{'/'.join(hit_c)} 共用（CN 未引）" if len(hit_c) >= 2 else f"仅 {hit_c[0]} 独有"
            rows.append(row)

        sum_parts = []
        if not cn_refs:
            sum_parts.append("CN 侧未录入对比文件。")
        elif shared_summary:
            sum_parts.append("；".join(shared_summary) + "。")
        else:
            sum_parts.append(f"CN 引用的 {len(cn_refs)} 篇对比文件在已获取的 JP/US/EP 审查意见中均未见重合。")
        uniq_parts = [f"{cty} 另引 {n} 篇" for cty, n in foreign_only_counts.items() if n > 0]
        if uniq_parts:
            sum_parts.append("外局独有：" + "、".join(uniq_parts) + "。")
        na_parts = [f"{cty}（{st}）" for cty, st in country_status.items() if st in ("无同族", "暂无 OA", "未取到审查文件")]
        if na_parts:
            sum_parts.append("未参与比对：" + "、".join(na_parts) + "。")

        _write_json(st_file, {
            "status": "done",
            "s4_id": s4_cid,
            "summary": " ".join(sum_parts),
            "country_status": country_status,
            "rows": rows,
            "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
    except BaseException as e:
        _write_json(st_file, {
            "status": "failed",
            "s4_id": s4_cid,
            "error": str(e)[:300],
            "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
    finally:
        with _LOCK:
            _RUNNING.discard(parent_id)


def ensure_started(parent_row: dict, s4_cid: str, cfg: dict, force: bool = False) -> dict:
    parent_id = parent_row["id"]
    parent_wd = Path(cfg["work_root"]) / parent_id
    cur = read_status(parent_wd)
    # 历史旧任务（超过 15 分钟且尚未跑过）不自动触发，避免翻看旧记录时并发打 OPD
    if not force and cur is None:
        fin = str(parent_row.get("finished") or parent_row.get("created") or "")
        try:
            ts = time.mktime(time.strptime(fin[:19], "%Y-%m-%d %H:%M:%S"))
            if time.time() - ts > 900:
                return {"status": "idle", "s4_id": s4_cid}
        except Exception:
            pass
    with _LOCK:
        if not force:
            if parent_id in _RUNNING:
                return cur or {"status": "running", "s4_id": s4_cid, "message": "正在获取 JP / US / EP 审查意见并比对对比文件…"}
            if cur and cur.get("s4_id") == s4_cid and cur.get("status") in ("done", "failed"):
                return cur
        if parent_id in _RUNNING:
            return cur or {"status": "running", "s4_id": s4_cid, "message": "正在获取 JP / US / EP 审查意见并比对对比文件…"}
        _RUNNING.add(parent_id)
        init = {
            "status": "running",
            "s4_id": s4_cid,
            "message": "正在获取 JP / US / EP 审查意见并比对对比文件…",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        _write_json(_status_path(parent_wd), init)
        t = threading.Thread(target=_run_compare, args=(parent_id, s4_cid, cfg), daemon=True, name=f"citecmp-{parent_id}")
        t.start()
        return init
