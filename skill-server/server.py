#!/usr/bin/env python3
"""Skill Server - 远程 skill 共享服务（零依赖，仅用标准库）

用法:
    python3 server.py [--host 0.0.0.0] [--port 8899] [--dir <skills目录>]

API:
    GET /api/health                     健康检查（无需鉴权）
    GET /api/skills                     列出所有 skill
    GET /api/skills/<name>              获取 skill 元数据 + 文件清单
    GET /api/skills/<name>/file/<path>  下载单个文件
    GET /api/skills/<name>/package      打包下载整个 skill（zip）

鉴权: 除 /api/health 外，所有请求需带 header:  Authorization: Bearer <key>

独立站点（审查员查询系统，与面板无关，公开无鉴权）:
    GET /                       门户页（NTDJP 工作台，各功能入口）
    GET /examiner/<file>        静态文件；支持 gzip 与 Last-Modified/304

专利同族检索（访问控制由 FAMILY_REQUIRE_AUTH 决定，默认不鉴权）:
    GET    /family/                     前端页面（静态）
    GET    /api/family/status           队列可用性
    GET    /api/family/tasks            最近任务列表
    GET    /api/family/task/<id>        任务状态与结果（前端轮询用）
    GET    /api/family/file/<id>/<name> 下载产物（PDF / 同族一覧.md / json）
    GET    /api/family/zip/<id>         把该任务全部产物打包下载
    POST   /api/family/task             建任务 {country,number,families,max_docs,dry_run,force
                                        [,cn_oa_b64,cn_oa_name]}  ← CN OA 可选，用于生成
                                         「引例 ↔ 外国引用文献」对应表（解析完即删）
    POST   /api/family/cancel           取消任务 {task_id}
    POST   /api/family/resolve          申请号 → 公开号（智慧芽，不经队列）
    DELETE /api/family/task/<id>        删除任务与产物

译文校对（访问控制与 /family/ 同层，默认不鉴权；产物为临时性质）:
    GET    /proofread/                  前端页面（静态）
    GET    /api/proofread/status/<id>    任务状态（前端轮询用）
    GET    /api/proofread/report/<id>    校对报告 HTML（自包含）
    GET    /api/proofread/queue         队列可用性
    POST   /api/proofread/task          建任务 {src_b64,trans_b64,src_name,trans_name[,term_b64,term_name,case_no]}
    POST   /api/proofread/purge/<id>     立即销毁该任务的报告与全部中间文件
隐私: 上传 docx 解析后立即删除，中间产物随报告销毁；任务状态**只存内存不落盘**，
      报告默认保留 48 小时（PROOFREAD_TTL）。详见 proofread/runner.py 顶部说明。

前端两步流程:
    dry_run=true  仅照会，出「同族構成 + 各国书类清单 + 每国可下载件数」
    dry_run=false 下载，families 只带用户在清单上勾选的国家
密钥管理: keys.json（与 server.py 同目录）
"""

import argparse
import base64
import csv
from collections import deque
import gzip
import fnmatch
import hashlib
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
import zipfile
from email.utils import formatdate, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent
KEYS_FILE = BASE_DIR / "keys.json"
LOG_FILE = BASE_DIR / "access.log"

# ---- PACKAGE 频控告警（"留痕不阻断"）----
# 单 key 在滑动窗口内拉取过多 skill（"批量拉空全库"）时，往 access.log 记一条
# RATE-ALERT，供 dashboard 访问日志查看。不阻断正常使用，仅留痕 + 可告警。
# 阈值可用环境变量覆盖（改 systemd unit 的 Environment= 后重启生效）。
PACKAGE_RATE_WINDOW = float(os.environ.get("PACKAGE_RATE_WINDOW", "60"))          # 滑动窗口（秒）
PACKAGE_RATE_MAX_TOTAL = int(os.environ.get("PACKAGE_RATE_MAX_TOTAL", "12"))       # 窗口内 PACKAGE 总次数
PACKAGE_RATE_MAX_DISTINCT = int(os.environ.get("PACKAGE_RATE_MAX_DISTINCT", "6"))  # 窗口内拉取的不同 skill 数

CHANGELOGS_FILE = BASE_DIR / "changelogs.json"
GLOSSARY_DIR = BASE_DIR / "glossaries"
# 参与个人术语表合并的文件（相对 skill 目录的路径）；一期仅主术语表
GLOSSARY_FILES = ("references/术语库.csv",)
GLOSSARY_HEADER = ("原文", "译文", "备注")
# 面板登录账户配置（独立文件，权限 600，密码不入前端/不入 server.py 源码）
DASHBOARD_AUTH_FILE = BASE_DIR / "dashboard_auth.json"

# ---- 独立站点：审查员查询系统 ----
# 刻意**不并入 /dashboard**：面板是给管理员看 skill 的，这个是独立的对外站点。
# 挂在 /examiner/ 下，根路径 302 过去，于是 http://<host>:<port>/ 直接可用。
# 注意：按用户要求不加鉴权，公网可直接访问（库内含审查员姓名与电话）。
SITE_DIR = BASE_DIR / "examiner"
# gzip 结果缓存：路径 -> ((mtime, size), 压缩后字节)。
# patent_index.json 有 12.9MB，每次请求现压代价太高；按 mtime+size 失效即可。
_GZIP_CACHE = {}
GZIP_MIN_BYTES = 1024

# ---- 门户页（NTDJP 工作台）----
# 根路径 / 与 /portal/ 都服务这个目录。门户是「功能入口页」，本身不含数据，
# 故同样不加鉴权；各功能自己的访问控制由各自的开关决定。
PORTAL_DIR = BASE_DIR / "portal"

# ---- 专利同族检索（异步任务）----
# 前端页面 /family/ 与数据接口 /api/family/* 。
# ⚠ 访问控制开关：用户 2026-09-23 明确选择「完全不鉴权」，故默认 False。
#   置 True 即恢复为标准的 Authorization: Bearer <key> 校验（改完重启服务）。
FAMILY_REQUIRE_AUTH = False
FAMILY_SITE_DIR = BASE_DIR / "family"
FAMILY_WORK_DIR = Path(os.environ.get("FAMILY_WORK_DIR", "/var/lib/skill-server/family"))
FAMILY_SKILL_DIR = Path(os.environ.get(
    "FAMILY_SKILL_DIR", "/opt/skill-server/skills/patent-family-search"))

# ---- 译文校对（异步任务，产物临时）----
# 前端页面 /proofread/ 与数据接口 /api/proofread/* 。访问控制与 /family/ 同层：放在
# _authenticate() 之前，由部署方决定是否加口令（当前无鉴权）。
# ⚠ 保密：本功能要接收客户案卷（原文+译文 docx）。已按用户 2026-09-23 的明确选择实现为
#   「跑完即删、不落盘」——上传文件解析完即删；14 个中间 CSV 与转换文本随报告一起清理；
#   任务状态只存内存（服务重启即清空）；报告保留 PROOFREAD_TTL 秒后可自动/手动销毁；
#   access.log 只记任务 id 与字节数，不记任何正文。
PROOFREAD_DIR = BASE_DIR / "proofread"
PROOFREAD_WORK_DIR = Path(os.environ.get(
    "PROOFREAD_WORK_DIR", "/var/lib/skill-server/proofread"))
# 报告保留期：**这里才是实际生效的开关**（显式传给 ProofreadManager，会覆盖
# proofread_tasks 里的 DEFAULT_TTL）。改保留期只需改这一处。
PROOFREAD_TTL = int(os.environ.get("PROOFREAD_TTL", "172800"))
PROOFREAD_RUNNER = PROOFREAD_DIR / "runner.py"

# 队列初始化失败时降级（与 family 同样处理，不影响 server 其他功能）
try:
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))
    import proofread_tasks as _proofread_tasks
    PROOFREAD_MGR = _proofread_tasks.ProofreadManager(
        PROOFREAD_WORK_DIR, PROOFREAD_RUNNER, python=sys.executable, ttl=PROOFREAD_TTL)
    PROOFREAD_IMPORT_ERROR = ""
except Exception as _pe:                    # noqa: BLE001
    _proofread_tasks = None
    PROOFREAD_MGR = None
    PROOFREAD_IMPORT_ERROR = str(_pe)
    print("[warn] proofread task manager unavailable: %s" % _pe)

# 申请号 → 公开号 解析（智慧芽开放平台）。
# 单独 try：即便没配密钥，也不该影响同族检索本身可用。
try:
    import family_resolve as _family_resolve
    FAMILY_RESOLVE_ERROR = ""
except Exception as _re:                    # noqa: BLE001
    _family_resolve = None
    FAMILY_RESOLVE_ERROR = str(_re)
    print("[warn] family resolve unavailable: %s" % _re)

# 队列初始化失败时降级（不影响 server 的其他功能）
try:
    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))
    import family_tasks as _family_tasks
    FAMILY_MGR = _family_tasks.FamilyTaskManager(
        FAMILY_WORK_DIR, FAMILY_SKILL_DIR,
        publication_resolver=getattr(_family_resolve, "resolve_publication", None))
    FAMILY_IMPORT_ERROR = ""
except Exception as _e:                     # noqa: BLE001
    _family_tasks = None
    FAMILY_MGR = None
    FAMILY_IMPORT_ERROR = str(_e)
    print("[warn] family task manager unavailable: %s" % _e)


def load_keys():
    if not KEYS_FILE.exists():
        return {}
    with open(KEYS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_keys(keys_dict):
    """原子写入 keys.json"""
    tmp = str(KEYS_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keys_dict, f, indent=2, ensure_ascii=False)
    os.replace(tmp, str(KEYS_FILE))


def load_dashboard_auth():
    """加载面板登录账户配置：{username: {"password": ..., "key": ...}}"""
    if not DASHBOARD_AUTH_FILE.exists():
        return {}
    try:
        with open(DASHBOARD_AUTH_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


# ==================== 个人术语表 ====================

def sanitize_user(name):
    """user 名转安全文件名：替换路径分隔符与非法字符，防路径穿越"""
    name = (name or "").strip()
    for ch in '/\\:*?"<>|':
        name = name.replace(ch, "_")
    name = name.replace("\x00", "")
    name = name.strip(". ")
    return name or "unknown"


def glossary_file(user, key):
    """个人术语表文件路径：{user}__{key哈希8位}.csv"""
    key_hash = hashlib.sha256((key or "").encode("utf-8")).hexdigest()[:8]
    return GLOSSARY_DIR / ("%s__%s.csv" % (sanitize_user(user), key_hash))


def normalize_term(s):
    """归一化术语原文（去重键）：去首尾空白、全角空格→半角、Tab→空格"""
    if s is None:
        return ""
    return str(s).replace("\u3000", " ").replace("\t", " ").strip()


def parse_glossary_csv(text):
    """解析术语表 CSV 文本 → [{"src","dst","note"}, ...]（跳过表头）"""
    terms = []
    try:
        reader = csv.reader(io.StringIO(text))
    except Exception:
        return terms
    for i, row in enumerate(reader):
        if i == 0:
            continue  # 跳过表头
        if not row or not row[0].strip():
            continue
        src = row[0].strip()
        dst = row[1].strip() if len(row) > 1 else ""
        note = row[2].strip() if len(row) > 2 else ""
        terms.append({"src": src, "dst": dst, "note": note})
    return terms


def terms_to_csv(terms):
    """条目列表 → CSV 文本（含表头 原文,译文,备注）"""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(GLOSSARY_HEADER)
    for t in terms:
        w.writerow([t.get("src", ""), t.get("dst", ""), t.get("note", "")])
    return buf.getvalue()


def load_glossary(user, key):
    """读个人术语表 → 条目列表（无则空列表）"""
    fp = glossary_file(user, key)
    if not fp.exists():
        return []
    try:
        text = fp.read_text(encoding="utf-8")
    except Exception:
        return []
    return parse_glossary_csv(text)


def save_glossary(user, key, terms):
    """写个人术语表（原子写），返回文件路径"""
    fp = glossary_file(user, key)
    GLOSSARY_DIR.mkdir(parents=True, exist_ok=True)
    text = terms_to_csv(terms)
    tmp = str(fp) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, str(fp))
    return fp


def merge_glossary(builtin_csv_text, user, key):
    """合并内置术语表 + 个人术语表；同名「原文」个人覆盖（优先级最高）。
    无个人表时原样返回内置文本。返回合并后的 CSV 文本。"""
    personal = load_glossary(user, key)
    if not personal:
        return builtin_csv_text
    builtin = parse_glossary_csv(builtin_csv_text)
    merged = {}
    order = []
    for t in builtin:
        k = normalize_term(t["src"])
        if k and k not in merged:
            merged[k] = t
            order.append(k)
    for t in personal:
        k = normalize_term(t["src"])
        if not k:
            continue
        if k in merged:
            merged[k] = t  # 个人覆盖内置
        else:
            merged[k] = t
            order.append(k)
    return terms_to_csv([merged[k] for k in order])


def load_changelogs():
    """加载版本日志，返回 {skill_name: [entry, ...]}"""
    if not CHANGELOGS_FILE.exists():
        return {}
    with open(CHANGELOGS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_changelogs(data):
    """原子写入 changelogs.json"""
    tmp = str(CHANGELOGS_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, str(CHANGELOGS_FILE))


CHANGELOG_PATTERNS = [
    # 优先从 SKILL.md 自身读取（最常见的做法）
    "SKILL.md",
    "references/changelog-archive.md",
    "references/changelog.md",
    "CHANGELOG.md",
    "changelog.md",
    "CHANGES.md",
    "HISTORY.md",
    "history.md",
    "修改日志.md",
    "更新日志.md",
    "版本历史.md",
]


def read_skill_changelog(skill_dir, version):
    """从 skill 目录中读取指定版本的修改日志内容。

    在 skill 目录和子目录中查找常见 changelog 文件，
    解析表格或列表格式，提取 version 对应的条目。
    返回 changelog 文本，找不到则返回 None。
    """
    # 1. 找到 changelog 文件
    changelog_file = None
    for pattern in CHANGELOG_PATTERNS:
        candidate = Path(skill_dir) / pattern
        if candidate.exists() and candidate.stat().st_size < 10 * 1024 * 1024:
            changelog_file = candidate
            break
    if changelog_file is None:
        # 递归搜索 references/ 目录
        ref_dir = Path(skill_dir) / "references"
        if ref_dir.is_dir():
            for f in ref_dir.rglob("*.md"):
                if any(kw in f.name.lower() for kw in ["changelog", "change", "修改", "更新", "history", "version"]):
                    if f.stat().st_size < 10 * 1024 * 1024:
                        changelog_file = f
                        break
    if changelog_file is None:
        return None

    # 2. 读取文件内容
    try:
        text = changelog_file.read_text(encoding="utf-8")
    except Exception:
        return None

    # 如果源文件是 SKILL.md，只提取「版本历史」/「Changelog」章节
    if changelog_file.name == "SKILL.md":
        section_text = None
        for pattern in [
            r"^##\s*版本历史\s*$",
            r"^##\s*[Cc]hangelog\s*$",
            r"^##\s*[Vv]ersion\s*[Hh]istory\s*$",
            r"^##\s*更新日志\s*$",
            r"^##\s*变更记录\s*$",
            r"^##\s*修改日志\s*$",
        ]:
            m_section = re.search(pattern, text, re.MULTILINE)
            if m_section:
                # 取该章节到下一个 ## 或文件尾
                start = m_section.end()
                next_section = re.search(r"^##\s", text[start:], re.MULTILINE)
                end = start + next_section.start() if next_section else len(text)
                section_text = text[start:end]
                break
        if section_text is None:
            return None
        lines = section_text.split("\n")
    else:
        lines = text.split("\n")
    version_norm = str(version).strip().lstrip("vV")

    # 3. 尝试表格格式：| **版本** | 日期 | 描述 |
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        # 匹配表格行中的版本号
        cells = [c.strip() for c in stripped.split("|")[1:-1]]
        if not cells:
            continue
        # 第一个 cell 检测版本号（支持 **2.15.0** / 2.15.0 / v2.15.0 格式）
        cell0 = cells[0].strip().lstrip("*").rstrip("*").strip().lstrip("vV")
        if cell0 == version_norm:
            # 取最后一个 cell 作为描述
            desc = cells[-1] if len(cells) > 1 else ""
            desc = desc.strip().lstrip("*").rstrip("*").strip()
            return desc

    # 4. 尝试 KeepAChangelog 格式：## [2.15.0] - 2026-08-09
    for i, line in enumerate(lines):
        m = re.match(
            r"^##\s+\[?v?" + re.escape(version_norm) + r"\]?\s*[-–]\s*\d{4}-\d{2}-\d{2}",
            line, re.IGNORECASE
        )
        if m:
            # 收集该版本下的所有说明行（到下一个 ## 或文件尾）
            parts = []
            for j in range(i + 1, len(lines)):
                if re.match(r"^##\s+\[", lines[j]):
                    break
                stripped = lines[j].strip()
                if stripped and not stripped.startswith("<!---"):
                    parts.append(stripped)
            return "; ".join(parts) if parts else None

    # 5. 尝试简单列表格式：- v2.15.0: xxx
    for line in lines:
        stripped = line.strip().lstrip("- *").strip()
        if stripped.lower().startswith("v" + version_norm.lower()):
            # 去掉版本前缀
            rest = stripped[len("v" + version_norm):].strip().lstrip(":-：").strip()
            if rest:
                return rest

    return None


def get_version_from_zip(zip_data):
    """从上传的 zip 中读取 SKILL.md，提取 version 字段。
    返回 (version, error_msg)。"""
    import io as _io
    try:
        zf = zipfile.ZipFile(_io.BytesIO(zip_data))
        if "SKILL.md" not in zf.namelist():
            return None, "SKILL.md not found in zip"
        text = zf.read("SKILL.md").decode("utf-8", errors="replace")
        m = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
        if not m:
            return None, "no frontmatter in SKILL.md"
        block = m.group(1)
        vm = re.search(r"^version:\s*(.+)$", block, re.MULTILINE)
        if not vm:
            return None, "no version field in frontmatter"
        return vm.group(1).strip().strip('"').strip("'"), None
    except zipfile.BadZipFile:
        return None, "invalid zip file"
    except Exception as e:
        return None, str(e)


def get_last_active_map():
    """从 access.log 提取每个用户最近活跃时间"""
    last_active = {}
    if not LOG_FILE.exists():
        return last_active
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line or "DENIED" in line:
                continue
            ts = line[:19]
            m = re.search(r"user=(\S+)", line)
            if m:
                last_active[m.group(1)] = ts
    return last_active


def log_access(msg):
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line)


# ================= 金丝雀变体（canary variations）=================
# 每个 key 有一个全局唯一 comb（16 位二进制串）；每个 skill 在 canary.json 里
# 预设若干特征点（A=0 / B=1 两个等价写法，均是有语义的可见正文）。
# 打包时按 comb 对应位织入 A/B，泄露后凭这些差异反查 key/user。
# （已下线零宽字符水印：会被 skills-security-check 判为 CRITICAL 且会被 agent strip。）

TEXT_EXTS = {".md", ".txt", ".py", ".json", ".csv", ".html", ".htm",
             ".js", ".yaml", ".yml", ".sh", ".xml"}

CANARY_FILE = BASE_DIR / "canary.json"
COMB_LEN = 16
# 保证 comb 前 PREFIX 位在活跃 key 中互不相同。这样任一 skill 泄露（其特征点数 <= PREFIX）
# 还原出的前缀位都唯一，可直接锁定 key，不会出现「两个 key 前缀撞车、方案A无法区分」。
# 因前缀唯一蕴含「任意更短前缀也唯一」，取 10 已覆盖「每 skill 8~10 个特征点」的约定。
COMB_PREFIX_LEN = 10


def load_canary():
    """加载 canary.json 特征点配置。
    结构：{"features": {"skill_name": [{"file": "SKILL.md", "a": "文本A", "b": "文本B"}, ...]}}"""
    if not CANARY_FILE.exists():
        return {"features": {}}
    try:
        with open(CANARY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {"features": {}}


def save_canary(data):
    tmp = str(CANARY_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, str(CANARY_FILE))


def gen_unique_comb(existing, prefix_len=COMB_PREFIX_LEN):
    """生成一个 COMB_LEN 位二进制串：既不在 existing 中，且前 prefix_len 位前缀唯一。"""
    existing_prefixes = {c[:prefix_len] for c in existing}
    for _ in range(20000):
        comb = "".join(secrets.choice("01") for _ in range(COMB_LEN))
        if comb in existing:
            continue
        if comb[:prefix_len] in existing_prefixes:
            continue
        return comb
    # 兜底：确定性枚举未占用前缀
    for n in range(1 << COMB_LEN):
        comb = format(n, "0%db" % COMB_LEN)
        if comb not in existing and comb[:prefix_len] not in existing_prefixes:
            return comb
    # 前缀全满（理论不可能）则退化为仅保证全串唯一
    for _ in range(20000):
        comb = "".join(secrets.choice("01") for _ in range(COMB_LEN))
        if comb not in existing:
            return comb
    raise RuntimeError("无法分配唯一 comb")


def backfill_combs(keys):
    """为所有启用中的 key 补齐/纠偏唯一 comb 并落盘。返回是否有改动。
    保证：每个活跃 key 的 comb 前 COMB_PREFIX_LEN 位互不相同（含已有 comb 的冲突纠偏）。"""
    changed = False
    used_prefixes = set()
    # 第一遍：收集已有 comb 的前缀，冲突者重置待重新分配
    for entry in keys.values():
        if entry.get("active") is False:
            continue
        comb = entry.get("comb")
        if not comb:
            continue
        prefix = comb[:COMB_PREFIX_LEN]
        if prefix in used_prefixes:
            entry["comb"] = None
            changed = True
        else:
            used_prefixes.add(prefix)
    # 第二遍：为缺失/被重置的 key 分配唯一 comb
    existing = {entry.get("comb") for entry in keys.values() if entry.get("comb")}
    for entry in keys.values():
        if entry.get("active") is False:
            continue
        if not entry.get("comb"):
            entry["comb"] = gen_unique_comb(existing)
            existing.add(entry["comb"])
            changed = True
    if changed:
        save_keys(keys)
    return changed


def get_comb_for_key(key):
    """读该 key 的 comb；不存在则分配一个（启动时 backfill 已兜底）。"""
    keys = load_keys()
    entry = keys.get(key)
    if not entry or entry.get("active") is False:
        return None
    comb = entry.get("comb")
    if comb:
        return comb
    existing = {e.get("comb") for e in keys.values() if e.get("comb")}
    comb = gen_unique_comb(existing)
    entry["comb"] = comb
    save_keys(keys)
    return comb


def weave_canary(features, comb, rel, text):
    """对单个文件内容按 comb 织入 canary 变体（A→B 当对应位=1）。"""
    if not features or not comb:
        return text
    for i, feat in enumerate(features):
        if feat.get("file") != rel:
            continue
        if i >= len(comb) or comb[i] != "1":
            continue
        a, b = feat.get("a"), feat.get("b")
        if a and b and a != b:
            text = text.replace(a, b)
    return text


def build_package(d, key):
    """打包 skill 目录为 zip；文本文件按 key 的 comb 织入 canary 变体；
    命中个人术语表文件时，额外合并该 key 的个人术语表（个人优先）。"""
    canary = load_canary()
    features = canary.get("features", {}).get(d.name, [])
    comb = get_comb_for_key(key) if features else None
    # key → user，用于个人术语表合并
    user = None
    if key:
        entry = load_keys().get(key)
        if entry:
            user = entry.get("user")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(d.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(d).as_posix()
            if p.suffix.lower() in TEXT_EXTS:
                try:
                    text = p.read_text(encoding="utf-8")
                except (UnicodeDecodeError, ValueError):
                    zf.write(p, rel)
                    continue
                # 个人术语表合并（仅对白名单术语表文件，且当前 key 有个人表）
                if user and rel in GLOSSARY_FILES:
                    text = merge_glossary(text, user, key)
                text = weave_canary(features, comb, rel, text)
                zf.writestr(rel, text)
            else:
                zf.write(p, rel)
    return buf.getvalue()


def parse_stats(requester, is_admin):
    """解析 access.log，聚合调用统计。
    管理员看全部用户；普通用户只能看自己的数据。"""
    per_user = {}      # user -> {"LIST": n, "META": n, "PACKAGE": n, "FILE": n, "last": str}
    per_skill = {}     # skill -> {"downloads": n, "users": set}
    recent = []        # 最近 20 条事件
    denied = 0

    if not LOG_FILE.exists():
        return {"users": {}, "skills": {}, "recent": [], "denied": 0}

    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            ts = line[:19]
            body = line[20:] if len(line) > 20 else ""

            if "DENIED" in body or body.startswith("EXPIRED"):
                denied += 1
                continue

            m = re.match(r"(LIST|META|PACKAGE|FILE|DOWNLOAD|UPLOAD|STATS|DELETE|DISABLE|ENABLE|FEEDBACK) user=(.+) ((?:count|skill|file|path|files|rating)=.*)$", body)
            if not m:
                continue
            action, user, rest = m.group(1), m.group(2), m.group(3)

            if not is_admin and user != requester:
                continue

            u = per_user.setdefault(user, {"LIST": 0, "META": 0, "PACKAGE": 0, "FILE": 0,
                                           "DOWNLOAD": 0, "UPLOAD": 0, "DELETE": 0,
                                           "DISABLE": 0, "ENABLE": 0, "last_active": ""})
            u[action] = u.get(action, 0) + 1
            u["last_active"] = ts

            skill = None
            sm = re.search(r"skill=([^\s]+)", rest)
            if sm:
                skill = sm.group(1)
            if action in ("PACKAGE", "DOWNLOAD") and skill:
                s = per_skill.setdefault(skill, {"downloads": 0, "users": set(), "last": ""})
                s["downloads"] += 1
                s["users"].add(user)
                s["last"] = ts

            recent.append({"time": ts, "user": user, "action": action,
                           "detail": rest.strip()})

    # set 转 list 以便 JSON 序列化
    skills_out = {}
    for k, v in sorted(per_skill.items(), key=lambda x: -x[1]["downloads"]):
        skills_out[k] = {"downloads": v["downloads"],
                         "users": sorted(v["users"]), "last": v["last"]}

    return {
        "users": per_user,
        "skills": skills_out,
        "recent": recent[-20:][::-1],
        "denied": denied,
        "scope": "all" if is_admin else "self",
    }


def parse_frontmatter(skill_md):
    """从 SKILL.md 中提取 name/version/description（简单解析，不依赖 yaml 库）"""
    meta = {}
    try:
        text = skill_md.read_text(encoding="utf-8")
    except Exception:
        return meta
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not m:
        return meta
    block = m.group(1)
    # name: xxx  （单行）
    for key in ("name", "version"):
        km = re.search(r"^%s:\s*(.+)$" % key, block, re.MULTILINE)
        if km:
            meta[key] = km.group(1).strip().strip('"').strip("'")
    # description: 支持 >（折叠）、|（字面）、单行
    dm = re.search(r"^description:\s*[>|]\s*\n((?:\s+.+\n?)+)", block, re.MULTILINE)
    if dm:
        meta["description"] = " ".join(
            ln.strip() for ln in dm.group(1).splitlines() if ln.strip()
        )
    else:
        dm = re.search(r'^description:\s*"?(.+?)"?\s*$', block, re.MULTILINE)
        if dm:
            meta["description"] = dm.group(1).strip()
    # summary: 作为 description 的备选
    if not meta.get("description"):
        sm = re.search(r"^summary:\s*\"?(.+?)\"?\s*$", block, re.MULTILINE)
        if sm:
            meta["description"] = sm.group(1).strip()
    return meta


def skill_info(skill_dir):
    """返回单个 skill 的元数据和文件清单"""
    info = {"id": skill_dir.name}
    skill_md = skill_dir / "SKILL.md"
    if skill_md.exists():
        info.update(parse_frontmatter(skill_md))
    files = []
    total = 0
    for p in sorted(skill_dir.rglob("*")):
        if p.is_file():
            rel = p.relative_to(skill_dir).as_posix()
            size = p.stat().st_size
            files.append({"path": rel, "size": size})
            total += size
    info["files"] = files
    info["total_size"] = total
    # 内容指纹：用于客户端判断是否有更新
    h = hashlib.sha256()
    for f in files:
        fp = skill_dir / f["path"]
        h.update(f["path"].encode())
        h.update(fp.read_bytes())
    info["hash"] = h.hexdigest()[:16]
    info["disabled"] = (skill_dir / ".disabled").exists()
    # 版本日志数量
    logs = load_changelogs()
    info["versions"] = len(logs.get(skill_dir.name, []))
    # 最新版本日志条目
    entries = logs.get(skill_dir.name, [])
    if entries:
        latest = entries[-1]
        info["latest_changelog"] = {
            "version": latest.get("version"),
            "time": latest.get("time"),
            "uploader": latest.get("uploader"),
            "message": latest.get("message", ""),
        }
    return info


def get_frozen_skill_dir(skills_dir, skill_name, frozen_at):
    """对于冻结用户，找到冻结时间点对应的 skill 版本目录。
    如果当前版本已变更，返回 .backups/ 中的旧版；否则返回当前目录。"""
    current_dir = skills_dir / skill_name
    if not current_dir.is_dir():
        return None
    logs = load_changelogs()
    entries = logs.get(skill_name, [])
    frozen_version = None
    for e in entries:
        if e.get("time", "") <= frozen_at:
            frozen_version = e.get("version")
    if frozen_version is None:
        return current_dir
    current_version = None
    cur_md = current_dir / "SKILL.md"
    if cur_md.exists():
        current_version = parse_frontmatter(cur_md).get("version")
    if current_version == frozen_version:
        return current_dir
    backup_dir = skills_dir / ".backups" / skill_name / frozen_version
    if backup_dir.is_dir():
        return backup_dir
    return current_dir


def get_frozen_skill_info(skills_dir, skill_name, frozen_at):
    """获取冻结用户的 skill 元数据（版本号替换为冻结时间点的版本）。"""
    d = get_frozen_skill_dir(skills_dir, skill_name, frozen_at)
    if d is None:
        return None
    info = skill_info(d)
    info["id"] = skill_name
    logs = load_changelogs()
    frozen_version = None
    for e in logs.get(skill_name, []):
        if e.get("time", "") <= frozen_at:
            frozen_version = e.get("version")
    if frozen_version and frozen_version != info.get("version"):
        info["version"] = frozen_version
    return info


def is_valid_name(name):
    """校验 skill 名：仅限字母数字 . _ -，且拒绝 . / .. / 一切以点开头的名字。

    ⚠️ 2026-09-17 安全修复（P0）：原实现只拒绝 "." 与 ".."，放过了 ".backups" 这类
    内部目录名。由于 skills_dir/.backups/ 存放着全部历史版本，且 GET
    /api/skills/<name>、/file/<rel>、/package、/download、/delete 等接口都只做
    「路径是否落在 skills_dir 内」的校验，因此 name=".backups" 可绕过全部限制，
    越权读取甚至整包下载备份目录中的内容（含客户案卷）。
    正规 skill 名不以点开头，故此收紧不影响任何既有 skill。
    """
    if not name or name.startswith(".") or ".." in name:
        return False
    return re.match(r"^[A-Za-z0-9._-]+$", name) is not None


# ============================================================================
# 服务端上传守卫（2026-11-20，补丁④）
# ----------------------------------------------------------------------------
# 背景：打包排除规则此前只存在于客户端 loader.py，服务器 /api/skills/<name>/package
# 收到 zip 后直接 extractall —— 旧版 loader、dashboard 网页上传、--all、以及任何用
# curl 直传的人都能绕过。2026-09-21 patent-proofreading 上传时再次夹带 22 个
# workspace/<案件号>/ 客户案卷，走的正是这条路径。此处把规则从客户端复制到服务端：
#   · 客户案卷 / 运行期数据 → 拒收 400，列出具体条目，让上传方清理后重传（不静默吞）
#   · 系统垃圾 / 编辑器产物 → 静默剔除，仅在 access.log 留痕
# 与 loader.py 的 EXCLUDE_* 对齐；三处差异是有意的（避免误伤合法资产）：
#   output/（wewrite 把成稿写在其中，属运行期产物）→ 剔除而非拒收
#   tmp/ temp/ → 剔除而非拒收（历史上无泄漏，多为占位）
#   根级 *.csv / *.tsv（darwin-skill/results.tsv 是正规评估流水）→ 不处理
# ============================================================================
UPLOAD_REJECT_DIR_NAMES = {"workspace", "workspaces", "outputs"}
UPLOAD_REJECT_DIR_PREFIXES = ("OPD_download_", "Workspace_", "案件_", "case_")
UPLOAD_STRIP_DIR_NAMES = {
    ".DS_Store", "__pycache__", "node_modules", ".git", ".svn", ".hg",
    ".venv", "venv", ".idea", ".vscode", ".pytest_cache", ".mypy_cache",
    ".cache", "tmp", "temp", "output",
}
UPLOAD_STRIP_FILE_SUFFIXES = (".bak", ".pyc", ".pyo", ".log", ".tmp", ".swp")
UPLOAD_REJECT_ROOT_GLOBS = (
    "原文*", "译文*", "original*", "translation*",
    "*_issues.json", "*_verify.json",
    "document_list*", "download_report.json",
)


def upload_entry_verdict(rel):
    """处置 zip 内单个成员。返回 (verdict, reason)，verdict ∈ keep / reject / strip。"""
    parts = [p for p in str(rel).replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        return "keep", ""
    # 1) 路径中任意一级目录命中黑名单
    for part in parts[:-1]:
        if part in UPLOAD_REJECT_DIR_NAMES:
            return "reject", "运行期目录 %s/" % part
        if part.startswith(UPLOAD_REJECT_DIR_PREFIXES):
            return "reject", "案件下载目录 %s/" % part
        if part in UPLOAD_STRIP_DIR_NAMES:
            return "strip", "系统/临时目录 %s/" % part
    name = parts[-1]
    # 2) 成员自身就是黑名单目录（zip 内的目录条目）
    if name in UPLOAD_REJECT_DIR_NAMES:
        return "reject", "运行期目录 %s/" % name
    if name.startswith(UPLOAD_REJECT_DIR_PREFIXES):
        return "reject", "案件下载目录 %s/" % name
    if name in UPLOAD_STRIP_DIR_NAMES:
        return "strip", "系统/临时项 %s" % name
    # 3) 备份 / 临时 / 云同步冲突副本
    if name.endswith(UPLOAD_STRIP_FILE_SUFFIXES):
        return "strip", "临时/备份文件 %s" % name
    if "_Conflict" in name or "conflicted" in name.lower():
        return "strip", "云同步冲突副本 %s" % name
    # 4) 仅根目录直接子文件适用「案卷特征」规则
    if len(parts) == 1:
        if re.match(r"^\d{6}", name) or any(
                fnmatch.fnmatch(name, g) for g in UPLOAD_REJECT_ROOT_GLOBS):
            return "reject", "根目录案卷/过程文件 %s" % name
    return "keep", ""


class Handler(BaseHTTPRequestHandler):
    server_version = "SkillServer/0.1"

    # ---- 独立站点 ----

    def _serve_site(self, path):
        """服务 /examiner/ 下的静态文件（公开，无鉴权）。"""
        rel = unquote(path[len("/examiner"):]).strip("/")
        if not rel:
            rel = "examiner_search.html"
        # 路径穿越防护：拒绝 NUL、绝对路径、任何 .. 片段
        if "\x00" in rel or rel.startswith("/") or ".." in Path(rel).parts:
            self._send_error_json(400, "invalid path")
            return
        target = (SITE_DIR / rel).resolve()
        try:
            target.relative_to(SITE_DIR.resolve())
        except ValueError:
            self._send_error_json(400, "invalid path")
            return
        if not target.is_file():
            self._send_error_json(404, "not found")
            return

        st = target.stat()
        mtime = int(st.st_mtime)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "application/javascript"):
            ctype += "; charset=utf-8"

        # 浏览器缓存：命中断言直接 304，省掉十几 MB 的重传
        ims = self.headers.get("If-Modified-Since")
        if ims:
            try:
                if int(parsedate_to_datetime(ims).timestamp()) >= mtime:
                    self.send_response(304)
                    self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
                    self.end_headers()
                    return
            except Exception:
                pass

        data = target.read_bytes()
        body = data
        encoding = None
        if len(data) >= GZIP_MIN_BYTES and "gzip" in self.headers.get("Accept-Encoding", "").lower():
            key = str(target)
            cached = _GZIP_CACHE.get(key)
            if cached and cached[0] == (mtime, st.st_size):
                body = cached[1]
            else:
                body = gzip.compress(data, compresslevel=1)
                _GZIP_CACHE[key] = ((mtime, st.st_size), body)
            encoding = "gzip"

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
        self.send_header("Cache-Control", "public, max-age=0, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(body)
        self._log("SITE path=%s bytes=%d gzip=%s" % (path, len(body), bool(encoding)))

    # ---- 门户页（NTDJP 工作台）----

    def _serve_portal_site(self, path):
        """服务门户页：根路径 / 与 /portal/ 下的静态文件（公开，无鉴权）。"""
        if path in ("/", "/index.html"):
            rel = "index.html"
        else:
            rel = unquote(path[len("/portal"):]).strip("/")
        if not rel:
            rel = "index.html"
        # 路径穿越防护：拒绝 NUL、绝对路径、任何 .. 片段
        if "\x00" in rel or rel.startswith("/") or ".." in Path(rel).parts:
            self._send_error_json(400, "invalid path")
            return
        if not PORTAL_DIR.is_dir():
            self._send_error_json(503, "portal not deployed")
            return
        target = (PORTAL_DIR / rel).resolve()
        try:
            target.relative_to(PORTAL_DIR.resolve())
        except ValueError:
            self._send_error_json(400, "invalid path")
            return
        if not target.is_file():
            self._send_error_json(404, "not found")
            return

        st = target.stat()
        mtime = int(st.st_mtime)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "application/javascript"):
            ctype += "; charset=utf-8"

        ims = self.headers.get("If-Modified-Since")
        if ims:
            try:
                if int(parsedate_to_datetime(ims).timestamp()) >= mtime:
                    self.send_response(304)
                    self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
                    self.end_headers()
                    return
            except Exception:
                pass

        data = target.read_bytes()
        body = data
        encoding = None
        if len(data) >= GZIP_MIN_BYTES and "gzip" in self.headers.get("Accept-Encoding", "").lower():
            key = str(target)
            cached = _GZIP_CACHE.get(key)
            if cached and cached[0] == (mtime, st.st_size):
                body = cached[1]
            else:
                body = gzip.compress(data, compresslevel=1)
                _GZIP_CACHE[key] = ((mtime, st.st_size), body)
            encoding = "gzip"

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
        self.send_header("Cache-Control", "public, max-age=0, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(body)
        self._log("PORTAL path=%s bytes=%d gzip=%s" % (path, len(body), bool(encoding)))

    # ---- 译文校对（静态页）----

    def _serve_proofread_site(self, path):
        """服务 /proofread/ 下的静态文件（公开；案卷数据由接口层把关）。"""
        rel = unquote(path[len("/proofread"):]).strip("/")
        if not rel:
            rel = "index.html"
        # 路径穿越防护：拒绝 NUL、绝对路径、任何 .. 片段
        if "\x00" in rel or rel.startswith("/") or ".." in Path(rel).parts:
            self._send_error_json(400, "invalid path")
            return
        if not PROOFREAD_DIR.is_dir():
            self._send_error_json(503, "proofread not deployed")
            return
        target = (PROOFREAD_DIR / rel).resolve()
        try:
            target.relative_to(PROOFREAD_DIR.resolve())
        except ValueError:
            self._send_error_json(400, "invalid path")
            return
        if not target.is_file():
            self._send_error_json(404, "not found")
            return

        st = target.stat()
        mtime = int(st.st_mtime)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "application/javascript"):
            ctype += "; charset=utf-8"

        ims = self.headers.get("If-Modified-Since")
        if ims:
            try:
                if int(parsedate_to_datetime(ims).timestamp()) >= mtime:
                    self.send_response(304)
                    self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
                    self.end_headers()
                    return
            except Exception:
                pass

        data = target.read_bytes()
        body = data
        encoding = None
        if len(data) >= GZIP_MIN_BYTES and "gzip" in self.headers.get("Accept-Encoding", "").lower():
            key = str(target)
            cached = _GZIP_CACHE.get(key)
            if cached and cached[0] == (mtime, st.st_size):
                body = cached[1]
            else:
                body = gzip.compress(data, compresslevel=1)
                _GZIP_CACHE[key] = ((mtime, st.st_size), body)
            encoding = "gzip"

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
        self.send_header("Cache-Control", "public, max-age=0, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(body)
        self._log("PROOFREAD path=%s bytes=%d gzip=%s" % (path, len(body), bool(encoding)))

    # ---- 译文校对（数据接口，公开层）----

    def _proofread_handle_get(self, path):
        """处理 /api/proofread/* 的 GET。已处理的路径返回 True。"""
        if not (path.startswith("/api/proofread/status/")
                or path.startswith("/api/proofread/report/")
                or path == "/api/proofread/queue"):
            return False
        if PROOFREAD_MGR is None:
            self._send_error_json(503, "proofread unavailable: %s" % PROOFREAD_IMPORT_ERROR)
            return True

        if path == "/api/proofread/queue":
            self._send_json(dict(PROOFREAD_MGR.stats(), ok=True))
            return True

        if path.startswith("/api/proofread/status/"):
            tid = unquote(path[len("/api/proofread/status/"):]).strip("/")
            st = PROOFREAD_MGR.status(tid) if _proofread_tasks._ID_RE.match(tid) else None
            if not st:
                self._send_error_json(404, "task not found")
                return True
            st["ok"] = True
            self._send_json(st)
            return True

        tid = unquote(path[len("/api/proofread/report/"):]).strip("/")
        f = PROOFREAD_MGR.report(tid) if _proofread_tasks._ID_RE.match(tid) else None
        if not f:
            self._send_error_json(404, "report not found or already purged")
            return True
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        # 报告含案卷正文：禁止任何中间缓存留存
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, private")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        self.wfile.write(data)
        self._log("PROOFREAD-REPORT task=%s bytes=%d" % (tid, len(data)))
        return True

    def _proofread_handle_post(self, path):
        """处理 /api/proofread/* 的 POST。已处理的路径返回 True。"""
        if not (path == "/api/proofread/task" or path.startswith("/api/proofread/purge/")
                or path.startswith("/api/proofread/cancel/")):
            return False
        if PROOFREAD_MGR is None:
            self._send_error_json(503, "proofread unavailable: %s" % PROOFREAD_IMPORT_ERROR)
            return True

        if path.startswith("/api/proofread/cancel/"):
            tid = unquote(path[len("/api/proofread/cancel/"):]).strip("/")
            if not _proofread_tasks._ID_RE.match(tid):
                self._send_error_json(400, "invalid task id")
                return True
            ok = PROOFREAD_MGR.cancel(tid)
            self._log("PROOFREAD-CANCEL task=%s ok=%s" % (tid, ok))
            self._send_json({"ok": ok})
            return True

        if path.startswith("/api/proofread/purge/"):
            tid = unquote(path[len("/api/proofread/purge/"):]).strip("/")
            if not _proofread_tasks._ID_RE.match(tid):
                self._send_error_json(400, "invalid task id")
                return True
            ok = PROOFREAD_MGR.purge(tid)
            self._log("PROOFREAD-PURGE task=%s ok=%s" % (tid, ok))
            self._send_json({"ok": ok})
            return True

        # 上传体：base64 内嵌 JSON。原始 2×15MB → base64 后约 40MB，留到 48MB。
        body = self._read_json_body(limit=48 * 1024 * 1024)
        if body is None:
            return True
        tid, err = PROOFREAD_MGR.submit(
            body.get("src_b64"), body.get("trans_b64"),
            body.get("src_name") or "", body.get("trans_name") or "",
            body.get("term_b64"), body.get("term_name") or "",
            body.get("case_no") or "未命名",
            body.get("mode") or "full",
        )
        if err:
            self._send_error_json(400, err)
            return True
        # 只记任务 id 与文件名长度，不记文件名与内容（文件名可能含案号）
        self._log("PROOFREAD-TASK id=%s src_len=%d trans_len=%d term=%s"
                  % (tid, len(body.get("src_name") or ""), len(body.get("trans_name") or ""),
                     "y" if body.get("term_b64") else "n"))
        self._send_json({"ok": True, "id": tid, "runs_hint": 14})
        return True

    # ---- 专利同族检索 ----

    def _serve_family_site(self, path):
        """服务 /family/ 下的静态前端（公开；是否为敏感数据由数据接口把关）。"""
        rel = unquote(path[len("/family"):]).strip("/")
        if not rel:
            rel = "index.html"
        if "\x00" in rel or rel.startswith("/") or ".." in Path(rel).parts:
            self._send_error_json(400, "invalid path")
            return
        if not FAMILY_SITE_DIR.is_dir():
            self._send_error_json(503, "family site not deployed")
            return
        target = (FAMILY_SITE_DIR / rel).resolve()
        try:
            target.relative_to(FAMILY_SITE_DIR.resolve())
        except ValueError:
            self._send_error_json(400, "invalid path")
            return
        if not target.is_file():
            self._send_error_json(404, "not found")
            return

        st = target.stat()
        mtime = int(st.st_mtime)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "application/javascript"):
            ctype += "; charset=utf-8"

        ims = self.headers.get("If-Modified-Since")
        if ims:
            try:
                if int(parsedate_to_datetime(ims).timestamp()) >= mtime:
                    self.send_response(304)
                    self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
                    self.end_headers()
                    return
            except Exception:
                pass

        data = target.read_bytes()
        body, encoding = data, None
        if len(data) >= GZIP_MIN_BYTES and "gzip" in self.headers.get("Accept-Encoding", "").lower():
            key = str(target)
            cached = _GZIP_CACHE.get(key)
            if cached and cached[0] == (mtime, st.st_size):
                body = cached[1]
            else:
                body = gzip.compress(data, compresslevel=1)
                _GZIP_CACHE[key] = ((mtime, st.st_size), body)
            encoding = "gzip"

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
        self.send_header("Cache-Control", "public, max-age=0, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(body)
        self._log("FAMILY-SITE path=%s bytes=%d gzip=%s" % (path, len(body), bool(encoding)))

    def _family_guard(self):
        """同族接口的访问控制。返回 (放行?, 用户名)。

        FAMILY_REQUIRE_AUTH 为 False 时不校验（用户明确选择完全不鉴权）。
        为 True 时沿用标准 Bearer 鉴权，鉴权失败已由此处回 401。
        """
        if not FAMILY_REQUIRE_AUTH:
            return True, "-"
        ok, entry, _key = self._authenticate()
        if not ok:
            return False, ""
        return True, entry.get("user", "unknown")

    def _family_ready(self):
        """队列不可用时统一回 503。"""
        if FAMILY_MGR is None:
            self._send_error_json(503, "同族检索服务未就绪：%s" % (FAMILY_IMPORT_ERROR or "未知原因"))
            return False
        return True

    def _read_json_body(self, limit=64 * 1024):
        length = int(self.headers.get("Content-Length", 0))
        if length <= 0 or length > limit:
            self._send_error_json(400, "invalid body size")
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_error_json(400, "invalid JSON")
            return None

    def _family_send_file(self, task_id, filename, user):
        """发送产物文件（含路径穿越防护，由 FAMILY_MGR.artifact 兜住）。"""
        f = FAMILY_MGR.artifact(task_id, filename)
        if not f:
            self._send_error_json(404, "artifact not found")
            return
        data = f.read_bytes()
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("+json"):
            ctype += "; charset=utf-8"
        self._log("FAMILY-FILE user=%s task=%s file=%s bytes=%d"
                  % (user, task_id, f.name, len(data)))
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _family_handle_get(self, path):
        """处理 /api/family/* 的 GET。已处理的路径返回 True。"""
        if not (path == "/api/family/status" or path.startswith("/api/family/task")
                or path.startswith("/api/family/file/") or path.startswith("/api/family/zip/")
                or path == "/api/family/tasks"):
            return False
        ok, user = self._family_guard()
        if not ok:
            return True
        if not self._family_ready():
            return True

        if path == "/api/family/status":
            # max_families 一并下发：前端据此决定「可勾选下载哪些国家」。
            # 后端只接受白名单内的国家，前端若不过滤，勾了白名单外的国家会静默不动。
            self._send_json({"ready": True, "error": "",
                             "auth_required": FAMILY_REQUIRE_AUTH,
                             "max_families": list(_family_tasks.MAX_FAMILIES),
                             "skill_dir": str(FAMILY_SKILL_DIR)})
            return True

        if path == "/api/family/tasks":
            self._send_json({"tasks": FAMILY_MGR.list(owner=None, limit=30)})
            return True

        if path.startswith("/api/family/zip/"):
            tid = unquote(path[len("/api/family/zip/"):]).strip("/")
            z, err = FAMILY_MGR.make_zip(tid)
            if not z:
                self._send_error_json(404, err or "打包失败")
                return True
            data = z.read_bytes()
            self._log("FAMILY-ZIP user=%s task=%s bytes=%d" % (user, tid, len(data)))
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition",
                             'attachment; filename="%s.zip"' % tid)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return True

        if path.startswith("/api/family/task/"):
            tid = unquote(path[len("/api/family/task/"):]).strip("/")
            t = FAMILY_MGR.get(tid)
            if not t:
                self._send_error_json(404, "task not found")
                return True
            self._send_json(t)
            return True

        if path.startswith("/api/family/file/"):
            rest = unquote(path[len("/api/family/file/"):])
            parts = [p for p in rest.split("/") if p]
            if len(parts) < 2:
                self._send_error_json(400, "invalid path")
                return True
            self._family_send_file(parts[0], "/".join(parts[1:]), user)
            return True
        return True

    def _family_resolve_apno(self):
        """申请号 → 公开号（智慧芽）。

        不走串行队列，也不碰 J-PlatPat —— 只是一次 HTTP 调用，
        故不检查队列就绪状态（否则队列忙时连解析都做不了）。
        """
        if _family_resolve is None:
            self._send_error_json(
                503, "申请号解析不可用：%s" % (FAMILY_RESOLVE_ERROR or "未知原因"))
            return
        body = self._read_json_body()
        if body is None:
            return
        r = _family_resolve.resolve(body.get("apno") or "",
                                    country_hint=body.get("country") or "",
                                    skill_dir=str(FAMILY_SKILL_DIR))
        # 只记录申请号与命中数，不回显密钥
        self._log("FAMILY-RESOLVE apno=%s ok=%s hits=%d"
                  % (r.get("input", ""), r.get("ok"), len(r.get("candidates") or [])))
        self._send_json(r)

    def _family_handle_post(self, path):
        """处理 /api/family/task、/api/family/cancel、/api/family/resolve 的 POST。"""
        if path not in ("/api/family/task", "/api/family/cancel", "/api/family/resolve"):
            return False
        ok, user = self._family_guard()
        if not ok:
            return True

        # 申请号解析排在队列就绪检查之**前**：它不占用 J-PlatPat 串行队列
        if path == "/api/family/resolve":
            self._family_resolve_apno()
            return True

        if not self._family_ready():
            return True

        if path == "/api/family/cancel":
            body = self._read_json_body()
            if body is None:
                return True
            ok2, msg2 = FAMILY_MGR.cancel(str(body.get("task_id") or ""))
            if not ok2:
                self._send_error_json(400, msg2)
                return True
            self._log("FAMILY-CANCEL user=%s task=%s" % (user, body.get("task_id")))
            self._send_json({"ok": True})
            return True

        # 可选：CN OA（用于生成「引例 ↔ 外国引用文献」对应表）。
        # 上限给到 20 MB（base64 后）——比 proofread 的 48 MB 保守，够放扫描件 CN OA。
        body = self._read_json_body(limit=20 * 1024 * 1024)
        if body is None:
            return True

        country = (body.get("country") or "").strip().upper()
        if country not in _family_tasks.SUPPORTED_COUNTRIES:
            self._send_error_json(400, "不支持的国家代码：%s" % (country or "(空)"))
            return True

        ok2, number, _kind, msg = _family_tasks.normalize_input(
            country, body.get("number") or "", force=bool(body.get("force")))
        if not ok2:
            self._send_error_json(400, msg)
            return True

        fams = []
        for x in str(body.get("families") or "").replace(" ", "").split(","):
            u = x.upper()
            if u and u in _family_tasks.MAX_FAMILIES and u not in fams:
                fams.append(u)

        try:
            max_docs = int(body.get("max_docs") or 30)
        except (TypeError, ValueError):
            max_docs = 30
        max_docs = max(1, min(max_docs, 50))

        params = {"country": country, "number": number,
                  "families": ",".join(fams), "max_docs": max_docs,
                  "dry_run": bool(body.get("dry_run"))}
        if country == "JP" and _kind == "publication":
            raw_number = re.sub(r"[\s,./-]", "", str(body.get("number") or "").strip().upper())
            if raw_number.startswith("JP"):
                raw_number = raw_number[2:]
            if re.search(r"[A-Z]\d{0,2}$", raw_number):
                publication_number = _family_tasks.jp_publication_identifier(
                    body.get("number") or "")
                if not publication_number:
                    self._send_error_json(400, "目前仅支持 10 位数字加 A/A1 的日本公开文本号；其他文献种类代码不会按纯数字检索")
                    return True
                if getattr(FAMILY_MGR, "publication_resolver", None) is None:
                    self._send_error_json(503, "日本公开号精确解析不可用，已拒绝提交不确定的纯数字检索")
                    return True
                params["publication_number"] = publication_number

        # CN OA（可选）：只解出字节交给任务管理器，随即丢掉引用；
        # **任何情况下都不进 params / state.json** —— /api/family/tasks 无鉴权可读。
        upload = None
        b64 = body.get("cn_oa_b64")
        if b64:
            try:
                raw = base64.b64decode(str(b64), validate=False)
            except Exception:
                raw = b""
            if not raw:
                self._send_error_json(400, "CN OA 上传内容无法解码（应为 base64）。")
                return True
            upload = (str(body.get("cn_oa_name") or "cn_oa"), raw)

        task, err = FAMILY_MGR.create(params, owner=user, upload=upload)
        if not task:
            self._send_error_json(429 if err.startswith("队列已满") else 400, err)
            return True
        self._log("FAMILY-CREATE user=%s task=%s %s%s%s dry=%s oa=%s"
                  % (user, task["id"], country, number,
                     ("/" + params["families"]) if fams else "", params["dry_run"],
                     params.get("cn_oa_ext") or "-"))
        self._send_json({"ok": True, "task_id": task["id"], "task": task})
        return True

    def _family_handle_delete(self, path):
        """处理 DELETE /api/family/task/<id>。已处理返回 True。"""
        if not path.startswith("/api/family/task/"):
            return False
        ok, user = self._family_guard()
        if not ok:
            return True
        if not self._family_ready():
            return True
        tid = unquote(path[len("/api/family/task/"):]).strip("/")
        ok2, msg2 = FAMILY_MGR.delete(tid)
        if not ok2:
            self._send_error_json(400, msg2)
            return True
        self._log("FAMILY-DELETE user=%s task=%s" % (user, tid))
        self._send_json({"ok": True})
        return True

    # ---- 工具方法 ----
    def _log(self, msg):
        log_access("%s ip=%s" % (msg, self.client_address[0]))

    def _check_pkg_rate(self, user, key, name):
        """PACKAGE 频控：单 key 短窗口内拉取过多 skill 时记一条 RATE-ALERT（不阻断）。

        共享的滑动窗口状态存于 self.server（ThreadingHTTPServer 实例），用一把锁保护；
        同一 key 在窗口内最多记一次告警，避免一次批量拉取刷屏。
        """
        srv = self.server
        lock = getattr(srv, "_pkg_lock", None)
        if lock is None:  # 未初始化（例如直接以类实例测试），静默跳过
            return
        now = time.time()
        with lock:
            hist = srv._pkg_history.setdefault(key, deque())
            while hist and now - hist[0][0] > PACKAGE_RATE_WINDOW:
                hist.popleft()
            hist.append((now, name))
            total = len(hist)
            distinct = len({n for _, n in hist})
            last = srv._pkg_alerted.get(key, 0.0)
            fire = (total >= PACKAGE_RATE_MAX_TOTAL
                    or distinct >= PACKAGE_RATE_MAX_DISTINCT) \
                and (now - last) > PACKAGE_RATE_WINDOW
            if fire:
                srv._pkg_alerted[key] = now
                self._log(
                    "RATE-ALERT user=%s packages=%d distinct_skills=%d window=%ds key=%s"
                    % (user, total, distinct, int(PACKAGE_RATE_WINDOW),
                       (key or "")[:12] + "…"))


    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status, msg):
        self._send_json({"error": msg}, status)

    def _client_key(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        return None

    def _authenticate(self):
        """返回 (ok, entry, key)。失败时已发送 401。"""
        key = self._client_key()
        keys = load_keys()
        if key and key in keys:
            entry = keys[key]
            # 检查是否被禁用
            if entry.get("active") is False:
                self._send_error_json(401, "key disabled")
                self._log("DISABLED key user=%s path=%s" % (entry.get("user"), self.path))
                return False, None, None
            exp = entry.get("expires")
            if exp:
                try:
                    if time.strftime("%Y-%m-%d") > exp:
                        self._send_error_json(401, "key expired")
                        self._log("EXPIRED key user=%s path=%s" % (entry.get("user"), self.path))
                        return False, None, None
                except Exception:
                    pass
            return True, entry, key
        self._send_error_json(401, "missing or invalid API key")
        # 浏览器自动请求的图标文件不记日志（纯噪音）
        if not re.search(r'(?:favicon\.ico|apple-touch-icon)', self.path):
            self._log("DENIED path=%s" % self.path)
        return False, None, None

    def log_message(self, fmt, *args):  # 静音默认 stderr 日志，走自己的 access.log
        pass

    # ---- 路由 ----
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self._send_json({"status": "ok", "time": time.strftime("%Y-%m-%d %H:%M:%S")})
            return

        # ---- 门户页：NTDJP 工作台（功能入口）----
        # 根路径直接给门户，故 http://<host>:<port>/ 与 http://<域名>:<port>/ 一致。
        # 放在鉴权之前：公开站点，不参与 /api/* 的 Bearer 鉴权
        if path in ("/", "/index.html"):
            self._serve_portal_site(path)
            return

        # ---- 独立站点：审查员查询系统 ----
        # 原来根路径 302 到 /examiner/，现在根路径归门户，故 302 已移除
        if path == "/examiner" or path.startswith("/examiner/"):
            self._serve_site(path)
            return

        # ---- 门户页静态资源 ----
        if path == "/portal" or path.startswith("/portal/"):
            self._serve_portal_site(path)
            return

        # ---- 独立站点：专利同族检索 ----
        # 放在鉴权之前：页面与数据接口的访问控制由 FAMILY_REQUIRE_AUTH / _family_guard 决定
        if path == "/family" or path.startswith("/family/"):
            self._serve_family_site(path)
            return
        if self._family_handle_get(path):
            return

        # ---- 独立站点：译文校对 ----
        # 与 /family/ 同层：放在鉴权之前。产物是临时的（TTL 后销毁），故不设口令。
        if path == "/proofread" or path.startswith("/proofread/"):
            self._serve_proofread_site(path)
            return
        if self._proofread_handle_get(path):
            return

        # /dashboard 无需鉴权（页面内有独立登录流程，API 调用走 key）
        if path == "/dashboard" or path == "/dashboard/":
            dash_file = BASE_DIR / "dashboard.html"
            if not dash_file.exists():
                self._send_json({"error": "dashboard.html not found"}, 404)
                return
            html = dash_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(html)
            return

        ok, entry, _key = self._authenticate()
        if not ok:
            return
        user = entry.get("user", "unknown")
        is_admin = entry.get("role") == "admin"

        if path == "/api/stats":
            is_admin = entry.get("role") == "admin"
            self._log("STATS user=%s" % user)
            self._send_json(parse_stats(user, is_admin))
            return

        if path == "/api/me":
            self._send_json({
                "user": user,
                "role": entry.get("role", "basic"),
                "expires": entry.get("expires"),
            })
            return

        # ---- 个人术语表（所有角色可用）----
        if path == "/api/glossary":
            terms = load_glossary(user, _key)
            self._send_json({
                "ok": True,
                "user": user,
                "total": len(terms),
                "terms": terms,
            })
            return

        # ---- 个人术语表汇总（仅 admin，查看所有用户）----
        if path == "/api/glossary/admin":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            out = []
            total_terms = 0
            if GLOSSARY_DIR.exists():
                for fp in sorted(GLOSSARY_DIR.glob("*.csv")):
                    name = fp.stem
                    if "__" in name:
                        guser, key_hash = name.rsplit("__", 1)
                    else:
                        guser, key_hash = name, ""
                    try:
                        terms = parse_glossary_csv(fp.read_text(encoding="utf-8"))
                    except Exception:
                        terms = []
                    out.append({
                        "user": guser,
                        "key_hash": key_hash,
                        "total": len(terms),
                        "terms": terms,
                    })
                    total_terms += len(terms)
            self._send_json({
                "ok": True,
                "users": out,
                "total_users": len(out),
                "total_terms": total_terms,
            })
            return

        # ---- 管理面板接口（仅 admin）----

        if path == "/api/keys":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            keys = load_keys()
            last_active = get_last_active_map()
            out = []
            for key_str, entry in keys.items():
                out.append({
                    "key": key_str,
                    "user": entry.get("user", ""),
                    "role": entry.get("role", "basic"),
                    "expires": entry.get("expires", ""),
                    "active": entry.get("active", True),  # 默认启用
                    "last_active": last_active.get(entry.get("user", ""), ""),
                })
            # 按用户名字典序排列
            out.sort(key=lambda x: x["user"])
            self._send_json({"keys": out})
            return

        if path == "/api/feedback":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            feedbacks = []
            fb_file = BASE_DIR / "feedbacks.json"
            if fb_file.exists():
                try:
                    feedbacks = json.loads(fb_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    feedbacks = []
            # 支持按 skill 筛选
            qs = parsed.query
            skill_filter = None
            if qs:
                from urllib.parse import parse_qs
                params = parse_qs(qs)
                skill_filter = params.get("skill", [None])[0]
            if skill_filter:
                feedbacks = [f for f in feedbacks if f.get("skill_name") == skill_filter]
            # 默认返回最近 200 条，最新的在前
            self._send_json({"feedbacks": list(reversed(feedbacks))[-200:], "total": len(feedbacks)})
            return

        if path == "/api/logs":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            limit = 200
            after = None
            action_filter = None
            qs = parsed.query
            if qs:
                from urllib.parse import parse_qs
                params = parse_qs(qs)
                try:
                    limit = int(params.get("limit", [200])[0])
                except ValueError:
                    limit = 200
                after = params.get("after", [None])[0]
                action_filter = params.get("action", [None])[0]
            limit = min(limit, 2000)
            events = []
            if LOG_FILE.exists():
                with open(LOG_FILE, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.rstrip("\n")
                        if not line:
                            continue
                        ts = line[:19]
                        if after and ts <= after:
                            continue
                        body = line[20:] if len(line) > 20 else ""

                        if "DENIED" in body or body.startswith("EXPIRED"):
                            m_ip = re.search(r"ip=([^\s]+)", body)
                            events.append({
                                "time": ts, "user": "-",
                                "action": "DENIED" if "DENIED" in body else "EXPIRED",
                                "detail": body, "ip": m_ip.group(1) if m_ip else "-"
                            })
                            continue

                        m = re.match(r"(LIST|META|PACKAGE|FILE|DOWNLOAD|UPLOAD|STATS|DELETE|DISABLE|ENABLE|FEEDBACK|RATE-ALERT|DOWNLOAD-DENIED|UPLOAD-DENIED)\s+user=(\S+)\s+(.*)", body)
                        if not m:
                            continue
                        act, usr, rest = m.group(1), m.group(2), m.group(3)
                        if action_filter and act != action_filter:
                            continue
                        m_skill = re.search(r"skill=([^\s]+)", rest)
                        m_ip = re.search(r"ip=([^\s]+)", body) or re.search(r"ip=([^\s]+)", rest)
                        events.append({
                            "time": ts, "user": usr, "action": act,
                            "detail": rest.strip(),
                            "skill": m_skill.group(1) if m_skill else None,
                            "ip": m_ip.group(1) if m_ip else "-"
                        })
            events.reverse()
            events = events[:limit]
            self._send_json({"events": events, "total": len(events), "limit": limit})
            return

        # ---- 审计日志（合并所有日志源）----
        if path == "/api/audit":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            limit = 500
            source_filter = None
            qs = parsed.query
            if qs:
                from urllib.parse import parse_qs
                params = parse_qs(qs)
                try:
                    limit = int(params.get("limit", [500])[0])
                except ValueError:
                    limit = 500
                source_filter = params.get("source", [None])[0]
            limit = min(limit, 3000)

            events = []

            # ---- 1. access.log ----
            if not source_filter or source_filter == "access":
                if LOG_FILE.exists():
                    with open(LOG_FILE, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.rstrip("\n")
                            if not line:
                                continue
                            ts = line[:19]
                            body = line[20:] if len(line) > 20 else ""

                            if "DENIED" in body or body.startswith("EXPIRED"):
                                m_ip = re.search(r"ip=([^\s]+)", body)
                                m_path = re.search(r"path=([^\s]+)", body)
                                events.append({
                                    "time": ts, "source": "access",
                                    "user": "-", "action": "DENIED" if "DENIED" in body else "EXPIRED",
                                    "detail": body,
                                    "ip": m_ip.group(1) if m_ip else "-",
                                    "path": m_path.group(1) if m_path else "-",
                                })
                                continue

                            m = re.match(r"(LIST|META|PACKAGE|FILE|DOWNLOAD|UPLOAD|STATS|DELETE|DISABLE|ENABLE|FEEDBACK|RATE-ALERT|KEY-CREATE|KEY-UPDATE|DASHBOARD-UPDATE|DOWNLOAD-DENIED|UPLOAD-DENIED)\s+user=(\S+)\s+(.*)", body)
                            if not m:
                                continue
                            act, usr, rest = m.group(1), m.group(2), m.group(3)
                            m_skill = re.search(r"skill=([^\s]+)", rest)
                            m_ip = re.search(r"ip=([^\s]+)", body)
                            events.append({
                                "time": ts, "source": "access",
                                "user": usr, "action": act,
                                "detail": rest.strip(),
                                "skill": m_skill.group(1) if m_skill else None,
                                "ip": m_ip.group(1) if m_ip else "-",
                            })

            # ---- 2. changelogs.json ----
            if not source_filter or source_filter == "changelog":
                changelogs = load_changelogs()
                for skill_name, entries in changelogs.items():
                    for e in entries:
                        events.append({
                            "time": e.get("time", ""),
                            "source": "changelog",
                            "user": e.get("uploader", "-"),
                            "action": "CREATE" if e.get("is_new") else "UPDATE",
                            "skill": skill_name,
                            "detail": "v%s→v%s files=%d size=%d msg=%s" % (
                                e.get("old_version") or "new", e.get("version"),
                                e.get("files_count", 0), e.get("size", 0),
                                e.get("message", "").replace("\n", " ")[:80],
                            ),
                            "ip": "-",
                        })

            # ---- 3. feedbacks.json ----
            if not source_filter or source_filter == "feedback":
                fb_file = BASE_DIR / "feedbacks.json"
                if fb_file.exists():
                    try:
                        feedbacks = json.loads(fb_file.read_text(encoding="utf-8"))
                        for fb in feedbacks:
                            comment = (fb.get("comment", "") or "").replace("\n", " ")[:60]
                            events.append({
                                "time": fb.get("time", ""),
                                "source": "feedback",
                                "user": fb.get("user", "-"),
                                "action": "FEEDBACK",
                                "skill": fb.get("skill_name"),
                                "detail": "rating=%d comment=%s" % (fb.get("rating", 0), comment),
                                "ip": "-",
                            })
                    except (json.JSONDecodeError, Exception):
                        pass

            # 按时间倒序
            events.sort(key=lambda x: x.get("time", ""), reverse=True)
            events = events[:limit]

            self._send_json({"events": events, "total": len(events), "limit": limit,
                             "source_filter": source_filter or "all"})
            return

        # ---- 系统日志（server.log 尾部）----
        if path == "/api/system-log":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            lines_count = 200
            grep = None
            qs = parsed.query
            if qs:
                from urllib.parse import parse_qs
                params = parse_qs(qs)
                try:
                    lines_count = int(params.get("lines", [200])[0])
                except ValueError:
                    lines_count = 200
                grep = params.get("grep", [None])[0]
            lines_count = min(lines_count, 2000)

            server_log = BASE_DIR / "server.log"
            lines = []
            if server_log.exists():
                with open(server_log, "r", encoding="utf-8", errors="replace") as f:
                    all_lines = f.readlines()
                    # 取最后 N 行
                    recent = all_lines[-lines_count:]
                    for line in recent:
                        line = line.rstrip("\n").rstrip("\r")
                        if not line:
                            continue
                        if grep and grep.lower() not in line.lower():
                            continue
                        # 尝试提取时间戳
                        ts = line[:19] if len(line) >= 19 and line[4] == "-" else ""
                        lines.append({"time": ts, "line": line})

            self._send_json({"lines": lines, "total": len(lines), "file": str(server_log)})
            return

        skills_dir = self.server.skills_dir

        if path == "/api/skills":
            out = []
            frozen_at = entry.get("frozen_at")
            for d in sorted(skills_dir.iterdir()):
                if not d.is_dir() or not (d / "SKILL.md").exists():
                    continue
                name = d.name
                if frozen_at:
                    info = get_frozen_skill_info(skills_dir, name, frozen_at)
                    if info is None:
                        continue
                else:
                    info = skill_info(d)
                if info.get("disabled") and not is_admin:
                    continue
                info.pop("files", None)
                out.append(info)
            self._log("LIST user=%s count=%d" % (user, len(out)))
            self._send_json({"skills": out})
            return

        m = re.match(r"^/api/skills/([^/]+)$", path)
        if m:
            name = unquote(m.group(1))
            if not is_valid_name(name):
                self._send_error_json(400, "invalid skill name")
                return
            frozen_at = entry.get("frozen_at")
            if frozen_at:
                info = get_frozen_skill_info(skills_dir, name, frozen_at)
                if info is None:
                    self._send_error_json(404, "skill not found: %s" % name)
                    return
                self._log("META user=%s skill=%s [frozen]" % (user, name))
                self._send_json(info)
                return
            d = skills_dir / name
            if not d.is_dir():
                self._send_error_json(404, "skill not found: %s" % name)
                return
            if (d / ".disabled").exists() and not is_admin:
                self._send_error_json(410, "skill disabled: %s" % name)
                return
            self._log("META user=%s skill=%s" % (user, name))
            self._send_json(skill_info(d))
            return

        m = re.match(r"^/api/skills/([^/]+)/changelog$", path)
        if m:
            name = unquote(m.group(1))
            if not is_valid_name(name):
                self._send_error_json(400, "invalid skill name")
                return
            logs = load_changelogs()
            entries = logs.get(name, [])
            # 也查 SKILL.md 当前版本
            d = self.server.skills_dir / name
            current_version = None
            if d.is_dir() and (d / "SKILL.md").exists():
                meta = parse_frontmatter(d / "SKILL.md")
                current_version = meta.get("version")
            self._send_json({
                "skill": name,
                "current_version": current_version,
                "changelog": list(reversed(entries))  # 最新的在前
            })
            return

        m = re.match(r"^/api/skills/([^/]+)/file/(.+)$", path)
        if m:
            name = unquote(m.group(1))
            rel = unquote(m.group(2))
            if not is_valid_name(name) or ".." in rel:
                self._send_error_json(400, "invalid path")
                return
            d = skills_dir / name
            if not d.is_dir():
                self._send_error_json(404, "skill not found: %s" % name)
                return
            if (d / ".disabled").exists() and not is_admin:
                self._send_error_json(410, "skill disabled: %s" % name)
                return
            fp = (d / rel).resolve()
            if not str(fp).startswith(str(skills_dir.resolve())) or not fp.is_file():
                self._send_error_json(404, "file not found")
                return
            if fp.suffix.lower() in TEXT_EXTS:
                try:
                    text = fp.read_text(encoding="utf-8")
                except (UnicodeDecodeError, ValueError):
                    data = fp.read_bytes()
                else:
                    canary = load_canary()
                    features = canary.get("features", {}).get(name, [])
                    comb = get_comb_for_key(self._client_key() or "") if features else None
                    data = weave_canary(features, comb, rel, text).encode("utf-8")
            else:
                data = fp.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self._log("FILE user=%s skill=%s file=%s size=%d hash=%s" % (
                user, name, rel, len(data), hashlib.sha256(data).hexdigest()[:16]))
            return

        m = re.match(r"^/api/skills/([^/]+)/(package|download)$", path)
        if m:
            name = unquote(m.group(1))
            mode = m.group(2)  # package=运行时使用（所有角色）；download=显式下载留存（premium+）
            if not is_valid_name(name):
                self._send_error_json(400, "invalid skill name")
                return

            if mode == "download" and entry.get("role", "basic") == "basic":
                log_access("DOWNLOAD-DENIED user=%s skill=%s" % (user, name))
                self._send_error_json(403, "download requires premium/admin role")
                return

            frozen_at = entry.get("frozen_at")
            if frozen_at:
                d = get_frozen_skill_dir(skills_dir, name, frozen_at)
            else:
                d = skills_dir / name
            if not d or not d.is_dir():
                self._send_error_json(404, "skill not found: %s" % name)
                return
            if (d / ".disabled").exists() and not is_admin:
                self._send_error_json(410, "skill disabled: %s" % name)
                return
            data = build_package(d, self._client_key() or "")
            ver = parse_frontmatter(d / "SKILL.md").get("version", "?")
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition", 'attachment; filename="%s.zip"' % name
            )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self._log("%s user=%s skill=%s version=%s size=%d hash=%s" % (
                mode.upper(), user, name, ver, len(data), hashlib.sha256(data).hexdigest()[:16]))
            if mode == "package":
                self._check_pkg_rate(user, _key or "", name)
            return

        self._send_error_json(404, "unknown endpoint: %s" % path)

    # ---- 上传 / 管理（仅 premium/admin；部分操作仅 admin）----
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        # ---- 面板登录（无需 key 鉴权，密码存服务器端 dashboard_auth.json）----
        if path == "/api/login":
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 1024:
                self._send_error_json(400, "invalid body size")
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_error_json(400, "invalid JSON")
                return
            username = (body.get("username") or "").strip()
            password = body.get("password") or ""
            accounts = load_dashboard_auth()
            acct = accounts.get(username)
            if not acct or acct.get("password") != password:
                # 记 DENIED，让 fail2ban 的 skill-server jail 自动封禁暴力破解
                self._log("DENIED path=/api/login user=%s" % (username or "-"))
                self._send_error_json(401, "用户名或密码错误")
                return
            self._log("LOGIN user=%s" % username)
            self._send_json({"ok": True, "user": username, "key": acct.get("key", "")})
            return

        # ---- 专利同族检索：建任务 / 取消（访问控制见 FAMILY_REQUIRE_AUTH）----
        if self._family_handle_post(path):
            return

        # ---- 译文校对：建任务 / 销毁（与 /family/ 同层，鉴权之前）----
        if self._proofread_handle_post(path):
            return

        ok, entry, _key = self._authenticate()
        if not ok:
            return
        user = entry.get("user", "unknown")
        role = entry.get("role", "basic")
        is_admin = role == "admin"

        # ---- 个人术语表上传（所有角色可用）----
        if path == "/api/glossary":
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 2 * 1024 * 1024:  # max 2MB
                self._send_error_json(400, "invalid body size")
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send_error_json(400, "invalid JSON")
                return

            incoming = []
            if isinstance(body.get("terms"), list):
                for t in body["terms"]:
                    if isinstance(t, dict):
                        src = str(t.get("src", "") or "").strip()
                        dst = str(t.get("dst", "") or "").strip()
                        note = str(t.get("note", "") or "").strip()
                    elif isinstance(t, (list, tuple)) and len(t) >= 2:
                        src, dst = str(t[0]).strip(), str(t[1]).strip()
                        note = str(t[2]).strip() if len(t) > 2 else ""
                    else:
                        continue
                    if src:
                        incoming.append({"src": src, "dst": dst, "note": note})
            elif isinstance(body.get("csv"), str):
                incoming = parse_glossary_csv(body["csv"])
            else:
                self._send_error_json(400, "need 'terms' list or 'csv' text")
                return

            if not incoming:
                self._send_error_json(400, "empty glossary")
                return
            for t in incoming:
                if len(t["src"]) > 500 or len(t["dst"]) > 500:
                    self._send_error_json(400, "term too long (max 500 chars)")
                    return

            # 合并：以归一化「原文」为键；本次上传覆盖旧的同名原文
            existing = load_glossary(user, _key)
            merged = {}
            order = []
            for t in existing:
                k = normalize_term(t["src"])
                if k and k not in merged:
                    merged[k] = t
                    order.append(k)

            added = updated = duplicated = 0
            for t in incoming:
                k = normalize_term(t["src"])
                if not k:
                    continue
                if k in merged:
                    if merged[k].get("dst", "") == t["dst"]:
                        duplicated += 1
                    else:
                        merged[k] = t  # 覆盖（客户端已做冲突确认）
                        updated += 1
                else:
                    merged[k] = t
                    order.append(k)
                    added += 1

            out_terms = [merged[k] for k in order]
            save_glossary(user, _key, out_terms)
            self._log("GLOSSARY user=%s added=%d updated=%d duplicated=%d total=%d" % (
                user, added, updated, duplicated, len(out_terms)))
            self._send_json({
                "ok": True,
                "user": user,
                "added": added,
                "updated": updated,
                "duplicated": duplicated,
                "total": len(out_terms),
            })
            return

        # ---- 提交反馈（所有角色可用）----
        if path == "/api/feedback":
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 2 * 1024 * 1024:  # max 2MB（放宽，允许内嵌大补丁全文）
                self._send_error_json(400, "invalid body size")
                return
            try:
                body = json.loads(self.rfile.read(length))
            except json.JSONDecodeError:
                self._send_error_json(400, "invalid JSON")
                return

            skill_name = body.get("skill_name", "").strip()
            rating = body.get("rating")
            if not skill_name:
                self._send_error_json(400, "skill_name is required")
                return
            if not isinstance(rating, int) or rating < 1 or rating > 5:
                self._send_error_json(400, "rating must be 1-5")
                return

            from datetime import datetime, timezone, timedelta
            tz = timezone(timedelta(hours=8))
            fb = {
                "time": datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S"),
                "user": user,
                "skill_name": skill_name,
                "rating": rating,
                "comment": body.get("comment", "").strip() or "",
                "input_type": body.get("input_type", "").strip() or "",
                "output_files": body.get("output_files", []),
                "client_info": body.get("client_info", {}),
            }

            fb_file = BASE_DIR / "feedbacks.json"
            feedbacks = []
            if fb_file.exists():
                try:
                    feedbacks = json.loads(fb_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    feedbacks = []
            feedbacks.append(fb)
            fb_file.write_text(json.dumps(feedbacks, ensure_ascii=False, indent=2), encoding="utf-8")
            self._log("FEEDBACK user=%s skill=%s rating=%d" % (user, skill_name, rating))
            self._send_json({"ok": True})
            return

        # ---- 更新管理面板 HTML（仅 admin）----
        if path == "/dashboard":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 2 * 1024 * 1024:
                self._send_error_json(400, "invalid body size")
                return
            data = self.rfile.read(length)
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                self._send_error_json(400, "invalid utf-8")
                return
            if "<!DOCTYPE html>" not in text[:200] and "<html" not in text[:200]:
                self._send_error_json(400, "does not look like HTML")
                return
            dash_file = BASE_DIR / "dashboard.html"
            dash_file.write_text(text, encoding="utf-8")
            self._log("DASHBOARD-UPDATE user=%s size=%d" % (user, length))
            self._send_json({"ok": True, "size": length})
            return

        # ---- 密钥管理（仅 admin）----
        if path == "/api/keys":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 10 * 1024:
                self._send_error_json(400, "invalid body size")
                return
            try:
                body = json.loads(self.rfile.read(length))
            except json.JSONDecodeError:
                self._send_error_json(400, "invalid JSON")
                return

            keys = load_keys()
            new_user = body.get("user", "").strip()
            new_role = body.get("role", "basic").strip()

            if not new_user:
                self._send_error_json(400, "user is required")
                return
            if new_role not in ("basic", "premium", "admin"):
                self._send_error_json(400, "invalid role: %s" % new_role)
                return

            new_key = "sk-" + secrets.token_hex(24)
            existing_combs = {e.get("comb") for e in keys.values() if e.get("comb")}
            keys[new_key] = {
                "user": new_user,
                "role": new_role,
                "expires": body.get("expires", "2027-12-31"),
                "comb": gen_unique_comb(existing_combs),
            }
            save_keys(keys)
            self._log("KEY-CREATE user=%s new_user=%s role=%s" % (user, new_user, new_role))
            self._send_json({
                "ok": True,
                "key": new_key,
                "user": new_user,
                "role": new_role,
            })
            return

        if path == "/api/keys/update":
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 10 * 1024:
                self._send_error_json(400, "invalid body size")
                return
            try:
                body = json.loads(self.rfile.read(length))
            except json.JSONDecodeError:
                self._send_error_json(400, "invalid JSON")
                return

            target_key = body.get("key", "")
            if not target_key or target_key not in (keys := load_keys()):
                self._send_error_json(404, "key not found")
                return

            entry = keys[target_key]
            changed = []

            if "role" in body and body["role"] in ("basic", "premium", "admin"):
                if entry.get("role") != body["role"]:
                    entry["role"] = body["role"]
                    changed.append("role=%s" % body["role"])

            if "active" in body and isinstance(body["active"], bool):
                entry["active"] = body["active"]
                changed.append("active=%s" % body["active"])

            if "user" in body and body["user"].strip():
                new_name = body["user"].strip()
                if entry.get("user") != new_name:
                    entry["user"] = new_name
                    changed.append("user=%s" % new_name)

            if "expires" in body:
                entry["expires"] = body["expires"]
                changed.append("expires=%s" % body["expires"])

            if "frozen_at" in body:
                if body["frozen_at"] is None or body["frozen_at"] == "":
                    entry.pop("frozen_at", None)
                    changed.append("frozen_at=cleared")
                else:
                    entry["frozen_at"] = body["frozen_at"]
                    changed.append("frozen_at=%s" % body["frozen_at"])

            if not changed:
                self._send_json({"ok": True, "changed": []})
                return

            save_keys(keys)
            self._log("KEY-UPDATE user=%s target=%s changes=%s" % (user, entry.get("user"), ",".join(changed)))
            self._send_json({"ok": True, "changed": changed, "user": entry.get("user")})
            return

        # ---- 上传 skill ----
        m = re.match(r"^/api/skills/([^/]+)/package$", path)
        if m:
            if role not in ("premium", "admin"):
                self._log("UPLOAD-DENIED user=%s role=%s" % (user, role))
                self._send_error_json(403, "upload requires premium/admin role")
                return

            name = unquote(m.group(1))
            if not is_valid_name(name):
                self._send_error_json(400, "invalid skill name")
                return

            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 100 * 1024 * 1024:
                self._send_error_json(400, "invalid or too large body")
                return
            data = self.rfile.read(length)

            import io as _io
            try:
                zf = zipfile.ZipFile(_io.BytesIO(data))
                names = zf.namelist()
            except zipfile.BadZipFile:
                self._send_error_json(400, "not a valid zip file")
                return
            if "SKILL.md" not in names:
                self._send_error_json(400, "zip must contain SKILL.md at root")
                return
            for n in names:
                if n.startswith("/") or ".." in n.split("/"):
                    self._send_error_json(400, "unsafe path in zip: %s" % n)
                    return

            # ---- 服务端上传守卫（2026-11-20 补丁④），见 upload_entry_verdict ----
            reject_hits, strip_hits = [], []
            for n in names:
                verdict, why = upload_entry_verdict(n)
                if verdict == "reject":
                    reject_hits.append("%s（%s）" % (n, why))
                elif verdict == "strip":
                    strip_hits.append("%s（%s）" % (n, why))
            if reject_hits:
                self._log("UPLOAD-REJECT user=%s skill=%s entries=%d :: %s"
                          % (user, name, len(reject_hits), " | ".join(reject_hits[:5])))
                shown = "；".join(reject_hits[:10])
                more = "" if len(reject_hits) <= 10 else "（等共 %d 项）" % len(reject_hits)
                self._send_error_json(
                    400,
                    "压缩包含案件/运行期数据，已拒收：%s%s。"
                    "请清理后重传，服务器只接收 skill 资产" % (shown, more))
                return
            if strip_hits:
                self._log("UPLOAD-STRIP user=%s skill=%s entries=%d :: %s"
                          % (user, name, len(strip_hits), " | ".join(strip_hits[:5])))
                names = [n for n in names if upload_entry_verdict(n)[0] == "keep"]

            # ---- 版本检测 ----
            target = self.server.skills_dir / name
            is_new = not target.exists()
            old_version = None
            new_version = None
            new_version, ver_err = get_version_from_zip(data)

            if not is_new:
                old_md = target / "SKILL.md"
                if old_md.exists():
                    old_meta = parse_frontmatter(old_md)
                    old_version = old_meta.get("version")
                # 旧版备份：放到统一的 backups 目录而非 skill 目录内
                # ⚠️ 2026-09-17 安全修复（P0，CWE-22）：old_version 直接取自 SKILL.md 的
                # version 字段，原实现未消毒就拼进路径并执行 rmtree —— 若某次上传把
                # version 写成 ".." / "../.."，backup_dir 会解析到 .backups/ 甚至 skills_dir
                # 之外，导致以 root 权限执行 shutil.rmtree 删除任意目录。此处先消毒再使用。
                safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", str(old_version or "unknown")) or "unknown"
                if safe_ver.startswith("."):
                    safe_ver = "unknown"
                backup_base = self.server.skills_dir / ".backups" / name
                backup_base.mkdir(parents=True, exist_ok=True)
                backup_dir = backup_base / safe_ver
                if backup_dir.exists():
                    shutil.rmtree(backup_dir)
                # ⚠️ 2026-09-17 安全修复（P0）：备份同样要排除运行时工作区与案件下载目录，
                # 否则 skill 目录内误留的客户案卷会随每一次版本迭代沉积进 .backups/，
                # 形成长期、可被下级用户读取的泄漏面。保留原有的 .versions 忽略行为。
                shutil.copytree(target, backup_dir, ignore=shutil.ignore_patterns(
                    ".versions",
                    "workspace", "workspaces", "outputs", "output", "tmp", "temp",
                    "OPD_download_*", "case_*", "案件_*",
                    "__pycache__", ".DS_Store", "*_Conflict*", "conflicted*",
                ))
                shutil.rmtree(target)
            target.mkdir(parents=True)
            # 逐条解压（等价 extractall，但跳过守卫剔除的成员）
            _keep = set(names)
            for _info in zf.infolist():
                if _info.filename in _keep:
                    zf.extract(_info, target)

            # ---- 记录版本日志 ----
            # 优先从 skill 自带的 changelog 文件读取修改日志
            skill_changelog = read_skill_changelog(target, new_version)
            if skill_changelog:
                changelog_msg = skill_changelog
                changelog_source = "skill"
            else:
                changelog_msg = self.headers.get("X-Changelog", "").strip()
                # X-Changelog 可能经过 latin-1 编码，需要还原 UTF-8
                if changelog_msg:
                    try:
                        changelog_msg = changelog_msg.encode("latin-1").decode("utf-8")
                    except (UnicodeDecodeError, UnicodeEncodeError):
                        pass
                changelog_source = "header"

            logs = load_changelogs()
            entries = logs.setdefault(name, [])
            # 版本号未变（重复上传）→ 不追加新记录，仅刷新已有记录的说明/时间
            if (not is_new and new_version and new_version == old_version
                    and entries and entries[-1].get("version") == new_version):
                last = entries[-1]
                last["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
                last["uploader"] = user
                if changelog_msg:
                    last["message"] = changelog_msg
                    last["source"] = changelog_source
                last["files_count"] = len(names)
                last["size"] = length
            else:
                entries.append({
                    "version": new_version or "unknown",
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "uploader": user,
                    "message": changelog_msg or "",
                    "source": changelog_source,
                    "is_new": is_new,
                    "old_version": old_version,
                    "files_count": len(names),
                    "size": length,
                })
            save_changelogs(logs)

            upload_type = "CREATE" if is_new else "UPDATE"
            if new_version != old_version:
                upload_type += " v%s→v%s" % (old_version or "?", new_version or "?")

            self._log("UPLOAD user=%s skill=%s files=%d size=%d %s" % (user, name, len(names), length, upload_type))
            self._send_json({
                "ok": True, "skill": name, "files": len(names), "size": length,
                "is_new": is_new, "old_version": old_version, "new_version": new_version,
                "action": upload_type,
            })
            return

        # ---- 禁用 / 启用 skill（仅 admin）----
        m2 = re.match(r"^/api/skills/([^/]+)/(disable|enable)$", path)
        if m2:
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            name = unquote(m2.group(1))
            action = m2.group(2)
            if not is_valid_name(name):
                self._send_error_json(400, "invalid skill name")
                return
            d = self.server.skills_dir / name
            if not d.is_dir() or not (d / "SKILL.md").exists():
                self._send_error_json(404, "skill not found: %s" % name)
                return
            if action == "disable":
                (d / ".disabled").touch()
                self._log("DISABLE user=%s skill=%s" % (user, name))
                self._send_json({"ok": True, "skill": name, "disabled": True})
            else:
                df = d / ".disabled"
                if df.exists():
                    df.unlink()
                self._log("ENABLE user=%s skill=%s" % (user, name))
                self._send_json({"ok": True, "skill": name, "disabled": False})
            return

        # ---- 删除 skill（仅 admin）----
        m3 = re.match(r"^/api/skills/([^/]+)/delete$", path)
        if m3:
            if not is_admin:
                self._send_error_json(403, "admin only")
                return
            name = unquote(m3.group(1))
            if not is_valid_name(name):
                self._send_error_json(400, "invalid skill name")
                return
            d = self.server.skills_dir / name
            if not d.is_dir() or not (d / "SKILL.md").exists():
                self._send_error_json(404, "skill not found: %s" % name)
                return
            shutil.rmtree(d)
            self._log("DELETE user=%s skill=%s" % (user, name))
            self._send_json({"ok": True, "skill": name, "deleted": True})
            return

        self._send_error_json(404, "unknown endpoint: %s" % path)

    def do_DELETE(self):
        """DELETE /api/glossary —— 清空当前用户的个人术语表；DELETE /api/family/task/<id>"""
        parsed = urlparse(self.path)
        path = parsed.path

        # ---- 专利同族检索：删除任务与产物（访问控制见 FAMILY_REQUIRE_AUTH）----
        if self._family_handle_delete(path):
            return

        ok, entry, _key = self._authenticate()
        if not ok:
            return
        user = entry.get("user", "unknown")
        if path == "/api/glossary":
            save_glossary(user, _key, [])
            self._log("GLOSSARY-CLEAR user=%s" % user)
            self._send_json({"ok": True, "user": user, "total": 0})
            return
        self._send_error_json(404, "unknown endpoint: %s" % path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--dir", default=str(BASE_DIR / "skills"))
    args = ap.parse_args()

    skills_dir = Path(args.dir).resolve()
    if not skills_dir.is_dir():
        raise SystemExit("skills dir not found: %s" % skills_dir)

    if not KEYS_FILE.exists():
        with open(KEYS_FILE, "w", encoding="utf-8") as f:
            json.dump({}, f, indent=2)
        print("[warn] created empty keys.json —— 请添加 API key 后再使用")
    else:
        # 为存量 key 补齐唯一 comb（金丝雀变体用，隐藏字段不外泄）
        if backfill_combs(load_keys()):
            print("[canary] backfilled comb for existing keys")

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.skills_dir = skills_dir
    # PACKAGE 频控告警的共享状态（线程安全）
    httpd._pkg_history = {}   # key -> deque[(ts, skill_name)]
    httpd._pkg_alerted = {}   # key -> 上次告警时间戳
    httpd._pkg_lock = threading.Lock()
    print("Skill Server listening on http://%s:%d  (skills: %s)" % (args.host, args.port, skills_dir))
    httpd.serve_forever()


if __name__ == "__main__":
    main()
