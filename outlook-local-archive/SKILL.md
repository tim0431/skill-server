---
name: outlook-local-archive
version: 1.1.0
description: Outlook 本地归档邮件迁移工具（跨平台：macOS + Windows）。每次运行先询问用户要归档的时间范围和文件夹，再把 Exchange 服务器文件夹（收件箱/已发送邮件等）中早于分界日期的邮件，批量移动到本机「在我的电脑上 / 本地数据文件(.pst)」的归档文件夹（如「收件箱归档」「已发送归档」）。触发词：归档邮件、移动邮件、收件箱归档、已发送归档、清理邮箱、邮件迁移、Outlook 归档。macOS 走 AppleScript，Windows 走 Outlook COM(pywin32)，统一入口 scripts/archive.py。
---

# Outlook 本地归档邮件迁移（macOS / Windows）

把 Exchange 服务器上的旧邮件，批量迁移到 Outlook 本机「在我的电脑上」（macOS）/ 本地数据文件 .pst（Windows）的归档文件夹。**关键前提：移动 = 从服务器删除**，移完后网页版(OWA)/手机/其他设备看不到这些邮件，只有本机 Outlook 有。

## 统一入口

所有操作走同一个脚本 `scripts/archive.py`，脚本内部按 `sys.platform` 自动分派：

| 平台 | 底层实现 | 前置依赖 |
|---|---|---|
| macOS (`darwin`) | AppleScript（`assess.scpt` / `chunk_move.scpt`） | Outlook for Mac 正在运行 |
| Windows (`win32`) | Outlook COM（`win32com.client`，即 pywin32） | Outlook 桌面版 + `pip install pywin32` |

```bash
python scripts/archive.py stores                                   # 列出数据文件与顶层文件夹（定位用）
python scripts/archive.py assess <源文件夹> <分界日期> [账号]       # 只读统计
python scripts/archive.py move   <源文件夹> <目标文件夹> <分界日期> <每批数量> [账号]  # 分批移动
```

- 分界日期统一 `YYYY-MM-DD`。
- 账号默认 `sunpengyu@chinantd.com`，其他账号作为最后一个参数传入。
- macOS 上用 `python3` 运行，Windows 上用 `python` 运行（或用当前环境的 `sys.executable`）。

---

## 核心认知（务必记住）

1. **「收件箱归档」「已发送归档」是本地文件夹**：macOS 在「在我的电脑上」节点，Windows 在本机数据文件 .pst 里，都不在 Exchange 服务器上。服务器文件夹树和在线存档 mailbox 里查不到它们。
2. **必须用 Outlook 原生移动接口，不能直接改数据库**：
   - macOS：不能改 `Outlook.sqlite`（运行时被占用，且移动涉及 Records/FolderID/服务器同步状态）。用 AppleScript `move`。
   - Windows：用 Outlook COM `MailItem.Move(destFolder)`，不要碰 .pst 文件本身。
3. **移动 = 服务器删除**：源在 Exchange、目标在本地，移动后服务器上就没了。
4. **默认账号**：`sunpengyu@chinantd.com`。若用户提到其他邮箱，替换脚本调用时的账号参数。

---

## 工作流程

### 第 0 步（每次必做）：询问用户时间范围和文件夹

**不要用任何默认值直接开工**。每次运行，先用 `AskUserQuestion` 问清楚两件事：

**问题 1 —— 归档的时间范围（分界日期）**
归档「早于该日期」的邮件。给几个常用选项，用户也可在「Other」里填具体日期：

| 选项 | 含义 |
|---|---|
| 半年前（推荐） | 分界日 = 今天往前 6 个月 |
| 3 个月前 | 分界日 = 今天往前 3 个月 |
| 1 年前 | 分界日 = 今天往前 1 年 |
| 今年年初 | 分界日 = 当年 1 月 1 日 |
| （Other 自由输入） | 具体日期，如 `2026-03-01`，或 "90 天前" |

**问题 2 —— 归档哪些文件夹（源 → 目标映射）**

| 选项 | 含义 |
|---|---|
| 收件箱 → 收件箱归档 | 只归档收件箱 |
| 已发送邮件 → 已发送归档 | 只归档已发送 |
| 两者都归档（推荐） | 收件箱 + 已发送邮件 一起归档 |
| （Other 自由输入） | 自定义源/目标文件夹名 |

拿到答案后，把「半年前 / 3 个月前 / 1 年前」换算成具体日期。**用 Python 计算，不要自己心算，也不要用平台专属的 `date`/PowerShell 命令**（macOS `date -v` 和 Windows 语法不通用）：

```python
import datetime
def months_ago(n):
    d = datetime.date.today()
    m = d.month - n
    y = d.year
    while m <= 0:
        m += 12; y -= 1
    return f"{y:04d}-{m:02d}-{d.day:02d}"

cutoff = months_ago(6)          # 半年前
cutoff = months_ago(3)          # 3 个月前
cutoff = months_ago(12)         # 1 年前
cutoff = f"{datetime.date.today().year:04d}-01-01"   # 今年年初
```

### 第 1 步：评估规模（只读，不动邮件）

```bash
python scripts/archive.py assess "收件箱" "2026-02-15"
python scripts/archive.py assess "已发送邮件" "2026-02-15"
```

输出：`源文件夹|total=总邮件数|old=早于分界日邮件数`。

（Windows 端若提示找不到文件夹，先跑 `python scripts/archive.py stores` 确认实际文件夹名。）

### 第 2 步：警告 + 确认

把规模汇总给用户，**必须明确警告**：移动 = 从服务器删除，移完后网页版/手机/其他设备看不到。用 `AskUserQuestion` 确认后再动手（选项：确认全量 / 先小样测试 / 取消）。

### 第 3 步：小样测试（每文件夹 5 封）

```bash
python scripts/archive.py move "收件箱" "收件箱归档" "2026-02-15" 5
python scripts/archive.py move "已发送邮件" "已发送归档" "2026-02-15" 5
```

核对：源减少 5、归档增加 5、主题/时间对得上。验证无误后再全量。

### 第 4 步：全量分批移动

用 Python 驱动循环调用 `archive.py move`（每批 300 封），直到 `remaining=0`：

```python
import subprocess, sys, datetime

def move_folder(src, dst, cutoff, chunk=300, acct="sunpengyu@chinantd.com"):
    total = 0
    while True:
        out = subprocess.run(
            [sys.executable, "scripts/archive.py", "move", src, dst, cutoff, str(chunk), acct],
            capture_output=True, text=True)
        line = out.stdout.strip()
        if out.returncode != 0 or not line:
            print(f"[ERR] {src}: {out.stderr.strip()[:200]}"); return total
        parts = dict(p.split("=", 1) for p in line.split("|")[1:])
        moved = int(parts["moved"]); rem = int(parts["remaining"])
        total += moved
        print(f"{datetime.datetime.now():%H:%M:%S} {src}->{dst} 本批={moved} 累计={total} 剩余={rem}", flush=True)
        if rem == 0:
            break
        if moved == 0 and rem > 0:
            print(f"[STOP] {src} 全部报错，停止"); break
    return total
```

### 第 5 步：最终核对

用 `archive.py assess` 复查：源文件夹 `old=0`，归档总数 = 迁移前 + 移出数。

---

## 平台关键要点（踩坑记录）

### macOS（AppleScript）

- **`move (列表) to folder` 会报错**：`-1700 不能将 {...} 转换为 specifier`。必须**逐封** `move m to folder`（在 `repeat` 循环里）。
- **筛选用 `whose`**：`messages of folder whose time received < cutoff`，快且准确。
- **构造分界日**（避免区域化日期字符串解析失败）：`.scpt` 已内置 `YYYY-MM-DD` → `current date` 逐字段赋值 + 英文月份名映射。
- **本地文件夹引用**：`folder "收件箱归档" of on my computer`
- **服务器文件夹引用**：`folder "收件箱" of exchange account "sunpengyu@chinantd.com"`
- **嵌套子文件夹**：`folder A of folder B of acct`（如「已删除邮件」下的「已发送邮件」）。
- **速度**：约 100 封 / 6 秒，每批 300 封稳定零错误。
- 发件人字段 AppleScript 返回会乱码（编码显示问题），不影响邮件本身，验证时以主题/时间/数量为准。

### Windows（Outlook COM / pywin32）

- **连接**：`win32com.client.Dispatch("Outlook.Application")` + `GetNamespace("MAPI")`。
- **区分 Exchange 与本地 .pst**：遍历 `ns.Folders`，用 `top.Store.ExchangeStoreType` 判断——`0`/`2` 是 Exchange 邮箱，其余（如 `3`）是本地数据文件 .pst。源文件夹在 Exchange Store 下，归档文件夹在非 Exchange Store 下。
- **时间字段**：收件箱用 `ReceivedTime`，已发送邮件的 `ReceivedTime` 常为空、要用 `SentOn`。脚本已按 `ReceivedTime → SentOn → CreationTime` 顺序回退取时间。
- **移动**：`mail.Move(destFolder)`；先收集旧邮件列表快照再移动，避免遍历 `Items` 集合时动态变化。
- **速度**：Windows COM 逐个属性访问比 AppleScript 慢，几千封可能要几分钟，属正常。
- **找不到文件夹时**：先跑 `archive.py stores` 确认数据文件 DisplayName 和顶层文件夹实际名称（中文 Outlook 里「已发送邮件」可能显示为「已发送邮件」或「Sent Items」）。
- **前置**：`pip install pywin32`，且 Outlook 桌面版需在运行（COM 会自动拉起）。

---

## 前置条件

- **macOS**：Outlook for Mac 正在运行；目标归档文件夹已存在于「在我的电脑上」。
- **Windows**：Outlook 桌面版（COM 支持）；`pip install pywin32`；本机已有 .pst 数据文件且其中已建好「收件箱归档」「已发送归档」文件夹（在 Outlook 里「文件 → 打开 Outlook 数据文件」或新建数据文件后手动建）。
- 脚本默认账号 `sunpengyu@chinantd.com`，其他账号作为最后一个参数传入。

## 注意事项

- 移动不可逆（可反向 move 回服务器但很麻烦），务必先小样测试 + 用户确认。
- 已删除邮件里的同名「已发送邮件」子文件夹不属于「已发送」范围，别误动（除非用户明确要求）。
- 每次运行都要重新询问用户，因为归档的时间范围和目标文件夹可能每次都不同。
