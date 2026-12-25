#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aat_prepare.py —— AAT 句段直传来料适配（patent-proofreading-aat 专用）

为什么要有这个脚本
------------------
主技能 patent-proofreading 的输入契约是「带【NNNN】编号、两侧已配对的原文/译文文本」。
Word 来料需要 docx 转换 → para_mark 补号 → align_paragraphs 内容对齐三步才能得到它。
AAT 来料天然满足这个契约：CAT.dataListFlat 每条句段自带 ID、原文、当前译文，且 AAT
已经保证了一一对应。故本脚本把句段 JSON 直接实体化为下游认识的中间产物，**跳过**
docx 转换 / 补号 / 内容对齐三步，其余预扫描 / 切批 / A1/A2/B / 报告全部照主流程跑。

产物（写入 --workdir，门户里即 out/）
------------------------------------
- 原文.txt / 译文.txt                 合并全文（说明书＋权利要求书），build_review_data 内部再拆
- 原文_spec.txt / 译文_spec.txt       说明书编号文本，单元号 = 句段序号（1..S），两侧同号
- 原文_claims.txt / 译文_claims.txt   权利要求文本，保留【請求項N】/【权利要求N】标记
- _para_align_spec.json               合成 matched 对齐（src_no=trans_no=句段序号，score=1.0）
- _para_align_claims.json             合成 matched 对齐（按权项号）
- aat_segment_map.json                句段序号/权项号 → AAT segId 映射（交付件，插件据此直接定位）

段号处理口径（用户 2026-12-24 拍板）
----------------------------------
- 说明书：剥离行首原文段号【0021】，只留正文；合成单元号用句段序号，互不冲突。
- 权利要求：保留【請求項N】行首结构，claim_mark 据此切项；地址用权项号。

来料 JSON schema（插件提交）
----------------------------
{
  "kind": "aat-segments",
  "taskId": "...", "caseNo": "...", "srcLang": "ja", "trgLang": "zh",
  "fileName": "...",
  "segments": [ {"id": <segId>, "idx": <0基顺序>, "src": "<纯文本原文>", "trg": "<纯文本译文>"} ... ]
}

用法
----
    python3 scripts/aat_prepare.py --input in/file1.json --workdir out --case-no 233xxx
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claim_mark  # noqa: E402

# 行首原文段号（说明书）：【0021】 / [0021] / 全角数字。只剥行首标记，保留正文。
_SPEC_MARK_RE = re.compile(r'^[【\[]\s*[0-9０-９]{1,4}\s*[】\]]\s*')
# 行首权项标记：【請求項N】 / 【权利要求N】 / [請求項N] 等（与 claim_mark 同口径）。
_CLAIM_MARK_RE = re.compile(r'^[【\[［]\s*(?:权利要求|請求項|権利要求)\s*([0-9０-９]+)\s*[】\]］]')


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


def is_claims_boundary(seg: dict) -> bool:
    """该句段是否为权利要求书标题行（spec/claims 分界）。"""
    for key in ('src', 'trg'):
        fl = first_line(seg.get(key, ''))
        if not fl:
            continue
        try:
            if claim_mark.is_claim_section_title(fl):
                return True
        except Exception:
            pass
        # 兜底：独立成行的常见标题写法
        if re.fullmatch(r'(【書類名】\s*)?(特許請求の範囲|权利要求书|權利要求書|権利要求書)', fl):
            return True
    return False


def claim_no_of(seg: dict):
    """从句段行首取权项号；取不到返回 None（属于上一权项的续句）。"""
    for key in ('src', 'trg'):
        m = _CLAIM_MARK_RE.match(first_line(seg.get(key, '')))
        if m:
            return int(_half(m.group(1)))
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
    # 按 idx 稳定排序，保证两侧与映射同序
    segs.sort(key=lambda s: s.get('idx', 0))
    return data


def write_text(path: Path, text: str):
    path.write_text(text if text.endswith('\n') or not text else text + '\n', encoding='utf-8')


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

    # 1. 找 spec/claims 分界
    boundary = next((i for i, s in enumerate(segs) if is_claims_boundary(s)), len(segs))
    spec_segs = segs[:boundary]
    claim_segs = segs[boundary:]

    # 2. 说明书：剥段号 + 顺序编号（两侧同号）
    spec_map = {}
    src_spec_lines, trg_spec_lines = [], []
    for no, s in enumerate(spec_segs, 1):
        spec_map[no] = s['id']
        src_spec_lines.append(f'【{no}】 {strip_spec_marks(s["src"])}')
        trg_spec_lines.append(f'【{no}】 {strip_spec_marks(s["trg"])}')
    src_spec = '\n'.join(src_spec_lines)
    trg_spec = '\n'.join(trg_spec_lines)

    # 3. 权利要求：保留权项标记，按权项号聚合 segId
    claims_map = {}
    abstract_ids, drawing_ids = [], []
    cur = None
    tail_sec = None
    src_claim_lines, trg_claim_lines = [], []
    _END_RE = re.compile(r'【\s*書類名\s*】\s*(要約書|図面)|^\s*(?:要約書?|図面|说明书摘要|摘要|附图|说明书附图)\s*$')
    for s in claim_segs:
        _fl = first_line(s.get('src', ''))
        _ft = first_line(s.get('trg', ''))
        _m = _END_RE.search(_fl) or _END_RE.search(_ft)
        if _m and claim_no_of(s) is None:
            cur = None
            _tok = _m.group(0)
            tail_sec = 'drawings' if ('図' in _tok or '图' in _tok) else 'abstract'
        if tail_sec is None:
            cn = claim_no_of(s)
            if cn is not None:
                cur = cn
            if cur is not None:
                claims_map.setdefault(cur, []).append(s['id'])
            src_claim_lines.append(str(s['src']).strip())
            trg_claim_lines.append(str(s['trg']).strip())
        elif tail_sec == 'drawings':
            drawing_ids.append(s['id'])
        else:
            abstract_ids.append(s['id'])
    src_claims = '\n'.join(l for l in src_claim_lines if l)
    trg_claims = '\n'.join(l for l in trg_claim_lines if l)
    # 用 claim_mark 复核权项号集合（与下游 load_units 同口径）
    try:
        src_claim_nos = sorted(claim_mark.split_claims(src_claims).keys())
    except Exception:
        src_claim_nos = sorted(claims_map.keys())
    if not src_claim_nos:
        src_claim_nos = sorted(claims_map.keys())

    # 4. 合并全文（保留权利要求书标题行，供 build_review_data 内部 split_spec_claims）
    title_line = first_line(claim_segs[0]['src']) if claim_segs else ''
    if not title_line and claim_segs:
        title_line = first_line(claim_segs[0]['trg'])
    src_full = src_spec + ('\n' + title_line + '\n' + src_claims if claim_segs else '')
    trg_full = trg_spec + ('\n' + title_line + '\n' + trg_claims if claim_segs else '')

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
        'abstract': abstract_ids,
        'drawings': drawing_ids,
        'segments': [
            {'id': s['id'], 'idx': s.get('idx', i),
             'scope': 'spec' if i < boundary else 'claims'}
            for i, s in enumerate(segs)
        ],
    }
    (work / 'aat_segment_map.json').write_text(
        json.dumps(seg_map, ensure_ascii=False, indent=1), encoding='utf-8')

    print(f'✓ AAT 句段适配：共 {len(segs)} 句段 → 说明书 {len(spec_segs)} 段 / 权利要求 {len(src_claim_nos)} 项')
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