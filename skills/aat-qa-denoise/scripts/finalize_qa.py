#!/usr/bin/env python3
"""
Stage 2: Merge Stage 0 + Stage 1 LLM decisions into:
  1. Self-contained interactive HTML report (`QA噪声清单`) where users confirm
     individual items or select-all before generating/downloading the AAT JSON.
  2. Optional CLI `--out-json` (omitted by default so JSON is only generated
     after user confirmation).

Zero external dependencies (Python 3 stdlib only).
"""

import argparse
import collections
import copy
import html
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MARK_SPLIT_RE = re.compile(r"(<mark>.*?</mark>)", re.DOTALL)

CODE_NAMES = {
    "10001": "遗漏数字",
    "10002": "符号检查",
    "10007": "全/半角检查",
    "10008": "html标签",
    "10009": "字母检查",
    "10010": "遗漏术语",
    "10011": "数字+字母组合",
    "10012": "多余数字",
    "10013": "多余术语",
    "10014": "错译词对检查",
    "10015": "译文禁用词检查",
    "10016": "换行前空格检查",
    "10019": "括号成对检查",
}


def render_marked_html(raw: str) -> str:
    """Safely escape HTML while preserving <mark>...</mark> and <br />."""
    if not raw:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
    parts = MARK_SPLIT_RE.split(text)
    out = []
    for part in parts:
        if part.startswith("<mark>") and part.endswith("</mark>"):
            inner = html.escape(part[6:-7])
            out.append(f"<mark>{inner}</mark>")
        else:
            out.append(html.escape(part))
    return "".join(out).replace("\n", "<br>")


def format_term(item: Dict[str, Any]) -> str:
    terms = item.get("term")
    if isinstance(terms, list) and terms:
        return " / ".join(f"{t.get('src', '')} → {t.get('trg', '')}" for t in terms if isinstance(t, dict))
    return ""


def build_decision_map(
    stage0: Dict[str, Any],
    decisions: Dict[str, Any],
) -> Dict[str, Dict[str, Any]]:
    """Map every warning_id to {status: must_fix|term_confirm|noise|already_ignored, source, group, reason}."""
    dmap: Dict[str, Dict[str, Any]] = {}

    for x in stage0.get("already_ignored", []):
        dmap[x["warning_id"]] = {
            "status": "already_ignored",
            "source": "AAT",
            "group": "导入前已手动忽略",
            "reason": x.get("reason", ""),
        }

    for x in stage0.get("protected_must_fix", []):
        dmap[x["warning_id"]] = {
            "status": "must_fix",
            "source": "规则保护",
            "group": x.get("rule", "高优保护"),
            "reason": x.get("reason", ""),
        }

    for x in stage0.get("auto_ignored", []):
        dmap[x["warning_id"]] = {
            "status": "noise",
            "source": "确定性规则",
            "group": x.get("rule", "确定性规则"),
            "reason": x.get("reason", ""),
        }

    cluster_lookup = {c["cluster_id"]: c for c in stage0.get("llm_clusters", [])}

    for cdec in decisions.get("clusters", []):
        cid = cdec.get("cluster_id")
        cl = cluster_lookup.get(cid)
        if not cl:
            continue
        base_status = cdec.get("decision", "must_fix")
        if base_status not in ("noise", "term_confirm", "must_fix"):
            base_status = "must_fix"
        base_reason = cdec.get("reason", "")
        base_group = cdec.get("group") or f"{cl['term_src']} → {cl['term_trg']}"
        overrides = {ov["warning_id"]: ov for ov in (cdec.get("overrides") or []) if "warning_id" in ov}

        for wid in cl["warning_ids"]:
            if wid in overrides:
                ov = overrides[wid]
                st = ov.get("decision", "must_fix")
                if st not in ("noise", "term_confirm", "must_fix"):
                    st = "must_fix"
                dmap[wid] = {
                    "status": st,
                    "source": "AI语义复核",
                    "group": ov.get("group") or base_group,
                    "reason": ov.get("reason", base_reason),
                }
            else:
                dmap[wid] = {
                    "status": base_status,
                    "source": "AI语义复核",
                    "group": base_group,
                    "reason": base_reason,
                }

    for sdec in decisions.get("singles", []):
        wid = sdec.get("warning_id")
        if not wid:
            continue
        st = sdec.get("decision", "must_fix")
        if st not in ("noise", "term_confirm", "must_fix"):
            st = "must_fix"
        dmap[wid] = {
            "status": st,
            "source": "AI语义复核",
            "group": sdec.get("group") or "非术语单条复核",
            "reason": sdec.get("reason", ""),
        }

    return dmap


def generate_html_report(
    meta: Dict[str, Any],
    raw_data: Dict[str, Any],
    dmap: Dict[str, Dict[str, Any]],
    download_filename: str,
) -> str:
    qa_list = raw_data.get("qaList", [])
    must_fix_items = []
    term_confirm_items = []
    noise_items = []
    already_ignored_items = []

    for it in qa_list:
        wid = it["warning_id"]
        info = dmap.get(wid, {"status": "must_fix", "source": "默认保留", "group": "未覆盖项", "reason": ""})
        rec = (it, info)
        st = info["status"]
        if st == "noise":
            noise_items.append(rec)
        elif st == "term_confirm":
            term_confirm_items.append(rec)
        elif st == "already_ignored":
            already_ignored_items.append(rec)
        else:
            must_fix_items.append(rec)

    total = len(qa_list)
    noise_cnt = len(noise_items)
    kept_cnt = len(must_fix_items) + len(term_confirm_items)
    ignored_cnt = len(already_ignored_items)
    active_total = kept_cnt + noise_cnt
    noise_pct = (noise_cnt / active_total * 100.0) if active_total else 0.0

    # Group noise cleanly by (term_str, code_name) — no internal source tags or reasons shown
    noise_by_group: Dict[Tuple[str, str], List[Tuple[Dict[str, Any], Dict[str, Any]]]] = collections.defaultdict(list)
    for it, info in noise_items:
        code_name = CODE_NAMES.get(it.get("warning_code", ""), it.get("warning_code", ""))
        tstr = format_term(it) or code_name
        noise_by_group[(tstr, code_name)].append((it, info))

    noise_html_parts = []
    for gid, ((tstr, code_name), recs) in enumerate(sorted(noise_by_group.items(), key=lambda kv: -len(kv[1]))):
        idxs = sorted({r[0]["index"] for r in recs})
        rows = []
        for it, _info in sorted(recs, key=lambda r: (r[0]["index"], r[0]["warning_id"])):
            wid_esc = html.escape(str(it["warning_id"]))
            rows.append(f"""
            <tr class="noise-row" data-gid="{gid}">
              <td class="col-chk"><input type="checkbox" class="row-chk" data-gid="{gid}" data-wid="{wid_esc}" onchange="onRowToggle(this)"></td>
              <td class="col-idx">#{it['index']}</td>
              <td class="col-code">{html.escape(code_name)}</td>
              <td class="col-txt">{render_marked_html(it.get('srcText', ''))}</td>
              <td class="col-txt">{render_marked_html(it.get('trgText', ''))}</td>
            </tr>
            """)
        idx_str = ", ".join(f"#{i}" for i in idxs[:8]) + (" 等" if len(idxs) > 8 else "")
        search_key = html.escape(f"{tstr} {code_name} {' '.join(f'#{i}' for i in idxs)}".lower())
        noise_html_parts.append(f"""
        <details class="noise-group" data-gid="{gid}" data-total="{len(recs)}" data-search="{search_key}">
          <summary>
            <label class="grp-chk-wrap" onclick="event.stopPropagation()">
              <input type="checkbox" class="grp-chk" data-gid="{gid}" onchange="onGroupToggle(this)">
            </label>
            <span class="badge badge-muted">{len(recs)} 条</span>
            <strong class="sum-term" title="{html.escape(tstr)}">{html.escape(tstr)}</strong>
            <span class="sum-code">[{html.escape(code_name)}]</span>
            <span class="sum-idx" title="句段：{idx_str}">句段：{idx_str}</span>
            <span class="sum-sel" data-gid="{gid}">已确认 0/{len(recs)}</span>
          </summary>
          <div class="table-wrap">
            <table>
              <thead><tr><th class="col-chk">确认</th><th class="col-idx">句段</th><th class="col-code">检查项</th><th>原文</th><th>译文</th></tr></thead>
              <tbody>{''.join(rows)}</tbody>
            </table>
          </div>
        </details>
        """)
    noise_section = "\n".join(noise_html_parts) if noise_html_parts else '<p class="empty">无待确认的噪声条目。</p>'

    file_name = html.escape(meta.get("fileName", ""))
    export_time = html.escape(meta.get("exportTime", ""))
    safe_raw_json = json.dumps(raw_data, ensure_ascii=False).replace("</", "<\\/")
    safe_dl_name = json.dumps(download_filename, ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>QA噪声清单 - {file_name}</title>
<style>
  :root {{
    --bg: #f6f8fa; --card: #ffffff; --text: #1f2328; --muted: #59636e;
    --border: #d0d7de; --ok: #1a7f37; --primary: #2563eb; --primary-hover: #1d4ed8;
    --mark-bg: #ffe58f; --sel-bg: #f0fdf4;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; background: var(--bg); color: var(--text); line-height: 1.55; }}
  .wrap {{ max-width: 1200px; margin: 0 auto; padding: 20px 20px 60px; }}
  header {{ margin-bottom: 14px; }}
  h1 {{ font-size: 20px; margin: 0 0 6px; }}
  .sub {{ color: var(--muted); font-size: 13px; }}
  .stats {{ display: grid; grid-template-columns: repeat(3, minmax(160px, 1fr)); gap: 12px; margin: 14px 0 18px; }}
  .stat {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 12px 16px; }}
  .stat .num {{ font-size: 22px; font-weight: 700; }}
  .stat .lbl {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
  .stat.s-ok .num {{ color: var(--ok); }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }}
  .badge-muted {{ background: #eaeef2; color: #24292f; }}
  mark {{ background: var(--mark-bg); padding: 0 2px; border-radius: 2px; }}
  .toolbar {{
    position: sticky; top: 0; z-index: 30;
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 10px 14px; margin-bottom: 12px; box-shadow: 0 2px 8px rgba(15, 23, 42, 0.06);
  }}
  .toolbar input[type="text"] {{ padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; width: 240px; font-size: 13px; }}
  .toolbar button {{ padding: 6px 11px; border: 1px solid var(--border); border-radius: 6px; background: var(--card); cursor: pointer; font-size: 12.5px; color: var(--text); }}
  .toolbar button:hover:not(:disabled) {{ background: #eef1f4; }}
  .toolbar .spacer {{ flex: 1; min-width: 8px; }}
  .sel-counter {{ font-size: 13px; font-weight: 600; color: var(--muted); }}
  .sel-counter.active {{ color: var(--ok); }}
  .toolbar button.btn-primary {{
    background: var(--primary); border-color: var(--primary); color: #fff; font-weight: 600; padding: 7px 15px;
  }}
  .toolbar button.btn-primary:hover:not(:disabled) {{ background: var(--primary-hover); }}
  .toolbar button.btn-primary:disabled {{ background: #94a3b8; border-color: #94a3b8; cursor: not-allowed; opacity: 0.75; }}
  .toast {{
    display: none; margin-bottom: 12px; padding: 10px 14px; border-radius: 8px;
    background: #dcfce7; border: 1px solid #86efac; color: #166534; font-size: 13px;
  }}
  details.noise-group {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; margin-bottom: 8px; }}
  details.noise-group summary {{
    padding: 10px 14px; cursor: pointer;
    display: grid; grid-template-columns: 22px 60px minmax(180px, 240px) 98px minmax(0, 1fr) 92px;
    align-items: center; gap: 10px; font-size: 13px; list-style: none;
    background: var(--card); border-radius: 8px;
  }}
  details.noise-group[open] > summary {{
    position: sticky; top: var(--toolbar-h, 54px); z-index: 20;
    background: #f8fafc; border-bottom: 1px solid var(--border);
    border-radius: 8px 8px 0 0; box-shadow: 0 2px 6px rgba(15, 23, 42, 0.06);
  }}
  details.noise-group summary::-webkit-details-marker {{ display: none; }}
  .grp-chk-wrap {{ display: inline-flex; align-items: center; justify-content: center; cursor: pointer; padding: 2px; }}
  details.noise-group summary .badge {{ text-align: center; white-space: nowrap; }}
  .sum-term {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  input[type="checkbox"] {{ width: 15px; height: 15px; accent-color: var(--primary); cursor: pointer; }}
  .sum-code {{ color: var(--muted); font-size: 12px; white-space: nowrap; }}
  .sum-idx {{ color: #0969da; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .sum-sel {{ text-align: right; font-size: 12px; color: var(--muted); font-weight: 500; white-space: nowrap; }}
  .sum-sel.has-sel {{ color: var(--ok); font-weight: 600; }}
  .table-wrap {{ overflow-x: auto; border-top: 1px solid var(--border); }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid #eaeef2; text-align: left; vertical-align: top; }}
  th {{ background: #f6f8fa; font-weight: 600; color: var(--muted); }}
  tr.noise-row.checked {{ background: var(--sel-bg); }}
  .col-chk {{ width: 46px; text-align: center; }}
  .col-idx {{ white-space: nowrap; font-weight: 600; width: 64px; }}
  .col-code {{ white-space: nowrap; width: 92px; }}
  .col-txt {{ width: 42%; word-break: break-word; }}
  .empty {{ color: var(--muted); font-size: 13px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>QA噪声清单</h1>
    <div class="sub">文件：{file_name} ｜ 导出时间：{export_time}</div>
  </header>

  <section class="stats">
    <div class="stat"><div class="num">{total}</div><div class="lbl">QA检查结果</div></div>
    <div class="stat"><div class="num">{kept_cnt}</div><div class="lbl">保留</div></div>
    <div class="stat s-ok"><div class="num">{noise_cnt} ({noise_pct:.1f}%)</div><div class="lbl">噪声（占非预忽略）</div></div>
    <div class="stat"><div class="num">{ignored_cnt}</div><div class="lbl">导入前已忽略</div></div>
  </section>

  <div class="toolbar">
    <input id="noiseSearch" type="text" placeholder="按词条、检查项或句段号筛选…" oninput="filterNoise(this.value)">
    <button type="button" onclick="toggleAllOpen(true)">全部展开</button>
    <button type="button" onclick="toggleAllOpen(false)">全部折叠</button>
    <button type="button" onclick="selectAllVisible(true)">全选确认</button>
    <button type="button" onclick="selectAllVisible(false)">取消全选</button>
    <span class="spacer"></span>
    <span id="selCounter" class="sel-counter">已确认 0 / {noise_cnt} 条</span>
    <button id="btnConfirm" type="button" class="btn-primary" disabled onclick="generateJson()" title="请先勾选确认需要忽略的条目">确认并生成 JSON</button>
  </div>
  <div id="toast" class="toast"></div>
  <div id="noiseList">
    {noise_section}
  </div>
</div>

<script type="application/json" id="orig-qa-data">{safe_raw_json}</script>
<script>
const OUT_FILENAME = {safe_dl_name};
const TOTAL_NOISE = {noise_cnt};

function syncStickyOffset() {{
  const tb = document.querySelector('.toolbar');
  if (tb) {{
    document.documentElement.style.setProperty('--toolbar-h', Math.ceil(tb.getBoundingClientRect().height) + 'px');
  }}
}}
window.addEventListener('load', syncStickyOffset);
window.addEventListener('resize', syncStickyOffset);
syncStickyOffset();

function filterNoise(q) {{
  q = (q || '').trim().toLowerCase();
  document.querySelectorAll('#noiseList details.noise-group').forEach(el => {{
    el.style.display = (!q || el.dataset.search.includes(q)) ? '' : 'none';
  }});
}}

function toggleAllOpen(open) {{
  document.querySelectorAll('#noiseList details.noise-group').forEach(el => {{
    if (el.style.display !== 'none') el.open = open;
  }});
}}

function syncGroupState(gid) {{
  const rows = document.querySelectorAll('.row-chk[data-gid="' + gid + '"]');
  const grp = document.querySelector('.grp-chk[data-gid="' + gid + '"]');
  const selLbl = document.querySelector('.sum-sel[data-gid="' + gid + '"]');
  let checked = 0;
  rows.forEach(r => {{
    if (r.checked) checked++;
    const tr = r.closest('tr');
    if (tr) tr.classList.toggle('checked', r.checked);
  }});
  if (grp) {{
    grp.checked = checked > 0 && checked === rows.length;
    grp.indeterminate = checked > 0 && checked < rows.length;
  }}
  if (selLbl) {{
    selLbl.textContent = '已确认 ' + checked + '/' + rows.length;
    selLbl.classList.toggle('has-sel', checked > 0);
  }}
}}

function syncTotalState() {{
  const all = document.querySelectorAll('.row-chk');
  let checked = 0;
  all.forEach(r => {{ if (r.checked) checked++; }});
  const counter = document.getElementById('selCounter');
  const btn = document.getElementById('btnConfirm');
  if (counter) {{
    counter.textContent = '已确认 ' + checked + ' / ' + TOTAL_NOISE + ' 条';
    counter.classList.toggle('active', checked > 0);
  }}
  if (btn) {{
    btn.disabled = checked === 0;
    btn.title = checked === 0 ? '请先勾选确认需要忽略的条目' : ('确认忽略 ' + checked + ' 条并生成 JSON 文档');
  }}
}}

function onRowToggle(chk) {{
  syncGroupState(chk.dataset.gid);
  syncTotalState();
}}

function onGroupToggle(grpChk) {{
  const gid = grpChk.dataset.gid;
  const rows = document.querySelectorAll('.row-chk[data-gid="' + gid + '"]');
  rows.forEach(r => {{ r.checked = grpChk.checked; }});
  syncGroupState(gid);
  syncTotalState();
}}

function selectAllVisible(checked) {{
  document.querySelectorAll('#noiseList details.noise-group').forEach(el => {{
    if (el.style.display === 'none') return;
    const gid = el.dataset.gid;
    el.querySelectorAll('.row-chk').forEach(r => {{ r.checked = checked; }});
    syncGroupState(gid);
  }});
  syncTotalState();
}}

function generateJson() {{
  const confirmed = new Set();
  document.querySelectorAll('.row-chk:checked').forEach(r => confirmed.add(r.dataset.wid));
  if (confirmed.size === 0) return;

  const rawText = document.getElementById('orig-qa-data').textContent;
  const data = JSON.parse(rawText);
  let flipped = 0;
  if (Array.isArray(data.qaList)) {{
    data.qaList.forEach(item => {{
      if (confirmed.has(String(item.warning_id))) {{
        item.ignored = true;
        flipped++;
      }}
    }});
  }}
  const blob = new Blob([JSON.stringify(data, null, 2)], {{ type: 'application/json;charset=utf-8' }});
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = OUT_FILENAME;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => {{
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }}, 1000);

  const toast = document.getElementById('toast');
  if (toast) {{
    toast.textContent = '已生成并下载 ' + OUT_FILENAME + '（本次确认忽略 ' + flipped + ' 条，其余原样保留）';
    toast.style.display = 'block';
  }}
}}
</script>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 2 finalize: interactive HTML confirmation report (+ optional denoised JSON)")
    parser.add_argument("input_json", help="Original AAT QA export JSON")
    parser.add_argument("--stage0", required=True, help="Stage 0 JSON from prefilter_and_cluster.py")
    parser.add_argument("--decisions", required=True, help="Stage 1 LLM decisions JSON")
    parser.add_argument("--out-json", default=None, help="Optional: output denoised AAT QA JSON immediately")
    parser.add_argument("--out-html", required=True, help="Output interactive HTML confirmation report")
    parser.add_argument("--download-name", default=None, help="Filename used when user clicks confirm & download JSON")
    args = parser.parse_args()

    raw_data = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
    stage0 = json.loads(Path(args.stage0).read_text(encoding="utf-8"))
    decisions = json.loads(Path(args.decisions).read_text(encoding="utf-8"))

    dmap = build_decision_map(stage0, decisions)

    counts = collections.Counter()
    for item in raw_data.get("qaList", []):
        info = dmap.get(item["warning_id"])
        if not info:
            counts["unclassified_kept"] += 1
        else:
            counts[info["status"]] += 1

    if args.out_json:
        denoised = copy.deepcopy(raw_data)
        for item in denoised.get("qaList", []):
            info = dmap.get(item["warning_id"])
            if not info:
                continue
            st = info["status"]
            if st == "noise":
                item["ignored"] = True
            elif st in ("must_fix", "term_confirm"):
                item["ignored"] = False
        out_json = Path(args.out_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(denoised, ensure_ascii=False, indent=2), encoding="utf-8")

    out_html = Path(args.out_html)
    if args.download_name:
        dl_name = args.download_name
    else:
        stem = out_html.stem
        if stem.endswith("_qa_report"):
            stem = stem[: -len("_qa_report")]
        dl_name = f"{stem}_denoised.json"

    html_content = generate_html_report(stage0.get("meta", {}), raw_data, dmap, dl_name)
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html_content, encoding="utf-8")

    print(f"Finalize done: {dict(counts)} | HTML report -> {out_html} (download JSON name: {dl_name})")


if __name__ == "__main__":
    main()
