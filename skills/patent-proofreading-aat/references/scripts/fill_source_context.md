# fill_source_context

- 所属步骤：3a.7
- 脚本：`fill_source_context.py`

## 一句话

**v3.3.10** B 回原文核证的两半（同一文件两种模式，**共用一套定位实现**：直接 `from verify_src_text import verify_src_text`）

## 完整说明（原文）

**v3.3.10** B 回原文核证的两半（同一文件两种模式，**共用一套定位实现**：直接 `from verify_src_text import verify_src_text`）。**① `--requests` 模式**：按 B 趟 1 的 `need_source_check` 取回**原文段落 + 译文段落**（支持多位置跨段请求、重复位置走缓存；`location_missing` 显性记账并写明「不得据此判定原文为空」），输出 `_src_context.json`，`stats` 保证 `resolved + unresolved == locations` 可自证；空请求 → rc 0 且落盘 `requested=0`（与「没跑」可区分）。**② `--check-quotes` 模式**：逐字核对 B 趟 2 每条 `source_original` 的 `src_quote`，**允许范围＝本次送审的段落**（跨段比对按并集判，但不放开到整篇——判据是「你有没有看过这句话」而非「原文里有没有」），引文真实却不在范围内单列 `out_of_scope` 并把理由与「疑似虚构」区分开；`src_quote` 短于 6 字符视为无证据。`passed` 是唯一可下发子集。**rc 语义**：0 正常 / 2 有发现（有位置取不到、或有作废）——**rc≠0 不是执行失败**
