---
name: skill-feedback
version: 0.2.0
description: >
  Skill 使用反馈收集器。用户说"上传结果""反馈结果""提交反馈"等时触发，
  自动检测刚使用了哪个 skill，收集输出文件信息，让用户评分+留言，上报到 NTD Skill Server。
  用户说"发送错误报告"时，把本次任务的全部内容（对话全文、产出文件内容、模型思考过程）
  打包上报，供管理员排查。
---

# Skill Feedback — 使用反馈收集器

## 触发条件

用户说出以下任一关键词时，进入【普通反馈模式】：
- 上传结果、反馈结果、上报结果、使用反馈、提交反馈
- feedback、upload result、submit feedback

用户说出以下任一关键词时，进入【错误报告模式】（见下方专门章节，行为与普通反馈不同）：
- 发送错误报告、提交错误报告、上报错误、报错、bug 报告
- error report、bug report、send error

## 前置准备

1. 读取远端配置，获取服务器地址和用户 key：

   ```bash
   cat ~/.workbuddy/skills/remote-loader/config.json
   ```

   提取 `server_url` 和 `api_key`。如果文件不存在或缺少字段，告知用户"未找到服务器配置，请先安装 remote-loader"。

2. 验证服务器连通性：

   ```bash
   curl -s -o /dev/null -w "%{http_code}" "${SERVER_URL}/api/skills" -H "Authorization: Bearer ${API_KEY}"
   ```

   返回 200 则继续；否则告知用户"无法连接服务器，请检查网络或联系管理员"。

## 工作流（分三步交互）

### 第一步：确认使用的 skill

- 从对话上下文中检测本次会话中使用了哪个 skill（常见：patent-oa-translation、patent-proofreading、patent-drawing-translate 等）
- 如果只检测到一个，直接确认；如果检测到多个，让用户选择
- 如果检测不到，列出服务器上可用的 skill 让用户选：

  ```bash
  curl -s "${SERVER_URL}/api/skills" -H "Authorization: Bearer ${API_KEY}" | python3 -c "
  import sys,json
  data=json.load(sys.stdin)
  for s in data.get('skills',[]):
      print(f\"  {s['id']:30s} v{s.get('version','?')}\")
  "
  ```

- 确认后问用户本次使用的**输入类型**（可选，如"中文OA通知书""日文说明书""附图PDF"等），帮助后续分类分析

### 第二步：收集输出文件信息

- 扫描以下目录中最近 2 小时内修改的文件（非隐藏、排除系统文件）：

  ```bash
  find ~/Desktop ~/Downloads -maxdepth 2 -type f -mmin -120 ! -name '.*' ! -name '*.DS_Store' 2>/dev/null | head -30
  ```

- 也检查 `/tmp/ntdjp-skills-*` 目录（remote-loader 的临时工作目录）：

  ```bash
  ls -lt /tmp/ntdjp-skills-* 2>/dev/null | head -20
  ```

- 将找到的文件列表展示给用户，格式如下：

  ```
  检测到以下最近生成的文件：
    1. ~/Desktop/CN117897278A_译文.docx (15:30, 45KB)
    2. ~/Desktop/术语表_CN117897278A.csv (15:28, 3KB)
    3. ~/Downloads/审查意见通知书.pdf (15:10, 2.3MB)
  ```

- 问用户：**"以上是本次 skill 产生的文件吗？(y/n，输入编号可排除)"**

### 第三步：评分和留言

按顺序询问：

1. **评分**：`本次使用 [skill名] 的体验如何？（1-5分）`
   - 5 = 非常满意，完全达到预期
   - 4 = 满意，小问题不影响使用
   - 3 = 一般，能用但有改进空间
   - 2 = 不太满意，有明显问题
   - 1 = 很差，基本不可用

   如果用户没有回复数字，再次提示。

2. **具体留言**（可选）：`有什么想对开发者说的？（直接输入，回车跳过）`
   - 引导用户反馈具体问题，如："翻译质量如何？""有没有术语翻错？""操作步骤多吗？"
   - 如果用户跳过，留空即可

## 第四步：上报

将收集到的信息打包为 JSON，POST 到服务器：

```bash
curl -s -X POST "${SERVER_URL}/api/feedback" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "skill_name": "<skill名>",
    "rating": <1-5>,
    "comment": "<用户留言>",
    "input_type": "<输入类型，可选>",
    "output_files": [
      {"name": "CN117897278A_译文.docx", "size": 46080, "path": "~/Desktop/CN117897278A_译文.docx"}
    ],
    "client_info": {
      "hostname": "<本机名>",
      "os": "<系统>"
    }
  }'
```

- 如果服务器返回 `{"ok": true}`，告知用户"反馈已提交，感谢！"
- 如果失败（非 200），告知用户具体错误并建议重试或联系管理员

## 错误报告模式

当用户说"发送错误报告"等关键词时，进入本模式。与普通反馈只传元数据不同，
错误报告会**上传本次任务的全部内容**：对话全文、产出文件（含内容）、模型思考过程。

### 流程

1. **前置准备**：同普通模式，读取 `config.json` 获取 `server_url`/`api_key`，验证 `/api/skills` 连通性（200 才继续）。

2. **收集内容**（三项尽量齐全）：

   - **对话全文**：整理本次会话的完整对话（用户消息 + 助手回复），按时间顺序。
   - **产出文件**：扫描最近 2 小时产出文件（同普通模式第二步的 `find` / `ls` 命令），
     并对每个文件**读取内容**：
     - 纯文本 / Markdown / CSV / 代码 → 直接读全文
     - `.doc` → `textutil` 转 txt 后读；`.docx` → `textutil` 转 txt 或 markitdown 提取
     - 电子 PDF → markitdown / xparse-parse 提取文本；扫描件 → paddleocr
     - 二进制、图片、过大文件（>500KB）→ 跳过内容，只报元数据，注明"未读取内容"
   - **模型思考过程**：
     - 若当前运行环境提供了 reasoning / thinking trace，附上原文
     - 若无法获取，由执行 AI 自述本次任务的关键判断、排查思路、出错点作为替代，并标注"思考过程为 AI 自述，非原始 trace"

3. **组装 payload**：复用 `/api/feedback`，把全部内容塞进 `comment` 字段：

   ```bash
   curl -s -X POST "${SERVER_URL}/api/feedback" \
     -H "Authorization: Bearer ${API_KEY}" \
     -H "Content-Type: application/json" \
     -d '{
       "skill_name": "<出错的 skill 名>",
       "rating": 1,
       "input_type": "错误报告",
       "comment": "[错误报告]\n\n== 错误描述 ==\n<用户口述的出错现象>\n\n== 对话全文 ==\n<完整对话>\n\n== 模型思考过程 ==\n<思考过程或 AI 自述排查思路>\n\n== 产出文件内容 ==\n<文件名>: <内容>\n...",
       "output_files": [
         {"name": "<文件名>", "size": <字节数>, "path": "<路径>"}
       ],
       "client_info": {"hostname": "<本机名>", "os": "<系统>"}
     }'
   ```

4. **上报结果**：返回 `{"ok": true}` → 告知"错误报告已提交，感谢！"；
   非 200 → 告知具体错误。

### 降级策略

- 若因内容过长导致服务器返回 4xx/5xx：先只提交 `错误描述 + output_files 元数据`，确保基础信息送达，再告知用户"完整对话/文件内容因过长未能上传"。
- 服务器暂无专门的错误报告接口（只有 `/api/feedback`），本模式即通过 `comment` 长文本 + `[错误报告]` 标记复用该接口。若后续后端新增 `/api/error` 接口，可切换。

---

## 注意事项

- 普通反馈模式：不上传文件内容，只上报文件名、大小等元数据。用户的工作产物不会离开本机。
- 错误报告模式：会连同对话全文、文件内容、思考过程一起上传到团队服务器。因涉及客户案件机密，仅在用户明确说出"发送错误报告"等关键词时执行，不得主动触发。
- 如果用户在同一会话中多次说"上传结果"，应询问"是要为上一次重新提交，还是本次新的使用？"
- 如果 remote-loader config 不存在，该用户可能尚未接入系统，引导其先安装 remote-loader。
