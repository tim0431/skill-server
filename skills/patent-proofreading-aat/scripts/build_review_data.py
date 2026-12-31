#!/usr/bin/env python3
"""
Step 6 报告数据生成器（Token 优化组件）

将 agent issues JSON 转换为 generate_html_report.py 所需的 _review_data.json，
避免 AI 手动整理大量中间结果。

用法：
  python3 build_review_data.py \
      --case-no P202504955 \
      --src 原文.txt \
      --trans 译文.txt \
      --spec-issues agentA1_spec_issues.json agentA2_spec_issues.json \
      --claim-issues agentA1_claims_issues.json agentA2_claims_issues.json \
      # --challenges（旧版兼容参数；v2.14.0 起挑战已并入 merged_issues.json，一般不再传）\
      --cross-consistency _cross_consistency.json \
      -o workspace/{案号}/_review_data.json
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError

import argparse
import json
import sys
import re

import claim_mark  # 权项标记的唯一实现（与各脚本共用）
from pathlib import Path
from collections import defaultdict
import pattern_merge  # v4.6.4：病句定级下限 + 同型病句合并
import para_mark  # 段号标记的唯一实现（与 runner.py 共用）


def load_json(path: str):
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        return None
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def load_json_list(paths: list[str]) -> list[dict]:
    """加载 JSON 列表；每个元素可以是 dict 或 list of dict"""
    results = []
    for path in paths:
        data = load_json(path)
        if not data:
            continue
        if isinstance(data, list):
            results.extend(data)
        elif isinstance(data, dict):
            results.append(data)
    return results


def extract_issues(challenge_data: list[dict]) -> list[dict]:
    """
    从 challenge JSON 中提取 issue 列表，支持 {challenges: [...]} / {issues: [...]} / list 形式。
    如果顶层 dict 有 scope 字段，会作为 _scope 附加到每个 issue 上，便于后续分类。
    """
    issues = []
    for d in challenge_data:
        if isinstance(d, list):
            for item in d:
                if isinstance(item, dict):
                    issues.append(item)
        elif isinstance(d, dict):
            parent_scope = d.get('scope', '')
            for key in ('challenges', 'issues'):
                if key in d and isinstance(d[key], list):
                    for item in d[key]:
                        if isinstance(item, dict):
                            if parent_scope and 'scope' not in item:
                                item['_scope'] = parent_scope
                            issues.append(item)
    return issues


def classify_issues(issues: list[dict]) -> tuple[list[dict], list[dict]]:
    """按 paragraph/claim_no/scope 将 issues 分为说明书和权利要求"""
    spec_issues = []
    claim_issues = []
    for issue in issues:
        scope = str(issue.get('scope', issue.get('_scope', ''))).lower()
        # v4.2.7：不能「按键存在」判 scope——agent 常写 {"paragraph":12,"claim_no":null}，
        # 会把说明书条目挂到「权 12」、原文列取空。必须判**值非空**。
        if issue.get('claim_no') not in (None, '') or scope in ('claim', 'claims'):
            claim_issues.append(issue)
        else:
            spec_issues.append(issue)
    return spec_issues, claim_issues


def split_paragraphs(text: str) -> dict[int, str]:
    """按段号切段，返回 {段号: 含段号的段全文}。统一走 scripts/para_mark.py。"""
    return para_mark.as_dict(para_mark.parse(text, autonumber=True), body=False)



def split_claims(text: str) -> dict[int, str]:
    """按权利要求编号拆分，返回 {权项号: 含编号标记的权项全文}。

    标记识别统一走 scripts/claim_mark.py——runner/build_review_data 与各脚本
    共用一份口径。原实现与 runner 侧不一致，实测中文译稿（主流写法「1、」）
    被切成 0 项，触发下面的「译文解析失败回退原文」，把日文原文当成中文译文
    渲染进报告。
    """
    return claim_mark.split_claims(text, keep_mark=True)


def split_spec_claims(text: str) -> tuple[str, str]:
    """按标题行分割说明书和权利要求。

    权项段截断到下一份文件标题（如「说明书」），避免把说明书正文里的编号
    列表当成权项。找不到权项标题时第二项返回 ""。
    """
    return claim_mark.split_spec_claims(text)


def merge_issues(issues_list: list[list[dict]]) -> list[dict]:
    """合并多个 agent 的 issues，按 paragraph/claim_no 去重"""
    seen = set()
    merged = []
    for issues in issues_list:
        for issue in issues:
            key = (
                issue.get('paragraph', issue.get('claim_no', 0)),
                issue.get('type', ''),
                issue.get('description', '')[:50]
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(issue)
    return merged


# ============================================================================
# 三色高亮报告的两个数据字段（v3.4.5 新增）
#   ① reason_short —— 「修改原因」列的简明原因（≤42 字）
#   ② src_hl       —— 「原文」列要着色的日文片段
# 背景：报告的颜色此前按**严重度**着色（hl-A/hl-B/hl-C），于是同一列会同时出现
# 红/橙/蓝三种颜色，读者无法从颜色判断「自己在看哪一侧」。现改为**颜色=列**
# （原文=蓝 / 译文=红 / 修改后=绿），严重度改由行首色条与徽章承担。
# ============================================================================

KANA_RE = re.compile(r'[\u3040-\u30ff]')
QUOTE_RE = re.compile(r'[「『]([^」』]{1,60})[」』]')
# 「A」改为「B」／「A」→「B」／「A」应改为「B」（连接词允许 应/需/可/宜/必须 前缀）
PAIR_RE = re.compile(
    r'[「『]([^」』]{1,90})[」』]\s*(?:应|需|可|宜|必须)?(?:直接)?'
    r'(?:改为|改作|应为|改成|更正为|替换为|统一为|→)\s*[「『]?([^」』；;。\n]{1,90})')
# 引用内部脚本产物的句子不进交付报告
_INTERNAL_RE = re.compile(r'_\w+\.(?:csv|json|md|txt)|agent[A-Z]|need_source')
_LIST_MARK_RE = re.compile(r'^[①②③④⑤⑥⑦⑧⑨⑩\s]+')
_REASON_STRIP = [
    (r'^【[^】]{0,24}】\s*', ''),
    (r'^原文缺陷（[^）]{0,20}）[：:]\s*', ''),
    (r'^原文缺陷[：:]\s*', ''),
    (r'^（?不建议改译文）?[：:，,、]\s*', ''),
    (r'^（?不建议改译文）?\s*', ''),
    (r'^不得改译文[；;，,、]\s*', ''),
    (r'^不修改译文[；;，,、]\s*', ''),
    (r'^仅记录[：:]\s*', ''),
    (r'^原文编号疑似笔误[（(][^）)]{0,40}[）)][，,]\s*', ''),
]
REASON_MAX = 42


def _strip_internal(d: str) -> str:
    """去掉引用内部脚本产物的话，但**保留同一句里的事实陈述**。

    初版是「整句含 `_xxx.csv` 就丢掉整句」，结果把「译文[0012] 行首残留全角空格，
    格式不统一（对应 _deterministic_checks_spec.csv 的 fullwidth_halfwidth 标记）」
    整条事实一起丢掉 → 简明原因为空（案号 233489 实测 5/74 条如此）。
    现改为只摘括号块与「对应 _x.csv 的 …」残句。
    """
    d = re.sub(r'[（(][^（()）]{0,120}?_\w+\.(?:csv|json|md|txt)[^（()）]{0,120}?[）)]', '', d)
    d = re.sub(r'对应\s*_\w+\.(?:csv|json|md|txt)\s*的[^，。；]{0,40}[，。；]?', '', d)
    d = re.sub(r'_\w+\.(?:csv|json|md|txt)\s*(候选|核实成立)?', '', d)
    d = re.sub(r'[（(]\s*(候选)?\s*[）)]', '', d)
    return d


def _clip(p: str) -> str:
    """把过长句截到 REASON_MAX 以内：优先在标点处断开，且不在「」内断开。

    ⚠️ 兜底不可省：句子以「开头且闭合引号在 42 字之外时，「回退到「」以左」会得到
    空串 —— 案号 233489 实测 2/74 条因此把简明原因整条丢掉（如「『使包括…』中，
    被比较的是『风格』与『部分』…」）。故不足 8 字时退回硬截。
    """
    cut = p[:REASON_MAX]
    if cut.count('「') > cut.count('」'):
        t = cut[:cut.rfind('「')]
        if len(t) >= 10:
            cut = t
    for sep in ('；', '。', '，', '、', '：', '）', '」'):
        i = cut.rfind(sep)
        if i >= 14:
            cut = cut[:i + 1]
            break
    if len(cut.strip('。；，、： ')) < 8:
        cut = p[:REASON_MAX]
    return cut


def reason_short(description: str) -> str:
    """把问题描述压成一句话（≤42 字）。

    规则：去掉引用内部脚本产物的话（保留同一句里的事实陈述）→ 剥掉「原文缺陷：」
    「不建议改译文」等套话 → 逐句累积到 42 字，超长句按标点回退且**不在「」内断开**
    → 结尾无终止标点时补「…」。
    「完整描述」仍保留在 issue.text 里（模板折叠在「详情」下），两者都不丢。
    AI 可在 `_review_data.json` 里按需覆写 `reason_short` 为更精准的一句话 ——
    机械摘录保证「一定有」，人工覆写保证「足够准」。
    """
    d = (description or '').replace('\n', ' ').strip()
    d = d.split('｜')[0].strip()          # 「｜」后是 M 路（单语）补充，不进简明原因
    d = re.sub(r'^(\s*(\[[^\]]{1,16}\]|【同型[^】]*】[^，。；]*[，；]?))+', '', d).strip()
    # v4.6.8：B 详情为「原文…现译为…，应为…，依据：…」时，卡片上已有原文/现译/改后三格，原因只取依据
    if '依据：' in d and '现译为' in d.split('依据：')[0]:
        d = d.split('依据：', 1)[1].strip()
    d = _strip_internal(d)
    for pat, rep in _REASON_STRIP:
        d = re.sub(pat, rep, d).strip()
    d = _LIST_MARK_RE.sub('', d)
    if not d:
        return ''
    core = ''
    for p in re.split(r'(?<=[。；])', d):
        if len(core) + len(p) <= REASON_MAX:
            core += p
            continue
        if not core:
            core = _clip(p)
        break
    core = core.strip('。；，、： ')
    # v3.4.6：截断留 1 字给文末「…」，否则「截满 42 + 补省略号」会得到 43 字
    # （案号 233489 实测 4/51 条超限）—— 42 是 SKILL.md 声明的硬约束。
    if len(core) > REASON_MAX - 1:
        core = core[:REASON_MAX - 1].rstrip('，、；：（「」')
    if core and core[-1] not in '。；」）》':
        core += '…'
    if len(core) > REASON_MAX:            # 兜底：任何分支都不得越界
        core = core[:REASON_MAX]
    return core


def load_terminology(path: str) -> list[tuple[str, str]]:
    """读案件术语表（md 表格 / TSV / CSV），返回 [(日文, 中文)]，长键优先。"""
    if not path:
        return []
    p = Path(path)
    if not p.exists():
        return []
    pairs = []
    for ln in p.read_text(encoding='utf-8').splitlines():
        ln = ln.strip()
        if not ln or ln.startswith('|--') or ln.startswith('#'):
            continue
        cells = None
        if ln.startswith('|'):
            cells = [c.strip() for c in ln.strip('|').split('|')]
        elif '\t' in ln:
            cells = [c.strip() for c in ln.split('\t')]
        elif ',' in ln:
            cells = [c.strip() for c in ln.split(',')]
        if cells and len(cells) >= 2 and cells[0] and cells[1]:
            if cells[0] in ('原文', '术语', '日文', 'term', 'jp'):
                continue
            pairs.append((cells[0], cells[1]))
    pairs.sort(key=lambda t: -len(t[0]))     # 长键优先，抑制短键误命中
    return pairs


def jp_anchors(issue: dict, term_pairs: list[tuple[str, str]]) -> list[str]:
    """在 issue 的 src_text 里定位**应着色的日文片段**（原文列用）。

    两个来源，取并集后再与 src_text 求交集（必须真出现在原文里，不做推测）：
      ① 术语表反查：建议里「A」改为「B」的 B（改动后的正确译法）→ 对应的日文术语；
      ② 描述/建议中带假名的引文（agent 通常会引原句里的问题词）。
    """
    src = issue.get('src_text') or ''
    if not src:
        return []
    cand: list[str] = []
    sug = issue.get('suggestion') or ''
    for _old, new in PAIR_RE.findall(sug):
        new = new.strip()
        for jp, zh in term_pairs:
            if len(zh) >= 2 and (zh == new or zh in new or new in zh):
                cand.append(jp)
    for txt in (issue.get('description') or '', sug):
        for q in QUOTE_RE.findall(txt):
            # 引文带省略号（「…を…する」）时整串不在原文里，拆成片段分别定位
            for frag in (re.split(r'…+|\.{3,}|⋯+', q) if re.search(r'…|\.{3}|⋯', q) else [q]):
                frag = frag.strip()
                # v4.8.1：原文类问题另收不带假名、但确在原文里的引文（如「前記H₂S濃度」「S6」），免得整句着色
                if 2 <= len(frag) <= 40 and (KANA_RE.search(frag) or (
                        issue.get('source') == 'original' and frag in src)):
                    cand.append(frag)
    return [c for c in dict.fromkeys(cand) if c and c in src][:4]


def norm_discovered_by(issue: dict) -> list[str]:
    """discovered_by 兼容 list 与「A1、A2」字符串两种形态。"""
    d = issue.get('discovered_by') or []
    if isinstance(d, str):
        d = re.split(r'[、,，/／\s]+', d)
    return [x for x in (str(v).strip() for v in d) if x]


# ============================================================================
# v3.5.0：A/B/C 改由「错误程度 × 证据门槛」算出（不再按「影响后果」定级）
#
# 旧口径（v3.4.x 及以前）判据是**后果**：影响技术方案/保护范围 → A，影响清楚支持
# → B，只影响体例 → C。三处病：
#   ①「影响不影响保护范围」是**法律判断**，校对没有证据去做 —— 属越界定级
#     （用户 2026-09-30 明确：「影像技术方案这个本身就是伪命题，这个 skill 的功能
#      是校对」）；
#   ②「程度」是连续量，没有可操作边界 —— 案号 233489 实测同一 `type` 横跨三级
#     （错译 A4 / B8 / C3），分类没把问题分开；
#   ③ 一个字母里压了后果 / 证据 / 来源三个维度，靠前端 `rvTier()` 事后拆，
#     于是侧栏 A7 与卡片 A5 对不上。
#
# 新口径 —— 错误程度 = 违背了哪一项**翻译义务**，全在校对职权内且可逐句核实：
#   Ⅰ 内容错：译文记载的内容与原文不符        （违背「忠实」）
#   Ⅱ 不统一：同一原文词/句式未统一处理        （违背「一致」）
#   Ⅲ 不规范：中文不合专利文体                （违背「规范」）
#
# 证据门槛（第二维度）决定能否落在 A：
#   原文原句（src_text 逐字命中原文）→ Ⅰ 记 A
#   译文本体（依据在译文内部，如同一术语两种译法）→ Ⅰ 记 B（待取证）、Ⅱ 记 B
#   Ⅲ 一律 C，不看证据（语体类问题填的 src_text 只是对照上下文，不是判定依据）
#
# `source=original` 者为「原文缺陷」，**单独成档、不进 ABC** —— 译文本身无错，
# 不得据此建议改译文，只建议向申请人确权。
# ============================================================================

ERR_LEVEL_I, ERR_LEVEL_II, ERR_LEVEL_III, ERR_LEVEL_ORIG = 'Ⅰ', 'Ⅱ', 'Ⅲ', '原文'

# `type` → 错误程度。未登记者按 Ⅲ 兜底并打印告警（宁轻勿重，避免误升 A）。
# 覆盖 `SKILL.md` 与各 agent 实际产出的全部 type；新增 type 时须同步登记。
TYPE_ERROR_LEVEL = {
    # Ⅰ 内容错 —— 译文与原文不符
    '错译': ERR_LEVEL_I,
    '漏译': ERR_LEVEL_I,
    '漏译（数字对账）': ERR_LEVEL_I,
    '漏译（语序/成分）': ERR_LEVEL_I,
    '引用基础缺失': ERR_LEVEL_I,
    '编号/附图标记': ERR_LEVEL_I,
    '引用不一致': ERR_LEVEL_I,
    '引用一致性': ERR_LEVEL_I,   # v4.2.5：原在 Ⅱ 段重复定义（后者覆盖前者）；按「有原文原句即坐实」归 Ⅰ
    '编号/引用一致性': ERR_LEVEL_I,
    '修饰关系（による 修饰方向）': ERR_LEVEL_I,
    '结构错误': ERR_LEVEL_I,
    '结构': ERR_LEVEL_I,
    '保护范围缩小': ERR_LEVEL_I,
    '编号错误': ERR_LEVEL_I,
    '附图标记错误': ERR_LEVEL_I,
    '附图标记': ERR_LEVEL_I,
    # v4.1.0：段对流程的 trans_only 段必产「多译」——原文无对应内容，属内容不符，
    # 与「漏译」同档。此前未登记，按 Ⅲ 兜底成 C 级（实测 /tmp 链路告警）。
    '多译': ERR_LEVEL_I,
    '多译（新增）': ERR_LEVEL_I,
    '新增': ERR_LEVEL_I,
    # Ⅱ 不统一 —— 同一原文词/句式未统一处理
    '术语一致性': ERR_LEVEL_II,
    '术语不一致': ERR_LEVEL_II,
    '术语中文统一': ERR_LEVEL_II,
    '跨段落术语漂移': ERR_LEVEL_II,
    '句式译法一致性': ERR_LEVEL_II,
    '平行句型不一致（通顺性）': ERR_LEVEL_II,
    '所述一致性': ERR_LEVEL_II,
    '擅自添加': ERR_LEVEL_II,
    '衍文/重复': ERR_LEVEL_II,
    '笔误': ERR_LEVEL_II,
    # v4.0.5：逐句语义校对（角色 S）的五类「关系偏移」——一律 Ⅱ 档（→ B）
    '限定强度偏差': ERR_LEVEL_II,
    '集合性质偏差': ERR_LEVEL_II,
    '管辖范围偏差': ERR_LEVEL_II,
    '量化框架偏差': ERR_LEVEL_II,
    '专业义项偏差': ERR_LEVEL_II,
    '语义偏差': ERR_LEVEL_II,
    # v4.0.7：Agent 实测常用但未登记的 type（避免静默兜底到 Ⅲ）
    '中文逻辑': ERR_LEVEL_I,
    '式/符号表达': ERR_LEVEL_II,
    '术语': ERR_LEVEL_II,
    '术语不规范': ERR_LEVEL_II,
    '格式不一致': ERR_LEVEL_III,
    '断句/标点': ERR_LEVEL_III,
    '并列结构': ERR_LEVEL_II,
    '引用基础': ERR_LEVEL_II,
    # Ⅲ 不规范 —— 中文不合专利文体
    '中文语体': ERR_LEVEL_III,
    '句式欧化': ERR_LEVEL_III,
    '指代不明': ERR_LEVEL_III,
    '标点符号': ERR_LEVEL_III,
    '格式': ERR_LEVEL_III,
    '格式规范': ERR_LEVEL_III,
    '漏译（语气）': ERR_LEVEL_III,
    '病句': ERR_LEVEL_II,
    '句子不成立': ERR_LEVEL_II,
    '成分残缺': ERR_LEVEL_II,
    '句式杂糅': ERR_LEVEL_II,
    '其他': ERR_LEVEL_III,
    '长句': ERR_LEVEL_III,
    '表述': ERR_LEVEL_III,
    '跨段不一致': ERR_LEVEL_II,
    # 7d40/44ca/77d4：Agent 实测常用简称与判据维度名
    '平行句型不一致': ERR_LEVEL_II,
    '平行句不一致': ERR_LEVEL_II,
    '句型译法不一致': ERR_LEVEL_II,
    '限定强度': ERR_LEVEL_II,
    '集合性质': ERR_LEVEL_II,
    '管辖范围': ERR_LEVEL_II,
    '量化框架': ERR_LEVEL_II,
    '专业义项': ERR_LEVEL_II,
    '施受与主语': ERR_LEVEL_I,
    '限定关系错误': ERR_LEVEL_I,
    '附图标记归属矛盾': ERR_LEVEL_I,
    '语法错误': ERR_LEVEL_II,
    '逻辑': ERR_LEVEL_I,
    '句子': ERR_LEVEL_III,
    '表达': ERR_LEVEL_III,
    '断句/可读性': ERR_LEVEL_III,
    '数字与单位写法': ERR_LEVEL_III,
    '不符合中文专利文书习惯': ERR_LEVEL_III,
    '不符合中文专利文书习惯的表达': ERR_LEVEL_III,
    # 原文侧 —— 不进 ABC
    '原文缺陷': ERR_LEVEL_ORIG,
    '原文笔误': ERR_LEVEL_ORIG,
    '原文矛盾': ERR_LEVEL_ORIG,
    '原文结构缺陷': ERR_LEVEL_ORIG,
    '引用基础尚存疑（原文缺陷）': ERR_LEVEL_ORIG,
}

ERR_LEVEL_LABEL = {
    ERR_LEVEL_I: '内容错',
    ERR_LEVEL_II: '不统一',
    ERR_LEVEL_III: '不规范',
    ERR_LEVEL_ORIG: '原文缺陷',
}

EV_VERBATIM, EV_TRANS_INTERNAL, EV_NONE = '原文原句', '译文本体', '无'
EV_PAIR = '段对级'  # v4.1.0：trans_only 段的段对级证据

# 未登记 type 的收集器。main() 结束时统一打印 —— 静默兜底会让新 type 悄悄落 C。
UNKNOWN_TYPES: set[str] = set()


def normalize_for_match(s: str) -> str:
    """逐字比对前的归一：去段号标记 + 去全部空白（含全角空格）。"""
    s = re.sub(r'【\s*\d{1,4}\s*】', '', s or '')
    return re.sub(r'[\s\u3000]+', '', s)


def error_level_of(issue: dict) -> str:
    """type → 错误程度（Ⅰ/Ⅱ/Ⅲ/原文）。未登记者按 Ⅲ 兜底并记入告警。"""
    t = (issue.get('type') or '').strip()
    lv = TYPE_ERROR_LEVEL.get(t)
    if lv is None and t:
        # v4.0.16：type 是自由文本，agent 常写复合值（「中文逻辑／成分杂糅」）
        # 或自造词（「句式冗余／特征引导语悬置」）。逐个登记永远追不上，
        # 改为：①按分隔符拆开后逐段精确匹配；②仍无则按关键词归类。
        for part in re.split(r'[／/、,，·]+', t):
            part = part.strip()
            if part and part in TYPE_ERROR_LEVEL:
                lv = TYPE_ERROR_LEVEL[part]
                break
    if lv is None and t:
        for kw, lvl in (('原文', ERR_LEVEL_ORIG),
                        ('漏译', ERR_LEVEL_I), ('错译', ERR_LEVEL_I),
                        ('保护范围', ERR_LEVEL_I),
                        ('术语', ERR_LEVEL_II), ('指代', ERR_LEVEL_II),
                        ('引证', ERR_LEVEL_II), ('引用', ERR_LEVEL_II),
                        ('编号', ERR_LEVEL_II), ('结构', ERR_LEVEL_II),
                        ('格式', ERR_LEVEL_III), ('标点', ERR_LEVEL_III),
                        ('语体', ERR_LEVEL_III), ('句式', ERR_LEVEL_III),
                        ('欧化', ERR_LEVEL_III), ('冗余', ERR_LEVEL_III),
                        ('残缺', ERR_LEVEL_III), ('杂糅', ERR_LEVEL_III),
                        ('笔误', ERR_LEVEL_III), ('残留', ERR_LEVEL_III),
                        ('管辖', ERR_LEVEL_II), ('限定强度', ERR_LEVEL_II),
                        ('量化', ERR_LEVEL_II), ('义项', ERR_LEVEL_II),
                        ('搭配', ERR_LEVEL_III), ('用词', ERR_LEVEL_III),
                        ('语序', ERR_LEVEL_III), ('表述', ERR_LEVEL_III)):
            if kw in t:
                lv = lvl
                break
    if lv is None:
        if t:
            UNKNOWN_TYPES.add(t)
        return ERR_LEVEL_III
    return lv


def evidence_strength(issue: dict, src_norm: str) -> str:
    """证据强度：原文原句 / 译文本体 / 无。

    ⚠️ 只判「**有没有**原文原句」，不等于「这条判定是否成立」。判 A 的门槛是前者 ——
    它可机械校验（`src_text` 是否逐字命中原文），不掺主观。
    """
    s = normalize_for_match(issue.get('src_text') or '')
    if s and src_norm and s in src_norm:
        return EV_VERBATIM
    # v4.1.0：段对流程的 trans_only 段（原文确无对应段）**结构上不可能**有原文原句，
    # 若仍按「无原文原句 → 不坐实」处理，「多译」会被永久压在 B 级。
    # 其证据形态是段对级：① align_paragraphs 判该译文段无对应原文；② trans_text 逐字命中译文。
    # 两条都可机械校验，故等同坐实。
    if str(issue.get('pair_kind') or '') == 'trans_only' \
            and issue.get('trans_verified') is True \
            and normalize_for_match(issue.get('trans_text') or ''):
        return EV_PAIR
    if normalize_for_match(issue.get('trans_text') or ''):
        return EV_TRANS_INTERNAL
    return EV_NONE


BUCKET_ORDER = ["高影响·强", "高影响·中", "高影响·待核", "低影响",
                "已被否定（B 判译文无误）", "原文待确认"]
BUCKET_TITLES = {
    "高影响·强": "高影响 · 高确信",
    "高影响·中": "高影响 · 中确信",
    "高影响·待核": "高影响 · 低确信",
    "低影响": "低影响",
    "已被否定（B 判译文无误）": "已被否定",
    "原文待确认": "原文待确认",
}
BUCKET_SLUG = {c: "b%d" % i for i, c in enumerate(BUCKET_ORDER)}
RANK_MAP = {}


def _withdrawn(issue):
    try:
        from rank_issues import verdict_kind
        return verdict_kind(issue.get('review_verdict')) == 'withdrawn'
    except Exception:
        return False


def load_ranking(path):
    """读 rank_issues.py 的 _ranking.json，优先按 issue_id 索引，兼容回退 (type, description前缀)。"""
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except Exception:
        return {}
    out = {}
    by_id = {}
    for it in data.get('items') or []:
        if not isinstance(it, dict):
            continue
        bucket = str(it.get('bucket') or '')
        if not bucket:
            continue
        iid = str(it.get('id') or it.get('issue_id') or '').strip()
        if iid:
            by_id[iid] = bucket
        key = (str(it.get('type') or ''), str(it.get('description') or '')[:80])
        out[key] = bucket
    if by_id:
        out['__by_id__'] = by_id
    return out


def grade_issue(issue: dict, src_norm: str) -> tuple[str, str, str, str]:
    """按新口径定级，返回 (level, tier, error_level, evidence)。

    - `level` ∈ {A,B,C} —— 供级别徽章与段落对照行首色条使用（原文类也给出级别，
      因为它同样反映「原文硬伤有多硬」）。
    - `tier`  ∈ {A,B,C,orig} —— 修订清单的分档依据；`source=original` 单独成档。

    v3.4.6：若上游 `apply_single_source_review.py` 已给出复核后的分档（`tier_html`），
    **必须优先采用**——否则「独立复核判降级/撤销」的结论会被这里的重算抹平，
    交付分类就退回原判级别，违背「交付分类以复核后级别为准」的硬约束。
    """
    err = error_level_of(issue)
    ev = evidence_strength(issue, src_norm)
    preset = str(issue.get('tier_html') or '').strip()
    if preset in ('A', 'B', 'C', 'orig'):
        return (issue.get('level') or 'C'), preset, err, ev
    if err == ERR_LEVEL_I:
        lvl = 'A' if ev in (EV_VERBATIM, EV_PAIR) else 'B'
    elif err == ERR_LEVEL_II:
        lvl = 'B'
    else:
        lvl = 'C'
    is_orig = str(issue.get('source', 'translation')) == 'original'
    return lvl, ('orig' if is_orig else lvl), err, ev


def _loc_key(issue: dict, default=0):
    """取条目的位置键（段号或权项号）。

    v4.0.8：修「paragraph 键存在但值为 null」导致权项编号全丢的缺陷。
    旧写法 `issue.get('paragraph', issue.get('claim_no', 0))` 只在**键不存在**时才回退；
    agent 常输出 `{"paragraph": null, "claim_no": 5}`（说明书字段留空），
    此时直接返回 None → 整份权项塌进 claim_no=None 一组，报告显示 None、
    且 src_map.get(None) 取不到原文。2026-11-20 用户提供三份报告（232921/232853）
    均为此症状。改为「依序取第一个非空值」。
    """
    for k in ('paragraph', 'para_no', 'claim_no', 'claim'):
        v = issue.get(k)
        if isinstance(v, (list, tuple)):
            # 一条问题跨多项（如 claim_no=[3,4]）：按首个有效位置归组，否则列表作字典键会崩
            v = next((x for x in v if x not in (None, '')), None)
        if v is None or v == '':
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            # f20c：兼容「译文第36段」「第36段」「【0036】」「P36」等字符串段号，提取整数防错成幽灵分组
            _sm = re.search(r"(?:译文|原文)?第\s*0*(\d+)\s*[段项条]|[【\[]\s*0*(\d+)\s*[】\]]|^[Pp]\s*0*(\d+)$", str(v).strip())
            if _sm:
                return int(next(g for g in _sm.groups() if g is not None))
            return v
    return default



def _sents(text: str) -> list[str]:
    import textnorm
    out = []
    for ln in para_mark._strip_mark(text or '').split('\n'):
        out += [x.strip() for x in textnorm.split_sentences(ln) if x.strip()]
    return out


def auto_src_text(trans_q: str, src_para: str, trans_para: str, cap: int = 400) -> tuple[str, str]:
    """v4.8.0：条目没带原文引文时，按译文引文回原文段找对应句；找不到给整段原文。

    返回 (原文, 'sentence'|'paragraph'|'')。只用于报告显示，不参与定级。
    """
    src_para = para_mark._strip_mark(src_para or '').strip()
    if not src_para:
        return '', ''
    q = re.sub(r'（【\d{1,4}】[^）]*）\s*$', '', str(trans_q or '')).strip()
    q = re.split(r'…|\.\.\.', q)[0].strip()
    ts, ss = _sents(trans_para), _sents(src_para)
    k = -1
    for key in (q[:20], q[:10]):
        if len(key) >= 4:
            k = next((i for i, t in enumerate(ts) if key in t), -1)
            if k >= 0:
                break
    if k >= 0 and ss:
        pt = k / max(len(ts) - 1, 1)
        best, bi = -1.0, -1
        for i, x in enumerate(ss):
            v = para_mark._pair_sim(ts[k], x) + 0.1 * (1 - abs(i / max(len(ss) - 1, 1) - pt))
            if v > best:
                best, bi = v, i
        if bi >= 0 and para_mark._pair_sim(ts[k], ss[bi]) >= para_mark.SIM_EVIDENT:
            return ss[bi], 'sentence'
    return (src_para if len(src_para) <= cap else src_para[:cap] + '…'), 'paragraph'


def build_section(section_id: str, title: str, issues: list[dict],
                  src_map: dict[int, str], trans_map: dict[int, str] = None,
                  is_claim: bool = False,
                  term_pairs: list[tuple[str, str]] = None,
                  src_norm: str = '') -> dict:
    """构建 review_data 的一个 section"""
    if trans_map is None:
        trans_map = {}
    if term_pairs is None:
        term_pairs = []
    # ee6d：跨段/平行句条目若挂在组首段但引文不在该段，按引文实际所在段回填正确归属段（AAT 与主技能共用）
    def _reanchor_cross_key(issue, cur_key):
        _tp = str(issue.get('type') or '')
        _by = issue.get('discovered_by') or []
        if isinstance(_by, str):
            _by = [_by]
        # f20c：不仅平行句/跨段路，任意 spec 条目若段号越界、原为「译文第N段」字符串、或 trans_text 不在声明段内而能唯一命中正确段时，均自动归位
        if not trans_map:
            return cur_key
        _is_cross = ('平行句' in _tp or 'parallel_gid' in issue
                     or any(str(b) in ('P', 'A1-cross', 'cross') for b in _by))
        _raw_p = str(issue.get('paragraph') or issue.get('para_no') or '')
        _cur_int_pre = int(cur_key) if str(cur_key).strip().isdigit() else cur_key
        _need_general = (not is_claim) and (
            (_cur_int_pre not in trans_map)
            or ('译文第' in _raw_p)
            or (len(re.sub(r'[\s\u3000，,。、；;：:「」『』“”"\x27（）()\[\]【】]+', '', str(issue.get('trans_text') or ''))) >= 8)
        )
        if not (_is_cross or _need_general):
            return cur_key
        _tq = re.sub(r'[\s\u3000，,。、；;：:「」『』“”"\x27（）()\[\]【】]+', '', str(issue.get('trans_text') or ''))
        if len(_tq) < 4:
            return cur_key
        def _norm_m(s):
            return re.sub(r'[\s\u3000，,。、；;：:「」『』“”"\x27（）()\[\]【】]+', '', str(s or ''))
        cur_int = int(cur_key) if str(cur_key).strip().isdigit() else cur_key
        if cur_int in trans_map and _tq in _norm_m(trans_map[cur_int]):
            return cur_key
        # 先在说明中列出的候选段号/权项号里找
        _desc = str(issue.get('description') or '')
        _pat = r'(?:权|請求項|权利要求|claim)\s*(\d+)' if is_claim else r'【\s*0*(\d+)\s*】'
        for _m in re.finditer(_pat, _desc, re.I):
            _cand = int(_m.group(1))
            if _cand in trans_map and _tq in _norm_m(trans_map[_cand]):
                return _cand
        # 退回全文唯一命中（非跨段条目仅在唯一命中或原段号越界/「译文第N段」时才按最近段归位，防短语误跳）
        _hits = [k for k, v in trans_map.items() if _tq in _norm_m(v)]
        if len(_hits) == 1:
            return _hits[0]
        if _hits and isinstance(cur_int, int) and (_is_cross or (cur_int not in trans_map) or ('译文第' in _raw_p)):
            return min(_hits, key=lambda k: abs(int(k) - cur_int) if str(k).isdigit() else 99999)
        return cur_key

    # 按段落/权项分组
    grouped = defaultdict(list)
    for issue in issues:
        # v3.4.6：兼容 `para_no`（agent 实测字段名）——此前只读 `paragraph`，
        # 缺失时全部落进 key=0，整份报告的分段会塌成一组（静默降级，极难察觉）。
        key = _reanchor_cross_key(issue, _loc_key(issue, default='未定位'))
        grouped[key].append(issue)

    items = []
    bucket_count = {c: 0 for c in BUCKET_ORDER}
    unranked = 0
    hidden_count = 0
    mono_count = 0

    # v3.4.1：key 可能是 int（段号/权项号）也可能是 str（摘要类条目位置写「摘要」），
    # 混在一起 sorted() 会直接 TypeError 崩掉整个报告生成（2026-09-27 案号 233378 实测）。
    # 统一按 (类型序号, 数值/字符串) 排序：数字在前，字符串在后。
    def _sort_key(k):
        if isinstance(k, int):
            return (0, k, '')
        s = str(k).strip()
        if s.isdigit():
            return (0, int(s), '')
        _d = re.search(r'\d+', s)
        return (1, int(_d.group()) if _d else 0, s)

    # 段落对照显示全部段落/权项：无问题的段也出一行（报告里可勾选「只显示有问题的段落」折叠）
    def _nk(k):
        return int(k) if str(k).strip().isdigit() else k
    _have = {_nk(k) for k in grouped}
    _extra = [k for k in set(src_map) | set(trans_map) if _nk(k) not in _have]
    for key in sorted(list(grouped.keys()) + _extra, key=_sort_key):
        issue_list = grouped.get(key, [])
        converted_issues = []
        for issue in issue_list:
            # v4.0.8：复核判「不成立／建议不改」的条目不进正文与段落对照，
            # 只在统计里留数（md 报告的「留档」章节仍会列出）。旧版无此过滤，
            # 撤销条目以 C 级混入正文，是用户反馈「噪声很多」的主要来源之一。
            _rk = (str(issue.get('type') or ''), str(issue.get('description') or '')[:80])
            _bk = RANK_MAP.get(_rk, '')
            # v4.3.11：只丢 hidden；archive（复核撤销/留档）进「已被否定」栏保留，
            # 与 rank_issues.py v4.3.10 的口径一致（否则该栏恒为 0）。
            # 缺 _ranking.json（排序失败）时 RANK_MAP 为空：archive 仍归「已被否定」栏，不静默丢弃。
            if issue.get('display') == 'archive' and not RANK_MAP:
                _bk = '已被否定（B 判译文无误）'
            if issue.get('display') == 'hidden' or (
                    issue.get('display') == 'archive' and '已被否定' not in _bk):
                hidden_count += 1
                continue
            # v3.5.0：级别不再读 agent 给的 `level`，改由「错误程度 × 证据门槛」算出
            # （旧字段仅在 grade_issue 内部不再使用；保留在原始 JSON 里供追溯）。
            level, tier, err_lv, ev = grade_issue(issue, src_norm)
            _iid = str(issue.get('id') or issue.get('issue_id') or '').strip()
            _rk_id_map = RANK_MAP.get('__by_id__', {}) if isinstance(RANK_MAP, dict) else {}
            _rk_key = (str(issue.get('type') or ''), str(issue.get('description') or '')[:80])
            bucket = (_rk_id_map.get(_iid, '') if _iid else '') or RANK_MAP.get(_rk_key, '') or (_bk if issue.get('display') == 'archive' else '')
            # 与 report_template.html 的 isMonoOnly 同口径：默认不渲染的单语提示不计入区块条数
            # 57f5：经 B 回原文核证并补齐有效原文引文（src_text）的 M 条目直接进主表，不再隐藏
            _by = norm_discovered_by(issue)
            _has_verified_src = bool(str(issue.get('src_text') or '').strip())
            _mono = (str(issue.get('source') or 'translation') != 'original'
                     and not _has_verified_src
                     and (_by == ['M'] or (issue.get('route_class') == 'mono_hint' and not _by)))
            if _mono and bucket in bucket_count:
                mono_count += 1
            elif bucket in bucket_count:
                bucket_count[bucket] += 1
            elif RANK_MAP and (issue.get('dup_of') or _withdrawn(issue)):
                # rank_issues 已按「撤销且非留档」出列；重复项也只在主条目处计数。
                # 这里不跳过会以「未排序」混进正文（生产 85 份报告里 36 份出现）。
                hidden_count += 1
                continue
            else:
                unranked += 1
                bucket = ''

            desc = issue.get('description', '')
            _src_txt, _src_auto = str(issue.get('src_text') or ''), ''
            if not _src_txt.strip() and str(issue.get('trans_text') or '').strip():
                _src_txt, _src_auto = auto_src_text(issue.get('trans_text'), src_map.get(key, ''),
                                                    trans_map.get(key, ''))
            converted_issues.append({
                'bucket': bucket,
                'bucket_title': BUCKET_TITLES.get(bucket, '未排序'),
                'bucket_slug': BUCKET_SLUG.get(bucket, 'bnone'),
                'error_level': err_lv,
                'error_level_label': ERR_LEVEL_LABEL.get(err_lv, ''),
                'evidence': ev,
                'source': issue.get('source', 'translation'),
                'type': issue.get('type', ''),
                'text': desc,
                # v3.4.5：三色高亮报告所需的两字段
                'reason_short': reason_short(desc),
                'src_hl': jp_anchors(issue, term_pairs),
                # 可信度旁证：发现路径（v3.5.0 起**不参与分档**，只作徽章）
                'discovered_by': norm_discovered_by(issue),
                'route_class': issue.get('route_class', ''),
                'suggestion': issue.get('suggestion', ''),
                'replacements': issue.get('replacements') or [],
                'after_text': issue.get('after_text') or '',
                'revision_mode': issue.get('revision_mode') or '',
                'highlight': str(issue.get('trans_text') or '')[:30],
                'src_text': _src_txt,
                'src_auto': _src_auto,
                'src_verified': _has_verified_src,
                'trans_text': issue.get('trans_text', ''),
            })

        _ord = {c: i for i, c in enumerate(BUCKET_ORDER)}
        converted_issues.sort(key=lambda x: _ord.get(x.get('bucket'), len(_ord)))
        item = {
            'issues': converted_issues,
        }
        if is_claim:
            item['claim_no'] = key
            item['text'] = src_map.get(key, '')
            item['translation'] = trans_map.get(key, '')
        else:
            item['para_no'] = key
            item['original'] = src_map.get(key, '')
            item['translation'] = trans_map.get(key, '')
        # Method B：若存在结构化 replacements / after_text，用完整现译做确定性校验
        try:
            _sd = str(Path(__file__).resolve().parent)
            if _sd not in sys.path:
                sys.path.insert(0, _sd)
            import fill_revisions as _fr
            _ft_chk = re.sub(r'^\s*[【\[]\s*[0-9０-９]{1,4}\s*[】\]]\s*', '', str(trans_map.get(key, '') or '')).strip()
            for _it_chk in item.get('issues') or []:
                if _it_chk.get('source') == 'original' or _it_chk.get('bucket') == '已被否定（B 判译文无误）':
                    continue
                if _it_chk.get('replacements') or _it_chk.get('after_text'):
                    _rv = _fr.resolve_revision(
                        _ft_chk or _it_chk.get('trans_text') or '',
                        replacements=_it_chk.get('replacements'),
                        after_text=_it_chk.get('after_text'),
                        suggestion=_it_chk.get('suggestion') or '',
                    )
                    if _rv:
                        _it_chk.update(_rv)
                    else:
                        _it_chk['replacements'] = []
                        _it_chk['after_text'] = ''
                        _it_chk['revision_mode'] = ''
        except Exception:
            pass
        items.append(item)

    summary_parts = []
    _seg_n = max(len(src_map), len(trans_map))
    _no_src = (not src_map and bool(trans_map))
    if is_claim:
        summary_parts.append(f'共 {_seg_n} 条权利要求' + ('（无原文，仅单语通读）' if _no_src else ''))
    else:
        summary_parts.append(f'说明书共 {_seg_n} 段' + ('（无原文，仅单语通读）' if _no_src else ''))
    # v3.5.0：分四档报数（原文缺陷单列，不占 ABC 名额）
    _bdesc = '，'.join(f'{BUCKET_TITLES[c]} {bucket_count[c]} 条'
                       for c in BUCKET_ORDER if bucket_count[c]) or '无'
    summary_parts.append(f'发现问题：{_bdesc}')
    if mono_count:
        summary_parts.append(f'另有仅单语路提示 {mono_count} 条（默认不显示，地址后加 ?mono=1 查看）')
    if unranked:
        _why_unr = '未参与排序（复核不成立/被排除）' if RANK_MAP else '缺 _ranking.json'
        summary_parts.append(f'另有 {unranked} 条未参与六栏排序（{_why_unr}）')

    return {
        'id': section_id,
        'title': title,
        'summary': '，'.join(summary_parts),
        'claims' if is_claim else 'paragraphs': items,
    }


# v3.4.7：**术语表维护动作**不列入校对报告。
# 用户 2026-09-29 明确要求：「建议回写到术语表 这种项目不显示」。
# 来源是 check_cross_consistency.py 的 `claim_missing_in_terminology` 组（建议恒为
# 「建议回写到术语表」）—— 它的动作是**维护术语表**，不是改译文；混进修订清单会让客户
# 误以为是译文问题。案号 233489 实测：交叉一致性章节 8 条全部属于该类，且案卷自身口径
# （full-review.md）早已把它们计入「不展示 8 条」，而 HTML 却渲染成 8 张 C 级卡片 ——
# 同一份材料两处口径相反。剔除后该章节自然不渲染，报告回到 74 条。
# 需要查看/回写时：加 `--include-writeback`，或直接读 `_cross_consistency.json` 原始输出。
WRITEBACK_ACTION = '建议回写到术语表'


def is_terminology_writeback(description: str, suggestion: str) -> bool:
    """判据：描述或建议**本身就是**「建议回写到术语表」这一术语表维护动作。

    只认「开头即该动作」，不做关键词包含 —— 否则「术语表规定 X→Y，译文未采用」这类
    **真·译文问题**（描述里也含「术语表」）会被误删。
    """
    for s in (suggestion, description):
        s = (s or '').strip().lstrip('【[（(')
        if s.startswith(WRITEBACK_ACTION):
            return True
    return False


def build_consistency_items(cross: dict, include_writeback: bool = False,
                            skipped: list | None = None) -> list[dict]:
    """把 check_cross_consistency.py 的 JSON 结果规范化为 HTML 模板消费的
    `consistency_items` 结构：[{term_pair, description, issues:[{level,text,suggestion}]}]

    v3.4.7：默认**剔除「建议回写到术语表」类条目**（见 `WRITEBACK_ACTION` / `is_terminology_writeback()`）。
    用户 2026-09-29 明确要求「建议回写到术语表 这种项目不显示」—— 案号 233489 实测该组 8 条
    全部被渲染成 C 级卡片，而案卷自身口径（full-review.md）早已把它们计入「不展示 8 条」，
    于是同一份材料在 HTML 与 md 两处口径相反。剔除后交叉一致性章节自然不渲染，报告回到 74 条。
    需要看它们时加 `--include-writeback`，或直接读 `_cross_consistency.json` 原始输出。

    v3.2.7：此前本函数不存在，代码直接读取 cross['items']，而
    check_cross_consistency.py 实际输出的键是 conflicts /
    spec_missing_in_claim / claim_missing_in_terminology / ok_items
    （且 HTML 模板消费的键是 section['consistency_items']），三方 schema 漂移
    导致交叉一致性章节被静默丢弃。现同时兼容旧 'items' 结构与真实 schema。
    """
    if 'items' in cross:
        return cross['items']

    items: list[dict] = []

    for c in cross.get('conflicts', []) or []:
        original = c.get('original', '')
        spec_zh = c.get('spec_translation', '')
        claim_zh = c.get('claim_translation', '')
        suggestion = c.get('suggestion', '')
        items.append({
            'term_pair': f'{original}（说明书：{spec_zh} ／ 权利要求：{claim_zh}）',
            'description': suggestion,
            'issues': [{
                'level': 'B',
                'tier': 'B',
                'error_level': ERR_LEVEL_II,
                'error_level_label': '不统一',
                'evidence': EV_TRANS_INTERNAL,
                'source': 'translation',
                'text': '同一日文术语在说明书与权利要求中使用了不同译法',
                'suggestion': suggestion,
            }],
        })

    for c in cross.get('spec_missing_in_claim', []) or []:
        original = c.get('original', '')
        spec_zh = c.get('spec_translation', '')
        note = c.get('note', '权利要求中未使用该标准译法')
        items.append({
            'term_pair': f'{original} → {spec_zh}',
            'description': note,
            'issues': [{
                'level': 'B',
                'tier': 'B',
                'error_level': ERR_LEVEL_II,
                'error_level_label': '不统一',
                'evidence': EV_TRANS_INTERNAL,
                'source': 'translation',
                'text': note,
                'suggestion': f'权利要求中改用说明书标准译法「{spec_zh}」',
            }],
        })

    for c in cross.get('claim_missing_in_terminology', []) or []:
        original = c.get('original', '')
        claim_zh = c.get('claim_translation', '')
        suggestion = c.get('suggestion', '建议回写到术语表')
        items.append({
            'term_pair': f'{original} → {claim_zh}',
            'description': suggestion,
            'issues': [{
                'level': 'C',
                'tier': 'C',
                'error_level': ERR_LEVEL_III,
                'error_level_label': '不规范',
                'evidence': EV_TRANS_INTERNAL,
                'source': 'translation',
                'text': '权利要求新增关键术语未回写术语表',
                'suggestion': suggestion,
            }],
        })

    # v3.3.8 新增第 4 组：术语表未落实（实际译法 ≠ 术语表规定译法）。
    # ⚠️ 刻意**不挂 `issues[]`**：这些条目来自确定性脚本比对，没经过模型核销，
    #    挂上 issues 会被 _grade_counts / 前端「确认数」当成已定级问题计数，
    #    等于把「待人工确认」冒充成「已核实的缺陷」。故只作展示行。
    for d in cross.get('termbase_deviations', []) or []:
        original = d.get('original', '')
        side = d.get('side', '')
        used = d.get('translation', '')
        std = d.get('standard_in_terminology', '')
        note = d.get('note', '')
        desc = (f'实际译作「{used}」，术语表规定 {std}。'
                f'这不等于译错 —— 可能是语境适配（agent 已论证）或术语表本身待修订，'
                f'请人工裁决。')
        if note:
            desc += f'　agent 备注：{note}'
        items.append({
            'term_pair': f'{original}（{side}）',
            'description': desc,
            'issues': [],
        })

    # v3.4.5：把 term_pair 一并挂到内层 issue 上 —— 修订清单卡片对交叉一致性条目
    # 没有段号可定位，只能以「检查项 + 建议」两行呈现，需要这个字段跟着条目走。
    for it in items:
        for iss in it.get('issues', []):
            iss.setdefault('term_pair', it.get('term_pair', ''))

    # v3.4.7：默认剔除「建议回写到术语表」类条目（术语表维护动作 ≠ 译文问题）
    if not include_writeback:
        kept = []
        for it in items:
            sug = '；'.join(str(i.get('suggestion') or '') for i in it.get('issues', []))
            if is_terminology_writeback(it.get('description') or '', sug):
                if skipped is not None:
                    skipped.append(it)
            else:
                kept.append(it)
        items = kept

    return items


def main():
    parser = argparse.ArgumentParser(description='Step 6 报告数据生成器')
    parser.add_argument('--case-no', required=True)
    parser.add_argument('--src', required=True)
    parser.add_argument('--trans', required=True)
    parser.add_argument('--spec-issues', nargs='+', default=[])
    parser.add_argument('--claim-issues', nargs='+', default=[])
    parser.add_argument('--challenges', nargs='+', default=[])
    parser.add_argument('--cross-consistency', default=None)
    parser.add_argument('--include-writeback', action='store_true',
                        help='把「建议回写到术语表」类条目也放进报告。默认**不放** —— '
                             '这类条目是术语表维护动作，不是译文问题（v3.4.7，用户要求）。')
    parser.add_argument('--terminology', default=None,
                        help='案件术语表（md 表格 / TSV / CSV）。用于在「原文」列反查并'
                             '着色对应的日文术语锚点；不传则该列表只在 source=original 时着色。')
    parser.add_argument('--ranking', default=None,
                        help='rank_issues.py 的 _ranking.json：按六栏（影响×确信度）排序与标注')
    parser.add_argument('--parallel-dir', default=None,
                        help='v4.6.3：_parallel_variants_*.json / _cross_para_*.json 所在目录（默认 -o 所在目录）')
    parser.add_argument('--preflight', action='store_true',
                        help='只校验不写产物（v4.6.8）：报告阶段反复重跑时用，避免覆盖已完成的数据')
    parser.add_argument('--no-dedup', action='store_true',
                        help='不做同位置/同型条目折叠（供 AAT 保留全部重复条目）')
    parser.add_argument('-o', '--output', required=True)
    args = parser.parse_args()
    global RANK_MAP
    RANK_MAP = load_ranking(args.ranking)

    src_text = Path(args.src).read_text(encoding='utf-8')
    trans_text = Path(args.trans).read_text(encoding='utf-8')
    src_spec, src_claims = split_spec_claims(src_text)
    trans_spec, trans_claims = split_spec_claims(trans_text)
    # v4.8.0：finalize_report 传的是已拆好的 原文/译文_spec.txt，其中没有权利要求 →
    # 报告权利要求栏原文、译文整栏为空。此时读同目录的 原文/译文_claims.txt。
    for _side, _name in (('src', '原文_claims.txt'), ('trans', '译文_claims.txt')):
        _cur = src_claims if _side == 'src' else trans_claims
        _sib = Path(args.src if _side == 'src' else args.trans).resolve().parent / _name
        if not _cur.strip() and _sib.is_file():
            _txt = _sib.read_text(encoding='utf-8')
            if _side == 'src':
                src_claims = _txt
            else:
                trans_claims = _txt

    spec_paras = split_paragraphs(src_spec)
    trans_spec_paras = split_paragraphs(trans_spec)
    claim_paras = split_claims(src_claims)
    # HTML 报告应显示译文全文。v4.2.5：译文解析失败时旧版直接拿**原文**顶替，
    # 报告里「译文」列出现日文却无任何标记，用户核对时会被误导（233853 复现）。
    # 现在保留回退但打标，让渲染层能显示「译文未解析」。
    _tc = split_claims(trans_claims)
    trans_claims_unparsed = not _tc
    if trans_claims_unparsed and trans_claims.strip():
        print('[WARN] 译文权利要求解析失败，报告「译文」列将回退显示原文；'
              '请核对译文_claims.txt 的权项标记', file=sys.stderr)
    trans_claim_paras = _tc or claim_paras

    spec_data_list = load_json_list(args.spec_issues)
    claim_data_list = load_json_list(args.claim_issues)
    challenge_data_list = load_json_list(args.challenges)

    # v3.2.7：判定某 scope 是否真的被审阅过。
    # 单 scope 运行（scope=claim 或 scope=spec）时，缺失一侧需传空占位 issues JSON
    # 以绕过脚本的强制参数检查；但该占位若被当成"已校对且 0 问题"渲染，
    # 会在 HTML 中产生"说明书共 N 段，发现问题 0"的**虚假保证**。
    # 判据：声明范围 total == 0 且无任何 issue → 视为未审阅，跳过该 section。
    def _scope_audited(data_list, issues):
        if issues:
            return True
        if not data_list:
            return False
        # v4.2.5：coverage 键存在但值为 null 时旧写法 None.get 直接崩
        totals = [(d.get('coverage') or {}).get('total', 0) for d in data_list
                  if isinstance(d, dict)]
        return any((t or 0) > 0 for t in totals)

    # v4.2.5：load_json_list 允许顶层数组（元素即 issue），此处旧写法只认 {issues:[...]}，
    # 数组形态会被 d.get('issues') 取成 [] → 全部条目静默消失、报告显示 0 条。
    def _flatten(dl):
        out = []
        for d in dl:
            if not isinstance(d, dict):
                continue
            if isinstance(d.get('issues'), list):
                out.extend(d['issues'])
            elif any(k in d for k in ('type', 'paragraph', 'claim_no', 'para_no')):
                out.append(d)          # 元素本身就是一条 issue
        return out

    spec_issues = _flatten(spec_data_list)

    claim_issues = _flatten(claim_data_list)

    # B agent challenges 可能混合说明书和权利要求，按 claim_no/scope 自动分类
    all_challenge_issues = extract_issues(challenge_data_list)
    spec_from_challenges, claim_from_challenges = classify_issues(all_challenge_issues)
    spec_issues.extend(spec_from_challenges)
    claim_issues.extend(claim_from_challenges)
    _pm_ws = next((Path(p).resolve().parent for p in (args.spec_issues or []) + (args.claim_issues or [])), None)
    spec_issues = pattern_merge.apply(spec_issues, ws=_pm_ws, no_dedup=args.no_dedup)
    claim_issues = pattern_merge.apply(claim_issues, ws=_pm_ws, no_dedup=args.no_dedup)

    sections = []
    term_pairs = load_terminology(args.terminology)
    # v3.5.0：逐字校验用的原文全文（去段号与空白）。判 A 的门槛是「src_text 能否在
    # 原文里逐字命中」，故必须拿整个 scope 的原文来比对，而不是单段。
    spec_norm = normalize_for_match(src_spec)
    claim_norm = normalize_for_match(src_claims)
    if _scope_audited(spec_data_list, spec_issues):
        sections.append(build_section('spec', '说明书校对', spec_issues,
                                      spec_paras, trans_spec_paras, is_claim=False,
                                      term_pairs=term_pairs, src_norm=spec_norm))
    if _scope_audited(claim_data_list, claim_issues):
        sections.append(build_section('claim', '权利要求校对', claim_issues,
                                      claim_paras, trans_claim_paras, is_claim=True,
                                      term_pairs=term_pairs, src_norm=claim_norm))

    # 交叉一致性
    cross = load_json(args.cross_consistency)
    if cross and isinstance(cross, dict):
        writeback: list = []
        consistency_items = build_consistency_items(
            cross, include_writeback=args.include_writeback, skipped=writeback)
        if consistency_items:
            sections.append({
                'id': 'consistency',
                'title': '交叉一致性检查',
                'summary': f'发现 {len(consistency_items)} 项术语/编号冲突',
                'consistency_items': consistency_items,
            })
        if writeback:
            print(f'  · 术语表维护类条目 {len(writeback)} 条未列入报告'
                  f'（「{WRITEBACK_ACTION}」，非译文问题；原始数据见 _cross_consistency.json）')

    # v4.6.3：中文体例统一建议（A1 跨段汇总遍判「统一」的同源异译组，按组列全部位置）
    try:
        from detect_parallel_variants import load_style_items
        _pdir = Path(args.parallel_dir) if args.parallel_dir else Path(args.output).resolve().parent
        style_items = load_style_items(_pdir)
    except Exception as _e:  # 体例栏出错不得拖垮报告
        print(f'[WARN] 中文体例统一建议未生成：{type(_e).__name__}: {_e}', file=sys.stderr)
        style_items = []
    if style_items:
        sections.append({
            'id': 'style_unify',
            'title': '中文体例统一建议',
            'summary': (f'{len(style_items)} 组 · 同一原文在中文侧出现两种以上写法。'
                        '不影响保护范围、不改也合法；同一文件内并用两种写法影响观感，建议按下表统一。'),
            'style_items': style_items,
        })

    review_data = {
        'case_no': args.case_no,
        'sections': sections,
    }

    out_path = Path(args.output)
    if getattr(args, 'preflight', False):
        print('[preflight] 跳过写盘：%s（校验通过才可去掉该参数正式生成）' % out_path)
    else:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump(review_data, f, ensure_ascii=False, indent=2)

    # v4.0.8：改报「进入报告的正条数」——旧版报原始 issue 数，
    # 复核判「不成立／建议不改」的条目虽已被过滤，仍被计入，数字对不上。
    _vis = {'spec': 0, 'claims': 0}
    _hid = 0
    for sec in sections:
        _k = 'paragraphs' if sec['id'] == 'spec' else 'claims'
        for _item in sec.get(_k, []) or []:
            _vis['spec' if sec['id'] == 'spec' else 'claims'] += len(_item.get('issues') or [])
    for _i in (spec_issues + claim_issues):
        if _i.get('display') == 'hidden':
            _hid += 1
    # v4.6.9（C1）：stdout 只留一行 JSON，详细统计落 summary.txt。
    # 原先是 5~8 行中文，每次调用都随上下文重发（本脚本单案被调 12 次）。
    _lines = [f'报告数据已生成: {args.output}',
              f'说明书问题: {_vis["spec"]}' + (f'（另有 {_hid} 条留档未列入）' if _hid else ''),
              f'权利要求问题: {_vis["claims"]}']

    # v3.5.0：分档计数（与前端 renderStats() 同源 —— 都读 tier 字段）
    _cnt = {c: 0 for c in BUCKET_ORDER}
    for sec in sections:
        for key in ('paragraphs', 'claims'):
            for item in sec.get(key, []) or []:
                for iss in item.get('issues', []) or []:
                    _cnt[iss.get('bucket')] = _cnt.get(iss.get('bucket'), 0) + 1
    _buckets = {c: _cnt.get(c, 0) for c in BUCKET_ORDER}
    _lines.append('六栏（影响×确信度）：' + ' / '.join(
        f'{BUCKET_TITLES[c]} {_cnt.get(c, 0)}' for c in BUCKET_ORDER))
    if UNKNOWN_TYPES:
        _lines.append('未登记错误程度的 type（已按 Ⅲ 兜底）：' + '、'.join(sorted(UNKNOWN_TYPES)))
    _sum = out_path.parent / '_build_review_data.summary.txt'
    try:
        _sum.write_text('\n'.join(_lines), encoding='utf-8')
    except OSError:
        _sum = None
    print(json.dumps({'ok': True, 'out': str(out_path), 'spec': _vis['spec'],
                      'claims': _vis['claims'], 'hidden': _hid, 'buckets': _buckets,
                      'unknown_types': sorted(UNKNOWN_TYPES),
                      'summary': str(_sum) if _sum else None}, ensure_ascii=False))


if __name__ == '__main__':
    main()