# 说明书/权利要求书分割验证（三步）

> 分割后必须执行以下完整性验证，否则可能产生残缺文件导致全案误报。
>
> **⚠️ v3.3.0 起，本节的分割与权项标记识别已收敛为唯一实现 `scripts/claim_mark.py`**
> （`runner.py` 与 8 个脚本全部 import 它）。下面的伪码保留为**口径说明**，
> 实际改动请改 `claim_mark.py` 并跑 `scripts/test_claim_mark.py` 回归。
> 改动理由：这同一片区域被打过三次补丁（v3.2.14 修 4 个脚本的中文【权利要求N】、
> v3.2.4 记录 claims 范围脚本空输出为常态、v3.3.0 修 runner 侧中文权项长期切 0 项），
> 每次都是「同一逻辑 N 份副本、只改了其中几份」。

## 分割方式

```python
# 日文：匹配「【書類名】特許請求の範囲」这一完整的结构化标题行
# 注意：不能只匹配"特許請求の範囲"——段落正文也包含该字符串
FOR i, line in enumerate(lines):
    IF line.strip().startswith('【書類名】') AND '特許請求の範囲' in line:
        分割点 = i
        BREAK

# 中文：匹配独立成行的"权   利   要   求   书"
# 或 line.strip().replace(' ', '') == '权利要求书'
FOR i, line in enumerate(lines):
    stripped = line.strip().replace(' ', '')
    IF stripped == '权利要求书' OR stripped == '權利要求書':
        分割点 = i
        BREAK

# 分割后：
# spec = lines[:分割点]     # 说明书段落
# claims = lines[分割点:终点] # 权利要求书（含标题行 + 各条权利要求）
#
# ⚠️ 终点不是文末，而是「下一份文件标题」——CN 常规排版是「权利要求书」在前、
#    「说明书」在后，若不截断，权项区会一路延伸到文末，把说明书正文里的
#    「1、2、…」编号列表当成权项（claim_mark.SECTION_END_TITLES 即此用）。
#    找不到下一份标题时才到文末。
```

## 权项起始标记（实测口径，v3.3.0）

> NTD 全库 1713 份带「权利要求书/特許請求の範囲」标题的文档实测（用
> `docx_to_text_subsup.py` 的真实输出统计）。**统计时不要用 python-docx 的
> `paragraph.text`**——它会丢掉 `w:ins` 修订插入的文字，实测 227640 的权项编号
> 全在 `w:ins` 里，用 `p.text` 统计会得出「编号丢失」的错误结论。

| 写法 | 份数 | 说明 |
|------|-----:|------|
| `N、` / `N.` | 1070 | 中文译稿主流 |
| `【权利要求N】` / `【請求項N】` | 515 | 日文原稿主流 |
| `[权利要求N]` | 46 | |
| `（附记N）` / `附記N` | — | 与主权项**并列的另一份清单**（主清单用「所述」、附记用「上述」） |
| `【N】`（无「請求項」字样） | — | 日文补正书，如 `【１】（補正あり）`；`{1,3}` 位限定，与说明书 4 位段号 `【0001】` 不重叠 |

两条易踩的坑：

1. **样式必须单一化**——一份文稿可能并列主权项与附记两份清单，两种标记都收会
   使两份清单的权项号互相覆盖。取**首个出现的样式**即可稳定锁定主权项。
2. **弱标记只在权项区内启用**——`N、`/`【N】` 在正文里太常见，整篇兜底场景
   （找不到权项书标题）只能用带括号/带「附记」的强标记。`N.` 后须加
   `(?![0-9])`，否则「1.5倍」会被当成权项 1。
3. **Word 自动编号**——套模板/分案译稿的权项编号常存在 `w:numPr` 里、段落文本中
   没有，`docx_to_text_subsup.py`（v3.3.0）已补数字型编号；若权项仍无编号，
   先用它转出的 txt 确认，而不是直接怀疑标记识别。

## 验证1：分段号连续性检查

```python
# 检查 spec 最后一个段落号和 claims 第一个段落号的连续性
# 如果正文段落号出现跳变或正文内容出现在错误分区，说明分割不准确
spec_paras = re.findall(r'【\d+】', spec_text)
claim_paras = re.findall(r'【\d+】', claims_text)
IF spec_paras 中最后一段的段落号与说明书的实际最大段号不符:
    → 🔴 阻断，重新检查分割逻辑
```

## 验证2：spec文件完整性（防止静默截断）

```python
# 分割后 spec 文件可能因文本中的不可见字符（分页符\f、空字符、零宽字符）
# 或 textutil/markitdown 转换异常而被静默截断，必须验证：

spec_text = ''.join(lines[:分割点])

# (a) 提取 spec 中所有段落号
spec_para_nums = sorted(set(int(re.sub(r'\D', '', m)) for m in re.findall(r'【(\d+)】', spec_text)))

# (b) 判断最大段号是否能对应说明书尾部
# 典型专利说明书最后有【符号説明】段落和总结段落，最大段号通常在 100~130 之间
max_para = max(spec_para_nums) if spec_para_nums else 0

# (c) 如果最大段号严重偏小（如 < 110），说明文件被静默截断！
IF max_para < 110:
    → 🟡 警告：spec 文件最大段落号仅 {max_para}，疑似被截断！
    → 尝试重新从原始文件读取（Office 文件换用 pandoc 或 textutil，扫描件 PDF 重新用 paddleocr），然后重新分割
    → 若多次尝试均无法获取完整内容，标记"因转换工具限制，说明书后半部分内容可能不完整"

# (d) 检查 spec 最后一段是否完整结束（不截断于句中）
last_para_text = 包含最大段号的完整行
IF last_para_text 以逗号、句号、或通常的段落结束方式结尾:
    → ✅ 正常
ELIF last_para_text 以 "，并且"、"以及"、"包含在" 等明显未结束的连词/介词结尾:
    → 🟡 警告：spec 最后一段疑似截断于句中！
    → 从原始全文中读取该段落与 spec 文件中的内容对比长度
    → 如果原始全文中的段落更长 → 确认截断，需修复分割逻辑
ENDIF
```

## 验证3：总段落数对比

```python
# 对比分割后的 spec 段落数和原始全文的 spec 段落数
original_spec_count = 在全文中统计所有段落号（排除 claims 及其后的）
split_spec_count = 在分割后 spec 中统计所有段落号

IF split_spec_count < original_spec_count:
    → 🔴 严重阻断：分割后 spec 缺少段落！
    → original_spec_count = {n1}, split_spec_count = {n2}, 差值 = {n1-n2}
    → 提示原因：可能是 markitdown/textutil 静默截断导致全文读取不全，或分割点选择错误
    → 降级策略：Office 文件尝试 pandoc 重新读取或 textutil 转换；扫描件 PDF 重新用 paddleocr 分页 OCR
```

> 🔴 CHECKPOINT · 验证3失败（spec段落数不足）时，完全阻断，必须修复数据源或分割逻辑后才能继续
