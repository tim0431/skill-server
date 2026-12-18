#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit_statements.py — 意见陈述「陈述层」审计器（引用之外的第二道闸）

职责：核验草稿中对**对比文件／本申请**的叙述是否超出原文、是否自行换词。

与 verify_citations.py 的分工：
  verify_citations  管「文档＋段号＋逐字摘录」三元组——摘录是否真在该段。
  audit_statements  管「没有引号的叙述」——断言有无原文支撑、名词动词是否沿用原文。
  两者缺一：引文可以字字准确，而夹在引文之间的概括把它说成原文没有的样子。

设计约束（重要）：中文没有分词器就不该逐个报「未登录词」——字符 n-gram 会大量跨词拼接
（「了壳」「体的载」），报出来是噪声，人就不会再看。因此本脚本只保留三条高精度规则，
每条都指向一个具体动作；「原文查不到的所有串」另有 --unseen 供人工自查，默认不输出。

检查项：
  OVERREACH            陈述用了数量/排他/程度词（仅/只/均/三种/显著…），所引段与全文均无记载。硬伤。
  REASON_STEP_REQUIRED 陈述用因果目的连词（由此/响应于/随着…）直下结论，原文只有并列记载。
  SUBJECT_MISMATCH     该词不在所引段、却见于同一文献其他段——须改引段落或删限定。
  TERM_SUSPECT         换词：草稿高频用 T，T 在原文 0 次；原文有同长度、同位置仅一字之差的
                       稳定术语 S，且 S 在草稿 0 次（原文「载置」→ 草稿「放置」）。硬伤。
  EXPAND               自行扩展：草稿串 = 修饰词 + 原文稳定术语（原文「壳体」→ 草稿「金属壳体」）。
  LOCK_VIOLATION       违反用户给定的术语锁定表。硬伤。
  PARA_MISSING         陈述标注的段号在该文献中不存在。硬伤。
  SUBJECT_UNKNOWN      陈述的「主体」不是 --src 声明的标签。硬伤。

陈述格式：每行一条断言，行首标「主体|段号」，主体须与 --src 标签一致：
  - [D1|0054] 对比文件1该段记载了壳体的载置结构。
  - [本申请|0031] 本申请通过一个传感器同时实现三种功能。

用法：
  python3 audit_statements.py --statements stmt.md \
      --src D1=derived/D1_CN1466709A_说明书.md \
      --src 本申请=derived/CN117098987A_说明书.md \
      --out derived/statement_audit.md
  # 整篇草稿（只审带 [主体|段号] 标记的句子）
  python3 audit_statements.py --draft output/答复稿.md --src D1=... --src 本申请=...
  # 术语锁定表（可选）：[{"source": "载置", "forbid": ["放置", "安放"]}]
  --terms terms_locked.json
  # 自查用：额外输出去重后的未登录字串（跨词拼接噪声多，默认关闭）
  --unseen

退出码：0 无硬伤（提示项可能非空）；1 存在 OVERREACH／TERM_SUSPECT／LOCK_VIOLATION／
PARA_MISSING／SUBJECT_UNKNOWN；2 输入或用法错误。

边界：只做字符串层面的确定性比对，不含语义理解。「换词」「扩展」的候选是**待人工裁决的线索**；
命中不等于错——原文确实没有（须改），或未取到全文（须补），两种都要回原文定。
"""
import argparse
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

CJK = r'\u4e00-\u9fff'
KANA_RE = re.compile(r'[\u3040-\u30ff]')
CJK_RUN_RE = re.compile(f'[{CJK}]+')
STMT_RE = re.compile(
    r'^\s*[-*+]\s*[\[【](?P<subj>[^|\[\]【】]{1,12})\|(?P<para>[0-9０-９]{3,5})[\]】]\s*'
    r'(?P<text>.+?)\s*$')
INLINE_RE = re.compile(r'[\[【](?P<subj>[^|\[\]【】]{1,12})\|(?P<para>[0-9０-９]{3,5})[\]】]')

TRIGGERS = {
    'EXCL': ['仅', '只', '均', '唯一', '全部', '所有', '任一', '无一', '不含', '不包括',
             '从不', '始终', '一律', '皆'],
    'QTY': ['三种', '3种', '两种', '2种', '三个', '3个', '两个', '2个', '多个', '若干',
            '数个', '一对', '一双', '至少一个', '第一', '第二', '第三'],
    'DEG': ['显著', '明显', '大幅', '极大', '根本', '完全', '彻底', '远高于', '大幅度',
            '极其', '最优', '最佳'],
    'CAUS': ['由此', '从而', '因此', '因而', '响应于', '随着', '基于', '以便', '使得',
             '进而', '从而能够'],
    'POS': ['内侧', '外侧', '上方', '下方', '之间', '内部', '外部', '前端', '后端',
            '一侧', '两侧', '上表面', '下表面'],
}
HARD_TRIGGERS = ('EXCL', 'QTY', 'DEG')
# 原文是英文时，中文触发词按英文对应说法查（同字形比对查不到中文词，不能据此判超载）
EN_EQUIV = {
    '仅': ['only', 'solely', 'exclusively', 'merely'], '只': ['only', 'solely', 'merely'],
    '均': ['all', 'each', 'every', 'both', 'respectively', 'either'], '唯一': ['only', 'sole', 'unique', 'single'],
    '全部': ['all', 'entire', 'entirely', 'whole', 'every'], '所有': ['all', 'every', 'each'],
    '任一': ['any', 'either', 'any one'], '无一': ['none', 'no one', 'neither'],
    '不含': ['free of', 'without', 'not contain', 'not include', 'does not', 'exclud'],
    '不包括': ['not include', 'exclud', 'without'], '从不': ['never'], '始终': ['always', 'constantly', 'at all times'],
    '一律': ['uniformly', 'all', 'always'], '皆': ['all', 'each', 'both'],
    '三种': ['three'], '3种': ['three', '3'], '两种': ['two', 'both'], '2种': ['two', '2', 'both'],
    '三个': ['three'], '3个': ['three', '3'], '两个': ['two', 'both', 'pair'], '2个': ['two', '2', 'pair'],
    '多个': ['plurality', 'plural', 'multiple', 'several', 'a number of'], '若干': ['several', 'some', 'a number of'],
    '数个': ['several'], '一对': ['pair'], '一双': ['pair'], '至少一个': ['at least one'],
    '第一': ['first'], '第二': ['second'], '第三': ['third'],
    '显著': ['significant', 'remarkabl', 'considerabl', 'marked', 'substantial', 'noticeabl'],
    '明显': ['obvious', 'clear', 'apparent', 'significant', 'noticeabl', 'marked'],
    '大幅': ['greatly', 'significantly', 'substantially', 'considerably', 'drastically', 'large'],
    '极大': ['greatly', 'extremely', 'enormous', 'tremendous'], '根本': ['fundamental', 'essential', 'basic'],
    '完全': ['complete', 'entire', 'fully', 'totally', 'whole'], '彻底': ['complete', 'thorough', 'entire'],
    '远高于': ['much higher', 'far higher', 'significantly higher', 'much greater', 'far greater'],
    '大幅度': ['greatly', 'significantly', 'substantially', 'considerably'], '极其': ['extremely', 'highly'],
    '最优': ['optimal', 'optimum', 'best'], '最佳': ['best', 'optimal', 'optimum', 'most preferabl'],
    '由此': ['thereby', 'thus', 'whereby', 'hence', 'as a result', 'accordingly'],
    '从而': ['thereby', 'thus', 'whereby', 'so that', 'such that', 'as a result'],
    '因此': ['therefore', 'thus', 'hence', 'accordingly', 'consequently', 'as a result'],
    '因而': ['therefore', 'thus', 'hence', 'accordingly', 'consequently', 'thereby'],
    '响应于': ['in response to', 'responsive to', 'upon'], '随着': ['as ', 'with increas', 'with decreas', 'along with'],
    '基于': ['based on', 'on the basis of', 'according to'], '以便': ['so that', 'so as to', 'in order to'],
    '使得': ['so that', 'such that', 'caus', 'allow', 'enabl', 'mak'], '进而': ['further', 'thereby', 'in turn'],
    '从而能够': ['thereby', 'so that', 'enabl', 'allow'],
    '内侧': ['inner', 'inside', 'interior'], '外侧': ['outer', 'outside', 'exterior'], '上方': ['above', 'upper', 'over'],
    '下方': ['below', 'lower', 'under', 'beneath'], '之间': ['between', 'among'], '内部': ['inside', 'interior', 'internal', 'within'],
    '外部': ['outside', 'exterior', 'external'], '前端': ['front end', 'tip', 'distal', 'leading end', 'front'],
    '后端': ['rear end', 'back end', 'proximal', 'rear'], '一侧': ['one side', 'side'], '两侧': ['both sides', 'two sides', 'opposite sides'],
    '上表面': ['upper surface', 'top surface'], '下表面': ['lower surface', 'bottom surface'],
}


# 触发词在这些复合词里不是数量/排他/程度限定（「均匀」不是「均」，「平均」不是「均」）
NOT_TRIGGER = {
    '均': ('均匀', '均衡', '均一', '均质', '平均', '均值', '均布'),
    '只': ('只要',), '所有': ('所有权', '所有人'), '仅': ('不仅',),
}


def strip_compounds(sent: str, w: str) -> str:
    for c in NOT_TRIGGER.get(w, ()):
        sent = sent.replace(c, '')
    return sent


def is_latin_doc(text: str) -> bool:
    """原文几乎没有汉字假名（英文等）。"""
    letters = len(re.findall(r'[A-Za-z]', text))
    cjk = len(re.findall(f'[{CJK}\u3040-\u30ff]', text))
    return letters > 200 and cjk < letters * 0.02


def en_has(text: str, w: str):
    """英文原文里有没有中文触发词的对应说法；没有对照表的词返回 None（无法核对）。"""
    eq = EN_EQUIV.get(w)
    if not eq:
        return None
    low = text.lower()
    return any(re.search(r'(?<![a-z])' + re.escape(e), low) for e in eq)
HARD_KINDS = ('OVERREACH', 'TERM_SUSPECT', 'LOCK_VIOLATION', 'PARA_MISSING',
              'SUBJECT_UNKNOWN')

# 术语稳定性判定用：内部出现这些字基本可判为跨词拼接（「了壳」「体的载」）
FUNC_INNER = set('的了着过是在与和及并而则即')
# 首尾出现这些字时，n-gram 多为句法拼接而非术语（「述壳」「载置的」）
STOP_EDGE = set('的了着过是在与和及并而则即可能会应须被由用将对从至或该其本各每一所述'
                '上下中内外前后间之等为以不未无有也都又再更最很较者此')
# 陈述语汇：意见陈述必然大量使用，而这些词在对比文件正文里通常不出现，不能当换词报
META = ('记载', '公开', '披露', '描述', '说明', '教导', '指出', '认为', '陈述',
        '对比文件', '对比文献', '引证文件', '对比', '文献', '文件', '说明书',
        '上述', '前述', '该段', '本段', '本案', '本申请', '本发明',
        '审查', '意见', '通知', '区别', '特征', '技术', '方案', '实施', '实施例',
        '内容', '部分', '方式', '作用', '效果', '问题', '相关', '相应', '综上所述')
# 扩展检测允许的修饰词（材料／数量／程度／结构关系）——不在此列时必须能在原文中
# 以稳定术语形态找到，否则不报（避免把「载置结构」这类跨词拼接当扩展）
MODIFIERS = ('金属', '树脂', '塑料', '陶瓷', '玻璃', '橡胶', '铝', '钢', '铜',
             '单个', '一个', '两个', '多个', '一体', '分体', '分离',
             '大型', '小型', '高温', '低温', '高压', '低压', '内置', '外置',
             '可拆', '可调', '可换', '同轴', '平行', '垂直')
# 陈述语汇的全部内部切片（「对比文件」→「比文」「文件」「对比」…）：
# 这些切片在对比文件正文里当然查不到，若逐个报换词会淹没真信号。
META_PIECES = {m[i:i + n] for m in META for n in range(2, len(m) + 1)
               for i in range(len(m) - n + 1)}

TERM_LENS = (2, 3, 4)
TERM_MIN_SRC_FREQ = 2
TERM_MIN_DRAFT_FREQ = 2
MAX_FINDINGS_PER_STMT = 10
UNSEEN_TOP = 60


class InputError(Exception):
    """输入/用法错误 → 退出码 2。"""


def norm(s: str) -> str:
    """NFKC 归一化并去掉全部空白（全角数字、全角括号一并拉平）。"""
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', s))


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError as exc:
        raise InputError(f'无法读取文件 {path}: {exc}') from exc


def termish(ng: str) -> bool:
    """判断一个字串是否「像术语」：不含内部虚字、首尾不是句法字、不是陈述语汇或其切片。"""
    if len(ng) < 2:
        return False
    if any(ch in FUNC_INNER for ch in ng):
        return False
    if ng[0] in STOP_EDGE or ng[-1] in STOP_EDGE:
        return False
    return ng not in META_PIECES


def looks_japanese(text: str) -> float:
    """返回假名占（假名＋汉字）的比例；>0.15 视为日文原文。

    陈述层的换词/扩展比对基于**同字形**中文词串。对着日文原文比对中文草稿，
    每个词都会「查不到」，报告会全是假阳性——因此宁可拒绝，也不给噪声。
    """
    kana = len(KANA_RE.findall(text))
    han = len(re.findall(f'[{CJK}]', text))
    total = kana + han
    return (kana / total) if total else 0.0


def cjk_runs(text: str):
    return CJK_RUN_RE.findall(norm(text))


def all_ngrams(text: str, lens=TERM_LENS):
    out = set()
    for run in cjk_runs(text):
        for n in lens:
            for i in range(len(run) - n + 1):
                out.add(run[i:i + n])
    return out


class SourceDoc:
    """一份源文献：原文、段号→段落、术语频次与「一字之差」变体索引。"""

    def __init__(self, label: str, path: Path):
        self.label = label
        self.path = path
        self.raw = read_text(path)
        self.norm = norm(self.raw)
        self.paras = self._parse_paras()
        self.freq = Counter()
        for run in cjk_runs(self.raw):
            for n in TERM_LENS:
                for i in range(len(run) - n + 1):
                    self.freq[run[i:i + n]] += 1
        # 稳定术语（出现≥2次且像术语），按「挖掉第 i 字后的剩余串」建索引，
        # 用于找出与草稿用词仅一字之差、且位置相同的原文术语。
        self.terms = {}
        self.variant_index = {}
        for ng, f in self.freq.items():
            L = len(ng)
            if L not in TERM_LENS or f < TERM_MIN_SRC_FREQ or not termish(ng):
                continue
            self.terms[ng] = f
            for i in range(L):
                self.variant_index.setdefault((L, i, ng[:i] + ng[i + 1:]), []).append(ng)

    def _parse_paras(self):
        """按行首段号 [0023]／【0023】 切分；与 verify_citations 的口径一致。"""
        mark = re.compile(r'^[ \t\u3000\u00a0]*[\[【]\s*([0-9]{3,5})\s*[\]】]')
        lines = self.raw.splitlines()
        hits = [(i, m.group(1)) for i, ln in enumerate(lines) if (m := mark.match(ln))]
        paras = {}
        for idx, (lineno, num) in enumerate(hits):
            end = hits[idx + 1][0] if idx + 1 < len(hits) else len(lines)
            body = '\n'.join([mark.sub('', lines[lineno], count=1)] + lines[lineno + 1:end])
            paras.setdefault(int(num), norm(body))
        return paras

    def para(self, num: int):
        return self.paras.get(num)

    def has(self, ng: str) -> bool:
        return ng in self.freq

    def variants(self, ng: str):
        """同长度、同位置仅一字之差的原文稳定术语。"""
        L = len(ng)
        out = []
        for i in range(L):
            out.extend(self.variant_index.get((L, i, ng[:i] + ng[i + 1:]), []))
        return out


def parse_statements(text: str):
    """解析陈述清单。返回 [{no, subj, para, text}]。"""
    stmts = []
    for line in text.splitlines():
        m = STMT_RE.match(line)
        if m:
            stmts.append({
                'no': len(stmts) + 1,
                'subj': m.group('subj').strip(),
                'para': int(unicodedata.normalize('NFKC', m.group('para'))),
                'text': m.group('text').strip(),
            })
        elif line.strip() and not line.lstrip().startswith('#'):
            for sent in re.split(r'(?<=[。；！？])', line):
                im = INLINE_RE.search(sent)
                if im and len(sent.strip()) > len(im.group(0)):
                    stmts.append({
                        'no': len(stmts) + 1,
                        'subj': im.group('subj').strip(),
                        'para': int(unicodedata.normalize('NFKC', im.group('para'))),
                        'text': sent.strip(),
                    })
    return stmts


def check_triggers(stmt, doc, all_docs):
    """超载词／推理步／主体错位。"""
    findings = []
    sent = norm(stmt['text'])
    para_text = doc.para(stmt['para']) or ''
    latin = getattr(doc, 'latin', None)
    if latin is None:
        latin = doc.latin = is_latin_doc(doc.raw)
    for kind, words in TRIGGERS.items():
        for w in words:
            if w not in strip_compounds(sent, w) or w in para_text:
                continue
            if latin:
                in_para = en_has(para_text, w)
                if in_para is None or in_para:
                    continue
                in_doc = en_has(doc.raw, w)
            else:
                in_doc = doc.has(w)
            if not in_doc:
                if kind in HARD_TRIGGERS:
                    elsewhere = [d.label for d in all_docs.values() if d is not doc and d.has(w)]
                    findings.append({
                        'kind': 'OVERREACH', 'trigger': w, 'sev': 'hard',
                        'detail': (f'{doc.label} 第{stmt["para"]}段及全文均未见「{w}」'
                                   + (f'（英文原文按 {"/".join(EN_EQUIV[w][:4])} 查）' if latin else '')
                                   + (f'（该词仅见于 {"/".join(elsewhere)}）' if elsewhere else '')),
                        'suggest': '删去该限定，或按原文口径重写；确属申请人主张时须显式标明',
                    })
                else:
                    findings.append({
                        'kind': 'REASON_STEP_REQUIRED', 'trigger': w, 'sev': 'warn',
                        'detail': (f'{doc.label} 第{stmt["para"]}段无「{w}」所示关系，'
                                   '原文多为并列记载'),
                        'suggest': '降为 B 档：写出推理步（原文记载…据此可认为…），不得直下结论',
                    })
            else:
                findings.append({
                    'kind': 'SUBJECT_MISMATCH', 'trigger': w, 'sev': 'warn',
                    'detail': f'「{w}」不在第{stmt["para"]}段，仅见于{doc.label}其他段落',
                    'suggest': '改引支持该陈述的段落，或删去该限定',
                })
    return findings


def check_terms(stmt, doc, draft_freq, locked):
    """换词／扩展／锁定词违规。"""
    findings = []
    sent = norm(stmt['text'])

    for rule in locked:
        for bad in rule.get('forbid', []):
            if bad and bad in sent:
                findings.append({
                    'kind': 'LOCK_VIOLATION', 'trigger': bad, 'sev': 'hard',
                    'detail': f'术语锁定表要求用「{rule["source"]}」，草稿用了「{bad}」',
                    'suggest': f'全文改为「{rule["source"]}」',
                })

    meta_spans = [(m.start(), m.end()) for w in META for m in re.finditer(re.escape(w), sent)]

    def straddles_meta(ng):
        # 与陈述用语（记载/申请/该段…）部分重叠的 n-gram 是跨词拼接，不是术语
        pos = [m.start() for m in re.finditer('(?=%s)' % re.escape(ng), sent)]
        return bool(pos) and all(any(s < p + len(ng) and p < e and not (s <= p and p + len(ng) <= e)
                                     for s, e in meta_spans) for p in pos)

    for ng in sorted(all_ngrams(sent)):
        if not termish(ng) or doc.has(ng) or straddles_meta(ng):
            continue
        # 换词：同长度、同位置一字之差，原文该词稳定出现且草稿从未用原文词。
        # 只认草稿里的**系统性**用词（≥2 次）：单次出现多为跨词拼接（「罩盖响」取自
        # 「罩盖响应」），报出来是噪声；单次漂移由术语锁定表与角色C 抽核兜。
        if draft_freq.get(ng, 0) >= TERM_MIN_DRAFT_FREQ:
            cands = [s for s in doc.variants(ng) if not draft_freq.get(s)]
            if cands:
                cands.sort(key=lambda s: -doc.terms[s])
                best = cands[0]
                findings.append({
                    'kind': 'TERM_SUSPECT', 'trigger': ng, 'sev': 'hard',
                    'detail': (f'草稿系统使用「{ng}」（{draft_freq[ng]} 次），'
                               f'{doc.label} 全文 0 次；该文献稳定用词为「{best}」'
                               f'（{doc.terms[best]} 次，草稿未用）'),
                    'suggest': (f'改为原文「{best}」并全文统一；'
                                '确属本案固定译法时写入术语锁定表并说明理由'),
                })
                continue
        # 扩展：草稿串 = 修饰词 ＋ 原文稳定术语，且该修饰词不在所引段内
        if len(ng) >= 3:
            hit = None
            for cut in (1, 2):
                if len(ng) - cut < 2:
                    continue
                for base, added in ((ng[:-cut], ng[-cut:]), (ng[cut:], ng[:cut])):
                    if doc.terms.get(base, 0) < TERM_MIN_SRC_FREQ:
                        continue
                    if added in MODIFIERS and added not in (doc.para(stmt['para']) or ''):
                        hit = (base, added)
                        break
                if hit:
                    break
            if hit:
                base, added = hit
                findings.append({
                    'kind': 'EXPAND', 'trigger': ng, 'sev': 'warn',
                    'detail': (f'「{ng}」＝修饰词「{added}」＋{doc.label} 原文术语「{base}」'
                               f'（{doc.terms[base]} 次）；原文无「{ng}」，该段亦无「{added}」'),
                    'suggest': f'去掉「{added}」用原文「{base}」，或补该限定的原文依据',
                })
    return findings


def audit(stmts, docs, locked):
    draft_freq = Counter()
    for s in stmts:
        for ng in all_ngrams(s['text']):
            draft_freq[ng] += 1

    rows, seen = [], Counter()
    for stmt in stmts:
        doc = docs.get(stmt['subj'])
        found = []
        if doc is None:
            found.append({'kind': 'SUBJECT_UNKNOWN', 'trigger': stmt['subj'], 'sev': 'hard',
                          'detail': f'主体「{stmt["subj"]}」不在 --src 标签中',
                          'suggest': '改为 --src 已声明的标签（如 D1／本申请）'})
        else:
            if doc.para(stmt['para']) is None:
                found.append({'kind': 'PARA_MISSING', 'trigger': f'[{stmt["para"]:04d}]',
                              'sev': 'hard',
                              'detail': f'{doc.label} 中不存在第 {stmt["para"]} 段',
                              'suggest': '核段号是否抄错，或该文献是否取到全文'})
            found.extend(check_triggers(stmt, doc, docs))
            found.extend(check_terms(stmt, doc, draft_freq, locked))
        # 同一问题（类型＋触发词）全文只报一次：系统性的问题报二十遍只会淹掉别的
        kept = []
        for f in found:
            key = (f['kind'], f['trigger'])
            seen[key] += 1
            if seen[key] == 1:
                kept.append(f)
        rows.append({'stmt': stmt, 'findings': kept})
    dupes = sum(v - 1 for v in seen.values() if v > 1)
    return rows, dupes


def unseen_report(stmts, docs):
    """--unseen：跨全文去重列出未登录术语候选（默认不输出，噪声大）。"""
    draft = Counter()
    for stmt in stmts:
        for ng in all_ngrams(stmt['text']):
            if termish(ng):
                draft[ng] += 1
    for doc in docs.values():
        draft = Counter({k: v for k, v in draft.items() if not doc.has(k)})
    return [k for k, _ in draft.most_common(UNSEEN_TOP)]


def summarize(rows):
    stat = Counter()
    for r in rows:
        for f in r['findings']:
            stat[f['kind']] += 1
    hard = sum(stat[k] for k in HARD_KINDS)
    return stat, hard


def to_markdown(rows, stat, hard, sources, unseen=None, dupes=0):
    lines = [
        '# 陈述层审计报告',
        '',
        f'- 陈述条数：{len(rows)}',
        '- 源文献：' + '、'.join(f'{k}（{v.path.name}）' for k, v in sources.items()),
        f'- 硬伤：{hard} 项　|　' + ('　'.join(f'{k} {v}' for k, v in sorted(stat.items())) or '无'),
        f'- 同类问题重复 {dupes} 处已合并（系统性问题只列首次出现位置）',
        '',
        '> 只做字符串层面的确定性比对：命中说明「原文查不到这个词/这个限定」，',
        '> 不等于该陈述必然错误——可能是原文确实没有（须删改），也可能是未取到全文（须补）。',
        '> 「换词」「扩展」给出的原文用词是待裁决线索，不是结论。',
        '',
    ]
    order = {'hard': 0, 'warn': 1, 'info': 2}
    shown = 0
    for r in rows:
        if not r['findings']:
            continue
        s = r['stmt']
        lines.append(f'## S{s["no"]}　[{s["subj"]}|{s["para"]:04d}]　{s["text"][:80]}')
        lines.append('')
        lines.append('| 类型 | 触发 | 级别 | 说明 | 建议 |')
        lines.append('|---|---|---|---|---|')
        fs = sorted(r['findings'], key=lambda x: order.get(x['sev'], 3))
        for f in fs[:MAX_FINDINGS_PER_STMT]:
            esc = lambda t: str(t).replace('|', r'\|').replace('\n', ' ')
            lines.append(f'| {f["kind"]} | {esc(f["trigger"])} | {f["sev"]} | '
                         f'{esc(f["detail"])} | {esc(f["suggest"])} |')
            shown += 1
        if len(fs) > MAX_FINDINGS_PER_STMT:
            lines.append(f'| … | … | … | 另有 {len(fs) - MAX_FINDINGS_PER_STMT} 项未列 | 见 JSON |')
        lines.append('')
    if shown == 0:
        lines.append('未发现需报告的问题。')
    if unseen is not None:
        lines.append('## 附：未登录术语候选（自查用）')
        lines.append('')
        lines.append('> 跨词拼接噪声多，仅作自查清单；命中不等于自造词。')
        lines.append('')
        lines.append('、'.join(unseen) if unseen else '（无）')
        lines.append('')
    return '\n'.join(lines) + '\n'


def load_locked(path):
    if not path:
        return []
    raw = read_text(Path(path))
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InputError(f'术语锁定表不是合法 JSON: {path} ({exc})') from exc
    if not isinstance(data, list):
        raise InputError('术语锁定表必须是数组：[{"source": "...", "forbid": ["..."]}]')
    rules = []
    for i, item in enumerate(data, 1):
        if not isinstance(item, dict) or not item.get('source'):
            raise InputError(f'术语锁定表第 {i} 项缺少 source 字段')
        forbid = item.get('forbid') or []
        if not isinstance(forbid, list):
            raise InputError(f'术语锁定表第 {i} 项的 forbid 必须是数组')
        rules.append({'source': str(item['source']).strip(),
                      'forbid': [str(x).strip() for x in forbid if str(x).strip()]})
    return rules


def load_sources(pairs):
    docs = {}
    for raw in pairs:
        if '=' not in raw:
            raise InputError(f'--src 需写成 标签=路径，收到：{raw}')
        label, path = raw.split('=', 1)
        label = label.strip()
        if not label:
            raise InputError(f'--src 标签为空：{raw}')
        p = Path(path.strip())
        if not p.is_file():
            raise InputError(f'--src 指定的源文献不存在: {p}')
        if label in docs:
            raise InputError(f'--src 标签重复: {label}')
        doc = SourceDoc(label, p)
        kana = looks_japanese(doc.raw)
        if kana > 0.15:
            raise InputError(
                f'源文献 {label}（{p.name}）判为日文原文（假名占比 {kana:.0%}）：'
                '陈述层的超载词/换词/扩展比对基于同字形中文词串，对日文原文会整篇误报。'
                '请改用本案采用的中文译文或中文对比文件作为 --src；'
                '跨语言段号另按 references/family-paragraph-mapping.md 核对。')
        docs[label] = doc
    if not docs:
        raise InputError('至少需要一个 --src 标签=路径')
    return docs


def main(argv=None):
    ap = argparse.ArgumentParser(description='意见陈述「陈述层」审计：超载词/换词/扩展/锁定词')
    ap.add_argument('--statements', help='结构化陈述清单 md')
    ap.add_argument('--draft', help='整篇草稿 md（只审带 [主体|段号] 标记的句子）')
    ap.add_argument('--src', action='append', default=[], metavar='标签=路径',
                    help='源文献，可重复，标签如 D1／本申请')
    ap.add_argument('--terms', help='术语锁定表 JSON（可选）')
    ap.add_argument('--out', help='报告输出路径（默认打印到标准输出）')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    ap.add_argument('--unseen', action='store_true', help='附未登录术语候选（噪声大，默认关闭）')
    args = ap.parse_args(argv)

    try:
        if not (args.statements or args.draft):
            raise InputError('须指定 --statements 或 --draft')
        stmts_text = read_text(Path(args.statements or args.draft))
        docs = load_sources(args.src)
        locked = load_locked(args.terms)
        stmts = parse_statements(stmts_text)
        if not stmts:
            raise InputError('未解析到任何陈述：每行须为「- [主体|段号] 陈述内容」'
                             '或句中带「[主体|段号]」标记')
        rows, dupes = audit(stmts, docs, locked)
        stat, hard = summarize(rows)
        unseen = unseen_report(stmts, docs) if args.unseen else None
    except InputError as exc:
        print(f'错误: {exc}', file=sys.stderr)
        return 2

    if args.json:
        payload = {
            'statements': len(rows),
            'counts': dict(stat),
            'hard': hard,
            'duplicate_occurrrences': dupes,
            'rows': [{
                'no': r['stmt']['no'], 'subject': r['stmt']['subj'],
                'para': f'{r["stmt"]["para"]:04d}', 'text': r['stmt']['text'],
                'findings': r['findings'],
            } for r in rows],
        }
        if unseen is not None:
            payload['unseen'] = unseen
        out = json.dumps(payload, ensure_ascii=False, indent=2)
    else:
        out = to_markdown(rows, stat, hard, docs, unseen, dupes)

    if args.out:
        path = Path(args.out)
        if path.resolve() in {d.path.resolve() for d in docs.values()}:
            print('错误: 输出路径与源文件冲突，拒绝覆盖原文', file=sys.stderr)
            return 2
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out, encoding='utf-8')
        print(f'陈述 {len(rows)} 条｜硬伤 {hard}｜'
              + (' '.join(f'{k}={v}' for k, v in sorted(stat.items())) or '无命中'))
        print(f'报告: {path}')
    else:
        print(out)

    return 1 if hard else 0


if __name__ == '__main__':
    sys.exit(main())
