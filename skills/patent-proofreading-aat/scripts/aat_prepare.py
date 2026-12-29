#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aat_prepare.py —— AAT 句段直传来料适配（patent-proofreading-aat 专用）

把 AAT 已对齐句段 JSON（in/file1.json）直接实体化为下游认识的中间产物，跳过
docx 转换 / 补号 / 内容对齐三步。

分节策略（顺序无关的状态机）：
- 支持 JP（说明书→权利要求→摘要→附图）、CN/WO（封面→摘要→权利要求→说明书[→附图]）、
  US/PCT（权利要求→说明书→摘要）等任意排布；
- 独立标题行触发分节切换（abstract / claims / spec / drawings），前置摘要不会吞掉后续正文；
- 权利要求标题兼容「权利要求 / 权利要求书 / 特許請求の範囲 / CLAIMS」等；若标题句段译文侧
  含错位噪声（如 [数学式1]），自动规范为对应语种的标准分节标题，确保下游 claim_mark 与
  run_prescan --scope claims 稳定识别。

用法：
    python3 scripts/aat_prepare.py --input in/file1.json --workdir out --case-no 233xxx
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claim_mark  # noqa: E402

# 行首原文段号（说明书）：【0021】 / [0021] / 全角数字。只剥行首标记，保留正文。
_SPEC_MARK_RE = re.compile(r'^[【\[]\s*[0-9０-９]{1,4}\s*[】\]]\s*')
# 行首权项标记：【請求項N】 / 【权利要求N】 / Claim N / N. / N、
_CLAIM_MARK_RE = re.compile(
    r'^(?:[【\[［]\s*(?:权利要求|請求項|権利要求)\s*([0-9０-９]+)\s*[】\]］]|'
    r'(?:Claim|CLAIM)\s+([0-9]+)\b|'
    r'([0-9０-９]{1,3})\s*[、．.](?![0-9])\s*)'
)
_SPEC_TITLE_RE = re.compile(
    r'^(?:【\s*書類名\s*】\s*)?(?:明細書|说明书|說明書|DESCRIPTION|SPECIFICATION|DETAILED\s+DESCRIPTION)\s*$',
    re.I,
)
_CLAIMS_TITLE_RE = re.compile(
    r'^(?:【\s*書類名\s*】\s*)?(?:特許請求の範囲|請求の範囲|権利請求の範囲|权利要求书|權利要求書|権利要求書|权利要求|權利要求|権利要求|CLAIMS|WHAT\s+IS\s+CLAIMED\s+IS:?)\s*$',
    re.I,
)
_ABSTRACT_TITLE_RE = re.compile(
    r'^(?:【\s*書類名\s*】\s*)?(?:要約書?|说明书摘要|說明書摘要|摘要|ABSTRACT)\s*$',
    re.I,
)
_DRAWINGS_TITLE_RE = re.compile(
    r'^(?:【\s*書類名\s*】\s*)?(?:図面|说明书附图|說明書附圖|附图|附圖|DRAWINGS)\s*$',
    re.I,
)


def _half(s: str) -> str:
    return s.translate(str.maketrans('０１２３４５６７８９', '0123456789'))


def strip_spec_marks(text: str) -> str:
    """逐行剥离行首说明书段号，保留正文与换行。"""
    out = []
    for ln in str(text or '').splitlines():
        s = ln.strip()
        if not s:
            continue
        s = _SPEC_MARK_RE.sub('', s).strip()
        if s:
            out.append(s)
    return '\n'.join(out)


def first_line(text: str) -> str:
    for ln in str(text or '').splitlines():
        s = ln.strip()
        if s:
            return s
    return ''


def _is_claims_title_str(line: str) -> bool:
    if not line:
        return False
    try:
        if claim_mark.is_claim_section_title(line):
            return True
    except Exception:
        pass
    return bool(_CLAIMS_TITLE_RE.fullmatch(line.strip()))


def classify_heading(seg: dict) -> str | None:
    """若句段是独立分节标题行，返回 'claims' | 'spec' | 'abstract' | 'drawings'；否则返回 None。"""
    for key in ('src', 'trg'):
        fl = first_line(seg.get(key, ''))
        if not fl:
            continue
        # 带段号【0001】或权项号「1、…」的正文行不判为分节标题
        if _SPEC_MARK_RE.match(fl):
            continue
        if _is_claims_title_str(fl):
            return 'claims'
        if _SPEC_TITLE_RE.fullmatch(fl):
            return 'spec'
        if _ABSTRACT_TITLE_RE.fullmatch(fl):
            return 'abstract'
        if _DRAWINGS_TITLE_RE.fullmatch(fl):
            return 'drawings'
    return None


def is_claims_boundary(seg: dict) -> bool:
    return classify_heading(seg) == 'claims'


def is_spec_boundary(seg: dict) -> bool:
    return classify_heading(seg) == 'spec'


def claim_no_of(seg: dict):
    """从句段行首取权项号；取不到返回 None（属于上一权项的续句）。"""
    for key in ('src', 'trg'):
        fl = first_line(seg.get(key, ''))
        if not fl or _SPEC_MARK_RE.match(fl):
            continue
        m = _CLAIM_MARK_RE.match(fl)
        if m:
            num = m.group(1) or m.group(2) or m.group(3)
            if num:
                return int(_half(num))
    return None


def load_segments(path: Path) -> dict:
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    segs = data.get('segments')
    if not isinstance(segs, list) or not segs:
        raise SystemExit('来料 JSON 缺少非空 segments 数组')
    for i, s in enumerate(segs):
        if not isinstance(s, dict) or 'id' not in s:
            raise SystemExit(f'segments[{i}] 缺少 id')
        s.setdefault('idx', i)
        s.setdefault('src', '')
        s.setdefault('trg', '')
    segs.sort(key=lambda s: s.get('idx', 0))
    return data


def write_text(path: Path, text: str):
    path.write_text(text if text.endswith('\n') or not text else text + '\n', encoding='utf-8')


def split_sections(segs: list[dict]) -> tuple[list[dict], list[dict], list[dict], list[dict], dict]:
    """顺序无关状态机分节：兼容封面/摘要/权利要求/说明书/附图任意排布。
    返回 (spec_segs, claim_segs, abstract_segs, drawing_segs, seg_scope_by_id)。
    """
    # 若全文无权利要求标题，但首段本身是权项且后文有说明书标题，初始态设为 claims
    has_claims_hdr = any(classify_heading(s) == 'claims' for s in segs)
    has_spec_hdr = any(classify_heading(s) == 'spec' for s in segs)
    if not has_claims_hdr and has_spec_hdr and segs and claim_no_of(segs[0]) is not None:
        cur_sec = 'claims'
    else:
        cur_sec = 'spec'

    spec_segs, claim_segs, abstract_segs, drawing_segs = [], [], [], []
    seg_scope_by_id = {}

    for s in segs:
        hdr = classify_heading(s)
        if hdr is not None:
            cur_sec = hdr
        seg_scope_by_id[s['id']] = cur_sec
        if cur_sec == 'spec':
            spec_segs.append(s)
        elif cur_sec == 'claims':
            claim_segs.append(s)
        elif cur_sec == 'abstract':
            abstract_segs.append(s)
        else:
            drawing_segs.append(s)

    return spec_segs, claim_segs, abstract_segs, drawing_segs, seg_scope_by_id


def _default_claims_title(lang: str) -> str:
    l = str(lang or '').lower()
    if l.startswith('ja'):
        return '【書類名】特許請求の範囲'
    if l.startswith('en'):
        return 'CLAIMS'
    return '权利要求书'


def _ensure_claims_title(claims_text: str, default_title: str) -> str:
    """确保权利要求文本首行为可识别的权利要求分节标题且不重复拼接。"""
    if not claims_text:
        return ''
    fl = first_line(claims_text)
    if _is_claims_title_str(fl):
        return claims_text
    return f'{default_title}\n{claims_text}'


def main():
    ap = argparse.ArgumentParser(description='AAT 句段直传来料适配')
    ap.add_argument('--input', required=True, help='句段 JSON（门户 in/file1.json）')
    ap.add_argument('--workdir', default='.', help='中间产物目录（门户里为 out/）')
    ap.add_argument('--case-no', default='', help='案号（缺省取来料 caseNo）')
    args = ap.parse_args()

    data = load_segments(Path(args.input))
    segs = data['segments']
    case_no = args.case_no or data.get('caseNo', '') or 'aat'
    work = Path(args.workdir)
    work.mkdir(parents=True, exist_ok=True)

    # 1. 状态机分节（兼容封面/摘要/权利要求/说明书/附图任意排布）
    spec_segs, claim_segs, abstract_segs, drawing_segs, seg_scope_by_id = split_sections(segs)

    # 2. 说明书：剥段号 + 顺序编号（两侧同号）
    spec_map = {}
    src_spec_lines, trg_spec_lines = [], []
    for no, s in enumerate(spec_segs, 1):
        spec_map[no] = s['id']
        src_spec_lines.append(f'【{no}】 {strip_spec_marks(s["src"])}')
        trg_spec_lines.append(f'【{no}】 {strip_spec_marks(s["trg"])}')
    src_spec = '\n'.join(src_spec_lines)
    trg_spec = '\n'.join(trg_spec_lines)

    # 3. 权利要求：保留权项标记，按权项号聚合 segId；标题行若含错位噪声则按语种规范
    default_src_title = _default_claims_title(data.get('srcLang', ''))
    default_trg_title = _default_claims_title(data.get('trgLang', ''))
    claims_map = {}
    claims_head_ids = []
    cur = None
    src_claim_lines, trg_claim_lines = [], []
    for s in claim_segs:
        if classify_heading(s) == 'claims' and cur is None:
            claims_head_ids.append(s['id'])
            s_src = str(s['src']).strip()
            s_trg = str(s['trg']).strip()
            src_claim_lines.append(s_src if _is_claims_title_str(first_line(s_src)) else default_src_title)
            trg_claim_lines.append(s_trg if _is_claims_title_str(first_line(s_trg)) else default_trg_title)
            continue
        cn = claim_no_of(s)
        if cn is not None:
            cur = cn
        if cur is not None:
            claims_map.setdefault(cur, []).append(s['id'])
        src_claim_lines.append(str(s['src']).strip())
        trg_claim_lines.append(str(s['trg']).strip())

    src_claims = _ensure_claims_title('\n'.join(l for l in src_claim_lines if l), default_src_title)
    trg_claims = _ensure_claims_title('\n'.join(l for l in trg_claim_lines if l), default_trg_title)

    # 用 claim_mark 复核权项号集合（与下游 load_units 同口径）
    try:
        src_claim_nos = sorted(claim_mark.split_claims(src_claims).keys())
    except Exception:
        src_claim_nos = sorted(claims_map.keys())
    if not src_claim_nos:
        src_claim_nos = sorted(claims_map.keys())

    # 4. 合并全文（供 build_review_data 内部 split_spec_claims，不重复拼接标题）
    src_full = '\n'.join(p for p in (src_spec, src_claims) if p)
    trg_full = '\n'.join(p for p in (trg_spec, trg_claims) if p)

    write_text(work / '原文_spec.txt', src_spec)
    write_text(work / '译文_spec.txt', trg_spec)
    write_text(work / '原文_claims.txt', src_claims)
    write_text(work / '译文_claims.txt', trg_claims)
    write_text(work / '原文.txt', src_full)
    write_text(work / '译文.txt', trg_full)

    # 5. 合成 matched 对齐 json（对齐已由 AAT 给定，score=1.0 避免「配对存疑」）
    def align_payload(scope, nos):
        return {
            'scope': scope,
            'src_total': len(nos), 'trans_total': len(nos),
            'matched': len(nos), 'src_only': [], 'trans_only': [],
            'code_blocks': [], 'weak_match': [], 'merged': [],
            'numbering_identical': True,
            'pairs': [{'src_no': n, 'trans_no': n, 'score': 1.0, 'kind': 'matched'} for n in nos],
            'aat_direct': True,
        }

    spec_nos = list(range(1, len(spec_segs) + 1))
    (work / '_para_align_spec.json').write_text(
        json.dumps(align_payload('spec', spec_nos), ensure_ascii=False, indent=1), encoding='utf-8')
    (work / '_para_align_claims.json').write_text(
        json.dumps(align_payload('claims', src_claim_nos), ensure_ascii=False, indent=1), encoding='utf-8')

    # 6. 句段映射（交付件，插件据此直接定位/采纳，不再文字匹配）
    abstract_ids = [s['id'] for s in abstract_segs]
    drawing_ids = [s['id'] for s in drawing_segs]
    seg_map = {
        'kind': 'aat-segment-map',
        'taskId': data.get('taskId', ''),
        'caseNo': case_no,
        'srcLang': data.get('srcLang', ''),
        'trgLang': data.get('trgLang', ''),
        'specCount': len(spec_segs),
        'claimCount': len(src_claim_nos),
        'spec': {str(no): sid for no, sid in spec_map.items()},
        'claims': {str(cn): ids for cn, ids in claims_map.items()},
        'claimsHead': claims_head_ids,
        'abstract': abstract_ids,
        'drawings': drawing_ids,
        'segments': [
            {'id': s['id'], 'idx': s.get('idx', i),
             'scope': seg_scope_by_id.get(s['id'], 'spec')}
            for i, s in enumerate(segs)
        ],
    }
    (work / 'aat_segment_map.json').write_text(
        json.dumps(seg_map, ensure_ascii=False, indent=1), encoding='utf-8')

    # 7. 5351/7111：自动转换同目录 AAT 术语表 in/file2.csv → out/用户术语表.md，供 align_terminology 直接并入
    aat_csv = Path(args.input).resolve().parent / 'file2.csv'
    aat_terms_n = 0
    if aat_csv.is_file():
        _hdr_set = {'原文', '日文', '术语', 'source', 'src', 'ja', 'jp', 'term', 'source_term'}
        _pairs = []
        try:
            for row in csv.reader(aat_csv.read_text(encoding='utf-8-sig', errors='ignore').splitlines()):
                if len(row) < 2:
                    continue
                k, v = row[0].strip(), row[1].strip()
                if not k or not v or k.lower() in _hdr_set:
                    continue
                _pairs.append((k, v))
        except Exception:
            _pairs = []
        if _pairs:
            md_lines = ['# AAT 术语表（自动由 in/file2.csv 转换）', '', '| 原文 | 译文 |', '|---|---|']
            for k, v in _pairs:
                md_lines.append(f'| {k.replace("|", "｜")} | {v.replace("|", "｜")} |')
            (work / '用户术语表.md').write_text('\n'.join(md_lines) + '\n', encoding='utf-8')
            aat_terms_n = len(_pairs)

    print(f'✓ AAT 句段适配：共 {len(segs)} 句段 → 说明书 {len(spec_segs)} 段 / 权利要求 {len(src_claim_nos)} 项 / 摘要 {len(abstract_ids)} 段 / 附图 {len(drawing_ids)} 段')
    if aat_terms_n:
        print(f'   术语 → 已将 {aat_csv.name}（{aat_terms_n} 条）转为 {work}/用户术语表.md')
    print(f'   说明书单元号 1..{len(spec_segs)}（两侧同号，已剥原文段号）；权项号 {src_claim_nos[:12]}'
          + (' …' if len(src_claim_nos) > 12 else ''))
    print(f'   产物 → {work}/原文.txt 译文.txt 原文_spec.txt 译文_spec.txt 原文_claims.txt 译文_claims.txt')
    print(f'   对齐 → _para_align_spec.json / _para_align_claims.json（matched，aat_direct）')
    print(f'   映射 → aat_segment_map.json（交付件，插件定位用）')
    if not spec_segs:
        print('   ℹ️ 无说明书句段：仅跑 claims 侧 pipeline')
    if not claim_segs:
        print('   ℹ️ 无权利要求句段：仅跑 spec 侧 pipeline')


if __name__ == '__main__':
    main()
