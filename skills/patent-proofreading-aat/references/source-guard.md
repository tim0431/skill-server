# 源文件保护（Word「占用 / 能打开不能保存」防护）

> 触发：仅本机 `.docx` / `.doc`（门户 `in/` 只读、AAT 为 JSON，均跳过）。

```bash
python3 scripts/source_guard.py check "<源文件.docx>"                        # exit 2 命中风险
python3 scripts/source_guard.py unlock "<源文件.docx>"                       # 预览清单（dry-run）
python3 scripts/source_guard.py unlock "<源文件.docx>" --yes                 # 用户同意后执行
python3 scripts/source_guard.py prepare "<源文件.docx>" --workdir workspace/{案号}  # 复制副本并记 md5
python3 scripts/source_guard.py verify "<源文件.docx>" --workdir workspace/{案号}   # 收尾验源文件未动
python3 scripts/check_holders.py "<源文件>" "<产出文件>"                     # 收尾验读写句柄
```

- 禁止写回源路径；禁止在源文件同目录生成任何中间文件。
- 落地修订一律用 `python-docx` 写新文件，不要用 `editor_sdk` 打开用户原稿（防跨天 `O_RDWR` 句柄占用）。
