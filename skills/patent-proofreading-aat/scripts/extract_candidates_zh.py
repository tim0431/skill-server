#!/usr/bin/env python3
"""
中文专利术语候选提取器（v4.0.0 新增）

用于「原文 = 中文」的方向（如 中文原稿 → 日文译文）。产出的是
「中文原文 → 日文译文」术语表，字段语义与 ja/en 版**相反**，见下。

为什么需要单独一支
----------------
v3.x 只有 extract_candidates_ja.py（日语）与 extract_candidates_en.py（英语），
SKILL.md Step 1 的判断是「原文含片假名 → ja；否则 → en」。中文原文既无片假名，
也几乎无拉丁词，会被 ELSE 兜到**英文**提取器（正则按 [A-Za-z] 切词、法律用语表
是 comprising/wherein），产出几乎全是噪声。本脚本补齐中文支。

字段语义（沿用同一 CSV schema，便于 score_candidates / filter_by_llr /
confirm_terminology 等下游脚本零改动复用）
  original    : 中文原稿中的技术术语（**原文侧**）
  zh_hint     : 日文译文线索。--translation 传日文译文时自动填充行对齐线索；
                无译文时留空，由 AI 在语义确认阶段补。
                （字段名沿用 ja/en 版以兼容下游；中文方向下它承载的是「日文译文」）
  category    : 技术主体 / 部件结构 / 动作操作 / 参数属性 / 法律用语 / 附图标记
  confidence  : HIGH / MED / LOW（仅排序提示；v2.5.0 起不影响是否进入候选池）
  source      : rule:legal / rule:abbr / rule:symbol / rule:mix / rule:cjk /
                rule:alphanum / rule:prefixed
  parent      : 更长的父词（子串关系；保留底层词，不删除）

中文专属信号（日语版没有的）
  1. 括注缩写对：「磁共振成像（MRI）」「实际翻转角法（AFI）」
                   「磁共振成像（以下，称为MRI）」→ 全称与缩写各出一条并互为线索
  2. CJK + 拉丁混合词：「MRI图像」「k空间」「T1加权图像」「B1映射」——中文专利高频
  3. 中文法律套语：「其特征在于」「包括」「所述」「一种」「根据权利要求」
  4. 附图标记：「【附图标记说明】」段内「数字+术语」条目，及「图1」「式1」「数1」
  5. 中文前缀剥离：「所述」「该」「上述」「前述」「本发明的」「本实施方式的」

使用方式：
  python3 extract_candidates_zh.py 原文.txt [--translation 日文译文.txt] -o candidates.csv
  python3 extract_candidates_zh.py 原文.txt -t internal_terminology.md --new-only
"""
from __future__ import annotations  # v4.2.0：3.9 下注解不求值，避免 `list | None` 导入即 TypeError
import textnorm

import argparse
import csv
import re
import sys
from pathlib import Path
from collections import defaultdict


# ── 正则规则 ──────────────────────────────────────────────────

# 汉字技术词（2-12字）——保留作为口径声明与自检用；
# 实际切词走 cjk_segments() + iter_cjk_candidates()（先断从句再切词，见该函数注释）
RE_CJK_TECH = re.compile(r'[\u4e00-\u9fff]{2,12}')

# 混合词：拉丁 + 汉字（如 MRI图像、k空间、T1加权图像）
# 拉丁部分要求是「缩写/编号」形态（全大写、单字母、或字母+数字），汉字尾限 1-4 字；
# 过宽的 [A-Za-z]{0,7} 会把 "image表示预扫描的相控" 这类从句吞进来。
RE_MIX_LATIN_CJK = re.compile(
    r'(?P<lat>[A-Z][A-Z0-9]{1,7}|[A-Za-z]|[A-Za-z][0-9]{1,2})(?P<cjk>[\u4e00-\u9fff]{1,4})'
)

# 括注缩写对
#   A：中文全称（拉丁缩写）          磁共振成像（MRI） / 实际翻转角法（AFI）
#   B：拉丁缩写（中文全称）          MRI（磁共振成像）
#   C：中文全称（中文简称）          发射磁场不均匀性（B1不均匀性）之外的纯中文简称
#   D：中文全称（以下，称为X）        磁共振成像（以下，称为MRI）
RE_ABBR_A = re.compile(r'([\u4e00-\u9fff]{2,20})\s*[（(]\s*([A-Za-z][A-Za-z0-9\-]{0,11})\s*[)）]')
RE_ABBR_B = re.compile(r'([A-Za-z][A-Za-z0-9\-]{0,11})\s*[（(]\s*([\u4e00-\u9fff]{2,20})\s*[)）]')
RE_ABBR_C = re.compile(r'([\u4e00-\u9fff]{4,20})\s*[（(]\s*([\u4e00-\u9fff]{2,8})\s*[)）]')
RE_ABBR_D = re.compile(
    r'([\u4e00-\u9fff]{2,20})\s*[（(]\s*以下[，,]?\s*(?:称为|称作|简称)\s*'
    r'([A-Za-z0-9\u4e00-\u9fff]{1,12})\s*[)）]'
)

# 图/式/数 编号
RE_FIGURE_REF = re.compile(r'(?:图|式|数|表)[0-9０-９]{1,3}')

# 拉丁缩写/编号（2-10 位大写字母，或 字母+数字 组合）
RE_ALPHANUM = re.compile(r'[A-Z]{2,10}\b|[A-Z][0-9]{1,2}\b')

# 附图标记段标题
RE_SYMBOL_SECTION = re.compile(r'【[^】]*(?:附图标记|符号说明|附图说明|标记说明)[^】]*】')

# 中文前缀（剥离后保留主词）
PREFIXES_ZH = ['所述', '上述', '前述', '该', '本发明的', '本实施方式的',
               '本实施形态的', '本申请的', '本实施例的', '本实施方式中',
               '所提到的', '该些', '一个', '一种']

# 技术后缀（提升置信度；含单字后缀，用于嵌套术语的「后/前片段」抽取）
TECH_SUFFIXES_ZH = [
    # 多字后缀
    '装置', '设备', '系统', '单元', '模块', '电路', '器件', '组件', '机构', '部件',
    '构件', '元件', '要素', '手段', '结构', '面板', '基板', '介质', '接口',
    '电极', '端子', '开关', '线圈', '传感器', '探头', '天线', '透镜', '磁体',
    '信号', '电压', '电流', '电阻', '电容', '电感', '脉冲', '梯度', '磁场',
    '图像', '数据', '参数', '系数', '矩阵', '向量', '函数', '模型', '算法',
    '空间', '区域', '部位', '位置', '方向', '角度', '温度', '压力', '速度',
    '时间', '频率', '振幅', '相位', '序列', '映射', '程序', '步骤', '方法',
    '控制', '检测', '转换', '放大', '输出', '输入', '连接', '驱动', '动作', '状态',
    '不均匀性', '均匀性', '翻转角', '扫描', '重建', '校正', '加权',
    '滤波', '方程', '公式', '定理', '通道', '载波', '调制', '编码', '解码',
    # 单字后缀（「全身线圈图像」→ 靠它取回「全身线圈」）
    '性', '率', '度', '量', '值', '法', '部', '器', '图', '表', '面', '体',
    '板', '片', '层', '线', '轴', '孔', '穴', '壁', '计', '数', '差', '比',
    '型', '压', '流', '温', '圈', '组', '端',
]

# 单字后缀单独拆出来：只对短词给 HIGH，否则任何以「部/面/体/器」收尾的从句都会被顶成 HIGH
SUFFIXES_ZH_MULTI = tuple(s for s in TECH_SUFFIXES_ZH if len(s) > 1)
SUFFIXES_ZH_SINGLE = frozenset(s for s in TECH_SUFFIXES_ZH if len(s) == 1)

# CJK+拉丁混合词中，汉字尾必须是名词性尾（否则多为从句残尾，如「WBC向被检体发」）
MIX_TAILS_ZH = (
    '图像', '空间', '值', '脉冲', '信号', '线圈', '磁场', '序列', '映射', '加权',
    '系数', '参数', '方法', '装置', '电路', '系统', '单元', '数据', '模型', '算法',
    '矩阵', '向量', '函数', '频谱', '波形', '编码', '重建', '校正', '梯度', '相位',
    '振幅', '频率', '角度', '法', '部', '器', '计', '图', '表', '率', '度', '量',
)

# 法律用语（固定收录，置信度 HIGH；zh_hint 给出日文对应译法）
LEGAL_TERMS_ZH = [
    ('其特征在于', 'ことを特徴とする'),
    ('根据权利要求', '請求項に記載の'),
    ('如权利要求', '請求項に記載の'),
    ('权利要求', '請求項'),
    ('一种', '〜に係る'),
    ('所述', '前記'),
    ('上述', '上記'),
    ('前述', '前記'),
    ('包括', '備える／含む'),
    ('包含', '含む'),
    ('由以下步骤组成', '以下の工程からなる'),
    ('由以下部分组成', '以下のものからなる'),
    ('由...组成', 'からなる'),
    ('具有', '有する'),
    ('用于', '〜するための'),
    ('技术方案', '技術方案'),
]

# 常见动作动词（提升汉字词置信度）
ACTION_VERBS_ZH = [
    '供给', '提供', '连接', '切换', '分离', '检测', '控制', '转换', '放大',
    '驱动', '输出', '输入', '遮断', '导通', '充电', '放电', '操作', '按压',
    '旋转', '升降', '移动', '定位', '固定', '开闭', '嵌合', '抵接', '贯通',
    '设置', '配置', '插设', '插入', '安装', '装配', '支持', '保持', '覆盖',
    '包围', '感知', '感测', '获取', '取得', '算出', '计算', '测量', '确定',
    '决定', '判定', '选择', '生成', '执行', '施加', '调整', '变更', '校正',
    '重建', '采集', '处理', '显示', '存储', '读取', '写入', '校正', '重排',
]

# 排除词：常见非术语汉字词（仍允许作为子串出现）
# 注意：不放入 包括/包含/所述/上述/前述 —— 它们是法律用语，已在前一步固定收录
EXCLUDE_ZH = {
    '以上', '以下', '以内', '以外', '情况', '方法', '部分', '全体', '各自', '分别',
    '一方面', '另一方面', '前者', '后者', '第一', '第二', '第三', '多个', '单个',
    '预定', '适当', '对应', '关系', '构成', '实施', '方式', '实现', '此时',
    '因此', '从而', '此外', '另外', '并且', '而且', '但是', '如果', '由于',
    '通过', '根据', '基于', '对于', '关于', '其中', '下述', '所谓', '即可',
    '能够', '可以', '需要', '进行', '形成', '成为', '得到', '存在', '发生',
    '使用', '利用', '作为', '所有', '任何', '每个', '多个', '至少', '例如',
    '进而', '而后', '接着', '首先', '其次', '最后', '其一', '其二',
}

# 附图标记条目中不应被视为术语的段首词
SYMBOL_REJECT_PREFIX = ('权利要求', '根据', '如权', '图', '式', '数', '表', '以下', '上述')

# 缩写括号内容中明显非术语的词
ABBR_REJECT = {'图1', '图2', '图3', '图4', '图5', '式1', '式2', '式3', '数1', '数2'}


# ── 术语合理性闸门 ────────────────────────────────────────────
# 中文无空格，正则切出的 CJK 串经常横跨从句（如「并将转换后的数字信号供给至处理电路」）。
# 这里用两道闸门兜住：① 单字虚词（几乎不会出现在技术术语内部）② 多字从句词。
# 闸门对 rule:cjk / rule:mix / rule:symbol / rule:abbr 统一生效，
# 宁可少收（漏检由 LLM 通路兜底）也不要让 AI 在语义确认阶段被从句淹没。

# ① 虚词字：出现在词的任何位置即判为非术语；同时也是断句点。
#    刻意排除「向/对/使/被/从」的裸字风险，改由 FUNC_EXCEPTIONS 保护
#    （方向、取向、对象、相对、使用、被检体、从属 都是合法术语）
FUNC_CHARS = set('的了吗着是也都就与及或从向在为由对于将把使被以而且并则若如等至来去此其仅却故乃亦又')

# ② 术语例外词：出现时，其内部的虚词字**不算虚词**（既不断句、也不否决）
FUNC_EXCEPTIONS = (
    '相对', '对称', '对准', '对象', '对应', '对向',
    '方向', '取向', '向量', '径向', '轴向', '周向', '法向', '倾向',
    '横向', '纵向', '朝向', '双向', '单向', '反向', '正向', '周方向',
    '从属', '被检体', '使用', '以上', '以下', '以内',
)

# ③ 多字从句词：作为子串出现即判为非术语，同时也是断句点
CLAUSE_WORDS = (
    '本发明', '本申请', '本实施方式', '本实施形态', '本实施例', '本发明中',
    '上述', '所述', '下述', '其中', '因此', '从而', '例如', '如下', '如图',
    '此外', '另外', '然后', '接着', '首先', '其次', '最后', '并且', '而且',
    '但是', '如果', '由于', '通过', '根据', '包括', '包含', '进行', '能够',
    '可以', '需要', '作为', '对于', '关于', '以及', '使得', '优选', '进一步',
    '特别', '尤其', '如下述', '如下式', '如上', '据此', '即', '也即', '也就是说',
    '本公开', '本方式', '本形态', '构成', '设置成', '用来', '用于', '成为',
    '出现', '呈现', '具备', '存在', '发生', '得到', '形成',
)

# ④ 不宜作为术语开头 / 结尾的字
REJECT_START_CHARS = set('的了是也和与及或则若等')
REJECT_END_CHARS = set('的了是也和与及或则若等在进行为由于从向对将把使被以')

# ⑤ 片段两侧残留的修饰/方位成分 —— cjk_segments 只按虚词切断，
#    片段两端仍会残留「一种」「中所」这类成分，使 iter_cjk_candidates 的截断落在词内部
#    （一种信号处理方法 → 号处理方法）。先削掉，再切词。
TAIL_CONTEXT_ZH = (
    '中所述', '中所', '一起', '同样地', '同样', '分别', '各自',
    '之间', '之内', '之中', '为止', '附近', '周边', '一侧', '两者',
)
TAIL_CHARS_ZH = set('中内里外前后上下所含此该')

# 最长化判定的频次下限：低于此频次的子串即使「更长候选压不过它」也不收，
# 避免短文档 / 孤立组合被当成术语。
MIN_SUBSTR_FREQ = 2

# ⑥ 合法左切词：切点落在这类词之后才可能是词界（取得｜发射磁场强度图）
#    不能只凭「剩余部分以技术后缀结尾」就切——那会把「相控阵线」这种
#    词内部截断（相控阵线｜圈图像）当成术语。
LEFT_CUT_WORDS = tuple(sorted({
    *PREFIXES_ZH,
    '取得', '推定', '涉及', '具有', '形成', '成为', '得到', '进行', '包含',
    '使用', '利用', '提供', '供给', '检测', '算出', '计算', '测量', '确定',
    '获得', '设置', '配置', '根据', '基于', '用于', '产生', '输出', '输入',
    '存储', '读取', '显示', '执行', '施加', '控制', '生成', '采集', '重建',
}, key=len, reverse=True))

# 裁掉全称左侧从句成分时使用（长词优先匹配）
SEGMENT_SEPARATORS = (
    '以及', '从而', '并且', '而且', '例如', '其中', '通过', '根据', '包括',
    '取得', '推定', '进行', '产生', '得到', '形成', '成为', '使用', '具有',
    '供给', '输出', '输入', '至', '的', '了', '是', '在', '为', '由', '从', '向',
    '对', '将', '把', '使', '被', '以', '而', '且', '并', '则', '若', '如', '等',
)


def _protected_indices(t: str, words=FUNC_EXCEPTIONS) -> set:
    """收集 t 中「例外词」覆盖的下标集合（这些位置的虚词字不算虚词）"""
    idx = set()
    for w in words:
        start = 0
        while True:
            i = t.find(w, start)
            if i == -1:
                break
            idx.update(range(i, i + len(w)))
            start = i + 1
    return idx


def is_plausible_term(term: str) -> bool:
    """术语合理性闸门：长度、虚词（含例外词保护）、从句词、首尾字四项检查。"""
    if not term:
        return False
    t = term.strip()
    if not (2 <= len(t) <= 12):
        return False
    if t in EXCLUDE_ZH:
        return False
    if any(w in t for w in CLAUSE_WORDS):
        return False
    prot = _protected_indices(t)
    for i, ch in enumerate(t):
        if ch in FUNC_CHARS and i not in prot:
            return False
    if t[0] in REJECT_START_CHARS or t[-1] in REJECT_END_CHARS:
        return False
    if t.startswith(SYMBOL_REJECT_PREFIX):
        return False
    return True


def trim_full_name(s: str) -> str:
    """从左侧裁掉从句成分，保留右侧最后一个名词性片段。"""
    cut = -1
    for w in SEGMENT_SEPARATORS:
        i = s.rfind(w)
        if i != -1:
            j = i + len(w)
            if j > cut:
                cut = j
    if cut > 0 and cut < len(s):
        cand = s[cut:]
        if len(cand) >= 3:
            return cand
    return s


# ── 汉字切词 ──────────────────────────────────────────────────
# 中文无空格，直接对整段跑 [\u4e00-\u9fff]{2,12} 会「贪心吃满 12 字」：
# 「发射磁场的不均匀性比周围高」会被切成「发射磁场的不均匀性比周围」——含「的」被闸门丢掉，
# 而真正的术语「不均匀性」因为落在切片内部从未被单独匹配。
# 因此先按「非汉字 / 虚词字 / 多字从句词」把文本切成**无虚词的汉字片段**，再在片段内切词。
# 例外词（方向、对象、被检体…）覆盖的虚词字**不切**，否则「方向」会被拆成「方」。


def _trim_segment(s: str) -> str:
    """削掉片段两端残留的修饰/方位成分（前缀词、尾部方位词、单字方位字）。

    只削「一层前缀」：避免「所述该」这类叠用被反复削成空串。
    """
    for w in PREFIXES_ZH:
        if len(s) > len(w) and s.startswith(w):
            s = s[len(w):]
            break
    for w in sorted(TAIL_CONTEXT_ZH, key=len, reverse=True):
        if len(s) > len(w) + 1 and s.endswith(w):
            s = s[:-len(w)]
            break
    while len(s) > 2 and s[-1] in TAIL_CHARS_ZH:
        s = s[:-1]
    return s


def cjk_segments(text: str) -> list[str]:
    """把文本切成「无虚词的汉字片段」（削净两端残留后长度 ≥2 才保留）"""
    prot = _protected_indices(text)
    segs = []
    cur = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if not ('\u4e00' <= ch <= '\u9fff'):
            if cur:
                segs.append(''.join(cur))
                cur = []
            i += 1
            continue
        cw = next((w for w in CLAUSE_WORDS if text.startswith(w, i)), None)
        if cw:
            if cur:
                segs.append(''.join(cur))
                cur = []
            i += len(cw)
            continue
        if ch in FUNC_CHARS and i not in prot:
            if cur:
                segs.append(''.join(cur))
                cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        segs.append(''.join(cur))
    out = []
    for s in segs:
        t = _trim_segment(s)
        if len(t) >= 2:
            out.append(t)
    return out


def make_substr_freq(text: str):
    """惰性子串频次函数 f(s) = 原文中 s 的出现次数（带缓存）。

    中文没有空格，「最长化（maximality）」判定需要文档自身的频次：
    若一个右锚候选的频次不高于任何比它更长的右锚候选，说明它只是长词的一部分
    （阵线圈图像 与 相控阵线圈图像 同频 → 前者是后者的词内截断，应丢弃）。
    """
    cache = {}

    def freq(s: str) -> int:
        r = cache.get(s)
        if r is None:
            r = text.count(s)
            cache[s] = r
        return r

    return freq


def iter_cjk_candidates(seg: str, freq=None, attested=frozenset()) -> list[str]:
    """
    对一个无虚词汉字片段产出候选词。

    产出三类：
      ① 片段本身（≤12 字）
      ② **右切**（保留右侧）：切点须落在「动界词」之后，或左侧被切掉的成分
         本身能在文档里独立成段；两者皆无线索时，用「最长化」频次判定兜底
         「取得发射磁场强度图」→ 发射磁场强度图
         「接收磁场强度图」  → 磁场强度图（最长化：其频次高于所有更长的右锚候选）
      ③ **左切**（保留左侧）：右侧被切掉的成分必须是文档中独立成段的已知词
         「相控阵线圈图像」→ 相控阵线圈（右侧 图像 独立成段）

    为什么不能只看「剩余部分以技术后缀结尾」：中文任何名词都能以「线/圈/法/部」收尾，
    只看后缀会把「相控阵线」（相控阵线圈的词内截断）放进来——这是 v4.0.0 首版的实际缺陷。
    为什么左切要比右切更严：左切的风险是把长词的前半截当成词（相控阵线），
    要求「被切掉的右侧是已知词」才安全；右切的风险是把长词的后半截当成词（号处理方法），
    用「动界词 + 最长化」双重约束。
    """
    out = []
    L = len(seg)
    if L < 2:
        return out
    if L <= 12:
        out.append(seg)
    hi = min(8, L - 2)
    if hi < 2:
        return out

    # ② 右切
    for k in range(2, hi + 1):
        cand = seg[k:]
        if not any(cand.endswith(s) for s in TECH_SUFFIXES_ZH):
            continue
        left = seg[:k]
        if any(left.endswith(w) for w in LEFT_CUT_WORDS) or left in attested:
            out.append(cand)
            continue
        if freq is None:
            continue
        fc = freq(cand)
        if fc < MIN_SUBSTR_FREQ:
            continue
        # 任何更长的右锚候选频次都不低于它 → 它是长词的一部分，丢弃
        if all(freq(seg[kk:]) < fc for kk in range(0, k)):
            out.append(cand)

    # ③ 左切
    for k in range(2, hi + 1):
        sub = seg[:k]
        if not any(sub.endswith(s) for s in SUFFIXES_ZH_MULTI):
            continue
        if seg[k:] in attested:
            out.append(sub)
    return out


# ── 工具函数 ──────────────────────────────────────────────────

def normalize_symbol_number(num_str: str) -> str:
    """将全角/半角数字统一为半角数字"""
    trans = textnorm.FW_DIGITS
    return num_str.translate(trans)


def score_cjk(term: str):
    """
    汉字技术词优先级评分。
    confidence 仅用于排序/提示，不影响是否进入候选池。
    返回 None 表示明确非术语通用词或从句片段，直接排除。

    降级规则：动作动词与单字后缀只对**短词**给 HIGH。
    否则「对象图像执行强度校正处理」这类以「处理」收尾的从句、
    「来取得被检体内部」这类以「部」收尾的从句会被顶到 HIGH，淹没真术语。
    """
    if not is_plausible_term(term):
        return None
    L = len(term)
    if any(term.endswith(s) for s in SUFFIXES_ZH_MULTI):
        if L <= 8:
            return 'HIGH'
        return 'MED'
    if term in ACTION_VERBS_ZH:
        return 'HIGH'
    if L <= 4 and (any(term.endswith(s) for s in ACTION_VERBS_ZH)
                   or term[-1] in SUFFIXES_ZH_SINGLE):
        return 'HIGH'
    if L <= 6 and term[-1] in SUFFIXES_ZH_SINGLE:
        return 'MED'
    if L >= 4:
        return 'MED'
    if L == 2:
        return 'LOW'
    return 'MED'


def score_mixed(term: str):
    """CJK+拉丁 混合词优先级评分；None 表示非术语，直接排除。"""
    if not is_plausible_term(term):
        return None
    if len(term) >= 4:
        return 'HIGH'
    if any(term.endswith(s) for s in TECH_SUFFIXES_ZH):
        return 'HIGH'
    return 'MED'


def categorize_cjk(term: str) -> str:
    """判断汉字词类别"""
    if any(term.endswith(s) for s in ['装置', '系统', '设备', '单元', '模块', '电路', '器件']):
        return '技术主体'
    if term in ACTION_VERBS_ZH or any(term.endswith(s) for s in ACTION_VERBS_ZH):
        return '动作操作'
    if any(term.endswith(s) for s in ['电压', '电流', '电阻', '电容', '特性', '温度',
                                      '时间', '速度', '压力', '频率', '角度', '振幅',
                                      '相位', '系数', '参数', '信号']):
        return '参数属性'
    return '部件结构'


def strip_prefix(term: str) -> str:
    """尝试剥离前缀，返回主词；若无前缀则返回原词"""
    for prefix in sorted(PREFIXES_ZH, key=lambda x: -len(x)):
        if term.startswith(prefix) and len(term) > len(prefix) + 1:
            return term[len(prefix):]
    return term


def has_prefix(term: str) -> bool:
    """判断术语是否以常见中文前缀开头（且剥离后仍有 >=2 字）"""
    return any(term.startswith(p) and len(term) > len(p) + 1 for p in PREFIXES_ZH)


def find_symbol_section(text: str) -> str:
    """提取中文「附图标记说明 / 符号说明」区域文本"""
    m = RE_SYMBOL_SECTION.search(text)
    if m:
        rest = text[m.start():]
        next_title = re.search(r'【', rest[1:])
        if next_title:
            return rest[:next_title.start() + 1]
        return rest
    return ''


def extract_symbol_definitions(text: str) -> list[dict]:
    """从附图标记说明区域或全文中提取「标记号 + 术语」绑定"""
    results = []
    seen_keys = set()

    def add_symbol(num: str, term: str, source_note: str) -> None:
        term = re.split(r'[\s\u3000（\(｜\[〔【、，,。]', term)[0]
        if not is_plausible_term(term):
            return
        key = f'{num}_{term}'
        if key in seen_keys:
            return
        seen_keys.add(key)
        results.append({
            'original': term,
            'zh_hint': '',
            'category': '附图标记',
            'confidence': 'HIGH',
            'source': f'rule:symbol[{num}]',
            'symbol_number': num,
            'parent': '',
        })

    # 1. 优先从附图标记说明区域提取（数字 + 空白 + 术语）
    section = find_symbol_section(text)
    if section:
        for line in section.splitlines():
            line = line.strip()
            if not line:
                continue
            line = re.sub(r'^【\d+】\s*', '', line)
            m = re.match(r'^([0-9０-９]{1,4})(?:\s+|\u3000+|\s*[-—－]\s*)(.+?)$', line)
            if m:
                add_symbol(normalize_symbol_number(m.group(1)), m.group(2), 'section')

    # 2. 全文兜底：术语紧跟数字/字母数字（如 主体10、线圈12a）
    #    汉字部分收紧到 2-8 字，先 trim_full_name 裁掉左侧从句（"按照由序列控制部100" → "序列控制部"），
    #    再过合理性闸门
    pattern_joint = re.compile(
        r'([\u4e00-\u9fff]{2,8})'          # 术语（汉字，限长）
        r'([0-9０-９]{1,4})'                # 标记号
        r'([a-zA-Z])?'                     # 可选子标记（如 12a）
    )
    for m in pattern_joint.finditer(text):
        term = trim_full_name(m.group(1))
        if not is_plausible_term(term):
            continue
        add_symbol(normalize_symbol_number(m.group(2)), term, 'joint')

    # 3. 全文兜底：数字 + 空格 + 术语（较少见的标注格式）
    pattern_split = re.compile(
        r'(?<![\u4e00-\u9fffA-Za-z0-9])'
        r'([0-9０-９]{1,4})'
        r'(?:\s+|\u3000+)'
        r'([\u4e00-\u9fff]{2,8})'
    )
    for m in pattern_split.finditer(text):
        term = m.group(2)
        if not is_plausible_term(term):
            continue
        add_symbol(normalize_symbol_number(m.group(1)), term, 'split')

    return results


def extract_abbr_pairs(text: str) -> list[dict]:
    """
    提取括注缩写对。产出两条候选（全称 + 缩写），并互为 zh_hint 线索。
    这是中文专利的高价值信号：首次出现处常以「全称（缩写）」形式定义术语。

    全称侧先经 trim_full_name 裁掉从句成分再过合理性闸门，
    否则中式长句会把「从而取得预扫描的相控阵线圈」整段当成全称。
    """
    out = []
    seen = set()

    def add(term, hint, cat):
        term = term.strip()
        if (term, cat) in seen or not is_plausible_term(term):
            return
        seen.add((term, cat))
        out.append({'original': term, 'zh_hint': hint, 'category': cat,
                    'confidence': 'HIGH', 'source': 'rule:abbr', 'parent': ''})

    def add_pair(full: str, abbr: str, tag: str) -> None:
        full = trim_full_name(full.strip())
        abbr = abbr.strip()
        if abbr in ABBR_REJECT or not is_plausible_term(abbr):
            return
        if is_plausible_term(full):
            add(full, f'[{tag}] {abbr}', '技术主体')
        add(abbr, f'[全称] {full}', '缩写')

    # A：中文全称（拉丁缩写）          磁共振成像（MRI） / 实际翻转角法（AFI）
    for m in RE_ABBR_A.finditer(text):
        add_pair(m.group(1), m.group(2), '缩写')

    # B：拉丁缩写（中文全称）          MRI（磁共振成像）
    for m in RE_ABBR_B.finditer(text):
        add_pair(m.group(2), m.group(1), '缩写')

    # C：中文全称（中文简称）
    for m in RE_ABBR_C.finditer(text):
        full, abbr = m.group(1).strip(), m.group(2).strip()
        if len(abbr) > len(full) * 0.75:
            continue
        add_pair(full, abbr, '简称')

    # D：中文全称（以下，称为X）
    for m in RE_ABBR_D.finditer(text):
        add_pair(m.group(1), m.group(2), '以下称为')

    return out


def add_candidate(candidates: list, seen: dict, term: str, zh_hint: str, category: str,
                  confidence: str, source: str, parent: str = '') -> None:
    """添加候选，维护父词关系；同词重复时保留更权威的来源。"""
    if term in seen:
        existing = seen[term]
        if source.startswith('rule:symbol') and not existing['source'].startswith('rule:symbol'):
            existing['source'] = source
            existing['confidence'] = confidence
            existing['category'] = category
        # 补空白的 hint（例如先由正则加入、后由缩写对补上）
        if not existing.get('zh_hint') and zh_hint:
            existing['zh_hint'] = zh_hint
        return
    cand = {
        'original': term,
        'zh_hint': zh_hint,
        'category': category,
        'confidence': confidence,
        'source': source,
        'parent': parent,
    }
    seen[term] = cand
    candidates.append(cand)


def build_parent_relationships(candidates: list) -> list:
    """标记子串-父词关系。不删除子串（保留底层词）。"""
    terms = [c['original'] for c in candidates]
    sorted_terms = sorted(terms, key=lambda x: -len(x))
    parent_map = {}
    for i, parent in enumerate(sorted_terms):
        for child in sorted_terms[i + 1:]:
            if child in parent and child != parent:
                if child not in parent_map or len(parent) < len(parent_map[child]):
                    parent_map[child] = parent
    for c in candidates:
        if c['original'] in parent_map and not c['parent']:
            c['parent'] = parent_map[c['original']]
    return candidates


# ── 主提取流程 ─────────────────────────────────────────────────

def extract_from_chinese(text: str, translation_text: str = '') -> list[dict]:
    """从中文文本中提取术语候选"""
    candidates = []
    seen = {}

    # 1. 法律用语（固定收录）
    for zh, ja_hint in LEGAL_TERMS_ZH:
        if zh in text:
            add_candidate(candidates, seen, zh, ja_hint, '法律用语', 'HIGH', 'rule:legal')

    # 2. 括注缩写对（中文专利高价值信号）
    for p in extract_abbr_pairs(text):
        add_candidate(candidates, seen, p['original'], p['zh_hint'], p['category'],
                      p['confidence'], p['source'], p['parent'])

    # 3. 附图标记说明（标记号 + 术语）
    for sym in extract_symbol_definitions(text):
        add_candidate(candidates, seen, sym['original'], sym['zh_hint'], sym['category'],
                      sym['confidence'], sym['source'])

    # 4. CJK + 拉丁混合词（MRI图像、T1加权图像、k空间、B1映射）
    #    汉字尾必须是名词性尾，否则多为从句残尾（"WBC向被检体发"）
    for m in RE_MIX_LATIN_CJK.finditer(text):
        term = m.group()
        tail = m.group('cjk')
        if not any(tail.endswith(t) for t in MIX_TAILS_ZH):
            continue
        conf = score_mixed(term)
        if conf:
            add_candidate(candidates, seen, term, '', '部件结构', conf, 'rule:mix')

    # 5. 汉字技术词：先切「无虚词汉字片段」，再在片段内切词（含嵌套前后片段）
    #    freq / attested 供 iter_cjk_candidates 判定词界（最长化 + 已知独立成段词）
    _segs = cjk_segments(text)
    _freq = make_substr_freq(text)
    _attested = set(_segs)
    for seg in _segs:
        for term in iter_cjk_candidates(seg, freq=_freq, attested=_attested):
            if term in seen:
                continue
            conf = score_cjk(term)
            if conf is None:
                continue
            cat = categorize_cjk(term)
            add_candidate(candidates, seen, term, '', cat, conf, 'rule:cjk')

    # 6. 图/式/数 编号 + 拉丁缩写
    for m in RE_FIGURE_REF.finditer(text):
        term = m.group()
        if term not in seen:
            add_candidate(candidates, seen, term, '', '附图标记', 'MED', 'rule:alphanum')
    for m in RE_ALPHANUM.finditer(text):
        term = m.group()
        if term not in seen:
            add_candidate(candidates, seen, term, '', '缩写', 'MED', 'rule:alphanum')

    # 7. 前缀剥离：对带前缀的术语补充主词（同时保留原词）
    for c in list(candidates):
        term = c['original']
        if has_prefix(term):
            base = strip_prefix(term)
            if base and base != term and len(base) >= 2 and base not in seen:
                base_conf = c['confidence'] if c['confidence'] == 'HIGH' \
                    else (score_cjk(base) or score_mixed(base) or 'MED')
                base_cat = categorize_cjk(base) if re.match(r'^[\u4e00-\u9fff]+$', base) \
                    else '部件结构'
                add_candidate(candidates, seen, base, '', base_cat, base_conf,
                              'rule:prefixed', parent=term)

    # 8. 建立子串-父词关系
    candidates = build_parent_relationships(candidates)

    # 9. 可选：从日文译文提取 zh_hint 线索
    if translation_text:
        candidates = attach_translation_hints(candidates, text, translation_text)

    return candidates


def attach_translation_hints(candidates: list, source_text: str,
                             translation_text: str) -> list:
    """
    行对齐粗略线索：对每个候选词找到其在中文原文首次出现的行，
    取日文译文同行的片段作为 zh_hint 素材（不做精确对齐，仅供 AI 参考）。
    """
    src_lines = [l.strip() for l in source_text.splitlines() if l.strip()]
    trans_lines = [l.strip() for l in translation_text.splitlines() if l.strip()]

    term_line_map = {}
    for idx, line in enumerate(src_lines):
        for c in candidates:
            term = c['original']
            if term in line and term not in term_line_map:
                term_line_map[term] = idx

    for c in candidates:
        term = c['original']
        if c.get('zh_hint'):
            continue
        if term in term_line_map:
            line_idx = term_line_map[term]
            if line_idx < len(trans_lines):
                hint = trans_lines[line_idx]
                if len(hint) > 60:
                    hint = hint[:60] + '...'
                c['zh_hint'] = f'[译文线索] {hint}'
    return candidates


# ── 输入输出 ───────────────────────────────────────────────────

def load_existing_terminology(terminology_path: str) -> set:
    """读取现有术语表，返回已收录的原文集合"""
    existing = set()
    path = Path(terminology_path)
    if not path.exists():
        return existing
    with open(path, encoding='utf-8') as f:
        for line in f:
            m = re.match(r'\|\s*([^|]+?)\s*\|', line)
            if m:
                term = m.group(1).strip()
                if term and term != '原文' and not term.startswith('-'):
                    existing.add(term)
    return existing


def sort_candidates(candidates: list) -> list:
    """按来源优先级 + 置信度 + 词长排序（confidence 仅为排序提示）"""
    source_order = {
        'rule:symbol': 0,
        'rule:legal': 1,
        'rule:abbr': 2,
        'rule:mix': 3,
        'rule:cjk': 4,
        'rule:alphanum': 5,
        'rule:prefixed': 6,
    }
    conf_order = {'HIGH': 0, 'MED': 1, 'LOW': 2}
    candidates.sort(key=lambda c: (
        source_order.get(c['source'].split('[')[0], 99),
        conf_order.get(c['confidence'], 3),
        -len(c['original'])
    ))
    return candidates


def write_csv(candidates: list[dict], output_path: str, new_only: bool, existing: set):
    """写出候选列表 CSV"""
    with open(output_path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'original', 'zh_hint', 'category', 'confidence', 'is_new', 'source', 'parent'
        ])
        writer.writeheader()
        for c in candidates:
            is_new = c['original'] not in existing
            if new_only and not is_new:
                continue
            writer.writerow({**c, 'is_new': 'YES' if is_new else 'NO'})
    print(f'✓ 候选列表已写出: {output_path}（共 {len(candidates)} 条）')


def main():
    parser = argparse.ArgumentParser(
        description='中文专利术语候选提取器（原文=中文方向，产出「中文原文 → 日文译文」表）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  # 基本提取
  python3 extract_candidates_zh.py 原文.txt -o candidates.csv

  # 带日文译文：自动为候选补「译文线索」
  python3 extract_candidates_zh.py 原文.txt --translation 译文.txt -o candidates.csv

  # 只输出术语表中没有的新候选
  python3 extract_candidates_zh.py 原文.txt -t internal_terminology.md --new-only
""")
    parser.add_argument('input', help='中文原文文件路径（.txt 或 .md）')
    parser.add_argument('-t', '--terminology', default=None,
                        help='现有术语表路径（.md），用于标注 is_new')
    parser.add_argument('-o', '--output', default=None,
                        help='输出 CSV 路径（默认：{input stem}-zh-candidates.csv）')
    parser.add_argument('--translation', default=None,
                        help='可选：日文译文文件路径，用于辅助补充 zh_hint（译法线索）')
    parser.add_argument('--new-only', action='store_true',
                        help='只输出术语表中没有的新候选')
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f'错误：找不到文件 {args.input}', file=sys.stderr)
        sys.exit(1)

    text = input_path.read_text(encoding='utf-8')
    translation_text = ''
    if args.translation:
        trans_path = Path(args.translation)
        if trans_path.exists():
            translation_text = trans_path.read_text(encoding='utf-8')
        else:
            print(f'警告：找不到译文文件 {args.translation}，将忽略', file=sys.stderr)

    candidates = extract_from_chinese(text, translation_text)
    candidates = sort_candidates(candidates)

    existing = set()
    if args.terminology:
        existing = load_existing_terminology(args.terminology)

    output_path = args.output or str(input_path.parent / f'{input_path.stem}-zh-candidates.csv')
    write_csv(candidates, output_path, args.new_only, existing)

    # 统计摘要
    conf = defaultdict(int)
    src = defaultdict(int)
    for c in candidates:
        conf[c['confidence']] += 1
        src[c['source'].split('[')[0]] += 1
    new = sum(1 for c in candidates if c['original'] not in existing)
    print(f'  HIGH={conf["HIGH"]}  MED={conf["MED"]}  LOW={conf["LOW"]}  新增={new}')
    print('  按来源：' + '  '.join(f'{k}={v}' for k, v in sorted(src.items())))
    print('→ 请用 AI 对候选列表进行语义确认，补充日文译法后合并到术语表')


if __name__ == '__main__':
    main()
