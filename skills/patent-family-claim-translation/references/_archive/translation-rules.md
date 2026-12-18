# 权利要求翻译规则参考

> 本文档供 AI 翻译和人工审核时参考。实际执行以母案中文说明书的术语和表达为准。

---

## 一、权利要求标准表述

### 1.1 独立权利要求

```
格式：一种[发明名称]，其特征在于，[技术特征]。

日文原文模式：
  [発明名称]であって、
  [技術的特徴]を備えることを特徴とする[発明名称]。

英文原文模式：
  A [invention name], comprising:
  [technical features],
  characterized in that [distinguishing features].

英文 Jepson 型：
  A [invention name] comprising [preamble],
  characterized by [characterizing portion].
```

### 1.2 从属权利要求

```
格式：根据权利要求X所述的[发明名称]，其中，[附加特征]。

日文原文模式：
  請求項Xに記載の[発明名称]において、
  [付加的特徴]を備えることを特徴とする[発明名称]。
  ※ 部分引用（～において）更常见

英文原文模式：
  The [invention name] according to claim X, wherein [additional feature].
  The [invention name] as claimed in claim X, further comprising [additional feature].
```

### 1.3 多项从属权利要求

```
格式：根据权利要求X至Y中任一项所述的[发明名称]，其中，[特征]。

日文：請求項XからYのいずれか一項に記載の[発明名称]において、
英文：The [invention name] according to any one of claims X to Y, wherein...
```

---

## 二、常见句式译法对照

### 2.1 结构/组成

| 日文 | 英文 | 中文（以母案为准） |
|------|------|-------------------|
| Aを備える | comprising A | 具备A / 包括A / 具有A |
| AとBとを備える | comprising A and B | 具备A和B |
| Aからなる | consisting of A | 由A构成 |
| Aを含む | including A | 包括A / 包含A |
| Aが設けられる | A is provided | 设置有A / 设有A |
| Aが配置される | A is arranged/disposed | A被配置为 / A配置在... |
| AとBとを有する | having A and B | 具有A和B |

### 2.2 连接/关系

| 日文 | 英文 | 中文（以母案为准） |
|------|------|-------------------|
| Aに接続される | connected to A | 与A连接 / 连接于A |
| Aに固定される | fixed to A | 固定于A |
| Aに取り付けられる | attached to A | 安装于A / 安装在A |
| Aに当接する | abuts A | 与A抵接 / 抵接于A |
| Aに対向する | faces A | 与A对置 / 面对A |
| Aを囲むように | so as to surround A | 包围A / 以包围A的方式 |
| Aに沿って | along A | 沿着A |

### 2.3 功能/动作

| 日文 | 英文 | 中文（以母案为准） |
|------|------|-------------------|
| ～ように構成される | configured to ~ | 构成为能够~ / 构成为~ |
| ～ように動作する | operates to ~ | 以~的方式动作 |
| ～が可能である | capable of ~ | 能够~ / 可以~ |
| ～するための | for ~ing | 用于~的 |
| ～に応じて | in response to / according to | 根据~/响应于~/对应于~ |
| ～に基づいて | based on | 基于 / 根据 |

### 2.4 限定/范围

| 日文 | 英文 | 中文（以母案为准） |
|------|------|-------------------|
| 前記 | said / the aforementioned | 所述 / 前述 |
| 該 | the / said | 该 / 所述 |
| 当該 | the / said | 该 / 所述 |
| 少なくとも1つ | at least one | 至少一个 |
| 実質的に | substantially | 实质上 / 大致 |
| 略 | approximately | 大致 / 约 |
| ～以上 | or more / or greater | ~以上 |
| ～以下 | or less / or smaller | ~以下 |

### 2.5 选择/并列

| 日文 | 英文 | 中文 |
|------|------|------|
| 及び / 並びに | and | 以及 / 和 |
| 又は / 若しくは | or | 或 / 或者 |
| A及びBの少なくとも一方 | at least one of A and B | A和B中的至少一方 |
| A又はBのいずれか | either A or B | A或B中的任一个 |
| A、B、及びCからなる群より選択される | selected from the group consisting of A, B, and C | 从由A、B和C构成的组中选择的 |

---

## 三、禁止事项（约束翻译特有）

除了 `patent-proofreading` 的 8 条通用禁止事项外，约束翻译额外遵守：

| # | 禁止事项 | 为什么 | 正确做法 |
|---|---------|--------|---------|
| 1 | **禁止替换母案术语** | 母案"凸缘部"不能翻成"法兰部""凸缘部分" | 100% 使用母案中文对应词 |
| 2 | **禁止改变母案句式风格** | 母案用"所述"，不能改成"该""前述" | 以母案说明书中的虚词用法为准 |
| 3 | **禁止忽略新增特征** | 外文权利要求的新增特征可能改变保护范围 | 检测到新增必须标注 |
| 4 | **禁止将相同概念翻成不同词** | 整个权要中同一外文词的中文译法必须统一 | 横向扫描全文术语一致性 |
| 5 | **禁止按"通用译法"而非母案译法** | 即使母案译法不常见，也必须以母案为准 | 母案 > 术语库 > 通用译法 |

---

## 四、日→中 翻译高发错误（翻译时防范）

> 详见 `patent-proofreading` SKILL.md「日→中机器翻译结构错误高发清单」13 类。

翻译权利要求时最危险的 5 类：

1. **类型7（による修饰方向）**：定语（"的"）vs 状语（"通过"）→ 直接影响保护范围
2. **类型1（格助词管辖范围）**：に+を同句 → 逐词确认语义角色
3. **类型8（多重并列+定语嵌套）**：成分列表层级 → 直接影响保护范围
4. **类型6（否定范围）**：句尾否定作用域 → 直接影响保护范围
5. **类型10（限定词范围）**：のみ/だけ 作用范围 → 直接影响保护范围

---

## 五、版本历史

| 版本 | 日期 | 变更 |
|------|------|------|
| v0.1.0 | 2026-08-03 | 初始版本 |
