#!/usr/bin/env python3
"""
build_family_map.py — 生成 family_map.json（同族映射），供 ref_match.py 判定用。

【用途】
一次 OPD 照会即可取得某文献的全ファミリー一覧。对 CN OA 的每篇引例各跑一次，
把互相构成同族的文献合并成 group，输出 family_map.json：

  {
    "version": 1,
    "updated": "2026-09-10",
    "groups": [
      {"id": "G001", "source": "OPD",
       "members": ["US8382008B1", "US20170066003A1", "US8177142B2", "US7641130B2"]}
    ]
  }

之后 generate_family_analysis.py 会据此把「番号不同但同一ファミリー」的引例
正确写成「今回の引例Xに対応する文献（Y）が引用されて、」。

【用法】
  # 1) 自动：对每个引例跑 OPD dry-run（每个号码约 3〜10 分钟，注意限速，一次一个实例）
  python3 scripts/build_family_map.py \
    --refs US8382008B1,CN209096030U,CN113412163A \
    --output ./OPD_download

  # 2) 手动补录（OPD 无数据时）：G1 组的成员直接列出
  python3 scripts/build_family_map.py \
    --manual "G1:US8382008B1,US20170066003A1" \
    --manual "G2:CN113412163A,JP7086506B2" \
    --output ./OPD_download

  # 3) 追加：对已有 family_map.json 补充
  python3 scripts/build_family_map.py --refs US8177142B2 --output ./OPD_download --append

【注意】
- J-PlatPat OPD 有反爬限制：同一时刻只跑一个实例，号码间已内置间隔。
- OPD 脚本在逻辑跑完后浏览器关闭会挂起，本脚本用超时机制处理，结果文件已落盘不受影响。
"""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

# OPD ファミリー一覧 表行： CC \t CC.appnum.kind \t yyyy-mm-dd \t CC.pubnum.kind
FAMILY_ROW_RE = re.compile(
    r'^([A-Z]{2})\t'
    r'([A-Z]{2}\.[A-Z0-9]+(?:\.[A-Z0-9]+)?)\t'
    r'(\d{4}-\d{2}-\d{2})\t'
    r'([A-Z]{2}\.[A-Z0-9]+(?:\.[A-Z0-9]+)?)'
)
# 次行可能是登録番号： \t CC.regnum.kind
REG_ROW_RE = re.compile(r'^\t([A-Z]{2}\.[A-Z0-9]+\.[A-Z0-9]+)\s*$')


def _flat(dotted):
    """'US.20170066003.A1' → 'US20170066003A1'"""
    return dotted.replace('.', '').upper()


def parse_family_from_expanded(path):
    """从 document_list_expanded.txt 抽取同族成员号（申请号＋公开号＋登録号）。"""
    members = set()
    lines = Path(path).read_text(encoding='utf-8', errors='ignore').splitlines()
    for i, line in enumerate(lines):
        m = FAMILY_ROW_RE.match(line)
        if not m:
            continue
        members.add(_flat(m.group(2)))   # 出願番号
        members.add(_flat(m.group(4)))   # 公開番号
        # 紧跟的登録番号行
        if i + 1 < len(lines):
            r = REG_ROW_RE.match(lines[i + 1])
            if r:
                members.add(_flat(r.group(1)))
    return members


def opd_query(country, number, work_dir, timeout, python_exe, script_dir):
    """对单个文献跑 OPD dry-run，返回其同族成员集合（失败返回 None）。"""
    out_dir = Path(work_dir) / f'{country}_{number}'
    if out_dir.exists():
        expanded = out_dir / 'document_list_expanded.txt'
        if expanded.exists():
            print(f'    [cache] 复用已有结果：{out_dir}')
            return parse_family_from_expanded(expanded)

    cmd = [python_exe, str(Path(script_dir) / 'jplatpat_opd.py'),
           '--country', country, '--number', number,
           '--output', str(out_dir), '--dry-run']
    print(f'    [OPD] {" ".join(cmd)}')
    try:
        subprocess.run(cmd, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        # OPD 脚本收尾时浏览器关闭会挂起，此时结果文件通常已写好
        print('    [warn] OPD 进程超时被终止（结果文件应已落盘，继续解析）')

    expanded = out_dir / 'document_list_expanded.txt'
    if not expanded.exists():
        print(f'    [fail] 未生成 document_list_expanded.txt：{out_dir}')
        return None
    return parse_family_from_expanded(expanded)


def main():
    ap = argparse.ArgumentParser(description='生成 family_map.json（同族映射）')
    ap.add_argument('--refs', default='',
                    help='逗号分隔的文献号，如 US8382008B1,CN113412163A')
    ap.add_argument('--refs-file', default='',
                    help='每行一个文献号的文件')
    ap.add_argument('--manual', action='append', default=[],
                    help='手动指定组："G1:US8382008B1,US20170066003A1"，可重复')
    ap.add_argument('--output', required=True,
                    help='输出目录（family_map.json 写在该目录下）')
    ap.add_argument('--work-dir', default='',
                    help='OPD 中间结果目录（默认 <output>/_family_map_work）')
    ap.add_argument('--append', action='store_true',
                    help='追加到已有 family_map.json（默认覆盖）')
    ap.add_argument('--timeout', type=int, default=900,
                    help='单个 OPD 查询超时秒数（默认 900）')
    ap.add_argument('--python', default=sys.executable,
                    help='用于调用 jplatpat_opd.py 的 Python 解释器')
    args = ap.parse_args()

    script_dir = Path(__file__).resolve().parent
    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(args.work_dir) if args.work_dir else output_dir / '_family_map_work'
    map_path = output_dir / 'family_map.json'

    sys.path.insert(0, str(script_dir))
    try:
        import ref_match
    except ImportError:
        sys.exit('ERROR: 找不到 ref_match.py（应与本脚本同目录）')

    # ---- 载入已有映射（追加模式） ----
    groups = []
    if args.append and map_path.exists():
        try:
            old = json.loads(map_path.read_text(encoding='utf-8'))
            groups = list(old.get('groups', []))
            print(f'追加模式：已载入 {len(groups)} 个既有 group')
        except Exception as e:
            print(f'WARNING: 既有 family_map.json 解析失败，忽略：{e}')

    # ---- 手动指定的组 ----
    for spec in args.manual:
        if ':' not in spec:
            print(f'WARNING: --manual 格式应为 "ID:ref1,ref2"...，跳过：{spec}')
            continue
        gid, refs = spec.split(':', 1)
        members = [r.strip() for r in refs.split(',') if r.strip()]
        if members:
            groups.append({'id': gid.strip(), 'source': 'manual',
                           'members': members})
            print(f'手动 group {gid.strip()}: {members}')

    # ---- 待查询的文献号 ----
    refs = []
    if args.refs_file and Path(args.refs_file).exists():
        refs += [l.strip() for l in Path(args.refs_file).read_text(
            encoding='utf-8').splitlines() if l.strip()]
    if args.refs:
        refs += [r.strip() for r in args.refs.split(',') if r.strip()]

    # 去重 & 跳过已在映射中的号
    known = set()
    for g in groups:
        for m in g['members']:
            known.add(ref_match.family_key(m))
    todo, seen = [], set()
    for r in refs:
        key = ref_match.family_key(r)
        if not key or key in seen or key in known:
            continue
        seen.add(key)
        todo.append(r)

    print(f'待查询文献：{len(todo)} 件' + (f'（已跳过映射内 {len(known)} 件）'
                                      if known else ''))
    if not ref_match:
        sys.exit('ERROR: ref_match 未就绪')

    # ---- 逐个 OPD 查询，做并查集合并（节点＝family_key，带国别防撞号） ----
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # 既有 group 先建集合
    for g in groups:
        keys = [ref_match.family_key(m) for m in g['members']]
        keys = [k for k in keys if k]
        for i in range(1, len(keys)):
            union(keys[0], keys[i])

    for i, ref in enumerate(todo):
        country, body = ref_match.normalize_ref(ref)
        if not country:
            print(f'  [skip] 无法识别国别：{ref}')
            continue
        print(f'  ({i + 1}/{len(todo)}) {country} {body}  （{ref}）')
        members = opd_query(country, body, work_dir, args.timeout,
                            args.python, script_dir)
        if not members:
            print(f'    [warn] OPD 无同族数据，请用 --manual 手动补录')
            continue
        keys = [ref_match.family_key(m) for m in members]
        keys = [k for k in keys if k]
        print(f'    同族 {len(set(keys))} 件：{sorted(set(keys))[:10]}'
              + (' …' if len(set(keys)) > 10 else ''))
        for j in range(1, len(keys)):
            union(keys[0], keys[j])
        if i < len(todo) - 1:
            time.sleep(3)  # 反爬：号码间隔 ≥3 秒

    # ---- 汇总 groups ----
    buckets = {}
    for node in list(parent):
        buckets.setdefault(find(node), []).append(node)

    # 既有 group 的编号尽量保留
    id_by_key = {}
    for g in groups:
        for m in g['members']:
            id_by_key[ref_match.family_key(m)] = g['id']
    merged, used_ids = [], set()
    for root, nodes in buckets.items():
        if len(nodes) < 2:
            continue  # 单件不成组
        gid = None
        for n in nodes:
            if n in id_by_key:
                gid = id_by_key[n]
                break
        if not gid or gid in used_ids:
            k = 1
            while f'G{k:03d}' in used_ids:
                k += 1
            gid = f'G{k:03d}'
        used_ids.add(gid)
        # 节点 'US:8382008' → 人类可读成员号 'US8382008'
        members = sorted({n.replace(':', '') for n in nodes})
        merged.append({'id': gid, 'source': 'OPD', 'members': members})

    # 保留未被本次查询触及的既有 group（append 模式防丢失）
    covered = set()
    for g in merged:
        for m in g['members']:
            covered.add(ref_match.family_key(m))
    for g in groups:
        if g['id'] in used_ids:
            continue  # 其 id 已被合并后的 group 沿用
        keys = {ref_match.family_key(m) for m in g['members']}
        if keys & covered:
            continue  # 成员已被并入其他 group
        merged.append(g)

    merged.sort(key=lambda g: g['id'])
    data = {
        'version': 1,
        'updated': time.strftime('%Y-%m-%d'),
        'groups': merged,
    }
    map_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding='utf-8')
    print(f'\nfamily_map.json 已写入：{map_path}')
    print(f'  {len(merged)} groups / '
          f'{sum(len(g["members"]) for g in merged)} refs')
    for g in merged:
        print(f'  {g["id"]}: {g["members"]}')
    if not merged:
        print('  ⚠ 未形成任何同族 group：确认 OPD 是否有数据，或用 --manual 补录')
    return 0


if __name__ == '__main__':
    sys.exit(main())
