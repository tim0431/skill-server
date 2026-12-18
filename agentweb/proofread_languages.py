"""52742 offline language evidence; never defaults Latin script to English."""
import re
import unicodedata

LANGS = {'zh': '中文', 'ja': '日文', 'en': '英文', 'de': '德文'}
PAIRS = frozenset((a, b) for a in LANGS for b in LANGS if a != b)
CLAIM_TITLES = frozenset(('权利要求书', '權利要求書', '特許請求の範囲', '請求の範囲', '権利請求の範囲', '権利要求書', 'claims', 'what is claimed is', 'the invention claimed is', 'we claim', 'what we claim is', 'patentansprüche', 'ansprüche', 'schutzansprüche'))
# 说明书小节标题：中日两种文本的编排惯例不同（中文常用「发明内容/具体实施方式」，
# 日文常用【発明の概要】【発明を実施するための形態】）。缺一个标题就会让该标题之后
# 的全篇被判进 other 桶，两侧桶内范围不同 → 同号窗口比到不同段落，产出整段假漏译。
# 因此各语种的小节标题必须成组登记，且 body 桶与 END 桶都要有（END 触发切换，BODY 决定去向）。
BODY_SECTION_TITLES = frozenset(('技术领域', '背景技术', '发明内容', '附图说明', '附图标记说明', '附圖說明', '技術領域',
                                 '具体实施方式', '具体实施例', '实施例', '實施例',
                                 '技術分野', '背景技術', '発明の概要', '発明の効果', '課題を解決するための手段',
                                 '図面の簡単な説明', '図面の説明', '符号の説明', '発明を実施するための形態', '実施例', '実施形態',
                                 'technical field', 'field of the invention', 'background', 'related art', 'summary of the invention',
                                 'brief description of the drawings', 'description of the drawings', 'detailed description',
                                 'description of embodiments', 'description of the embodiments', 'embodiments', 'detailed description of the invention',
                                 'technisches gebiet', 'hintergrund', 'kurze beschreibung der zeichnungen',
                                 'ausführliche beschreibung', 'beschreibung der ausführungsformen', 'ausführungsformen'))
END_TITLES = frozenset(('说明书', '說明書', '明細書', '摘要', '要約書', '说明书摘要', '附图说明', '附圖說明', '図面', 'description', 'detailed description', 'detailed description of the invention', 'abstract', 'brief description of the drawings', 'drawings', 'summary of the invention', 'beschreibung', 'ausführliche beschreibung', 'kurzbeschreibung der zeichnungen', 'zusammenfassung', 'zeichnungen')) | BODY_SECTION_TITLES
CLAIM_PREFACES = frozenset(('補正案', '補正後', '補正後の請求項', '補正クレーム', '权利要求修改稿', '權利要求修改稿', '修改后权利要求', '修订后权利要求', 'amended claims', 'proposed amended claims', 'geänderte patentansprüche', 'geänderte ansprüche'))
BODY_TITLES = frozenset(('说明书', '說明書', '明細書', 'description', 'detailed description', 'detailed description of the invention', 'beschreibung', 'ausführliche beschreibung')) | BODY_SECTION_TITLES


def title(line):
    s = unicodedata.normalize('NFKC', line).casefold()
    s = re.sub(r'\s+', '', s).rstrip(':')
    s = re.sub(r'^(?:【(?:書類名|文件名)】|\[(?:書類名|文件名)\]|書類名)', '', s)
    if (s.startswith('【') and s.endswith('】')) or (s.startswith('[') and s.endswith(']')):
        s = s[1:-1]
    return s.rstrip(':')


CLAIM_KEYS, END_KEYS, BODY_KEYS = (frozenset(map(title, titles)) for titles in (CLAIM_TITLES, END_TITLES, BODY_TITLES))
_EN = frozenset('the a an and or of is are was were be been being in on at from by for as with without into than that this these those which wherein whereby each said having configured comprising comprises includes including claim claims device method according when while least one between corresponding associated during provided'.split())
_DE = frozenset('der die das den dem des ein eine einem eines einer einen und oder ist sind war waren als dass daß wird werden wurde wurden durch mit für vom zum zur von aus auf bei beim nach über unter zwischen wobei gemäß gegenüber mindestens jeweiligen dadurch gekennzeichnet umfassend aufweist aufweisen vorrichtung verfahren anspruch ansprüche patentansprüche dadurch einem sowie während'.split())
_OTHER = frozenset('les une des dans pour avec cette qui sont par aux ainsi selon étant lequel laquelle procédé dispositif comprenant lorsque leur sous los las una del para con este estos estas como por entre mediante dicha dichoso dispositivo procedimiento donde según reivindicación delle della uno nella nella secondo che quale cui sono conzione dispositivo procedimento comprendente gemäßgleichen een het van voor wordt waarbij inrichting werkwijze deze dat'.split()) - _DE - _EN
_WORD = re.compile(r'[^\W\d_]+', re.UNICODE)
_KANA = re.compile(r'[\u3041-\u3096\u30a1-\u30fa]')
_HAN = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0003134f]')
_ZH = frozenset('这个配置执行设置连接包括模块组件传输用于其中装置根据所述电路保护系统驱动检测控制传感器数据请求多个处理检测与为将一个进行具有对应通过组服务器结构产生种实现打开时可以基于装置耦合')


def _vote(text):
    kana = len(_KANA.findall(text))
    han = _HAN.findall(text)
    h = len(han)
    # Count only actual Unicode Latin letters; reject other alphabetic scripts.
    latin = sum(c.isalpha() and 'LATIN' in unicodedata.name(c, '') for c in text)
    if kana + h + latin < 20 or sum(c.isalpha() for c in text) - kana - h - latin > max(8, (kana+h+latin)//5):
        return ''
    if kana + h >= max(12, latin * 1.4):
        if kana >= 4 and (kana >= (kana+h)*.065 or kana >= 15 and kana >= (kana+h)*.035):
            return 'ja'
        if h >= 16 and kana <= max(2, h*.018) and (any(c in _ZH for c in han) or re.search(r'[，；：。]', text)):
            return 'zh'
        return ''
    if latin < max(24, (kana+h) * 1.5):
        return ''
    words = _WORD.findall(text.lower())
    en = sum(w in _EN for w in words)
    de = sum(w in _DE for w in words)
    other = sum(w in _OTHER for w in words)
    if de >= 3 and de >= 2 * en + 1 and de >= 2 * other + 1:
        return 'de'
    if en >= 3 and en >= 2 * de + 1 and en >= 2 * other + 1:
        return 'en'
    return ''


def detect(text):
    # Bounded, evenly distributed samples: a bilingual cover is not the answer.
    text = unicodedata.normalize('NFKC', text)
    # A clearly labelled foreign-language abstract must not overwrite body evidence.
    boundary = re.search(r'(?im)^\s*(?:english abstract|abstract in english)\s*[:：]?\s*$', text)
    if boundary and boundary.start() >= 120:
        body = _vote(text[max(0, boundary.start()-950):boundary.start()])
        if body:
            return body
    n = len(text)
    if n <= 150:
        return _vote(text)
    count = min(11, max(3, (n+119)//120))
    size = min(750, (n+count-1)//count)
    votes = [_vote(text[i:i+size]) for i in (j*(n-size)//(count-1) for j in range(count))]
    winner = max(LANGS, key=votes.count)
    lead = votes.count(winner)
    runner = max(votes.count(x) for x in LANGS if x != winner)
    if lead >= (count+1)//2 and lead >= 2 * runner + 1:
        return winner
    overall = _vote(text) if n <= 1100 else ''
    return overall if overall and not any(v and v != overall for v in votes) else ''
