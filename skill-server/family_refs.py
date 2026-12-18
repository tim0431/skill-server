#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同族审查过程中的对比文件（引例）对应表 —— 网页层模块。

为什么放在 /opt/skill-server/ 而不是 skill 里
--------------------------------------------
本模块**只服务网页层**，不是 skill 的功能。`server.py` 的 `/api/skills` 会把
`skills/` 下的 skill **整包对外分发**，把网页层逻辑塞进去会污染分发包。
故与 `family_tasks.py` / `family_resolve.py` 同居 `/opt/skill-server/`，
以 importlib 只读复用 skill 的解析器（不复制实现，避免两套解析器漂移）。

数据流向
--------
    CN OA（docx / pdf）
        └─ extract_cn_refs() ────────────→ 引例 [{id:'D1', number:'CN101577262A'}]

    OPD 下载的 JP 拒絶理由通知書（可多份）
        └─ parse_refusal_notice() ───────→ 引用文献 [{no:1, text:'特開昭63-240056号公報', nums:['1988240056']}]

    智慧芽 P014（按引例 / 引用文献号逐个查）
        └─ build_family_map() ───────────→ family_map（并查集合并出的同族 group）

    ref_match.classify()
        └─ classify_pairs() ─────────────→ 同一文献 / 同一ファミリー / 別の文献 / 要人工核验

保密约束（与 proofread 同口径，**不可放宽**）
--------------------------------------------
1. 上传的 CN OA **只用于当场解析，读完立即删除**，不留在任务目录、不进 state.json。
2. 产出物只含**公开书目号**（文献号 / 国别 / 判定依据文本），不含案卷正文。
   —— 引例本身是审查员写在通知书上的公开信息，不含本案技术内容。
3. 解析不出、查询失败，一律降级为 ref_match 的 `'unknown'` 并写明原因；
   **不许猜、不许拿相似的号顶替**。

为什么同族映射走智慧芽 P014 而不走 OPD
--------------------------------------
`build_family_map.py` 的 OPD 路径对**每个引例**跑一次 OPD dry-run，实测一个号
3~10 分钟且有反爬限流；网页任务硬超时 20 分钟，引例通常 2~5 篇，必然跑不完。
P014 一次 0.05 元、秒级返回，且已有 `family_resolve.py` 在同一条链路上用着。
"""

import json
import os
import re
import sys
import unicodedata
from pathlib import Path

# ── 常量 ────────────────────────────────────────────────────────────────────
#: 智慧芽 P014 同族。**必须是 GET**（POST 实测 405，见 fetch_family_members 注释）。
API_FAMILY_URL = 'https://connect.zhihuiya.com/basic-patent-data/patent-family'

#: OPD 产物文件名：{国別}_{YYYYMMDD}_{文件名}.pdf
DOC_NAME_RE = re.compile(r'^([A-Z]{2})_(\d{8})_(.+?)\.pdf$', re.I)

#: 哪些文书里会出现「引用文献」（JP 拒絶理由通知書；US/EP 的名称见 KEY_DOC_PATTERNS）
JP_NOTICE_HINT = re.compile(r'拒絶理由|拒絶理由通知書|Notice of Reasons for Refusal', re.I)

#: 明确**不含**「請求項ごとの引用関係」的 JP 文书 —— 直接跳过，省一次 PDF 解析。
#: 注意：这是白名单式排除，不是白名单式收录。名字没见过的仍会去试解析，
#: 有引用文献才收（见 extract_foreign_cited 的注释）。
JP_SKIP_HINT = re.compile(r'意見書|手続補正書|補正書|特許査定|拒絶査定|審判請求書|'
                          r'出願審査請求書|登録査定|Amend|Argument|Written Opinion of',
                          re.I)

#: 日文文献名 → 国别。**只认实测过的写法**，认不出就留空（不猜）。
#: 实测（2026-09-29）：P014 对 `JP1988240056A`/`JP2013118336A`/`US20100165582A1` 有效；
#: `WO2022100580A` **无效**（WO 的 pn 形态未确认），故 WO 不做 P014，标为未取到。
TEXT_PREFIX_COUNTRY = (
    ('国際公開', 'WO'),
    ('欧州特許出願公開', 'EP'),
    ('欧州特許', 'EP'),
    ('米国特許出願公開', 'US'),
    ('米国特許', 'US'),
    ('中国特許出願公開', 'CN'),
    ('中国特許', 'CN'),
    ('特開', 'JP'),
    ('特表', 'JP'),
    ('特許', 'JP'),
    ('実開', 'JP'),
)

#: 国别 → 可查号要补的种类码候选（按优先级）。
#: ⚠ 实测（2026-09-29）：P014 **必须给完整 pn（含文献种类码）**，
#:   裸号一律返回空 —— `CN101577262` 空 / `CN101577262A` 命中；
#:   `WO2022100580` 空 / `WO2022100580A1` 命中。
#:   故这里**不放 '' 兜底**：多试一次空号只是白花一次调用费。
KIND_CANDIDATES = {
    'JP': ('A', 'B2', 'B1'),
    'US': ('A1', 'B2', 'B1'),
    'CN': ('A', 'B', 'U'),
    'EP': ('A1', 'A2', 'B1'),
    'KR': ('A', 'B1'),
    'WO': ('A1', 'A2'),
}

#: P014 明确不适合查询的国别。当前为空 —— WO 一度被误判为不支持，
#: 实为当时漏了 `A1` 后缀（见上）。
P014_UNSUPPORTED = set()


def _log(msg, sink=None):
    if sink is not None:
        try:
            sink(msg)
        except Exception:
            pass


# ── skill 解析器装载（只读复用，不复制实现）─────────────────────────────────
class SkillParsers(object):
    """按需装载 patent-family-search skill 里的解析器。

    装载失败时各项为 None，调用方须自行降级（本模块全部调用点都有回落）。
    """

    def __init__(self, skill_dir):
        self.skill_dir = Path(skill_dir)
        self.scripts = self.skill_dir / 'scripts'
        self.ref_match = None
        self.build_family_report = None
        self.generate_family_analysis = None
        self.patsnap_fallback = None
        self.errors = []
        for attr, fname in (('ref_match', 'ref_match.py'),
                            ('build_family_report', 'build_family_report.py'),
                            ('generate_family_analysis', 'generate_family_analysis.py'),
                            ('patsnap_fallback', 'patsnap_fallback.py')):
            mod = self._load(fname)
            if mod is None:
                self.errors.append(fname)
            setattr(self, attr, mod)

    def _load(self, fname):
        path = self.scripts / fname
        if not path.is_file():
            return None
        try:
            import importlib.util
            name = 'pfskill_' + fname[:-3]
            spec = importlib.util.spec_from_file_location(name, str(path))
            mod = importlib.util.module_from_spec(spec)
            if str(self.scripts) not in sys.path:
                sys.path.insert(0, str(self.scripts))
            spec.loader.exec_module(mod)
            return mod
        except SystemExit:
            # patsnap_fallback 缺 requests 时会 sys.exit，绝不能带走服务进程
            return None
        except Exception:
            return None


# ── 文本抽取 ────────────────────────────────────────────────────────────────
def read_text_from_docx(path):
    """docx → 纯文本。python-docx 优先；缺依赖时用 zipfile + 正则兜底。

    兜底路径不是"简化版"：`word/document.xml` 里 `<w:t>` 就是正文文本节点，
    表格单元格（`<w:tc>`）也在同一文档流里，故引例表也能取到。
    """
    try:
        from docx import Document
        doc = Document(str(path))
        parts = [p.text for p in doc.paragraphs]
        for tb in doc.tables:
            for row in tb.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        return '\n'.join(parts)
    except Exception:
        pass
    try:
        import zipfile
        with zipfile.ZipFile(str(path)) as z:
            xml = z.read('word/document.xml').decode('utf-8', errors='ignore')
        xml = re.sub(r'</w:p\s*>', '\n', xml)
        xml = re.sub(r'<w:tab\s*/>', '\t', xml)
        return re.sub(r'<[^>]+>', '', xml)
    except Exception:
        return ''


def read_text_from_pdf(path, max_pages=None):
    """PDF → 文本。复用 skill 的 RKSJ 文字化け修复。"""
    try:
        import pypdf
    except ImportError:
        return ''
    try:
        r = pypdf.PdfReader(str(path))
        pages = r.pages if max_pages is None else list(r.pages)[:max_pages]
        t = '\n'.join((p.extract_text() or '') for p in pages)
    except Exception:
        return ''
    return _fix_sjis(t)


def _fix_sjis(t):
    """JP 庁 PDF 的 CMap 文字化け修复（与 skill 内实现等价，仅在缺模块时启用）。"""
    if not t:
        return t
    try:
        cand = t.encode('latin-1', errors='ignore').decode('cp932', errors='ignore')
    except Exception:
        return t
    def kana(s):
        return sum(1 for c in s if '\u3040' <= c <= '\u30ff')
    return cand if kana(cand) > kana(t) else t


def read_text(path):
    p = Path(path)
    if p.suffix.lower() == '.docx':
        return read_text_from_docx(p)
    if p.suffix.lower() == '.pdf':
        return read_text_from_pdf(p)
    try:
        return p.read_text(encoding='utf-8', errors='ignore')
    except Exception:
        return ''


# ── CN 引例抽取 ─────────────────────────────────────────────────────────────
def extract_cn_refs(oa_path, parsers):
    """CN OA（docx / pdf）→ 引例信息。

    返回：{ok, source, cited_refs, non_patent, rejected_claims, rejection_grounds, reason}

    `cited_refs` 每项 `{id, number, country, source}`（source: table=首页引例表 / body=正文引用）。
    `non_patent` 是识别到但**不是专利文献**的条目（论文/教科书等）—— 必须一并报出来，
    否则用户会以为"这篇引例被漏掉了"。

    ⚠ 抽取器优先用 `patent-cited-docs-patsnap` 的 `identify_cited_docs()`：
    它同时吃「首页引例表」与「正文（公开号）」两种写法，正对 CNIPA 通知书的实际版式。
    skill 自带 `generate_family_analysis._extract_cited_refs()` 只认**冒号**
    （`对比文件1：CN…`），而 CNIPA 实际写的是**全角括号**（`对比文件 1（CN101577262A）`），
    故它在这份真实通知书上抽不到东西（2026-09-29 实测），只作末级兜底。
    """
    p = Path(oa_path)
    out = {'ok': False, 'source': p.name if p.is_file() else '',
           'cited_refs': [], 'non_patent': [],
           'rejected_claims': '', 'rejection_grounds': '', 'reason': ''}
    if not p.is_file():
        out['reason'] = '未提供 CN OA 文件'
        return out

    text = read_text(p)
    if not text.strip():
        out['reason'] = ('CN OA 取不到文字（可能为扫描件且无文字层）'
                         '—— 请改传可选中文字的 PDF / docx')
        return out

    gfa = getattr(parsers, 'generate_family_analysis', None)
    if gfa is not None:
        try:
            out['rejected_claims'] = gfa._extract_rejected_claims(text)
            out['rejection_grounds'] = gfa._extract_rejection_grounds(text)
        except Exception:
            pass

    cited, non_patent, extractor = None, [], ''
    ident = load_cited_identifier(oa_path)
    if ident is not None:
        try:
            cited, non_patent = ident.identify_cited_docs(text)
            extractor = 'patent-cited-docs-patsnap.identify_cited_docs'
        except Exception:
            cited = None

    if cited:
        out['cited_refs'] = [{'id': c['label'], 'number': c['pn'],
                              'country': c['pn'][:2].upper(),
                              'source': c.get('source', '')} for c in cited]
        # 非专利文献里可能藏着**漏了种类码的专利号**（CNIPA 常写「WO2016/189314」不带 A1）。
        # 这类补一个种类码就能查 P014，故升格为引例并在 source 里标明是推断的。
        promoted, still = [], []
        for np in non_patent:
            hit = re.search(r'([A-Z]{2}\d{5,})([A-Z]\d{0,2})?\b', np.get('desc') or '')
            if hit and hit.group(1)[:2] in KIND_CANDIDATES:
                promoted.append({'id': np['label'], 'number': hit.group(1) + (hit.group(2) or ''),
                                 'country': hit.group(1)[:2],
                                 'source': 'table/非专利文献行内推断'})
            else:
                still.append(np)
        out['cited_refs'] += promoted
        out['non_patent'] = still
        out['extractor'] = extractor
        if not out['cited_refs']:
            out['reason'] = ('引例表中只有非专利文献（%d 条），未识别到专利号'
                             % len(still))
            return out
        out['ok'] = True
        return out

    gfa = getattr(parsers, 'generate_family_analysis', None)
    tried = []
    if gfa is not None:
        try:
            fb = gfa._extract_cited_refs(text)
            tried.append(fb)
            out['rejected_claims'] = gfa._extract_rejected_claims(text)
            out['rejection_grounds'] = gfa._extract_rejection_grounds(text)
        except Exception:
            pass
    fb = _extract_cited_refs_fallback(text)
    tried.append(fb)
    for cand in tried:
        if cand:
            out['ok'] = True
            out['cited_refs'] = cand
            out['extractor'] = 'skill 自带抽取器（兜底：只认冒号写法）'
            return out

    out['non_patent'] = non_patent
    out['reason'] = ('未识别出引例：通知书里的引例表可能为图片，或版式超出已知的两种写法'
                     '（首页「引用下列对比文件」表 / 正文「对比文件N（公开号）」）。'
                     '请核对原件后再试')
    return out


#: 引例识别器的候选位置（skill 整包在服务器上，也允许本机开发路径）
CITED_IDENTIFIER_DIRS = (
    os.environ.get('FAMILY_REFS_CITED_SKILL_DIR', ''),
    '/opt/skill-server/skills/patent-cited-docs-patsnap',
)
_CITED_MOD = {}


def load_cited_identifier(oa_path=''):
    """装载 patent-cited-docs-patsnap 的引例识别器（只读复用，不复制实现）。

    装载失败返回 None —— 调用方回落到 skill 自带的抽取器。
    该模块顶层只有常量与函数定义，import 无副作用（2026-09-29 已核）。
    """
    if 'mod' in _CITED_MOD:
        return _CITED_MOD['mod']
    cands = [d for d in CITED_IDENTIFIER_DIRS if d]
    cands.append(str(Path.home() / '.workbuddy/skills/patent-cited-docs-patsnap'))
    mod = None
    for d in cands:
        f = Path(d) / 'scripts' / 'oa_cited_download.py'
        if not f.is_file():
            continue
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location('cited_ids', str(f))
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            if hasattr(m, 'identify_cited_docs'):
                mod = m
                break
        except Exception:
            continue
    _CITED_MOD['mod'] = mod
    return mod


def _extract_cited_refs_fallback(text):
    """skill 全都装载不上时的最后兜底（与 generate_family_analysis 的三条正则等价）。

    只认冒号写法，故在 CNIPA 实版式（全角括号）上会抽不到 —— 这是**已知的弱兜底**，
    存在只为「skill 目录整个缺失」这一种情形下不至于给空白结果。
    """
    pats = [r'对比文件\s*(\d+)[：:]\s*([A-Z]{2}\s*[\d/\-A-Z]+)',
            r'引例\s*(\d+)[：:]\s*([A-Z]{2}\s*[\d/\-A-Z]+)',
            r'\b(D\d+)[：:\s]+([A-Z]{2}\s*[\d/\-A-Z]+)']
    refs = []
    for pat in pats:
        for m in re.findall(pat, text, re.I):
            rid, num = m[0].strip(), m[1].strip()
            if not any(r['number'] == num for r in refs):
                refs.append({'id': rid, 'number': num,
                             'country': num[:2].upper(),
                             'source': 'fallback'})
    return refs


# ── 外国审查文书的引用文献抽取 ──────────────────────────────────────────────
def extract_foreign_cited(docs_dir, parsers):
    """扫描下载目录，解析各国「拒絶理由通知書」的引用文献。

    返回 `(out, diag)`：
      out  = {CC: [{file, date, notice}]}，notice 为 parse_refusal_notice 的结果；
      diag = {unreadable:[...], no_refs:[...]} —— 「取不到」与「原文为空」必须分开报，
             否则会把"读取失败"误读成"该案没有引用文献"。

    **同一国多份通知书全部保留**（v2.2.8 的教训：一次審査＋中間処理各有一份，
    只留最后一份会丢掉第 1 回的引用文献）。
    """
    out, diag = {}, {'unreadable': [], 'no_refs': []}
    bfr = getattr(parsers, 'build_family_report', None)
    d = Path(docs_dir)
    if bfr is None or not d.is_dir():
        return out, diag
    for f in sorted(d.glob('*.pdf')):
        m = DOC_NAME_RE.match(f.name)
        if not m:
            continue
        cc, date, stem = m.group(1).upper(), m.group(2), m.group(3)
        if cc != 'JP':
            # US / EP 的引用文献在文书正文里（"References Cited" / "Documents cited"），
            # 但实测 OPD 下发的 US 文书是**纯扫描件**（三引擎 0 字符），故不解析、不假装。
            continue
        if JP_SKIP_HINT.search(stem):
            continue
        # ⚠ 不以文件名判「是不是通知书」：OPD 的 JP 文书名有日文/英文两套写法，
        #   按名字过滤会静默漏掉。改为**解析后看有没有抽出引用文献**——有才收，
        #   并把"读过但没有引用文献"的份数单独记在 diag 里。
        txt = read_text_from_pdf(f)
        if not txt.strip():
            diag['unreadable'].append(f.name)
            continue
        try:
            notice = bfr.parse_refusal_notice(txt)
        except Exception:
            diag['unreadable'].append(f.name)
            continue
        if not (notice.get('cited') or notice.get('claims')):
            diag['no_refs'].append(f.name)
            continue
        out.setdefault(cc, []).append({'file': f.name, 'date': date, 'notice': notice})
    for lst in out.values():
        lst.sort(key=lambda x: x['date'])
    return out, diag


# ── 文献号 → 可查询号 ───────────────────────────────────────────────────────
def guess_country(text, nums):
    """从日文文献名判定国别。认不出返回空串（不猜）。"""
    s = unicodedata.normalize('NFKC', text or '')
    for pref, cc in TEXT_PREFIX_COUNTRY:
        if pref in s:
            return cc
    if nums and len(nums[0]) >= 10 and nums[0][:4].isdigit():
        y = int(nums[0][:4])
        if 1970 <= y <= 2100:
            return ''          # 只说明是"西历形式的号"，不足以定国别
    return ''


def query_candidates(text, nums):
    """把「特開昭63-240056号公報 + ['1988240056']」变成 P014 可查的候选号列表。

    只有**实测验证过的形态**才进候选，其余一律不进 —— 宁可查不到（unknown），
    也不能拿形态相近的号去撞出一个错误的同族。
    """
    cc = guess_country(text, nums)
    if not cc or cc in P014_UNSUPPORTED:
        return cc, []
    body = (nums or [''])[0]
    if not body or not body.isdigit():
        return cc, []
    outs = []
    for kind in KIND_CANDIDATES.get(cc, ('',)):
        cand = '%s%s%s' % (cc, body, kind)
        if cand not in outs:
            outs.append(cand)
    return cc, outs


# ── 智慧芽 P014 同族映射 ────────────────────────────────────────────────────
def _key_files():
    """智慧芽密钥候选路径，按可信度排序。

    服务器上是 `/etc/ntd-skill-server/patsnap.json`（0600，与 family_resolve.py 一致）；
    **刻意不放 skill 目录** —— `/api/skills` 会对外分发 skill 整包，放进去会随分发包泄漏。
    后两项只为本机自测/开发用（与 skill 自己的 CONFIG_CANDIDATES 同源）。
    """
    env = os.environ.get('FAMILY_REFS_PATSNAP_KEY_FILE', '')
    home = Path.home()
    return [Path(env)] if env else [] + [
        Path('/etc/ntd-skill-server/patsnap.json'),
        Path('/opt/skill-server/.patsnap.json'),
        home / '.workbuddy/skills/patsnap-search/config.json',
        home / '.workbuddy/skills/patent-family-search/config.json',
    ]


def patsnap_client(parsers, key_file=None):
    """构造 P014 客户端。密钥缺失返回 (None, 原因)。"""
    pf = getattr(parsers, 'patsnap_fallback', None)
    if pf is None:
        return None, '无法加载智慧芽客户端（skill 脚本缺失）'
    cands = [Path(key_file)] if key_file else _key_files()
    for p in cands:
        try:
            if p.is_file():
                k = (json.loads(p.read_text(encoding='utf-8')).get('api_key') or '').strip()
                if k:
                    return pf.PatsnapClient(k), ''
        except Exception:
            continue
    return None, '未配置智慧芽 API Key'


def fetch_family_members(client, number):
    """P014 → [{country, doc_number, kind}]。失败返回 (None, 原因)。

    ⚠ skill 的 `PatsnapClient.family()` 用 **POST** 调 `/basic-patent-data/patent-family`，
    实测该端点只收 **GET**，POST 会 `405 Method Not Allowed`。
    这里直接发 GET，不依赖那个坏掉的方法（skill 侧问题另行上报）。
    """
    auth = ''
    try:
        auth = client.session.headers.get('Authorization') or ''
    except Exception:
        pass
    if not auth:
        return None, '客户端未持有 Authorization 头'
    headers = {'Authorization': auth, 'Content-Type': 'application/json'}
    params = {'patent_number': number}
    try:
        sess = getattr(client, 'session', None)
        if sess is not None and hasattr(sess, 'get'):
            r = sess.get(API_FAMILY_URL, headers=headers, params=params, timeout=60)
        else:
            import requests
            r = requests.get(API_FAMILY_URL, headers=headers, params=params, timeout=60)
        data = r.json()
    except Exception as e:                     # noqa: BLE001
        return None, '请求异常：%s' % e
    if not data.get('status'):
        return None, 'API错误 error_code=%s %s' % (data.get('error_code'),
                                                  data.get('error_msg') or '')
    rows = data.get('data') or []
    if not rows:
        return None, 'P014 无该号数据'
    fam = ((rows[0] or {}).get('patent_family') or {})
    members = fam.get('inpadoc_family') or fam.get('simple_family') or []
    out = []
    for m in members:
        c = (m.get('country') or '').upper()
        n = m.get('doc_number') or ''
        if c and n:
            out.append({'country': c, 'doc_number': n, 'kind': m.get('kind') or ''})
    return (out or None), ('' if out else 'P014 返回空同族')


def build_family_map(queries, client, ref_match, log=None):
    """对一组文献号逐个查 P014，用并查集合并成 family_map。

    `queries`: [{key, label, candidates:[可查号]}]，key 是**原始引用文本**（用于回填结果）。
    `ref_match`: skill 的 ref_match 模块（用于 family_key；为 None 则不做分组）。
    返回 {family_map, detail:{key: {tried, ok, members, reason}}}
    """
    detail, parent = {}, {}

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

    rm = ref_match

    for q in queries:
        key, label, cands = q['key'], q.get('label') or q['key'], q.get('candidates') or []
        rec = {'tried': [], 'ok': False, 'members': [], 'reason': ''}
        if not cands:
            rec['reason'] = '无可查号形态（国别未识别，或该形态未经实测）'
            detail[key] = rec
            continue
        for cand in cands:
            rec['tried'].append(cand)
            members, err = fetch_family_members(client, cand)
            if members:
                rec['ok'] = True
                rec['members'] = ['%s%s%s' % (m['country'], m['doc_number'], m['kind'])
                                  for m in members]
                rec['reason'] = 'P014 命中 %s' % cand
                if rm is not None:
                    keys = [rm.family_key(x) for x in rec['members']]
                    keys = [k for k in keys if k]
                    if keys:
                        # ⚠ 必须先 find() 一下把节点建出来。
                        #   P014 对「同族里只有它自己」的文献只返回 1 个成员，
                        #   此时 `range(1,1)` 是空循环，什么节点都不建 —— 该文献
                        #   于是"不在同族マップ上"，ref_match 会判成 unknown
                        #   「一方の同族のみ登記済み」，把本该是「別の文献」的结论顶掉。
                        #   （2026-09-29 实测：190937 的引3 就是这样丢掉 L3 的。）
                        find(keys[0])
                        for i in range(1, len(keys)):
                            union(keys[0], keys[i])
                break
            rec['reason'] = err or ''
            _log('  [P014] %s → %s：%s' % (cand, label, err), log)
        detail[key] = rec

    # 汇总 group。**单件 group 也要保留** —— 正是"两边都登记且分属不同 group"
    # 才让 ref_match 能判出 L3「別の文献」；丢掉单件会让结论退回 unknown。
    buckets = {}
    for node in list(parent):
        buckets.setdefault(find(node), []).append(node)

    groups = []
    for i, (root, nodes) in enumerate(sorted(buckets.items()), 1):
        groups.append({'id': 'G%03d' % i, 'source': 'P014',
                       'members': sorted({n.replace(':', '') for n in nodes})})
    fmap = {'version': 1, 'groups': groups}
    return {'family_map': fmap, 'detail': detail,
            'group_count': len(groups), 'ref_count': len(parent)}


def load_family_map_inline(data, ref_match):
    """把内存里的 family_map 直接喂给 ref_match（不落盘）。

    `ref_match.load_family_map` 只吃文件路径；为了**不把案卷相关中间产物落盘**，
    这里复刻它的 by_ref 构造（逻辑等价，见 ref_match.load_family_map）。
    """
    by_ref, groups = {}, {}
    for g in (data or {}).get('groups', []):
        gid = str(g.get('id') or '')
        groups[gid] = {'members': list(g.get('members') or []),
                       'source': g.get('source', '')}
        for m in (g.get('members') or []):
            k = ref_match.family_key(m)
            if k and not k.startswith('?:'):
                by_ref[k] = gid
    return {'by_ref': by_ref, 'groups': groups, 'source': 'inline'}


# ── 对应关系判定 ────────────────────────────────────────────────────────────
VERDICT_ORDER = {'same': 0, 'family': 1, 'different': 2, 'unknown': 3}
VERDICT_CN = {'same': '同一文献', 'family': '同一ファミリー',
              'different': '別の文献', 'unknown': '要人工核验'}


def classify_pairs(cn_refs, foreign, fmap, ref_match):
    """CN 引例 × 各国引用文献 的两两判定。

    对每个引用文献，用它的**多个候选形态**（日文名 / 西历号）分别判定，取最强结论；
    若各形态结论不一致，降级为 'unknown' 并写明"形态间结论不一致，须人工确认"。
    """
    rows = []
    for cc, notices in (foreign or {}).items():
        for nt in notices:
            for cited in (nt['notice'].get('cited') or []):
                label = '引%s' % cited.get('no')
                forms = []
                if cited.get('text'):
                    forms.append(cited['text'])
                for n in (cited.get('nums') or []):
                    forms.append(n)
                for cn in (cn_refs or []):
                    per = []
                    for form in forms:
                        try:
                            v = ref_match.classify(cn['number'], form, fmap)
                        except Exception as e:      # noqa: BLE001
                            v = {'verdict': 'unknown', 'level': '-',
                                 'reason': '判定异常：%s' % e}
                        per.append({'form': form, 'verdict': v.get('verdict'),
                                    'level': v.get('level'),
                                    'reason': v.get('reason') or ''})
                    best = min(per, key=lambda x: VERDICT_ORDER.get(x['verdict'], 9))
                    verdicts = {x['verdict'] for x in per}
                    row = {
                        'country': cc,
                        'notice_file': nt['file'],
                        'notice_date': nt['date'],
                        'foreign_label': label,
                        'foreign_text': cited.get('text') or '',
                        'foreign_nums': cited.get('nums') or [],
                        'cn_id': cn['id'],
                        'cn_number': cn['number'],
                        'verdict': best['verdict'],
                        'verdict_cn': VERDICT_CN.get(best['verdict'], best['verdict']),
                        'level': best['level'],
                        'reason': best['reason'],
                        'per_form': per,
                    }
                    if len(verdicts) > 1 and 'unknown' not in verdicts:
                        row['verdict'] = 'unknown'
                        row['verdict_cn'] = VERDICT_CN['unknown']
                        row['reason'] = ('同一文献的不同写法得出不一致结论（%s），'
                                         '以人工核对为准' % '／'.join(sorted(verdicts)))
                    rows.append(row)
    rows.sort(key=lambda r: (r['cn_id'], r['country'], r['notice_date'],
                             r['foreign_label']))
    return rows


def summarize(rows):
    """按 CN 引例汇总：每个引例对应哪些外国引用文献。"""
    by_cn = {}
    for r in rows:
        d = by_cn.setdefault(r['cn_id'], {'cn_id': r['cn_id'],
                                          'cn_number': r['cn_number'],
                                          'matches': []})
        d['matches'].append({
            'country': r['country'], 'label': r['foreign_label'],
            'text': r['foreign_text'], 'verdict': r['verdict'],
            'verdict_cn': r['verdict_cn'], 'reason': r['reason'],
        })
    return [by_cn[k] for k in sorted(by_cn)]


# ── 顶层入口 ────────────────────────────────────────────────────────────────
def build(docs_dir, oa_path, skill_dir, log=None):
    """产出「同族审查过程中的对比文件」数据块。

    任何一步失败都只降级、不抛异常 —— 引例对应表是**附加信息**，
    不能因为它出问题就让整次同族检索失败。
    """
    result = {
        'ok': False,
        'cn': {'ok': False, 'source': '', 'cited_refs': [], 'non_patent': [],
               'rejected_claims': '', 'rejection_grounds': '', 'reason': '',
               'extractor': ''},
        'foreign': {},        # {CC: [{file, date, articles, examiner, claims, cited}]}
        'diag': {'unreadable': [], 'no_refs': []},
        'family_map': {'groups': []},
        'p014': {},
        'pairs': [],
        'summary': [],
        'verdict_counts': {},
        'notes': [],
    }
    parsers = SkillParsers(skill_dir)
    if parsers.errors:
        result['notes'].append('skill 解析器未全部装载：%s' % '、'.join(parsers.errors))

    # ① 外国引用文献（JP 侧，已实测可解析）
    foreign, diag = extract_foreign_cited(docs_dir, parsers)
    result['diag'] = diag
    for cc, lst in foreign.items():
        result['foreign'][cc] = [{
            'file': x['file'], 'date': x['date'],
            'app_no': x['notice'].get('app_no'),
            'articles': x['notice'].get('articles'),
            'examiner': x['notice'].get('examiner'),
            'field': x['notice'].get('field'),
            'claims': x['notice'].get('claims') or [],
            'cited': x['notice'].get('cited') or [],
        } for x in lst]
    if not result['foreign']:
        if diag['unreadable']:
            result['notes'].append('有 %d 份 JP 文书读不出文字（%s）—— '
                                   '这是**取不到**，不等于该案没有引用文献'
                                   % (len(diag['unreadable']), '、'.join(diag['unreadable'][:3])))
        elif diag['no_refs']:
            result['notes'].append('JP 文书已读取 %d 份，但均未抽出引用文献'
                                   % len(diag['no_refs']))
        else:
            result['notes'].append('下载产物中没有可解析的 JP 拒絶理由通知書；'
                                   'US/EP 文书实测为扫描件，暂不解析')

    # ② CN 引例（可选）
    if oa_path:
        result['cn'] = extract_cn_refs(oa_path, parsers)
        try:
            Path(oa_path).unlink()          # ★ 保密：读完立即删，不留在任务目录
        except Exception:
            pass
    cn_refs = result['cn'].get('cited_refs') or []

    # ③ 同族映射（P014）—— 只为「能定出可查号」的文献查
    if not cn_refs or not result['foreign'] or parsers.ref_match is None:
        result['ok'] = bool(result['foreign'])
        if cn_refs and result['foreign'] and parsers.ref_match is None:
            result['notes'].append('ref_match 未装载，无法做引例对应判定')
        return result

    client, err = patsnap_client(parsers)
    if client is None:
        result['notes'].append('同族映射未建立：%s（引例对应表因此只能给出"要人工核验"）' % err)
        fmap = load_family_map_inline({'groups': []}, parsers.ref_match)
        result['pairs'] = classify_pairs(cn_refs, foreign, fmap, parsers.ref_match)
        result['summary'] = summarize(result['pairs'])
        result['verdict_counts'] = _count(result['pairs'])
        result['ok'] = True
        return result

    queries = []
    for cn in cn_refs:
        cc = (cn.get('country') or '').upper()
        body = re.sub(r'\D', '', cn['number'] or '')
        cands = []
        if cc and cc not in P014_UNSUPPORTED and body:
            for kind in KIND_CANDIDATES.get(cc, ('',)):
                cand = '%s%s%s' % (cc, body, kind)
                if cand not in cands:
                    cands.append(cand)
        queries.append({'key': 'CN:%s' % cn['id'], 'label': cn['number'],
                        'candidates': cands})
    for cc, notices in foreign.items():
        for nt in notices:
            for cited in (nt['notice'].get('cited') or []):
                gcc, cands = query_candidates(cited.get('text'), cited.get('nums'))
                queries.append({'key': '%s|%s|%s' % (cc, nt['file'], cited.get('no')),
                                'label': cited.get('text') or '',
                                'candidates': cands})

    fm = build_family_map(queries, client, parsers.ref_match, log)
    result['family_map'] = fm['family_map']
    result['p014'] = fm['detail']
    fmap = load_family_map_inline(fm['family_map'], parsers.ref_match)
    result['pairs'] = classify_pairs(cn_refs, foreign, fmap, parsers.ref_match)
    result['summary'] = summarize(result['pairs'])
    result['verdict_counts'] = _count(result['pairs'])
    result['ok'] = True
    return result


def _count(rows):
    out = {}
    for r in rows:
        out[r['verdict']] = out.get(r['verdict'], 0) + 1
    return out


# ── CLI 自测 ────────────────────────────────────────────────────────────────
def main():
    """python3 family_refs.py <docs_dir> <skill_dir> [cn_oa]"""
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(0)
    docs_dir, skill_dir = sys.argv[1], sys.argv[2]
    oa = sys.argv[3] if len(sys.argv) > 3 else ''
    res = build(docs_dir, oa, skill_dir, log=lambda m: sys.stderr.write(m + '\n'))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
