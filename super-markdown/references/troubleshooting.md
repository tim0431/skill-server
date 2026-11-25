# 常见问题

| 问题 | 解决 |
|------|------|
| markitdown: command not found | 使用管理路径：`/Users/work/.workbuddy/binaries/python/envs/default/bin/markitdown` |
| `markitdown[all]` 安装失败 | 确保使用托管 Python 3.13.12，不要用系统 Python 3.9 |
| OCR 识别为空 | 检查 tesseract 是否安装：`brew list tesseract`，确保中文语言包：`brew install tesseract-lang` |
| xparse-cli: command not found | 运行安装脚本：`source <(curl -fsSL https://dllf.intsig.net/download/2026/Solution/xparse-cli/install.sh)` |
| rapidocr 未安装 | `pip install rapidocr_onnxruntime pymupdf`（约 30 秒，无需 paddlepaddle） |
| 日文识别报缺模型 | 确认 `models/japan_PP-OCRv4_rec_infer.onnx` 存在；缺则见 environment-setup.md 下载地址 |
| 加密 PDF | markitdown 不支持加密 PDF；xparse 可用 `--password <PWD>` 参数 |
| 文件太大 | 使用 `max_pages` 参数先预览前10页：`extract_pdf.py document.pdf 10` |
| 扫描版检测不准 | 手动指定：电子版用 markitdown，扫描版用 rapidocr_ocr.py / xparse-parse |
| .doc 旧格式无法转换 | 使用 `textutil -convert docx` 先转为 .docx（macOS 自带，无需安装） |
