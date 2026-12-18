#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OA 对比文件智慧芽下载工具（含日文同族）

流程：
  1. 从 OA 通知书（PDF/docx）提取文本，识别对比文件（D编号 + 公开号）
  2. 智慧芽 API 检索 patent_id → 下载对比文件 PDF
  3. 非日文（国别 != JP）对比文件 → 查同族 → 下载日文同族公开文本
  4. 无日文同族的对比文件 → 记入报告并提示用户

用法：
  python oa_cited_download.py --oa OA.pdf [--outdir DIR] [--case-number 428627]
  python oa_cited_download.py --cited "D1:US2020227895A1,D2:US2007165685A1"
  python oa_cited_download.py --oa OA.pdf --dry-run        # 只识别不下载
  python oa_cited_download.py --oa OA.pdf --no-family      # 跳过日文同族
"""
import argparse
import json
import re
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import requests

SCRIPT_DIR = Path(__file__).parent.absolute()
SKILL_DIR = SCRIPT_DIR.parent
API_BASE = "https://connect.zhihuiya.com"

# 常见专利国别/组织代码（用于公开号合法性校验）
KNOWN_CC = {
    "CN", "US", "JP", "WO", "EP", "KR", "DE", "GB", "FR", "CA", "AU",
    "RU", "TW", "HK", "IN", "BR", "IT", "ES", "SE", "CH", "NL", "AT",
    "BE", "DK", "FI", "NO", "PL", "SG", "IL", "MX", "ZA", "NZ", "EA",
}

# 公开号正则：国别2字母 + 数字(可含/) + 种类码
PN_RE = r"([A-Z]{2}\d{4,}[A-Z]\d{0,2})"


# ---------------------------------------------------------------- 配置

def load_config(config_path: str = ""):
    """加载智慧芽 API key（本 skill 自包含，不依赖其他 skill）：
    1. --config 指定  2. 本 skill 目录 config.json
    """
    candidates = []
    if config_path:
        candidates.append(Path(config_path))
    candidates.append(SKILL_DIR / "config.json")
    for c in candidates:
        if c.is_file():
            with open(c, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("api_key"):
                return cfg["api_key"], cfg.get("base_url", API_BASE)
    print("错误：未找到智慧芽 api_key。请在本 skill 目录创建 config.json：\n"
          '  {"api_key": "sk-xxx", "base_url": "https://connect.zhihuiya.com"}', file=sys.stderr)
    sys.exit(1)


class PatSnap:
    def __init__(self, api_key: str, base_url: str = API_BASE):
        self.base = base_url
        self.s = requests.Session()
        self.s.headers.update({
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        })

    def _check(self, r):
        data = r.json()
        if not data.get("status", False):
            raise RuntimeError(f"API错误 error_code={data.get('error_code')}: {data.get('error_msg')}")
        return data

    def search_patent_id(self, pn: str):
        """按公开号检索，返回 (patent_id, 标准化公开号)；未命中返回 (None, None)"""
        r = self.s.post(f"{self.base}/search/patent/query-search-patent/v2",
                        json={"query_text": f"PN: {pn}", "offset": 0}, timeout=30)
        results = self._check(r).get("data", {}).get("results", [])
        if not results:
            return None, None
        cc = pn[:2].upper()
        for p in results:  # 优先国别一致
            if p.get("authority") == cc:
                return p["patent_id"], p.get("pn", pn)
        return results[0]["patent_id"], results[0].get("pn", pn)

    def pdf_url(self, patent_id: str):
        r = self.s.get(f"{self.base}/basic-patent-data/pdf-data",
                       params={"patent_id": patent_id}, timeout=30)
        entries = self._check(r).get("data", [])
        if entries and entries[0].get("pdf", {}).get("path"):
            return entries[0]["pdf"]["path"]
        return None

    def family_members(self, patent_id: str):
        """返回 simple_family 全部成员 [{'country','doc_number','kind','sequence'}]"""
        r = self.s.get(f"{self.base}/basic-patent-data/patent-family",
                       params={"patent_id": patent_id}, timeout=30)
        data = self._check(r).get("data", [])
        if not data:
            return []
        return data[0].get("patent_family", {}).get("simple_family", [])


def pick_jp_family(fam):
    """从同族成员中按优先级选出日文同族候选，返回 [(公开号, 类型说明)]：
      1. WO 开头（日文 PCT 原文）——仅当该 WO 有对应 JPWO 公表（doc_number 对得上）
         才确认是日文 PCT；英文 PCT 的 WO 成员不算
      2. JPWO 开头（日文 PCT 在日本的公表）
      3. JP 开头（普通日文公开/特表，A 类公开优先于 B 类授权公告）
    """
    def dn(m):
        return str(m.get("doc_number", ""))

    jp = [m for m in fam if m.get("country") == "JP"]
    wo = [m for m in fam if m.get("country") == "WO"]
    jpwo_docs = {dn(m) for m in jp if dn(m).startswith("WO")}
    by_a_first = lambda m: (not str(m.get("kind", "")).startswith("A"), m.get("sequence", 99))

    cands = []
    for w in sorted(wo, key=lambda m: m.get("sequence", 99)):
        if ("WO" + dn(w)) in jpwo_docs:  # 有 JPWO 公表 ⇒ 该 WO 为日文 PCT
            cands.append((f"WO{dn(w)}{w.get('kind', '')}", "WO日文PCT原文"))
    for m in sorted([m for m in jp if dn(m).startswith("WO")], key=by_a_first):
        cands.append((f"JP{dn(m)}{m.get('kind', '')}", "JPWO日本公表"))
    for m in sorted([m for m in jp if not dn(m).startswith("WO")], key=by_a_first):
        cands.append((f"JP{dn(m)}{m.get('kind', '')}", "JP公开"))
    return cands


# ---------------------------------------------------------------- 文本提取

def extract_text(path: str) -> str:
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        try:
            import pdfplumber
        except ImportError:
            sys.exit("缺少 pdfplumber。请改用启动器运行（自动装依赖）："
                     "scripts/run.sh (macOS/Linux) 或 scripts\\run.bat (Windows)")
        with pdfplumber.open(str(p)) as pdf:
            return "\n".join((pg.extract_text() or "") for pg in pdf.pages)
    elif suffix in (".docx",):
        try:
            from docx import Document
        except ImportError:
            sys.exit("缺少 python-docx。请改用启动器运行（自动装依赖）："
                     "scripts/run.sh (macOS/Linux) 或 scripts\\run.bat (Windows)")
        doc = Document(str(p))
        return "\n".join(par.text for par in doc.paragraphs)
    else:
        sys.exit(f"暂不支持的文件类型：{suffix}（请转 PDF/docx，或用 --cited 手动指定）")


# ---------------------------------------------------------------- 对比文件识别

def normalize_pn(raw: str) -> str:
    """公开号标准化：去空格/连字符/斜杠/点，全大写"""
    pn = re.sub(r"[\s\-/.,，、]", "", raw).upper()
    return pn


def valid_pn(pn: str) -> bool:
    return len(pn) >= 6 and pn[:2] in KNOWN_CC and re.fullmatch(PN_RE, pn) is not None


def extract_case_number(filename: str) -> str:
    """从 OA 文件名提取案号：取最后一个「恰好6位」的数字串。
    如 2020-0071CN01_JPUSH182166-spy-OA1.pdf → 182166
       ACG10034653CNA_ACG034653-CHN-A1_JPTOS185796-spy-OA1.pdf → 185796
    （12位申请号、8位编号内的6位子串不会被误匹配；取最后一个是因为
     所内案号通常出现在文件名后段的类型前缀之后）
    """
    base = Path(filename).name
    matches = re.findall(r"(?<!\d)\d{6}(?!\d)", base)
    return matches[-1] if matches else ""


def identify_cited_docs(text: str):
    """识别对比文件，返回 (cited, non_patent)：
      cited:      [{'label': 'D1', 'pn': 'US2020227895A1', 'source': 'table'|'body'}, ...]
      non_patent: [{'label': 'D3', 'desc': '论文标题/期刊信息...'}, ...]  非专利文献

    来源取并集：
      ① 首页「引用下列对比文件」表格（source=table，主来源）
      ② 正文「对比文件N（公开号）」引用（source=body）——编号与表格一致则合并；
         表格中没有的编号（多为 A 类补充引用）也收录下载，并在确认清单中标注来源
    非专利文献（论文/教科书等）不下载，但列入 non_patent 报告用户。
    检索报告区（相関专利文献表，含 X/Y/A 类）不采；不做全文扫描兜底。
    """
    cited = {}            # label -> pn
    body_only = set()     # 仅正文出现的编号
    non_patent = []       # [{'label', 'desc'}]

    # --- ① 表格区：截取“引用下列对比文件”之后最多 3000 字符，按编号分组
    m = re.search(r"引用下列对比文件[^\n]*\n", text)
    if m:
        tbl_zone = text[m.end(): m.end() + 3000]
        entries = []          # [(num, joined_text)]
        cur_num, cur_lines = None, []
        for line in tbl_zone.splitlines():
            # 表格区结束：下一节标题（如“6.审查的结论性意见”）
            if "结论性意见" in line or re.match(r"^\s*\d{1,2}\s*[.．]", line):
                break
            hm = re.match(r"^\s*(\d{1,2})(?:\s+(\S.*))?\s*$", line)
            if hm:
                if cur_num is not None:
                    entries.append((cur_num, " ".join(cur_lines)))
                cur_num, cur_lines = hm.group(1), ([hm.group(2)] if hm.group(2) else [])
            elif cur_num is not None and line.strip():
                cur_lines.append(line.strip())  # 折行内容并入当前条目
        if cur_num is not None:
            entries.append((cur_num, " ".join(cur_lines)))

        for num, entry_text in entries:
            pm = re.search(PN_RE, entry_text)
            pn = normalize_pn(pm.group(1)) if pm else ""
            if pn and valid_pn(pn):
                cited.setdefault(f"D{num}", pn)
            else:
                desc = re.sub(r"\s+", " ", entry_text).strip(" ，,。")
                if desc:
                    non_patent.append({"label": f"D{num}", "desc": desc[:120]})

    # --- ② 正文引用补充：对比文件N（公开号）
    # 正文范围：「结论性意见」节之后（表格区结束处）→「检索报告」标题之前，
    # 避开首页表格区与末尾检索报告区（X/Y/A 类列表不采）
    body_start = m.end() if m else 0
    ce = re.search(r"结论性意见", text[body_start:])
    if ce:
        body_start += ce.start()
    body_zone = text[body_start:]
    sr = re.search(r"检\s*索\s*报\s*告", body_zone)
    if sr:
        body_zone = body_zone[: sr.start()]
    for m in re.finditer(r"对比文件\s*(\d{1,2})\s*[（(]\s*" + PN_RE + r"\s*[）)，,；;]", body_zone):
        num, pn = m.group(1), normalize_pn(m.group(2))
        if valid_pn(pn):
            label = f"D{num}"
            if label not in cited:
                cited[label] = pn
                body_only.add(label)  # 表格未列出、仅正文引用

    def sort_key(k):
        return int(k[1:]) if k[1:].isdigit() else 99
    cited_list = [{"label": k, "pn": cited[k],
                   "source": "body" if k in body_only else "table"}
                  for k in sorted(cited, key=sort_key)]
    return cited_list, non_patent


# ---------------------------------------------------------------- 下载

def is_japanese_pdf(pdf_path: Path) -> bool:
    """检测 PDF 首页是否为日文（含 ≥5 个假名）。
    用于判断 WO 对比文件的原文语言：日文 PCT 无需再下日文同族。
    判定失败（提取异常等）保守返回 False —— 宁可多查同族，不漏。
    """
    try:
        import pdfplumber
        with pdfplumber.open(str(pdf_path)) as pdf:
            if not pdf.pages:
                return False
            t = pdf.pages[0].extract_text() or ""
        return len(re.findall(r"[ぁ-んァ-ン]", t)) >= 5
    except Exception:
        return False


def download_pdf(url: str, outfile: Path, retries: int = 3) -> bool:
    for i in range(retries):
        try:
            r = requests.get(url, timeout=120)
            r.raise_for_status()
            if not r.content.startswith(b"%PDF"):
                raise ValueError("非PDF内容")
            outfile.write_bytes(r.content)
            return True
        except Exception as e:
            print(f"    下载失败(第{i+1}次): {e}", file=sys.stderr)
            time.sleep(2 * (i + 1))
    return False


def process_one(ps: PatSnap, label: str, pn: str, case_no: str,
                outdir: Path, with_family: bool, report: dict, source: str = "table"):
    """处理一篇对比文件：下载本体 +（非JP时）日文同族"""
    entry = {"label": label, "pn": pn, "country": pn[:2], "source": source,
             "status": "", "file": "", "jp_family": []}
    print(f"\n[{label}] {pn}（{pn[:2]}）")

    # 1. 检索 patent_id
    patent_id, std_pn = ps.search_patent_id(pn)
    if not patent_id:
        entry["status"] = "not_found"
        print("    ✗ 智慧芽未检索到该公开号")
        report["results"].append(entry)
        report.setdefault("no_jp_family", []).append({"label": label, "pn": pn,
                                                      "reason": "检索失败，同族未查"})
        return
    time.sleep(0.8)

    # 2. 下载对比文件本体 PDF
    url = ps.pdf_url(patent_id)
    if url:
        fname = f"{case_no}-{label}-{std_pn}.pdf" if case_no else f"{label}-{std_pn}.pdf"
        if download_pdf(url, outdir / fname):
            entry["status"] = "success"
            entry["file"] = fname
            print(f"    ✓ 本体已下载: {fname}")
        else:
            entry["status"] = "download_failed"
            print("    ✗ 本体下载失败")
    else:
        entry["status"] = "no_pdf"
        print("    ✗ 智慧芽无PDF数据")
    report["results"].append(entry)

    # 3. 日文同族（仅非 JP 对比文件）
    if not with_family or pn[:2] == "JP":
        return
    # WO 特例①：PDF 有文本层且首页含假名 → 原文为日文 PCT，零成本跳过
    if pn[:2] == "WO" and entry["status"] == "success":
        if is_japanese_pdf(outdir / entry["file"]):
            print("    ✓ WO 原文为日文（PDF文本判定），跳过日文同族查询")
            return
    time.sleep(0.8)
    fam = ps.family_members(patent_id)
    jpwo_docs = {str(m.get("doc_number", "")) for m in fam
                 if m.get("country") == "JP" and str(m.get("doc_number", "")).startswith("WO")}
    # WO 特例②：WO 对比文件且同族含其对应 JPWO 公表（doc_number 对得上）
    # ⇒ 原文为日文 PCT，本体即日文本，无需再下日文同族
    if pn[:2] == "WO":
        mwo = re.match(r"WO(\d+)", std_pn or pn)
        if mwo and ("WO" + mwo.group(1)) in jpwo_docs:
            print("    ✓ WO 原文为日文（同族含对应 JPWO 公表），无需下载日文同族")
            return

    # 日文同族候选，按优先级：WO日文PCT原文 > JPWO日本公表 > JP公开（A类优先）
    cands = pick_jp_family(fam)
    if not cands:
        report.setdefault("no_jp_family", []).append(
            {"label": label, "pn": std_pn, "reason": "同族中无日文成员（WO日文PCT/JPWO/JP均无）"})
        print("    ⚠ 无日文同族")
        return

    # 按优先级下载（首个成功即止，最多尝试前2个候选）
    got = False
    for jp_pn, kind_desc in cands[:2]:
        time.sleep(0.8)
        jp_id, jp_std = ps.search_patent_id(jp_pn)
        if not jp_id:
            print(f"    ⚠ 日文同族 {jp_pn} 检索失败")
            continue
        time.sleep(0.8)
        jp_url = ps.pdf_url(jp_id)
        if not jp_url:
            print(f"    ⚠ 日文同族 {jp_pn} 无PDF")
            continue
        fname = (f"{case_no}-{label}-日文同族-{jp_std}.pdf" if case_no
                 else f"{label}-日文同族-{jp_std}.pdf")
        if download_pdf(jp_url, outdir / fname):
            entry["jp_family"].append({"pn": jp_std, "file": fname, "type": kind_desc})
            print(f"    ✓ 日文同族已下载: {fname}（{kind_desc}）")
            got = True
            break  # 每篇对比文件只下载1篇日文同族公开文本
    if not got:
        report.setdefault("no_jp_family", []).append(
            {"label": label, "pn": std_pn,
             "reason": f"存在日文同族({[p for p, _ in cands]})但下载失败"})


def main():
    ap = argparse.ArgumentParser(description="OA对比文件智慧芽下载（含日文同族）")
    ap.add_argument("--oa", help="OA通知书文件（PDF/docx）")
    ap.add_argument("--cited", help='手动指定，如 "D1:US2020227895A1,D2:US2007165685A1" 或逗号分隔公开号')
    ap.add_argument("--case-number", default="", help="案号（默认从OA文件名提取6位数字）")
    ap.add_argument("--outdir", default="", help="输出目录（默认 {案号}_cited_docs）")
    ap.add_argument("--config", default="", help="智慧芽 config.json 路径")
    ap.add_argument("--dry-run", action="store_true", help="只识别对比文件，不下载")
    ap.add_argument("--no-family", action="store_true", help="跳过日文同族下载")
    args = ap.parse_args()

    if not args.oa and not args.cited:
        ap.error("必须指定 --oa 或 --cited")

    # ---- 识别对比文件
    text = ""
    non_patent = []
    if args.oa:
        text = extract_text(args.oa)
        cited, non_patent = identify_cited_docs(text)
    else:
        cited = []
        for item in args.cited.split(","):
            item = item.strip()
            if ":" in item:
                label, pn = item.split(":", 1)
                cited.append({"label": label.strip(), "pn": normalize_pn(pn)})
            else:
                cited.append({"label": f"D{len(cited)+1}", "pn": normalize_pn(item)})

    if not cited and not non_patent:
        sys.exit("未识别到任何对比文件。请检查OA文本，或用 --cited 手动指定。")

    case_no = args.case_number or (extract_case_number(args.oa) if args.oa else "")
    if not case_no:
        print("⚠ 文件名中未识别到6位数字案号（仅影响输出文件命名，不影响检索）；"
              "可用 --case-number 指定", file=sys.stderr)
    print("=" * 56)
    print(f"案号: {case_no or '(未提取到)'}")
    print(f"识别到 {len(cited)} 篇专利对比文件:")
    for c in cited:
        src = "（正文补充引用，首页表格未列出）" if c.get("source") == "body" else ""
        print(f"  {c['label']}: {c['pn']}（{c['pn'][:2]}）{src}")
    if non_patent:
        print(f"另识别到 {len(non_patent)} 篇非专利文献（不下载，需人工获取）:")
        for x in non_patent:
            print(f"  {x['label']}: {x['desc'][:70]}")
    print("=" * 56)

    if not cited:
        print("表格中的文献全部为非专利文献，无需下载。请将上述清单报告用户。")
        return

    if args.dry_run:
        print("dry-run 模式，不下载。")
        return

    outdir = Path(args.outdir) if args.outdir else Path(f"{case_no or 'OA'}_cited_docs")
    outdir.mkdir(parents=True, exist_ok=True)

    api_key, base_url = load_config(args.config)
    ps = PatSnap(api_key, base_url)

    report = {"case_number": case_no, "oa_file": args.oa or "(手动指定)",
              "source": "智慧芽开放平台", "total_cited": len(cited),
              "results": [], "no_jp_family": [], "non_patent_refs": non_patent}

    for c in cited:
        try:
            process_one(ps, c["label"], c["pn"], case_no, outdir,
                        not args.no_family, report, c.get("source", "table"))
        except RuntimeError as e:
            # API 层致命错误（67200005 余额不足 / 67200004 无权限等）：
            # 保留已下载成果，明确告知后中止，不抛 traceback
            print(f"\n✗ 智慧芽 API 中止：{e}", file=sys.stderr)
            print("  已下载的文件保留在输出目录；67200005=套餐余额不足请充值，"
                  "67200004=接口无权限请联系智慧芽开通。", file=sys.stderr)
            report["aborted"] = str(e)
            break
        time.sleep(1.5)  # 礼貌间隔

    report["downloaded"] = sum(1 for r in report["results"] if r["status"] == "success")
    (outdir / "download_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 汇总
    print("\n" + "=" * 56)
    print(f"完成：{report['downloaded']}/{len(cited)} 篇对比文件下载成功")
    jp_ok = sum(1 for r in report["results"] if r.get("jp_family"))
    print(f"日文同族：{jp_ok} 篇已下载")
    if non_patent:
        print("⚠ 以下为非专利文献（论文/教科书等），未下载，请人工获取并报告客户：")
        for x in non_patent:
            print(f"  {x['label']}: {x['desc']}")
    if report["no_jp_family"]:
        print("⚠ 以下对比文件无日文同族（或同族下载失败），请告知用户：")
        for x in report["no_jp_family"]:
            print(f"  {x['label']}: {x['pn']} —— {x['reason']}")
    print(f"输出目录: {outdir.resolve()}")
    print("=" * 56)


if __name__ == "__main__":
    main()
