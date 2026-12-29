#!/usr/bin/env python3
"""split_pair_batches.py —— 段对切批：把「原文段 ↔ 译文段」实体化为送审批

## 为什么要有这个脚本（v4.1.0）

v4.1.0 把 A1 的读法由「通读全文、发现不对就报」改为「先成对、再逐对一个不漏地裁决」，
并把原 S 路的五个关系维度并入 A1 的判据。理由（233078 实证）：A1 的清单里本来就写着
限定词作用域、格助词管辖、否定范围，但通读式检索一条也没报 —— 缺的不是清单，是
「不回答就不算完成」的闸门。

闸门要落地，前提是把每一对**实体化**成可编号、可回收、可核销的单元：

- 段号两侧本就不同（译文删段/并段是常态），故配对走 `align_paragraphs.py` 的内容对齐，
  段号只作地址；
- 每对给一个稳定 ID（`P0001`，全局递增），台账与覆盖率都以它为准；
- 未配对段（src_only / trans_only / code_block / merged / weak_match）**各有处置**，
  不得靠「凑一对」蒙过去。

## 输入

- `--align`：`_para_align_{scope}.json`（`align_paragraphs.py` 产物）
- `--src` / `--trans`：原文 / 译文文本（取段落全文）
- `--sentence-index`：可选，`_sentence_index_{scope}.csv`；把各段的 `needs_review=1`
  待判句挂到所属段对下，供 A1 在批内一并销号
- `--glossary`：可选，术语表 md/csv；缺省时在 `-o` 目录按 `{术语表}` 约定自动找
  （`_terminology_slim.md` 优先，否则 `internal_terminology.md`）。v4.6.5：门户只把批次文件
  发给 A1 子代理，术语表必须写进批次文件本身；每批只附本批原文里出现的条目

## 输出

- `_pair_batches/{scope}_pNN.md`：送审批（判据 + 逐对原文/译文 + 答复模板）
- `_pair_batch_index_{scope}.json`：批号 → pair_id 映射 + 每对的 kind/段号/score/suspect

用法：
    python3 scripts/split_pair_batches.py \
        --align _para_align_spec.json --src 原文_spec.txt --trans 译文_spec.txt \
        --scope spec --sentence-index _sentence_index_spec.csv --batch-size 60 -o .
    （索引输出 `_pair_batch_index_{scope}.json`，spec/claims 各自一份）
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import para_mark  # noqa: E402


SUSPECT_SCORE = 0.15


def load_units(path, scope='spec'):
    """[(no, 正文)] —— 与 align_paragraphs 同口径：剥段号标记与标题行。"""
    raw = Path(path).read_text(encoding='utf-8')
    if scope == 'claims':
        import claim_mark
        c = claim_mark.split_claims(raw)
        if isinstance(c, dict) and c:
            return [(n, '\n'.join(l.strip() for l in str(t).splitlines() if l.strip())) for n, t in sorted(c.items())]
    out = []
    for no, unit in para_mark.parse(raw, autonumber=True).units:
        body = []
        lead = True
        for ln in unit.splitlines():
            s = ln.strip()
            if not s:
                continue
            # 只剥本段开头的段号；段内行首的「[8]根据[7]所述…」是方案编号，属于正文
            m = re.match(r'^[【\[]\s*([0-9０-９]{1,4})\s*[】\]]\s*', s) if lead else None
            lead = False
            if m and (len(m.group(1)) == 4 or int(m.group(1)) == no):
                s = s[m.end():].strip()
            if s:
                body.append(s)
        out.append((no, '\n'.join(body)))
    return out


def as_int(v):
    # 8767：段号 0（【0000】摘要段）是合法段号，不是缺失。旧写 n>0 把 0 归 None，
    # 下游真值判断又把 0 当 absent，整对误判 trans_only 且原文置空。0 须保留。
    try:
        n = int(str(v).strip())
        return n if n >= 0 else None
    except (TypeError, ValueError):
        return None


def load_sentence_requests(path):
    """location → [{id, status}]，只收 needs_review=1。"""
    if not path or not Path(path).exists():
        return {}
    req = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            if str(row.get('needs_review', '')).strip() not in ('1', '1.0', 'true', 'True'):
                continue
            loc = as_int(row.get('location'))
            if loc is None:
                continue
            req.setdefault(loc, []).append({
                'id': (row.get('pair_id') or '').strip() or (row.get('sentence_id') or '').strip() or f"{loc}#?",
                'status': (row.get('status') or '').strip(),
            })
    return req


GLOSSARY_CAP = 120


def load_glossary(path):
    """[(原文, 译文, 备注)]：认 md 表格行（| 原文 | 译文 | … |）、csv 与「原文 → 译文」行。"""
    if not path or not Path(path).is_file():
        return []
    out, seen, active = [], set(), True
    for ln in Path(path).read_text(encoding='utf-8', errors='replace').splitlines():
        s = ln.strip()
        if s.startswith('## '):
            # 瘦身表只有 A 节是「原文→译法」；B 节第二栏是段落号，C 节无译法
            active = not re.match(r'##\s*[BC][.．、\s]', s)
            continue
        if not s or s.startswith('#') or not active:
            continue
        if s.startswith('|'):
            cells = [c.strip() for c in s.strip('|').split('|')]
        elif '→' in s:
            cells = [c.strip() for c in s.lstrip('-* ').split('→', 1)]
        elif str(path).endswith('.csv') and s.count(',') >= 1:
            cells = [c.strip() for c in next(csv.reader([s]))]
        else:
            continue
        if len(cells) < 2:
            continue
        src, tgt = cells[0].strip('`*'), cells[1].strip('`*')
        if not src or not tgt or src in ('原文', 'source', 'src', '日文', '术语') \
                or set(src) <= set('-: '):
            continue
        if len(src) < 2 or src in seen:
            continue
        seen.add(src)
        note = ' '.join(c for c in cells[3:4] if c)
        out.append((src, tgt, note))
    return out


def find_glossary(arg, out_dir):
    if arg:
        return Path(arg)
    for name in ('_terminology_slim.md', 'internal_terminology.md'):
        f = Path(out_dir) / name
        if f.is_file():
            _check_lock(Path(out_dir) / 'internal_terminology.md')
            return f
    return None


def _check_lock(f):
    try:
        from align_terminology import verify
    except Exception:
        return
    err = verify(f)
    if err:
        raise SystemExit(err)


def _used_in(trans_all, tgt, src=''):
    """表中译法在全文译文里是否作为独立的词出现过。

    只出现在更长的词里、多出的那个字取自原文术语本身、且长词不比原文术语长的，不算用过（234989 实测：表定「誤判断→误判」，
    译文全篇只有「误判断」，子串命中后附进批次，A1 据此报「术语不一致」，41 次运行报了 33 次）。
    """
    alts = [a.strip() for a in re.split(r'[／/;；、]', tgt or '') if a.strip()]
    for a in alts:
        for m in re.finditer(re.escape(a), trans_all):
            prv = trans_all[m.start() - 1:m.start()]
            nxt = trans_all[m.end():m.end() + 1]
            if src and len(a) < len(src) and ((nxt and nxt in src) or (prv and prv in src)):
                continue
            return True
    return False


# 含平假名的语法词（により、に対して、に記載の…）只供脚本统计，不附给 A1：234989 实测附上后 A1 按表报「对/针对」这类用词差异。
_KANA_RE = re.compile(r'[ぁ-ゟ]')


def glossary_section(glossary, src_text, gname, trans_all=''):
    """本批原文里出现的术语条目（长词优先，去掉被更长条目完全覆盖的短词）。

    只附「表中译法在全文译文里至少出现过一次」的条目：切批时术语表可能还是 T 路落表前的草稿
    （234572 实测：草稿登记「读出放大器」，译文全篇一贯「感测放大器」，A1 据此报 5 条，全被 B 撤销）。
    表中译法全文一次都没用过的，交给 T 路判，不让 A1 拿它逐段比。
    """
    hits = [(src_text.find(g[0]), g) for g in glossary
            if g[0] in src_text and not _KANA_RE.search(g[0])
            and (not trans_all or _used_in(trans_all, g[1], g[0]))]
    if not hits:
        return []
    hits.sort(key=lambda x: (-len(x[1][0]), x[0]))
    kept = []
    for pos, g in hits:
        if any(g[0] in k[0] and src_text.count(g[0]) <= src_text.count(k[0]) for _, k in kept):
            continue
        kept.append((pos, g))
    kept = sorted(kept, key=lambda x: x[0])[:GLOSSARY_CAP]
    lines = [f'## 本批相关术语表条目（{len(kept)} 条，摘自 {gname}）', '',
             '判据 A「术语是否合术语表」以此为准：原文出现表中术语、本批译文却用了别的译法（表中译法在全文其他处用过），'
             '报「术语不一致」；表外的词不因「未入表」而报。全文一贯使用的另一译法不在这里判（交 T 路）。', '',
             '| 原文 | 译文 | 备注 |', '|------|------|------|']
    for _, (a, b, n) in kept:
        lines.append(f'| {a} | {b} | {n} |')
    return lines + ['']


def build_pairs(align_json, src_map, trans_map):
    """按 pairs 列表顺序生成实体化段对（含非 1:1 五类）。"""
    pairs = []
    for r in align_json.get('pairs', []):
        kind = (r.get('kind') or '').strip()
        src_no = as_int(r.get('src_no'))
        trans_no = as_int(r.get('trans_no'))
        if kind == 'matched' and (src_no is None or trans_no is None):
            kind = 'src_only' if src_no is not None else 'trans_only'
        score = r.get('score')
        # 配对存疑 = 锚点弱 **且** 长度严重失衡。
        # 只用 score 会误伤（228381 实测：5/118 对正确配对的 score<0.15，日文汉字与简体不同形，
        # 二元组几乎不重合，而译文长度比为 0.63~0.77，全部正常）；真错配的特征是长度比离谱
        # （合成件里「薄膜トランジスタ…」66 字 ↔ 「各所述像素包含开关元件」13 字 = 0.2）。
        sus = False
        if kind == 'matched' and (score is None or float(score) < SUSPECT_SCORE):
            a = len(src_map.get(src_no, '')) if src_no is not None else 0
            b = len(trans_map.get(trans_no, '')) if trans_no is not None else 0
            ratio = (b / a) if a else 0.0
            sus = ratio < 0.45 or ratio > 2.2
        pairs.append({
            'kind': kind,
            'suspect': sus,
            'src_no': src_no,
            'trans_no': trans_no,
            'score': r.get('score'),
            'src': src_map.get(src_no, '') if src_no is not None else '',
            'trans': trans_map.get(trans_no, '') if trans_no is not None else '',
        })
    # 译文多出的段（trans_only）在 pairs 里已带 kind，无需补；此处只保证顺序稳定
    for i, p in enumerate(pairs, 1):
        p['id'] = f'P{i:04d}'
    return pairs


def _neighbor_src(pair, pairs):
    """同批内前后最近的、带段号的匹配对（跨批时可能取不到，返回 None）。"""
    i = pairs.index(pair)
    prev = next((x for x in reversed(pairs[:i]) if x.get('src_no') is not None), None)
    nxt = next((x for x in pairs[i + 1:] if x.get('src_no') is not None), None)
    return (prev or {}).get('src_no'), (nxt or {}).get('src_no')


def _neighbor_trans(pair, pairs):
    i = pairs.index(pair)
    prev = next((x for x in reversed(pairs[:i]) if x.get('trans_no') is not None), None)
    nxt = next((x for x in pairs[i + 1:] if x.get('trans_no') is not None), None)
    return (prev or {}).get('trans_no'), (nxt or {}).get('trans_no')


INSTRUCTION = """# 段对逐对校对送审批 {name}（{n} 对）

**任务**：对下面每一个段对（pair）给出**裁决**。不是通读找错，是逐对一个不漏地判。
每个 pair 都必须出现在输出的 `pairs` 数组里，`verdict` 只有两种取值：`没问题` / `有问题`。
漏判的 pair 会被脚本记为未核销，本轮不算完成。

**本批判定范围**：{span}（{n} 对）。
标【上下文·不判】的段对是相邻批次的**重叠段**，只用于理解前后衔接（是否并入、是否移位、
术语是否漂移），**不要给 verdict，也不要写进 pairs 数组**。

## 先看 kind，再决定怎么判

| kind | 含义 | 怎么判 |
|------|------|--------|
| `matched` | 1:1 段对 | 原文段全文 ↔ 译文段全文，段内逐句对照 |
| `merged` | 原文该段被并入右侧译文段 | 判**是否完整并入**：并入后原有信息无遗漏、无错位 |
| `src_only` | 原文段在译文中找不到 | **先查邻段**：改写稿常把 2~3 段原文并进 1 段译文（本对已附「上一对/下一对原文·译文」）。能在邻段找到 → 判 `没问题` 并注明「并入 Pxxxx」/「并入译文[XXXX]」；确认整段内容无处可寻 → 判**漏译** |
| `trans_only` | 译文多出原文没有的段 | 同样先查邻段（附记/改写新增常见）。属新增、非缺陷 → 判 `没问题` 并说明来源；确为无据多译 → 判**多译** |
| `code_block` | 纯代码/公式段 | **不得判段落漏译 A 级**；只判代码内容是否错 |
| `weak_match` | 锚点弱、疑似错配 | 先判**配对是否成立**；不成立则按两侧实际内容判漏译/多译 |
| （附：非 1:1 对自带邻域证据） | `src_only`/`trans_only`/`weak_match` 三类的段对，正文后附「上一对/下一对」的原文与译文各至多 600 字 | 这是判断「并入/移位/新增」的唯一依据；不要凭本对单独内容就下漏译结论 |
| 配对存疑 | `matched`、锚点弱**且**译文/原文长度比 <0.45 或 >2.2 | 先判配对是否成立再判内容。这是**真错配的形态**（长度严重失衡）；锚点弱但长度比正常（0.6~0.9）的，通常是对的，不必怀疑 |

## 判据 A：段级完整性（**只判本段内可见的**）

漏译 / 错译 ｜ 术语是否合术语表 ｜ 编号笔误（段号·附图标记·公式编号）｜ 格式 ｜
技术方案完整性 ｜ 原文缺陷（`source: original`，只建议向客户确认）

⚠️ 跨段项（全文术语一致性、跨段落术语漂移、附图标记首现说明、平行句型译法）**不在批内判**：
逐对看不到全文，硬判必出假阳性。它们由跨段汇总遍处理；这里只报「本段内就能坐实」的问题。

「所述」与原文（前記/該/当該）一致性、「所述」引用基础（须先定义后引用）按 A 级判；
定语后置拆句的句内回指除外。

## 判据 B：段内逐句七个关系维度（原 S 路五维判据，v4.1.0 并入；v4.6.5 扩为七维）

依次问，任一答「否」即为问题：

1. **限定强度与情态**——只判**跨档**：原文「必须／优选／可以」哪一档，译文是否落到另一档
   （强制↔推荐↔许可、能够↔必须等真正改变限定关系的才算）。**同档措辞不报**：原文为非强制的
   推荐/选择性表达时，译文用「可以为／宜为／优选为／可以」等同档措辞均属译法选择，不得仅以
   「宜为/优选为更准」建议替换「可以为」；是否同档以原文该表达在本领域实际承载的强度为准，不靠字面对应词。
   推测／可能／许可同样要对档：`～と考えられる`「可认为」、`～場合がある`「有时」、
   `～得る`「能够／可能」、`～てもよい`「也可以」、`～可能性がある`「有可能」——
   译成确定判断（「是」「会」）或整句丢掉情态，都算问题。
2. **集合性质与列举项数**——穷尽还是举例？封闭（からなる）还是开放（含有）？`や`≠`と`、
   `など／等` 不可省。原文列举几项（`Ａ、Ｂ及びＣ`），译文是否同数；`さらに／また` 引出的追加项
   是否译出（漏「还／进一步」使追加构成看不出来）。
3. **管辖范围**——该修饰语／状语／并列项管到哪一段？`またはＢによって形成されたＣ` 中
   `によって` 管 Ｂ 还是 Ａ＋Ｂ？边界扩大或缩小都算。
4. **量化框架**——这个数字是倍数／增量／占比？基准点是谁？
   `Ａよりも1.2倍高い`＝为Ａ的1.2倍（高 20%），不是「比Ａ高1.2倍」。数字对不代表框架对。
5. **专业义项**——该词在本领域取哪个义项？是否丢了承载限定的语素？（`格子点`＝网格点，
   非晶格点；`地鉄` 译「基底」丢了「铁」这一材质限定）
6. **施受与主语**——每个谓语的动作主体、对象是谁？原文省略主语时从上下文补出的主体对不对？
   `ＡがＢを～する`／`ＢはＡによって～される` 译后施受是否颠倒、主体是否换人。
   注意：日文无显式被使役者的使役态（如 `AはBをCに出力させる／蓄積させる` 未明写「使谁（Dに）」），译为「A向C输出/蓄积B」属中文专利常见忠实译法，**严禁凭技术推测硬补原文未写的动作主体**（如无中生有加「使像素电路321…」）。原文作 `第1の前記X／2以上の前記X` 时直译为「第一所述X／2个以上所述X」与原文一致，不报。
7. **边界与单位**——`以上／以下`（含端点）≠`未満／超える`（不含端点）；范围两端、单位、
   正负号、上下标是否与原文一致。

只报**有原文依据**的偏差：原文本身就含糊的，不因译文含糊而报。
**忠实优先于清晰**：译文已按原文修饰/语序结构忠实直译、技术含义可还原的，不得仅以「中文更清晰/
指代更明/语序更顺」要求重构（括号例示化、移主语、改修饰关系）；这类清晰化改写只有在译文确实
改变或丢失了原文限定关系时才报。

⚠️ 这类错误的中文往往**比原文更通顺**（「可以为」比「优选为」顺），故「读着别扭才可疑」
对其反向失效；也不要因为「只是语气」就判没问题。

**管辖核对法（v4.6.6，补第 1、3、6 维）**——遇到下列句子，先写出原文的管辖范围，再按中文正常语法读译文，两者不同即报：
- 情态／可能性收尾：`ＡでありＢである可能性があり`、`可能性の高いＡ及びＢ`、`～てもよい`——情态覆盖到哪几项？
  译文是否把前项写成确定事实、只让末项带「可能」（如「为第一世代，可能是缺失部件的不良品」），或只修饰了其中一个名词。
- 并列取舍：`Ａ及びＢの少なくとも一つ`——「至少一个」是否仍覆盖 Ａ、Ｂ 整体（「Ａ以及Ｂ中的至少一个」），而不是只挂在 Ｂ 上。
- 范围状语：`～において`、`～では`、`～に対して…を統合する`、`付記Ｎに記載の…において、～てもよい`——状语管的是哪个谓语、限定哪个对象？
  是否被改成别的谓语的处所或对象（「记载在…产品中，…这样的信息」），是否被换成「根据」「对」等不同关系，「在…」是否缺「中」不闭合。
- 状语变定语：`～を用いて／に基づいて／として ～する` 的状语是否被塞进宾语的长定语（「生成基于所述表的所述数据」）。

报这类问题时，reason 必须写成「原文管：…；译文读成：…」两句；两句写不出实质差异的不报（不得以「读着别扭」代替）。

## 判据 C：日→中结构错误（段内逐句过；13 类 + 新增类型14–21：定语动作被提升／ことにより成因被拆成手段／は…が～される改主动／定义句「包括…、即…」／に比べ句「与」复用／谓语缺宾语／主题单独成段致「所述Ｘ」悬空／宾语串前置成定语致无谓语——判断信号见 references/ja-zh-structure-errors.md）

格助词管辖 / 长定语误挂 / 并列断句 / 主省略致施受颠倒 / 从句嵌套 / 否定范围 /
による 修饰方向 / 多重并列嵌套归属 / 被动使役连锁 / 限定词作用域 / 同格断句 /
平行句型不一致 / 上下标丢失错位（上下标须回原始 docx 查 `vertAlign`，不得只看转出的 txt）

类型19–21 判断信号（新增，须逐句过）：
- 谓语缺宾语：「向／对／在＋长定语…的Ｘ＋谓语」后无宾语（「向将…转换为直流电力的直流线路供给」）。
- 「所述Ｘ」悬空：一行只有「所述Ｘ」，后面直接接条件分句、无谓语承接（多见权利要求）。
- 无谓语：「Ａ具备的Ｂ、Ｃ…以及Ｄ。」或判断句丢「是／为」，句号前找不到主句谓语。
- 「ことにより」表原因（结果是自然发生的现象）却译「通过…」。
以上同样须写出原文与译文的实质差异，写不出不报。

## 判据 D：体例三条（每批必查，不得因「内容对」而跳过）

这三条与语义无关，但直接决定定稿能不能用。**内容正确不等于可以放行**。

1. **项末标点** —— 每条权项的最后一个字符必须是「。」。
   以「，」「；」「、」收口即为问题（type：`格式-项末标点`）。
   引用式写法把「根据权利要求N所述的…」前置到句首时，句尾同样要用「。」。
2. **单一权项不得内含句号** —— 一个权项＝一句话。
   项内出现「。」（末尾那个除外）即为问题（type：`格式-项内断句`），
   应改为逗号或分号。原文是一整句，译文就必须是一整句；不得为顺读而拆句。
3. **相邻权项必须各起一段** —— N. 与 N+1. 之间要有段分隔。
   两条权项挤在同一段即为问题（type：`格式-项间分段`）。
   ⚠ kind=`merged` 只表示「内容并入了相邻段」，**不表示分段可以丢**：
   内容无遗漏但分段缺失，仍要按本条报出来。

报这三类时 `src_text` / `trans_text` 取该权项首尾的逐字片段（≥6 字）即可，
`reason` 写清「应该是什么标点／应该断在哪里」。

## 输出格式（只输出 JSON）

```json
{{"batch":"{name}","pairs":[
  {{"id":"P0001","kind":"matched","verdict":"没问题","dims":"①–⑦ 全过","anchor":"数字3/3 术语2/2"}},
  {{"id":"P0002","kind":"matched","verdict":"有问题","dims":"①③",
    "issues":[{{"type":"限定强度","src_text":"…原文逐字…","trans_text":"…译文逐字…",
               "reason":"优选被译为可以，强度降一档","suggest":"改为「优选为」"}}]}},
  {{"id":"P0003","kind":"src_only","verdict":"有问题",
    "issues":[{{"type":"漏译","src_text":"…","trans_text":"","reason":"…","suggest":"补译"}}]}}
],
"sentence_review":{{"reviewed":[],"dismissed":[{{"id":"23@4-4","reason":"…"}}]}}}}
```

**硬约束**

- `verdict="没问题"` 必须给 `dims`（matched/merged：七维逐项结论）或 `reason`（其余 kind）；
  只有结论没有依据的，视为未判。
- `issues[].src_text` / `trans_text` 必须是**本段内**的逐字片段（≥6 字）；脚本会回原文/译文核对，
  不实者标 `unverified`，条目作废。
- 术语、格式标点：`type` 写实际类别即可；`level` 不用你填，由 `build_review_data.py` 统一算。
- 若本批附有「待判句」（源自 `_sentence_index`，`needs_review=1`），必须逐条销号填入
  `sentence_review`：成立的进 `reviewed`，驳回的进 `dismissed` 并附理由。

---
"""

KIND_NOTE = {
    # 2026-11-27（案 235262 实测）：原提示语把「判漏译」摆在前面，模型看到这几行就直接判漏译，
    # 明明上一对译文里就是该段的完整译文（[0005]+标题+[0006] 被并成一段）。
    'src_only': '**译文**：（本段无独立对应译文。**先在下方「上一对/下一对译文」逐句查找**——'
                 '若本段内容已并入相邻译文段，判 `没问题` 并在 note 写明「并入 Pxxxx」；'
                 '只有整段原文内容在两侧邻段中确实找不到，才判 `漏译`）',
    # 与 src_only 对称：原文把「判多译」摆在前面，同样会诱导模型直接判多译。
    'trans_only': '**原文**：（本段无独立对应原文。**先在下方「上一对/下一对原文」逐句查找**——'
                   '若本段内容来自相邻原文段的拆译、合并或改写，判 `没问题` 并在 note 注明来源 Pxxxx；'
                   '只有整段译文内容在两侧邻段原文中都找不到依据，才判 `多译`）',
    'code_block': '**提示**：纯代码/公式段，不得判段落漏译 A 级。',
    'merged': '**提示**：本段原文已并入下方译文段，判是否完整并入。',
    'weak_match': '**提示**：锚点弱、疑似错配，先判配对是否成立。',
}


def main():
    ap = argparse.ArgumentParser(description='段对切批（A1 逐对校对的送审批）')
    ap.add_argument('--align', required=True, help='_para_align_{scope}.json')
    ap.add_argument('--src', required=True, help='原文文本')
    ap.add_argument('--trans', required=True, help='译文文本')
    ap.add_argument('--scope', default='spec')
    ap.add_argument('--sentence-index', help='_sentence_index_{scope}.csv（可选，附待判句）')
    ap.add_argument('--glossary', help='术语表（可选；缺省按 {术语表} 约定在 -o 目录自动找）')
    ap.add_argument('--batch-size', type=int, default=60, help='每批最多段对数（默认 60）')
    ap.add_argument('--max-chars', type=int, default=24000,
                    help='每批正文字符上限（默认 24000，超限即断批）')
    ap.add_argument('--overlap', type=int, default=10,
                    help='相邻批次的重叠段对数（默认 10）：每批除判定区外，另附上一批尾部/下一批头部各 N 对作上下文，只读不判')
    ap.add_argument('-o', '--out-dir', required=True)
    args = ap.parse_args()

    align_path = Path(args.align)
    if not align_path.exists():
        print(f'错误：找不到对齐文件 {align_path}', file=sys.stderr)
        sys.exit(1)
    if args.scope == 'spec':
        for d in dict.fromkeys([Path(args.src).parent, Path(args.out_dir)]):
            g = d / '_align_gate_spec.json'
            if g.is_file() and json.loads(g.read_text(encoding='utf-8')).get('status') == 'blocked':
                print('错误：段对齐状态为 blocked，请先重新调用 build_terminology（会自动记录告警并放行）后再切批', file=sys.stderr)
                sys.exit(3)
    align_json = json.loads(align_path.read_text(encoding='utf-8'))
    src_map = dict(load_units(args.src, args.scope))
    trans_map = dict(load_units(args.trans, args.scope))
    req = load_sentence_requests(args.sentence_index)

    pairs = build_pairs(align_json, src_map, trans_map)
    if not pairs:
        print('错误：对齐结果为空，先检查 align_paragraphs 的输入是否带段号', file=sys.stderr)
        sys.exit(2)

    out = Path(args.out_dir)
    gpath = find_glossary(args.glossary, out)
    glossary = load_glossary(gpath)
    trans_all = Path(args.trans).read_text(encoding='utf-8', errors='replace') if glossary else ''
    bdir = out / '_pair_batches'
    bdir.mkdir(parents=True, exist_ok=True)

    batches, cur, cur_chars = [], [], 0
    for p in pairs:
        size = len(p['src']) + len(p['trans'])
        if cur and (len(cur) >= args.batch_size or cur_chars + size > args.max_chars):
            batches.append(cur)
            cur, cur_chars = [], 0
        cur.append(p)
        cur_chars += size
    if cur:
        batches.append(cur)

    # 尾巴再平衡：max-chars 断批常在末尾留 1~2 对，白跑一个 agent 往返。
    # 做法是「从前一批尾部挪过来」而不是合并 —— 合并会顶破 max-chars。
    floor = max(4, args.batch_size * 0.25)
    while len(batches) > 1 and len(batches[-1]) < floor \
            and len(batches[-2]) > len(batches[-1]) + 1:
        batches[-1].insert(0, batches[-2].pop())

    index = {'scope': args.scope, 'mode': 'para_align', 'total_pairs': len(pairs),
             'batch_size': args.batch_size, 'batches': {}, 'pairs': []}

    ov = max(0, int(args.overlap or 0))
    for bi, batch in enumerate(batches, 1):
        name = f'{args.scope}_p{bi:02d}'
        ctx_before = batches[bi-2][-ov:] if (bi >= 2 and ov) else []
        ctx_after = batches[bi][:ov] if (bi < len(batches) and ov) else []
        span = f"{batch[0]['id']}–{batch[-1]['id']}" if batch else '（空）'
        lines = [INSTRUCTION.format(name=name, n=len(batch), span=span), '']
        if glossary:
            lines += glossary_section(
                glossary, '\n'.join(p['src'] for p in ctx_before + batch + ctx_after), gpath.name,
                trans_all)
        if ctx_before:
            lines += [f'> 以下 {len(ctx_before)} 对为**上一批尾部**，仅作衔接上下文，不判。', '']
        material = [(p, False) for p in ctx_before] + [(p, True) for p in batch] + [(p, False) for p in ctx_after]
        for p, is_core in material:
            src_no_prev, src_no_next = _neighbor_src(p, pairs)
            trans_no_prev, trans_no_next = _neighbor_trans(p, pairs)
            loc = []
            if p['src_no'] is not None:
                loc.append(f"原文[{p['src_no']:04d}]")
            if p['trans_no'] is not None:
                loc.append(f"译文[{p['trans_no']:04d}]")
            _mark = '' if is_core else ' ｜【上下文·不判】'
            lines += [f"## {p['id']} ｜ {' ↔ '.join(loc) or '（无段号）'} ｜ kind={p['kind']}{_mark}", '']
            if p['src']:
                lines += ['**原文**：', '', p['src'], '']
            if p['trans']:
                lines += ['**译文**：', '', p['trans'], '']
            note = KIND_NOTE.get(p['kind'])
            if note:
                lines += [note, '']
            # 非 1:1 的段必须带邻域证据：改写稿常见的合段是「多段原文并进一段译文」，
            # 锚点在跨语言改写后会失效，脚本判不出，只能让 A1 对照邻段一眼确认。
            if p['kind'] in ('src_only', 'trans_only', 'weak_match'):
                for tag, nb in (('上一对', src_map.get(src_no_prev) if src_no_prev is not None else None),
                                ('下一对', src_map.get(src_no_next) if src_no_next is not None else None)):
                    if nb:
                        lines += [f'（{tag}原文，仅供判断是否并入/移位）', '', nb[:600], '']
                for tag, nb in (('上一对', trans_map.get(trans_no_prev) if trans_no_prev is not None else None),
                                ('下一对', trans_map.get(trans_no_next) if trans_no_next is not None else None)):
                    if nb:
                        lines += [f'（{tag}译文，仅供判断是否并入/移位）', '', nb[:600], '']
            if p.get('suspect'):
                lines += [f"**配对存疑**：score={p.get('score')}（无共享锚点）——"
                          "先判配对是否成立；不成立则按两侧实际内容判漏译/多译。", '']
            for s in req.get(p['src_no'], []) + req.get(p['trans_no'], []):
                lines.append(f"- 待判句 `{s['id']}`（{s['status']}）")
            lines += ['---', '']
            index['pairs'].append({'id': p['id'], 'kind': p['kind'],
                                   'src_no': p['src_no'], 'trans_no': p['trans_no'],
                                   'score': p.get('score'), 'suspect': p.get('suspect'),
                                   'batch': name})
        (bdir / f'{name}.md').write_text('\n'.join(lines), encoding='utf-8')
        index['batches'][name] = [p['id'] for p in batch]
        index.setdefault('overlap', ov)
        index.setdefault('batch_detail', {})[name] = {
            'core': [p['id'] for p in batch],
            'context_before': [p['id'] for p in ctx_before],
            'context_after': [p['id'] for p in ctx_after],
            'span': span}

    # v4.1.0：索引必须带 scope——spec 与 claims 各跑一次，不带 scope 时后者会覆盖前者，
    # 回收阶段就会拿 spec 的索引去回收 claims 的裁决（静默配错，最坏情况整批判成未裁决）。
    (out / f'_pair_batch_index_{args.scope}.json').write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')

    kinds = {}
    for p in pairs:
        kinds[p['kind']] = kinds.get(p['kind'], 0) + 1
    print(f'✓ 段对送审批已生成：{len(batches)} 批 / {len(pairs)} 对（相邻重叠 {ov} 对，仅上下文不判）')
    print('   类型分布：' + '，'.join(f'{k} {v}' for k, v in sorted(kinds.items())))
    print(f'   术语表：{gpath.name if gpath else "未找到"}（{len(glossary)} 条，每批只附本批出现的，上限 {GLOSSARY_CAP}）')
    if req:
        print(f'   附带待判句 {sum(len(v) for v in req.values())} 条')
    for name, ids in index['batches'].items():
        print(f'   {name}.md  {len(ids)} 对')
    print(f'→ {bdir}')


if __name__ == '__main__':
    main()
