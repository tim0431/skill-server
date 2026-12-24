# check_holders

- 所属步骤：防护
- 脚本：`check_holders.py`

## 一句话

**v4.0.2（新增）** 收尾句柄体检——回答「校对完为什么这个 word 打不开/存不了」

## 完整说明（原文）

**v4.0.2（新增）** 收尾句柄体检——回答「校对完为什么这个 word 打不开/存不了」。用 `lsof -Fpcn` 取持有者、`lsof -p` 补 FD 模式（`r` 只读／`u` 读写／`w` 只写），只把**写句柄**判为风险：`editor_sdk`／`editor_sd`（WorkBuddy 的 `@tencent/tencent-docs-ai-engine` 后端）以 `u` 持有时 exit 2 并给出处置路径；`Electron` 单独归为 INFO（对文档仅只读缓存，对自身 db 为读写属正常，**不可 kill 主进程**）；Word／WPS／python 视为用户或本流程正在编辑。**来历**：实测 PID 36235 打开 7 次、close 5 次，跨 5 天以 O_RDWR 持有 3 个 docx，用户 Word 只读——而 `source_guard.py check` 当时全绿，故句柄与属性必须分开查。**`--scan`**：不指定文件时扫全盘（`lsof -c editor_sd`）列出 editor_sdk 仍攥着的全部 Office 文档，用于「又一个文件打不开了」的一键普查；实测 kill 36235 后该模式返回干净、源文件 md5/mtime 未变、源目录原子替换（Word 保存路径）畅通
