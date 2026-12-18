# 命令行用法、脚本说明、依赖与故障排除（本地 CLI 运行时参考；门户内无需阅读）

## 快速开始

### 命令行用法（跳过前置流程，直接下载）

```bash
# 推荐：一次查询下载多个同族，所有文件保存到同一目录（JP 日文命名，US/EP 英文命名）
python3 scripts/jplatpat_opd.py --country CN --number 117897278 --output ./OPD_download --families JP,US,EP

# 单独下载某个同族（同样保存到指定目录）
python3 scripts/jplatpat_opd.py --country JP --number 2023045254 --output ./OPD_download

# 照会／下载完成后，生成同族一覧.md（v2.2.0・推奨）
python3 scripts/build_family_report.py \
  --report   ./OPD_download/download_report.json \
  --docs-dir ./OPD_download \
  --case-id  183380-JPHOM \
  --output   "./OPD_download/183380-同族一覧.md"
```

> 💡 `--families` を省略すると **查询国だけ**が対象になり、外国の書類は
> 「Found 0 candidate documents after filtering」となって全部スキップされる。
> 外国の審査ファイルを落とすときは必ず `--families JP,US` のように明示すること。

### 脚本参数

| 参数 | 必填 | 说明 | 默认值 |
|------|------|------|--------|
| `--country` | 是 | 国别代码：JP/US/EP/WO/CN/KR/AU/CA/IN/NZ/TW/IL | - |
| `--exclude-apps` | 否 | 逗号分隔申请号（如 `JP2022196778A,JP2022196779A`）：这些申请的**全部书类不下载**。用于用户选择「不含分案」 | 空（不排除） |
| `--number` | 是 | 公开号/申请号（不含国别代码，或含国别代码的完整号码） | - |
| `--output` | 是 | 输出目录 | - |
| `--families` | 否 | 要下载的同族国家，逗号分隔，如 `JP,US,EP`。为空则仅下载 `--country` 指定的查询国 | `--country` 指定国 |
| `--max-docs` | 否 | 每个同族最大下载文件数，默认 50 | 50 |
| `--timeout` | 否 | 页面加载超时毫秒数 | 60000 |
| `--max-retries` | 否 | 关键操作失败时的重试次数 | 3 |
| `--dry-run` | 否 | 仅检索文档列表，不实际下载 | false |
| `--mode` | 否 | 输出模式：`simple`（默认，现状）或 `complex`（日文审查经过报告） | simple |
| `--oa-file` | 否 | 复杂模式下需要用户上传的 CN OA 文件路径（.docx） | - |
| `--headless` | 否 | 是否无头模式，默认 true | true |

> 注：JP 文件使用日文命名，US/EP 文件使用英文命名。


## 故障排除

### 问题 1：J-PlatPat 返回「該当するデータがありません」

- 检查号码是否输入正确，并确保已去掉末尾的文献种类代码（A1/A2/B1/B2等）
- 检查是否选择了正确的国别
- 对于 US 公开号，使用纯数字公开号（去掉 A1 等后缀），例如 `US20240176972A1` 应输入 `20240176972`
- 对于 JP 申请号，使用纯数字格式
- 该专利在 J-PlatPat OPD 中无数据是正常现象，J-PlatPat 主要收录 JP/US/EP 审查文件

### 问题 2：OPD 中无数据怎么办？

- 如实告知用户"该号码在 J-PlatPat OPD 中无数据"
- 询问用户是否有 JP/US/EP 同族的号码可以查询
- 用户提供后，用新号码重新 dry-run 再确认

### 问题 3：下载失败或超时

- 增加页面超时：`--timeout 90000`
- 增加重试次数：`--max-retries 5`
- 使用 dry-run 先检查文档列表：`--dry-run`
- 关闭无头模式排查： `--headless false`
- 检查网络连接和 J-PlatPat 网站状态

### 问题 4：PDF URL 无法获取

- 某些文档可能为文本形式而非 PDF
- 脚本会保存 viewer 页面 HTML 供人工检查
- 单个文件失败不会影响其他文件下载

### 问题 5：`同族一覧.md` 的某个节写成「（未取得）」（v2.2.0）

| 未取得的节 | 原因 | 处理 |
|------------|------|------|
| 発明名称・出願人 等 | 没传 `--cn-pdf`，或该 PDF 首页文本层缺失 | 传 CN 公开公報 PDF；扫描件先 OCR |
| 1. 同族構成 | 没找到 `document_list_expanded.txt` | 用 `--expanded` 明确指定 |
| 3. 審査書類の要旨 | `--docs-dir` 里没有 `JP_YYYYMMDD_拒絶理由通知書.pdf` 形式の PDF | 先下载审查文件；文件名格式必须为 `<CC>_<YYYYMMDD>_<種別>.pdf` |
| 3. 審査書類の要旨（**空欄**） | JP 庁 PDF が RKSJ CMap（`90ms-RKSJ-H`）で、抽出テキストが `\x8b\x91…` のように化けていた。**v2.2.2 で自動復元済み** | それでも空なら `--docs-dir` の PDF にテキスト層があるか確認（スキャン画像なら OCR が必要） |
| 4. 引例対応 | 没传 `--case-dir`，或文件夹里没有 `*-D<n>-*.pdf` | 传案件文件夹路径 |

> 抽不出来时**不要手写数值**。先确认上面 4 项，再重跑。

### 问题 6：OPD 脚本跑完不退出（结果已落盘）

`jplatpat_opd.py` 在写出结果文件后，进程有时不会自行结束（浏览器 close 挂起）。
- **结果文件是完整的**，可以正常读取使用。
- 用外部超时/后台任务方式调用，落盘后手动结束即可。
- 判定依据：`document_list_expanded.txt` / `download_report.json` 已生成且内容完整。


## 脚本说明

### `scripts/jplatpat_opd.py`

Python 入口脚本，负责：
- 解析命令行参数
- 验证国别支持性
- 调用 Node.js 下载脚本
- 整理输出文件

### `scripts/download_opd_docs.js`

Node.js + Playwright 核心自动化脚本，负责：
- 浏览器操作
- 文档列表提取
- PDF 下载

### `scripts/generate_family_analysis.py` 🆕

Python 分析脚本（复杂模式专用），负责：
- 解析 CN OA 文件提取引例信息
- 分析下载的外国审查通知书 PDF
- 对照 CN 引例与外国引用
- 生成日文「本願の対応する外国出願の審査経緯について」报告

### `scripts/build_family_report.py` 🆕 (v2.2.0)

同族一覧レポート生成脚本。照会／下载の出力から `同族一覧.md` を作る。
詳細・引数・運用ルールは「同族一覧レポート（v2.2.0）」章を参照。

主な内部関数（他スクリプトからも import 可）：

| 関数 | 作用 |
|------|------|
| `parse_family_table(text)` | `document_list_expanded.txt` → 同族構成表（国別の出願/公開/登録番号） |
| `parse_document_lists(text)` | 同 → 国別書類一覧（**全同族分**。`--families` で絞られない） |
| `parse_cn_pub(pdf)` | CN 公開公報 PDF → 著録事項（名称/出願人/発明者/優先権） |
| `parse_refusal_notice(text)` | 日文拒絶理由通知書 → 適用条文・審査官・**請求項別引用関係**・**引用文献等一覧** |
| `parse_response_docs(texts)` | 意見書／補正書 → 提出日・**補正の説明**・**相違点の主張** |
| `jp_doc_number(s)` / `jp_doc_numbers(s)` | 日文文献表記 → 比較用番号（昭/平/令 を西暦換算） |
| `doc_numbers_from_name(name)` | ファイル名から文献番号を抽出（案件番号・D 番号は拾わない） |
| `pretty_docnum(raw, cc, role)` | `JP.2021071730.A` → `JP2021071730A`（無記号の「国コード＋番号＋種別コード」。v2.2.10 以降。`特願2021-071730` 等の記号付き表記は廃止） |
| `scan_case_dir` / `match_case_refs` | 引例ファイル ↔ 引用文献番号の突き合わせ |

⚠️ 日文 PDF は全角で組まれる。正規化は NFKC を通すため、
`＜引用文献等一覧＞` は `<引用文献等一覧>`、`［相違点］` は `[相違点]` になる。
**パターンを書くときは半角・全角の両方を受けること。**

### `scripts/patsnap_fallback.py` 🆕 (v1.8.0)

Python 兜底脚本（OPD 失败时使用），负责：
- P002 检索：公开号 → patent_id
- P014 同族成员列表（可选 `--family`）
- P048 海外审查文件清单（自动翻页，limit 固定 10）
- 按与主路径一致的默认规则筛选并下载 PDF
- 生成 `download_report.json`（含 `finalOutcomes` 和 `cost_calls` 计费统计）


## 依赖

- Python 3.9+
- Node.js 18+
- Playwright（通过 `npm install playwright` 安装）
- pymupdf（用于复杂模式 PDF 文本提取）
- 同族一覧レポート（v2.2.0）：`pypdf`（PDF テキスト抽出）。**`pymupdf` ではなく `pypdf` を使う**
  （テキスト抽出のみで十分かつ軽量。`pip install pypdf`）
- requests（兜底路径 API 调用）
- 智慧芽 API Key（兜底路径用，读取本 skill `config.json` 或 patsnap-search skill 的 `config.json`）

> ⚠️ **浏览器安装（版本错配坑）**：本 skill 自带 `node_modules/playwright-core`，
> 必须用**该自带版本**对应的 Chromium 构建号，否则报
> `Executable doesn't exist ... chromium_headless_shell-<rev>`。
> 若启动报此错，用 skill 自带 cli 补装（而非全局 playwright）：
> ```bash
> node <skill>/node_modules/playwright-core/cli.js install chromium
> ```


## 平台兼容性

本 skill 同时支持 **macOS** 和 **Windows**：

- `jplatpat_opd.py`：通过 `shutil.which` 动态查找 Node.js，通过相对路径定位 `node_modules`
- `download_opd_docs.js`：使用 Node.js 原生 `https` 模块下载 PDF（不依赖系统命令如 `curl`）
- `generate_family_analysis.py`：全部使用 `pathlib.Path` / `os.path.join` 处理路径
- 可通过环境变量 `WORKBUDDY_NODE_ROOT` 自定义 Node.js 安装根目录

