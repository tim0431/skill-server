
"""英文结构风险召回；仅提示，不作翻译成立结论。"""
import argparse
import csv
from pathlib import Path
import re
import claim_mark
import para_mark
from english_overlay_support import read_terms, term_pattern, split_english_sentences

STD_COLS = ["check_type", "scope", "location", "severity", "detail", "src_snippet", "trans_snippet"]
CLASSES = (('开放/封闭列举', '(?<!\\w)(?:comprising|consisting\\s+(?:essentially\\s+)?of)(?!\\w)', 'comprising 开放式；consisting of 封闭式；essentially 的例外边界不可丢。'), ('最低数量', '(?<!\\w)at\\s+least(?:\\s+one)?(?!\\w)', 'at least one/至少一个，不是仅一个；保留数量下限。'), ('单复数选择', '(?<!\\w)(?:one\\s+or\\s+more|a\\s+plurality\\s+of)(?!\\w)', 'one or more 可为一个或多个，plurality 不可误成单个。'), ('否定范围', '(?<!\\w)(?:not|without|neither|nor|no)(?!\\w)', 'not/without 的否定对象及与并列的作用域须回原文判断。'), ('条件例外', '(?<!\\w)(?:unless|except|if|only\\s+if|provided\\s+that)(?!\\w)', 'unless/except 是条件或例外，不能无条件化；if 与 only if 方向不同。'), ('限定从句', '(?<!\\w)(?:wherein|whereby|which|that)(?!\\w)', 'wherein/which/that 的修饰对象、限定性与结果关系不可移位。'), ('明确回指', '(?<!\\w)(?:said|the\\s+aforementioned|aforementioned)(?!\\w)', 'said/the aforementioned 回溯实际引入对象；不得预设添加所述。'), ('定冠词', '(?<!\\w)the(?!\\w)', 'the 是定冠词：按上下文区分泛指、已知对象和回指，不能一律译为所述。'), ('逐一分配', '(?<!\\w)(?:each|every|respectively)(?!\\w)', 'each/every 的分配范围和 respectively 的一一对应不可遗漏。'), ('任意范围', '(?<!\\w)(?:any|either|both)(?!\\w)', 'any/either/both 的任意、任选或二者含义依上下文，不可偷换量词。'), ('逻辑并列', '(?<!\\w)(?:and/or|or|and)(?!\\w)', 'and/or/and/or of lists 检查集合、任选与并存关系；不机械判排他。'), ('前后置修饰', '(?<!\\w)(?:of|with|by|between|from|to|adjacent\\s+to)(?!\\w)', 'of/with/by、分词和介词链核查最近名词、主干及多个候选修饰对象。'), ('功能程度时序', '(?<!\\w)(?:configured\\s+to|adapted\\s+to|capable\\s+of|substantially|about|before|after|while)(?!\\w)', 'configured to 的功能限定、about/substantially 的程度、before/after/while 的时序不可强化弱化。'))


def scan(src_text, trans_text="", scope="spec", terminology=None):
    spec, claims = claim_mark.split_spec_claims(src_text)
    tspec, tclaims = claim_mark.split_spec_claims(trans_text)
    if scope not in ("spec", "claim", "full"):
        raise ValueError("scope 非法")
    selections = ("spec", "claim") if scope == "full" else (scope,)
    rows = []
    for selected in selections:
        if selected == "claim":
            source = claim_mark.split_claims(claims)
            translated = claim_mark.split_claims(tclaims)
        else:
            source = para_mark.as_dict(para_mark.parse(spec, autonumber=True), body=True)
            translated = para_mark.as_dict(para_mark.parse(tspec, autonumber=True), body=True)
        for number, text in source.items():
            for sentence in split_english_sentences(text):
                for index, (label, pattern, guidance) in enumerate(CLASSES, 1):
                    if re.search(pattern, sentence, re.I):
                        rows.append({"check_type": "structure_risk", "scope": selected,
                                     "location": str(number),
                                     "severity": "C", "detail": f"EN{index:02d} {label}：候选仅提示非结论；{guidance}",
                                     "src_snippet": sentence, "trans_snippet": translated.get(number, "")})
                for term, variants in (terminology or {}).items():
                    count = len(list(term_pattern(term).finditer(sentence)))
                    translated_unit = translated.get(number, "")
                    if count and not any(v in translated_unit for v in variants):
                        rows.append({"check_type": "term_risk", "scope": selected,
                                     "location": str(number),
                                     "severity": "C", "detail": f"术语 {term} 原文出现{count}次；译法未字面命中，仅提示非漏译结论",
                                     "src_snippet": sentence, "trans_snippet": translated_unit})
    return rows


def main():
    parser = argparse.ArgumentParser(description="英文→中文结构风险召回，候选仅提示")
    parser.add_argument("--src", required=True)
    parser.add_argument("--trans")
    parser.add_argument("--scope", choices=("spec", "claim", "full"), default="spec")
    parser.add_argument("--terminology")
    parser.add_argument("-o", "--output", required=True)
    args = parser.parse_args()
    rows = scan(Path(args.src).read_text(encoding="utf-8"),
                Path(args.trans).read_text(encoding="utf-8") if args.trans else "",
                args.scope, read_terms(args.terminology))
    with open(args.output, "w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=STD_COLS)
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
