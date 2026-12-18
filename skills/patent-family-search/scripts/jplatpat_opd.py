#!/usr/bin/env python3
"""
J-PlatPat OPD 审查文件下载命令行入口


包装 Node.js + Playwright 脚本，提供统一的命令行接口。
"""


import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path




SUPPORTED_COUNTRIES = {
    'JP': '日本',
    'US': 'アメリカ',
    'EP': 'EPO',
    'WO': 'WIPO',
    'CN': '中国',
    'KR': '韓国',
    'AU': 'オーストラリア',
    'CA': 'カナダ',
    'IN': 'インド',
    'NZ': 'ニュージーランド',
    'TW': '台湾',
    'IL': 'イスラエル',
}




def find_node_script():
    """定位本 skill 中的 download_opd_docs.js 脚本。"""
    script_dir = Path(__file__).resolve().parent
    candidate = script_dir / 'download_opd_docs.js'
    if candidate.exists():
        return str(candidate)


    # 备选：从 skill 根目录查找
    skill_root = script_dir.parent
    candidate2 = skill_root / 'scripts' / 'download_opd_docs.js'
    if candidate2.exists():
        return str(candidate2)


    raise FileNotFoundError('Cannot find download_opd_docs.js in skill directory')




def _home():
    """跨平台获取用户主目录。"""
    return Path(os.path.expanduser('~'))




def _managed_node_root():
    """返回 managed Node.js 根目录（跨平台）。优先级：环境变量 > 默认路径。"""
    # 支持通过环境变量覆盖
    env_root = os.environ.get('WORKBUDDY_NODE_ROOT', '')
    if env_root:
        return Path(env_root)
    return _home() / '.workbuddy' / 'binaries' / 'node'




def find_node_binary():
    """定位 Node.js 可执行文件（跨平台）。"""
    is_win = platform.system() == 'Windows'
    node_name = 'node.exe' if is_win else 'node'


    # 优先使用 managed Node.js
    managed_root = _managed_node_root()
    versions_dir = managed_root / 'versions'
    if versions_dir.exists():
        for ver_dir in sorted(versions_dir.iterdir(), reverse=True):
            if not ver_dir.is_dir():
                continue
            candidate = ver_dir / 'bin' / node_name
            if candidate.exists():
                return str(candidate)
    # Fallback: 系统 PATH 中的 node
    system_node = shutil.which('node')
    if system_node:
        return system_node
    return 'node'




def find_node_modules():
    """定位 node_modules 目录（跨平台）。"""
    # 1. 优先相对路径：脚本所在 skill 目录的 node_modules
    script_dir = Path(__file__).resolve().parent
    for candidate_base in [script_dir, script_dir.parent]:
        nm = candidate_base / 'node_modules'
        if nm.exists():
            return str(nm)


    # 2. managed workspace
    managed_ws = _managed_node_root() / 'workspace' / 'node_modules'
    if managed_ws.exists():
        return str(managed_ws)


    return None




def normalize_number(country, number):
    """去除用户可能输入的国别代码前缀，以及末尾的文献种类代码（A/A1/B/B2等）。


    OPD 只接受纯数字号码，因此需要：
    1. 去掉国别前缀（CN、US、JP、EP 等）
    2. 去掉末尾的文献种类代码（A、A1、B、B2 等）
    3. 去掉号码中的逗号、连字符、空格、斜杠
    """
    number = number.strip().upper()
    prefixes = [country, f'{country}.', f'{country}-', f'{country}/']
    for prefix in prefixes:
        if number.startswith(prefix):
            number = number[len(prefix):]
            break
    # 去掉常见的分隔符
    number = number.replace(',', '').replace(' ', '').replace('-', '').replace('/', '')
    # 去掉末尾的文献种类代码（A、A1、B、B2 等，最多两位字母数字）
    number = re.sub(r'[A-Z]\d?$', '', number)
    return number




_FAIL_MSG = '情報が取得できませんでした'


def unavailable_families(output_dir, families):
    """照会画面で書類一覧が「情報が取得できませんでした」になった対象国（OPD 側の一時的な取得失敗）。"""
    p = Path(output_dir) / 'document_list_expanded.txt'
    if not p.is_file():
        return []
    targets = {f.strip().upper() for f in (families or '').split(',') if f.strip()}
    text = p.read_text(encoding='utf-8', errors='replace')
    failed = []
    for block in re.split(r'\n(?=[A-Z]{2}\t[A-Z]{2}\.)', text)[1:]:
        cc = block[:2]
        if targets and cc not in targets:
            continue
        if _FAIL_MSG in block and not re.search(r'^\t\d{4}-\d{2}-\d{2}\t', block, re.M) and cc not in failed:
            failed.append(cc)
    return failed


def mark_unavailable(output_dir, failed):
    p = Path(output_dir) / 'download_report.json'
    try:
        import json
        data = json.loads(p.read_text(encoding='utf-8'))
        data['unavailableFamilies'] = failed
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    except (OSError, ValueError) as e:
        print('WARNING: could not mark unavailable families:', e)


def main():
    parser = argparse.ArgumentParser(
        description='Download patent examination documents from J-PlatPat OPD'
    )
    parser.add_argument('--country', required=True, choices=list(SUPPORTED_COUNTRIES.keys()),
                        help='Target country/region code supported by J-PlatPat OPD')
    parser.add_argument('--number', required=True,
                        help='Publication or application number (with or without country prefix)')
    parser.add_argument('--output', required=True,
                        help='Output directory for downloaded files')
    parser.add_argument('--kind', default='',
                        help='Document kind (e.g. A1, B2). Optional.')
    parser.add_argument('--max-docs', type=int, default=50,
                        help='Maximum number of documents to download per family (default: 50)')
    parser.add_argument('--families', default='',
                        help='Comma-separated family country codes to download (e.g. JP,US,EP). '
                             'If empty, only the query country specified by --country is downloaded. '
                             'All selected families are saved to the same --output directory.')
    parser.add_argument('--timeout', type=int, default=60000,
                        help='Page load timeout in milliseconds (default: 60000)')
    parser.add_argument('--max-retries', type=int, default=3,
                        help='Maximum retries for critical operations (default: 3)')
    parser.add_argument('--mode', choices=['simple', 'complex'], default='simple',
                        help='Output mode: simple (default) or complex (日文审查经过报告)')
    parser.add_argument('--oa-file', default='',
                        help='Path to CN office action file (.docx) for complex mode analysis')
    parser.add_argument('--dry-run', action='store_true',
                        help='Only search and list documents, do not download')
    parser.add_argument('--exclude-apps', default='',
                        help='逗号分隔的申请号：这些申请的书类不下载（用于「不含分案」）')
    parser.add_argument('--include-final', action='store_true',
                        help='Also download the final-disposition document '
                             '(拒絶査定/特許査定). Default: record only, do not download')
    parser.add_argument('--headless', type=lambda x: x.lower() == 'true', default=True,
                        help='Run browser in headless mode (default: true)')
    parser.add_argument('--profile-dir', default='',
                        help='Reuse a persistent Chromium profile dir. '
                             'J-PlatPat /p0000 cold-loads in 16~36s; a warm profile brings '
                             'it down to ~2~4s. Strongly recommended for repeated runs.')
    parser.add_argument('--include', default='',
                        help='Comma-separated regexes for documents that must be downloaded '
                             'even though the default skip rules exclude them '
                             '(e.g. "面接記録,応対記録,List of references cited,'
                             'First notice of examination opinion").')
    args = parser.parse_args()


    country = args.country.upper()
    number = normalize_number(country, args.number)
    output_dir = Path(args.output).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)


    print(f'Target: {country} {number}')
    print(f'Output: {output_dir}')
    if args.dry_run:
        print('Mode: DRY-RUN (list documents only, no download)')


    script = find_node_script()
    node = find_node_binary()
    node_modules = find_node_modules()


    env = os.environ.copy()
    env['NODE_OPTIONS'] = ''  # 清除可能冲突的 NODE_OPTIONS
    if node_modules:
        env['NODE_PATH'] = node_modules


    cmd = [
        node,
        script,
        '--country', country,
        '--number', number,
        '--output', str(output_dir),
        '--max-docs', str(args.max_docs),
        '--timeout', str(args.timeout),
        '--max-retries', str(args.max_retries),
        '--headless', 'true' if args.headless else 'false',
    ]
    if args.families:
        cmd.extend(['--families', args.families])
    if getattr(args, 'exclude_apps', ''):
        cmd.extend(['--exclude-apps', args.exclude_apps])
    if args.kind:
        cmd.extend(['--kind', args.kind])
    if args.dry_run:
        cmd.append('--dry-run')
    if args.include_final:
        cmd.append('--include-final')
    if args.mode:
        cmd.extend(['--mode', args.mode])
    if args.profile_dir:
        cmd.extend(['--profile-dir', args.profile_dir])
    if args.include:
        cmd.extend(['--include', args.include])


    print('Running:', ' '.join(cmd))
    result = subprocess.run(cmd, env=env)

    # OPD は同族ごとの書類一覧を個別に取りに行き、一時的に「情報が取得できませんでした」になることがある
    # （bb388d：EP だけ取得失敗、数分後の再照会では 42 件取得）。照会のみのときは一度だけ照会し直す。
    if result.returncode == 0:
        failed = unavailable_families(output_dir, args.families)
        if failed and args.dry_run:
            print('OPD document list unavailable for', ','.join(failed), '- retrying once')
            import time
            time.sleep(5)
            result = subprocess.run(cmd, env=env)
            failed = unavailable_families(output_dir, args.families) if result.returncode == 0 else failed
        if failed and result.returncode == 0:
            print('OPD document list still unavailable for', ','.join(failed))
            mark_unavailable(output_dir, failed)


    if result.returncode != 0:
        sys.exit(result.returncode)


    # === 复杂模式：下载完成后运行分析脚本 ===
    if args.mode == 'complex' and not args.dry_run:
        print('')
        print('=' * 60)
        print('Complex mode: Running family examination analysis...')
        print('=' * 60)
        analysis_script = Path(__file__).resolve().parent / 'generate_family_analysis.py'
        if not analysis_script.exists():
            print(f'ERROR: Analysis script not found at {analysis_script}')
            sys.exit(1)


        analysis_cmd = [
            sys.executable,
            str(analysis_script),
            '--report', str(output_dir / 'download_report.json'),
            '--output', str(output_dir),
        ]
        if args.oa_file:
            analysis_cmd.extend(['--oa-file', args.oa_file])


        print('Running:', ' '.join(analysis_cmd))
        analysis_result = subprocess.run(analysis_cmd, env=os.environ.copy())
        if analysis_result.returncode != 0:
            print('WARNING: Family analysis failed with error code', analysis_result.returncode)
        else:
            print('Family examination analysis completed.')


    sys.exit(result.returncode)




if __name__ == '__main__':
    main()


