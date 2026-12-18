import re

_NONEMPTY = {"-", "—", "–", "待补充", "待确认", "无", ""}
_HEADER = {"原文", "译文", "术语", "日文", "日语", "英文", "english", "source", "original", "ja", "en", "term"}


def is_english(term):
    return bool(re.search(r"[A-Za-z]", term)) and not re.search(r"[\u3040-\u30ff\u3400-\u9fff]", term)


def term_pattern(term):
    # Unicode \w（含非 ASCII 字母数字）防止 motor 命中 motorized/é motor 的连写。
    # 普通词 ASCII 忽略大小写；单个全大写缩略词保持 case，禁 Unicode I/i 特殊折叠。
    flags = 0 if re.fullmatch(r"[A-Z][A-Z0-9]{1,}", term) else re.I | re.A
    core = re.escape(term)
    if flags:
        core = "(?ai:" + core + ")"
    return re.compile(r"(?<!\w)" + core + r"(?!\w)")


def read_terms(path):
    from pathlib import Path
    if not path or not Path(path).exists():
        return {}
    result = {}
    for raw in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if not raw.strip().startswith("|"):
            continue
        cells = [c.strip() for c in raw.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        original, translated = cells[:2]
        if original.lower() in _HEADER or not original or set(original) <= set("-: "):
            continue
        if not translated or translated in _NONEMPTY or set(translated) <= set("-: "):
            continue
        variants = [v.strip() for v in re.split(r"[/／｜]", translated) if v.strip() not in _NONEMPTY]
        if variants:
            result[original] = variants
    return result


def split_english_sentences(text):
    # 点号必须后接空白和大写开头；排除小数、e.g./i.e./Fig. 等常见缩写。
    text = text.replace("\r", " ").replace("\n", " ")
    start, parts = 0, []
    for match in re.finditer(r"(?<=[。．！？；!?;])\s*|(?<=\.)\s+(?=[A-Z])", text):
        end = match.start()
        if end and text[end - 1] == ".":
            prior = text[:end]
            if re.search(r"(?:\b(?:e\.g|i\.e|figs?|eqs?|nos?|dr|mr|ms|prof|vs|etc)|\b[A-Z])\.$", prior, re.I):
                continue
        piece = text[start:end].strip()
        if piece:
            parts.append(piece)
        start = match.end()
    final = text[start:].strip()
    if final:
        parts.append(final)
    return parts
