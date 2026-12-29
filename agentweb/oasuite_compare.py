"""一站式 OA · 同族对比文件比较（CN / JP / US / EP，两阶段异步自动执行）。

设计原则：
  - 不阻塞第一阶段：S4 同族照会完成后立刻出小结与同族表，本模块随后自动在后台跑。
  - 只比较 CN、JP、US、EP（不含 WO）；第一列固定为 CN。
  - 数据全部来自真实审查意见：
      CN：S1 确认的对比文件 D1/D2/...
      JP/US/EP：经 J-PlatPat OPD（--only-office，只下审查意见/检索报告 PDF）抽取引用文献号
      跨国同族归组：智慧芽 P014 同族接口 + ref_match（识别同一文献 / 同族文献 / 独有文献）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

TARGET_COUNTRIES = ("JP", "US", "EP")
_LOCK = threading.Lock()
_RUNNING: set[str] = set()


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
        return f"Final OA"
    return f"OA{oa_idx}"


def _load_patsnap_client(s4_cid: str, cfg: dict):
    """复用任务专属的智慧芽配置构造 P014 同族查询客户端（失败时降级返回 None）。"""
    priv = Path(cfg["work_root"]).parent / "patsnap-private" / f"{s4_cid}.json"
    if not priv.is_file():
        # 兜底查找目录里任一有效配置（不打印密钥）
        pdir = Path(cfg["work_root"]).parent / "patsnap-private"
        cands = sorted(pdir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if pdir.is_dir() else []
        priv = cands[0] if cands else None
    if not priv or not priv.is_file():
        return None
    try:
        sc_dir = str(_scripts_dir(cfg))
        if sc_dir not in sys.path:
            sys.path.insert(0, sc_dir)
        os.environ["PATSNAP_CONFIG"] = str(priv)
        import patsnap_fallback as pf
        key = pf.load_api_key()
        if not key:
            return None
        return pf.PatsnapClient(key)
    except Exception:
        return None


def _build_family_map_via_patsnap(refs: list[str], client, ref_match) -> dict:
    """对每篇不重复对比文件调一次 P014 同族接口，快速构建 family_map 供 ref_match.classify 使用。"""
    groups = []
    if not client:
        return {"version": 1, "groups": groups}
    seen_norm = set()
    # 最多查 14 篇，避免极端长列表拖慢或超额
    for idx, raw_ref in enumerate(refs):
        norm = ref_match.normalize_ref(raw_ref)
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
                members.add(ref_match.normalize_ref(pn) or pn)
        if len(members) >= 2:
            groups.append({"id": f"G{idx+1:03d}", "source": "PatSnap-P014", "members": sorted(members)})
    return {"version": 1, "groups": groups}


def _find_node() -> str:
    for cand in ("/opt/node20/bin/node", "/usr/local/bin/node", "/usr/bin/node"):
        if os.path.isfile(cand):
            return cand
    return "node"


def _run_compare(parent_id: str, s4_cid: str, cfg: dict) -> None:
    work_root = Path(cfg["work_root"])
    parent_wd = work_root / parent_id
    s4_wd = work_root / s4_cid
    st_file = _status_path(parent_wd)
    sc_dir = _scripts_dir(cfg)
    if str(sc_dir) not in sys.path:
        sys.path.insert(0, str(sc_dir))
    import ref_match
    import generate_family_analysis as gfa

    try:
        _write_json(st_file, {
            "status": "running",
            "s4_id": s4_cid,
            "message": "正在获取 JP / US / EP 审查意见并比对对比文件…",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })

        # 1. 读取 CN 对比文件（来自 S1 确认结果）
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
                    "ref": ref_match.normalize_ref(doc) or doc,
                    "raw": doc,
                })

        # 2. 读取 S4 照会报告，确定 JP/US/EP 同族与审查意见文件清单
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

        # 3. 仅下载 JP/US/EP 的审查意见/检索报告 PDF（放入独立子目录，不污染 S4 产物）
        foreign_refs: dict[str, list[dict]] = {cty: [] for cty in TARGET_COUNTRIES}
        if need_download:
            _write_json(st_file, {
                "status": "running",
                "s4_id": s4_cid,
                "message": f"正在下载 {' / '.join(need_download)} 审查意见并提取对比文件…",
                "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            cmp_dir = parent_wd / "out" / "_cite_opd"
            cmp_dir.mkdir(parents=True, exist_ok=True)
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
            rep_p = cmp_dir / "download_report.json"
            if not rep_p.is_file():
                err_tail = (done.stderr or done.stdout or "").strip()[-200:]
                raise RuntimeError(f"外局审查意见下载失败（{err_tail or '未生成报告'}）")
            dl_rep = json.loads(rep_p.read_text(encoding="utf-8"))
            if not dl_rep.get("success"):
                errs = dl_rep.get("errors") or []
                raise RuntimeError("外局审查意见获取失败：" + ("；".join(errs)[:200] if errs else "OPD 返回异常"))

            # 用现有 generate_family_analysis 抽取每份已下载 OA PDF 的引用文献
            analysis = gfa.analyze_foreign_examination(str(cmp_dir), dl_rep)
            for cty in need_download:
                fa = analysis.get(cty) or {}
                oa_evts = fa.get("oa_events") or []
                dl_evts = [e for e in oa_evts if e.get("filename")]
                if not dl_evts:
                    country_status[cty] = "未取到审查文件"
                    continue
                country_status[cty] = f"已分析 {len(dl_evts)} 份审查意见"
                by_norm: dict[str, dict] = {}
                for idx_e, evt in enumerate(dl_evts, 1):
                    tag = _oa_tag(evt.get("name") or "", cty, idx_e)
                    for r in (evt.get("cited_refs") or []):
                        norm = ref_match.normalize_ref(r)
                        if not norm or len(norm) < 5:
                            continue
                        # 排除引用自身申请/公开号
                        if q_number and q_number in norm:
                            continue
                        rec = by_norm.setdefault(norm, {"ref": norm, "tags": []})
                        if tag not in rec["tags"]:
                            rec["tags"].append(tag)
                foreign_refs[cty] = list(by_norm.values())

        # 4. 智慧芽 P014 同族归组（CN 对比文件优先 + 外局全部对比文件）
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

        # 5. 构建以 CN 为第一列的对照矩阵（不要 WO）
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
                    rel = ref_match.classify(c["ref"], fr["ref"], fmap)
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

        # 6. 归并外局独有（CN 未引）的文献（若 JP/US/EP 之间同族也合并成同一行！）
        unmatched_groups: list[dict] = []
        for cty in TARGET_COUNTRIES:
            if country_status.get(cty) in ("无同族", "暂无 OA", "未取到审查文件"):
                continue
            for fr in foreign_refs[cty]:
                if fr["ref"] in used_foreign[cty]:
                    continue
                placed = False
                for grp in unmatched_groups:
                    rel = ref_match.classify(grp["anchor"], fr["ref"], fmap)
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

        # 7. 生成一句清晰对照小结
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
    except Exception as e:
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
    """S4 完成后自动触发第二阶段对比文件比较（幂等，不重复启动）。"""
    parent_id = parent_row["id"]
    parent_wd = Path(cfg["work_root"]) / parent_id
    cur = read_status(parent_wd)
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
