# xparse-cli 详细参考

## 安装与配置

```bash
# 一键安装
source <(curl -fsSL https://dllf.intsig.net/download/2026/Solution/xparse-cli/install.sh)

# 验证
xparse-cli --version
```

## 免费 API（零配置）

支持格式：PDF、图片（jpg/png/tiff/bmp）

```bash
xparse-cli parse document.pdf                  # Markdown → stdout
xparse-cli parse document.pdf --view json      # JSON → stdout（结构化数据）
xparse-cli parse document.pdf --output /tmp    # 保存到目录
```

## 付费 API

需先认证：`xparse-cli auth`

解锁格式：doc(x)/ppt(x)/xls(x)/HTML/OFD/RTF

```bash
xparse-cli parse document.docx --page-range 1-5
xparse-cli parse sheet.xlsx --include-char-details
xparse-cli parse protected.pdf --password "mypassword"
```

## 常用参数

| 参数 | 说明 |
|------|------|
| `--view json` | 输出结构化 JSON（含坐标、置信度） |
| `--output <DIR>` | 保存 Markdown + 图片到指定目录 |
| `--page-range 1-5` | 指定页码范围 |
| `--password <PWD>` | 加密文档密码 |
| `--include-char-details` | 输出字符级详情（bbox + 置信度） |
