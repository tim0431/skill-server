# J-PlatPat OPD 下载脚本参考

## 支持的国别代码

| 代码 | 界面显示 | 备注 |
|------|----------|------|
| JP | 日本(JP) | 优先使用公开号或申请号 |
| US | アメリカ(US) | 优先使用 A1 公开号 |
| EP | EPO(EP) | 仅当存在 EP 同族成员时有效 |
| WO | WIPO(WO) | 需存在 PCT 申请 |
| CN | 中国(CN) | 可尝试 |
| KR | 韓国(KR) | 可尝试 |
| AU | オーストラリア(AU) | 可尝试 |
| CA | カナダ(CA) | 可尝试 |
| IN | インド(IN) | 可尝试 |
| NZ | ニュージーランド(NZ) | 可尝试 |
| TW | 台湾(TW) | 可尝试 |
| IL | イスラエル(IL) | 可尝试 |

## 环境要求

- Node.js 18+
- Playwright 已安装
- Python 3.9+

## 命令示例

```bash
# 日本
python3 scripts/jplatpat_opd.py --country JP --number 2023045254 --output ./JP2023045254

# 美国
python3 scripts/jplatpat_opd.py --country US --number 20230090527 --output ./US20230090527

# 欧洲（EP）
python3 scripts/jplatpat_opd.py --country EP --number 2023XXXXXX --output ./EP2023XXXXXX
```

## 常见问题

### 1. 德国(DE)无法下载

J-PlatPat OPD 不支持德国国家局。若只有 DE 成员，请改用：
- DPMA: https://register.dpma.de/DPMAregister/pat/experte
- Espacenet: https://worldwide.espacenet.com/

### 2. Node.js 报错 `--use-system-ca is not allowed`

Python 脚本已自动清除 `NODE_OPTIONS`，若仍遇到请手动执行：

```bash
NODE_OPTIONS="" NODE_PATH=/Users/work/.workbuddy/binaries/node/workspace/node_modules node scripts/download_opd_docs.js ...
```

### 3. 找不到 Playwright 模块

确保 Playwright 已安装在 Node 工作区：

```bash
cd /Users/work/.workbuddy/binaries/node/workspace
npm install playwright
```

## 输出文件说明

- `document_list.txt`: 搜索结果页面文本
- `document_list_expanded.txt`: 展开文档列表后的文本
- `download_report.json`: 下载结果 JSON
- `*.pdf`: 下载的 PDF 文件
- `*_viewer.html`: 当无法提取 PDF URL 时保存的 viewer 页面

