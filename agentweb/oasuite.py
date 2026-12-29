"""一站式 OA 面板（kind='oasuite'）。

S1：受限进程解析 OA 通知书/案件信息列表 → 任务停在 paused（pending.kind=oasuite_confirm）。
确认：用户核对后的字段写 out/suite.json，按勾选步骤建子任务（kind='skill'）：
  S4 同族照会 patent-family-search（只照会）
  S5 答复分析 patent-office-action（全文模式，智慧芽取正文）
  S6 Comment  patent-oa-transfer-fill（具体意见可选，中/日）
父任务随即 done；面板按子任务状态汇总，交付件可一键打包。
"""
import base64, io, json, os, re, shutil, signal, subprocess, time, uuid, zipfile
from pathlib import Path

import db
import skill_runtime

HERE = Path(__file__).resolve().parent
STEPS = {
    'S4': ('patent-family-search', '同族分析'),
    'S5': ('patent-office-action', 'OA 辅助'),
    'S6': ('patent-oa-transfer-fill', 'Comment模版'),
}
STEP_ORDER = ('S4', 'S5', 'S6')


def _live_labels():
    labels = {k: v[1] for k, v in STEPS.items()}
    try:
        names = db.skill_names() or {}
        for k, (sid, _) in STEPS.items():
            v = names.get(sid)
            nm = v.get(name) if isinstance(v, dict) else v
            if isinstance(nm, str) and nm.strip():
                labels[k] = nm.strip()
    except Exception:
        pass
    return labels
FILE_SLOTS = {'oa': True, 'info': False, 'claims': False, 'opinion': False}
DOC_RE = re.compile(r'^[A-Z]{2}[A-Z0-9./\-]{3,30}$')
SAFE_NAME = re.compile(r'^[^/\\\x00-\x1f]{1,180}$')


class SuiteError(ValueError):
    pass


def _skills_dir(cfg):
    return Path(cfg.get('skills_dir') or '/opt/skill-server/skills')


def _chown(p):
    try:
        os.chown(p, 65534, 65534)
    except OSError:
        pass


# ----------------------------------------------------------------- S1 解析
def run(tid, params, workdir, log, cfg):
    out = workdir / 'out'
    out.mkdir(exist_ok=True)
    out.chmod(0o700)
    _chown(out)
    in_dir = workdir / 'in'
    in_dir.mkdir(exist_ok=True)
    files = params.setdefault('files', {})
    names = params.setdefault('names', {})
    if not files.get('oa') and params.get('mode') == 'intranet':
        import intranet_bridge
        res = intranet_bridge.fetch_case(params.get('case_no'), log=log, timeout=90)
        if not res.get('ok'):
            err = res.get('error') or '内网拉取失败'
            log('内网拉取失败：' + err)
            return {'status': 'failed', 'files': [], 'error': err}
        oa_f = res['oa']
        oa_name = 'oa' + oa_f['suffix']
        (in_dir / oa_name).write_bytes(oa_f['raw'])
        _chown(in_dir / oa_name)
        files['oa'] = oa_name
        names['oa'] = oa_f['name']
        info = {
            'case_no': params.get('case_no'),
            'total_files': res.get('total_files') or 0,
            'oa': {k: oa_f[k] for k in ('name', 'desc', 'category', 'date')},
            'claims': None,
            'case_meta': res.get('case_meta') or {},
            'warnings': res.get('warnings') or [],
        }
        cl_f = res.get('claims')
        if cl_f:
            cl_name = 'claims' + cl_f['suffix']
            (in_dir / cl_name).write_bytes(cl_f['raw'])
            _chown(in_dir / cl_name)
            files['claims'] = cl_name
            names['claims'] = cl_f['name']
            info['claims'] = {k: cl_f[k] for k in ('name', 'desc', 'category', 'date')}
            log('已获取 OA（%s %s）和权利要求（%s %s）' % (oa_f['desc'], oa_f['date'], cl_f['desc'], cl_f['date']))
        else:
            log('已获取 OA（%s %s）；未找到权利要求书' % (oa_f['desc'], oa_f['date']))
        params['intranet_info'] = info
        db.task_update(tid, params=json.dumps(params, ensure_ascii=False))
    payload = {'oa': 'in/' + files['oa'], 'info': ('in/' + files['info']) if files.get('info') else '',
               'extract_src': (_skills_dir(cfg) / 'patent-oa-transfer-fill' / 'extract_fields.py').read_text(encoding='utf-8')}
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': str(out), 'TMPDIR': str(out), 'PYTHONDONTWRITEBYTECODE': '1'}
    argv = ['/usr/bin/setpriv', '--reuid=65534', '--regid=65534', '--clear-groups', '--no-new-privs',
            '/usr/bin/python3', '-I', '-B', str(HERE / 'oasuite_worker.py')]
    log('S1 解析 OA 通知书（不调用模型）')
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            cwd=workdir, env=env, start_new_session=True, text=True)
    proc.stdin.write(json.dumps(payload, ensure_ascii=False))
    proc.stdin.close()
    deadline = time.monotonic() + 1000
    while proc.poll() is None:
        row = db.task_get(tid)
        if not row or row['status'] == 'canceled' or time.monotonic() > deadline:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            if row and row['status'] == 'canceled':
                return {'status': 'canceled', 'files': []}
            break
        time.sleep(1)
    try:
        parsed = json.loads((out / 'suite-parse.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        parsed = {'ok': False, 'error': '解析超时或失败'}
    dirty = False
    oa_d = parsed.setdefault('oa', {})
    if not oa_d.get('对比文件'):
        oa_f = wd / 'in' / (params.get('files') or {}).get('oa', '')
        if oa_f.is_file():
            body_cited = _scan_body_cited(oa_f)
            if body_cited:
                oa_d['对比文件'] = body_cited
                ws = parsed.get('warnings')
                if isinstance(ws, list):
                    parsed['warnings'] = [w for w in ws if '未识别到对比文件' not in str(w)]
                dirty = True
    cm = (params.get('intranet_info') or {}).get('case_meta') or {}
    if cm:
        dirty = True
        info_d = parsed.setdefault('info', {})
        for k in ('我方案号', '对方案号', '申请人案号', '中文发明名称', '客户名称', '代理人', '事务所名称', '案件状态'):
            if cm.get(k) and not info_d.get(k):
                info_d[k] = cm[k]
        oa_d = parsed.setdefault('oa', {})
        if cm.get('申请号') and not oa_d.get('申请号'):
            oa_d['申请号'] = cm['申请号']
        if cm.get('中文发明名称') and not oa_d.get('发明名称'):
            oa_d['发明名称'] = cm['中文发明名称']
        if cm.get('客户名称') and not oa_d.get('申请人'):
            oa_d['申请人'] = cm['客户名称']
    if dirty:
        (out / 'suite-parse.json').write_text(json.dumps(parsed, ensure_ascii=False, indent=1), encoding='utf-8')
        _chown(out / 'suite-parse.json')
    log('S1 解析%s：对比文件 %d 件' % ('完成' if parsed.get('ok') else '失败', len((parsed.get('oa') or {}).get('对比文件') or [])))
    return {'status': 'paused', 'files': [],
            'pending': {'kind': 'oasuite_confirm', 'question': '请在一站式 OA 面板核对解析结果并确认对比文件。'}}


# ----------------------------------------------------------------- 视图

def _scan_body_cited(oa_path):
    """OA2/OA3 未引用新对比文件时首页表格为空，兜底从通知书正文提取「对比文件N（公开号）」。"""
    text = ""
    suf = oa_path.suffix.lower()
    try:
        if suf == ".pdf":
            import pymupdf
            doc = pymupdf.open(str(oa_path))
            text = "\n".join(pg.get_text("text") for pg in doc)
            doc.close()
        elif suf == ".docx":
            with zipfile.ZipFile(oa_path) as z:
                raw = z.read("word/document.xml").decode("utf-8", errors="replace")
            text = re.sub(r"<[^>]+>", "", raw)
        elif suf in (".txt", ".md"):
            text = oa_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    seen = {}
    for m in re.finditer(r"对比文件\s*(\d+)\s*[（(]\s*([A-Z]{2}[A-Z0-9./-]{4,22})\s*[）)]", text):
        num, pn = m.group(1), re.sub(r"\s+", "", m.group(2)).upper()
        if num not in seen:
            seen[num] = pn
    return [{"编号": k, "文件号": seen[k], "公开日期": ""} for k in sorted(seen, key=lambda x: int(x))]


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None




def _strip_md(text):
    """彻底清除 Markdown 语法（标题 #、加粗 **、表格 |---|、引用 >、列表 - 等），输出可直接粘贴到 Word 的纯净正文。"""
    if not text:
        return ""
    lines = text.replace("\r\n", "\n").split("\n")
    is_sep = lambda s: bool(re.fullmatch(r"\s*\|?[\s:\-]+(\|[\s:\-]+)+\|?\s*", s))
    split_row = lambda s: [c.strip() for c in s.strip().strip("|").split("|")]

    def _clean_inline(s):
        s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
        s = re.sub(r"__(.+?)__", r"\1", s)
        s = re.sub(r"(?<![\w\*])\*([^\*\n]+?)\*(?![\w\*])", r"\1", s)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        return s

    out_lines = []
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        s = ln.strip()
        # 1. Markdown 表格块
        if "|" in s and i + 1 < n and is_sep(lines[i + 1]):
            hdr = [_clean_inline(c) for c in split_row(s)]
            i += 2
            trows = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                trows.append([_clean_inline(c) for c in split_row(lines[i])])
                i += 1
            if len(hdr) == 2:
                # 两列键值表（如 项目|内容）直接转为「键：值」
                generic_hdr = hdr[0] in ("项目", "字段", "名称", "项", "条目") and hdr[1] in ("内容", "信息", "值", "说明", "详情")
                if not generic_hdr and any(hdr):
                    out_lines.append(f"{hdr[0]}：{hdr[1]}")
                for r in trows:
                    if len(r) >= 2 and r[0]:
                        out_lines.append(f"{r[0]}：{r[1]}")
                    elif r:
                        out_lines.append(" ".join(x for x in r if x))
            else:
                if any(hdr):
                    out_lines.append("\t".join(hdr))
                for r in trows:
                    out_lines.append("\t".join(r))
            continue
        # 2. 水平分隔线
        if re.fullmatch(r"[-*_]{3,}", s):
            i += 1
            continue
        # 3. 标题、引用、无序列表前缀
        ln = re.sub(r"^\s{0,3}#{1,6}\s+", "", ln)
        ln = re.sub(r"^\s*>+\s?", "", ln)
        ln = re.sub(r"^(\s*)[-*+]\s+", r"\1", ln)
        ln = _clean_inline(ln)
        out_lines.append(ln)
        i += 1

    res = "\n".join(out_lines)
    res = re.sub(r"\n{3,}", "\n\n", res).strip()
    return res


def _normalize_claims_for_diff(text):
    t = _strip_md(text)
    t = re.sub(r"^\s*权\s*利\s*要\s*求\s*书\s*\n+", "", t)
    t = re.sub(r"(?m)^(\s*\d+)[、．]\s*", r"\1.", t)
    lines = [ln.strip() for ln in t.split("\n")]
    merged = []
    for ln in lines:
        if not ln:
            if merged and merged[-1] != "":
                merged.append("")
            continue
        if merged and merged[-1] != "" and not re.match(r"^\d+\.", ln) and not re.search(r"[。；：:]$", merged[-1]):
            merged[-1] = merged[-1] + ln
        else:
            merged.append(ln)
    return "\n".join(merged).strip()


def _compute_diff_ops(orig_text, new_text):
    import difflib
    a = _normalize_claims_for_diff(orig_text)
    b = _normalize_claims_for_diff(new_text)
    if not a or not b:
        return [["eq", b or a]]
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    ops = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            ops.append(["eq", b[j1:j2]])
        elif tag == "delete":
            ops.append(["del", a[i1:i2]])
        elif tag == "insert":
            ops.append(["ins", b[j1:j2]])
        elif tag == "replace":
            ops.append(["del", a[i1:i2]])
            ops.append(["ins", b[j1:j2]])
    return ops


def _ops_to_tagged(ops):
    parts = []
    for op, txt in ops:
        if op == "del":
            parts.append(f"<del>{txt}</del>")
        elif op == "ins":
            parts.append(f"<ins>{txt}</ins>")
        else:
            parts.append(txt)
    return "".join(parts)


def _tagged_to_ops(tagged):
    ops = []
    pos = 0
    for m in re.finditer(r"<(del|ins)>(.*?)</\1>", tagged, flags=re.S):
        if m.start() > pos:
            ops.append(["eq", tagged[pos:m.start()]])
        ops.append([m.group(1), m.group(2)])
        pos = m.end()
    if pos < len(tagged):
        ops.append(["eq", tagged[pos:]])
    return ops or [["eq", tagged]]


def _extract_s5_docs(out_dir):
    if not out_dir or not out_dir.is_dir():
        return []
    exclude = {"oa-text.md", "claims-text.md", "result.md"}
    orig_claims = ""
    ocp = out_dir / "claims-text.md"
    if ocp.is_file():
        try:
            orig_claims = ocp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    best = {}
    for p in sorted(out_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
        nm = p.name
        if nm in exclude or nm.startswith(".") or "核对记录" in nm or "ledger" in nm.lower() or "修改对照" in nm:
            continue
        kind = label = None
        if "意见陈述" in nm or ("答复" in nm and "修改" not in nm):
            kind, label = "statement", "意见陈述书"
        elif "修改后的权利要求" in nm or "修改后权利要求" in nm:
            kind, label = "claims", "修改后的权利要求书"
        if not kind or kind in best:
            continue
        try:
            raw = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not raw:
            continue
        clean = _strip_md(raw)[:80000]
        ja_file = out_dir / f"_ja_{p.stem}.txt"
        ja_text = ""
        if ja_file.is_file():
            try:
                ja_text = _strip_md(ja_file.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        item = {"name": nm, "kind": kind, "label": label, "text": clean, "ja_text": ja_text}
        if kind == "claims":
            item["diff_ops"] = _compute_diff_ops(orig_claims, clean) if orig_claims else None
            jdf = out_dir / f"_ja_diff_{p.stem}.json"
            if jdf.is_file():
                item["ja_diff_ops"] = _read_json(jdf)
            else:
                item["ja_diff_ops"] = None
        best[kind] = item
    return [best[k] for k in ("statement", "claims") if k in best]


def translate_s5_doc(row, name, with_diff, cfg, username=""):
    import sys, urllib.request
    params = json.loads(row["params"] or "{}")
    s5_cid = (params.get("children") or {}).get("S5")
    if not s5_cid or not DOC_ID(s5_cid):
        raise SuiteError("尚未生成 OA 辅助文档")
    out_dir = Path(cfg["work_root"]) / s5_cid / "out"
    docs = _extract_s5_docs(out_dir)
    doc = next((d for d in docs if d["name"] == name), None)
    if not doc:
        raise SuiteError("未找到指定文档")
    stem = Path(name).stem
    if with_diff and doc["kind"] == "claims" and doc.get("diff_ops"):
        cache_f = out_dir / f"_ja_diff_{stem}.json"
        if cache_f.is_file():
            cached = _read_json(cache_f)
            if cached:
                return {"ja_diff_ops": cached}
        src_text = _ops_to_tagged(doc["diff_ops"])
        sys_prompt = (
            "你是资深中日专利代理师。请将以下带有修订标记的中文专利权利要求书忠实准确地翻译为规范的日本专利实务日语（特許請求の範囲）。\n"
            "严格要求：\n"
            "1. 保留原有的 <del>...</del>（删除部分）和 <ins>...</ins>（新增部分）标签，将标签内文字准确译为对应日文，不要丢弃或破坏标签配对。\n"
            "2. 保留权利要求编号与段落结构。\n"
            "3. 绝对不要输出 #、##、*、**、` 等任何 Markdown 符号，不要添加任何解释性前后缀。"
        )
    else:
        cache_f = out_dir / f"_ja_{stem}.txt"
        if cache_f.is_file():
            cached = _strip_md(cache_f.read_text(encoding="utf-8", errors="replace"))
            if cached:
                return {"ja_text": cached}
        src_text = doc["text"]
        kind_desc = "专利意见陈述书（意見書）" if doc["kind"] == "statement" else "专利权利要求书（特許請求の範囲）"
        sys_prompt = (
            f"你是资深中日专利代理师。请将以下中文{kind_desc}忠实准确地翻译为地道规范的日本专利实务日语。\n"
            "严格要求：\n"
            "1. 保持原有条款、段落结构、编号与专有名词前后一致。\n"
            "2. 绝对不要输出 #、##、*、**、` 等任何 Markdown 符号，不要添加任何解释性前后缀。"
        )

    if "/opt/skill-server" not in sys.path:
        sys.path.insert(0, "/opt/skill-server")
    import llm
    c = llm.config()
    uk = db.get_user_model_key(username) if username and hasattr(db, "get_user_model_key") else None
    api_key = (uk.get("api_key") if isinstance(uk, dict) else "") or c.get("key") or ""
    base_url = ((uk.get("base_url") if isinstance(uk, dict) else "") or c.get("base") or "https://api.deepseek.com").rstrip("/")
    model = "deepseek-chat"
    if not api_key:
        raise SuiteError("未配置翻译模型密钥")

    url = base_url if base_url.endswith("/chat/completions") else (base_url + "/chat/completions" if base_url.endswith("/v1") else base_url + "/v1/chat/completions")
    payload = json.dumps({
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": src_text[:30000]},
        ],
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except Exception as exc:
        raise SuiteError(f"日文翻译调用失败：{exc}")
    out = _strip_md(out)
    if not out:
        raise SuiteError("日文翻译返回为空")
    if with_diff and doc["kind"] == "claims" and doc.get("diff_ops"):
        ops = _tagged_to_ops(out)
        cache_f.write_text(json.dumps(ops, ensure_ascii=False), encoding="utf-8")
        return {"ja_diff_ops": ops}
    cache_f.write_text(out, encoding="utf-8")
    return {"ja_text": out}


def _clean_cell_text(s):
    import html as _h
    s = re.sub(r'<[^>]+>', '', s or '')
    s = _h.unescape(s).replace('\xa0', ' ').strip()
    # 与同族技能干净表格对齐：去掉冗余括号说明（保留 ✅ 与核心号/日期）
    s = re.sub(r'[（(](?:国際公開が国内公開を兼ねる|OPD\s*无书类信息|特許査定[^）)]*|Decision to grant[^）)]*|eGrant[^）)]*|Written Decision[^）)]*|拒絶査定[^）)]*)[）)]', '', s)
    s = re.sub(r'\s*／\s*', ' / ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def _extract_s4_data(raw_h, out_dir):
    """提取同族纯净小结文本与表格（与同族技能输出一致，去掉速查/换号依据/候选计数/补充说明等过程文字）。"""
    import html as _h
    summary_lines = []
    headers, rows = [], []
    # 解析表格
    m_tbl = re.search(r'<table[^>]*>(.*?)</table>', raw_h, re.S | re.I)
    if m_tbl:
        tbl = m_tbl.group(1)
        m_th = re.search(r'<thead[^>]*>(.*?)</thead>', tbl, re.S | re.I)
        if m_th:
            headers = [_clean_cell_text(x) for x in re.findall(r'<th[^>]*>(.*?)</th>', m_th.group(1), re.S | re.I)]
        m_tb = re.search(r'<tbody[^>]*>(.*?)</tbody>', tbl, re.S | re.I)
        for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', (m_tb.group(1) if m_tb else tbl), re.S | re.I):
            tds = [_clean_cell_text(x) for x in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S | re.I)]
            if tds:
                rows.append(tds)
    drop_kws = (
        '已按门户', '速查', '只查询清单', '未下载任何文件', '换号依据', 'J-PlatPat OPD',
        'out/同族一覧', 'out/download_report', '候选文件数', '补充说明', '智慧芽',
        '申请号 → 公开号', 'APN:(', '公开文本', '命中 ',
        '检索对象', '同族状态日语小结', '同族状态小結', '同族状态小结', '同族表（', 'ファミリー件数',
        '随后用', '已用 ',
    )
    # 优先从脚本生成的 同族一覧.md 提取纯净「同族状態小結」，彻底避免混入模型换号依据等过程文字
    mp = Path(out_dir) / '同族一覧.md'
    if mp.is_file() and not mp.is_symlink():
        mt = mp.read_text(encoding='utf-8', errors='replace')
        ms = re.search(r'##\s*0\.\s*[^\n]*小[結结][^\n]*\n+(.*?)(?=\n##\s|\Z)', mt, re.S)
        if ms:
            for ln in ms.group(1).splitlines():
                s = ln.strip().lstrip('-•* ').replace('**', '').replace('`', '').strip()
                if s and not s.startswith('>') and not any(k in s for k in drop_kws):
                    summary_lines.append(s)
    # 兜底：从回复正文提取小结（跳过过程行、换号依据与标题行）
    if not summary_lines and m_tbl:
        before = raw_h[:m_tbl.start()]
        m_pre = re.search(r'<pre class="content">(.*?)</pre>', before, re.S)
        if m_pre:
            txt = _h.unescape(m_pre.group(1))
            for block in re.split(r'\n\s*\n', txt):
                kept = []
                for ln in block.splitlines():
                    s = ln.strip().replace('**', '').replace('`', '')
                    if not s or any(k in s for k in drop_kws):
                        continue
                    kept.append(s)
                if kept:
                    summary_lines.extend(kept)
    return {'summary': '\n'.join(summary_lines).strip(), 'headers': headers, 'rows': rows}

def view(row, cfg, product_files, tail_fn=None):
    wd = Path(cfg['work_root']) / row['id']
    params = json.loads(row['params'] or '{}')
    parsed = _read_json(wd / 'out' / 'suite-parse.json') or {}
    confirmed = _read_json(wd / 'out' / 'suite.json')
    labels = _live_labels()
    children_map = params.get('children') or {}
    child_errors = params.get('child_errors') or {}
    children = []
    import oa_chat
    for step in STEP_ORDER:
        sid = STEPS[step][0]
        label = labels[step]
        cid = children_map.get(step) or ''
        item = {'step': step, 'label': label, 'skill_id': sid, 'id': cid if DOC_ID(cid) else ''}
        if not item['id']:
            err_msg = child_errors.get(step) or ''
            item.update(status='failed' if err_msg else 'idle', error=err_msg, files=[])
            children.append(item)
            continue
        c = db.task_get(cid)
        if not c:
            item.update(status='failed', error=child_errors.get(step) or '子任务未创建', files=[])
            children.append(item)
            continue
        try:
            res = json.loads(c['result'] or '{}')
        except ValueError:
            res = {}
        c_files = product_files(res.get('files') or [], 'skill', sid)
        out_dir = Path(cfg['work_root']) / cid / 'out'
        s4_data = None
        if step == 'S4' and c['status'] in ('done', 'paused'):
            hp = out_dir / 'result.html'
            raw_h = ''
            try:
                if hp.is_file() and not hp.is_symlink():
                    raw_h = hp.read_text(encoding='utf-8', errors='replace')
            except OSError:
                raw_h = ''
            if raw_h or (out_dir / '同族一覧.md').is_file():
                s4_data = _extract_s4_data(raw_h, out_dir)
        cite_compare = None
        if step == 'S4' and c['status'] == 'done':
            import oasuite_compare
            cite_compare = oasuite_compare.ensure_started(row, cid, cfg)
        conv = None
        can_message = False
        s5_docs = []
        if step == 'S5':
            try:
                conv = oa_chat.conversation(c, cfg)
            except Exception:
                conv = None
            pend = (res.get('pending') or {})
            can_message = c['status'] in ('done', 'failed', 'blocked') or (
                c['status'] == 'paused' and pend.get('kind') == 'oa_finished'
            )
            s5_docs = _extract_s5_docs(Path(cfg['work_root']) / cid / 'out')
        log_tail = ''
        if tail_fn and c['status'] in ('running', 'queued', 'failed', 'paused', 'blocked'):
            try:
                tlines = tail_fn(cid, 12)
                log_tail = '\n'.join(tlines) if isinstance(tlines, list) else str(tlines or '')
            except Exception:
                log_tail = ''
        item.update(
            status=c['status'], error=c['error'] or '',
            started=c['started'], finished=c['finished'],
            files=c_files, s4_data=s4_data, cite_compare=cite_compare, conversation=conv, s5_docs=s5_docs,
            can_message=can_message, log_tail=log_tail,
            pending_kind=((res.get('pending') or {}).get('kind') or '') if c['status'] == 'paused' else '',
            pending_digest=((res.get('pending') or {}).get('digest') or '') if c['status'] == 'paused' else '',
            question=((res.get('pending') or {}).get('question') or '') if c['status'] == 'paused' else '',
        )
        children.append(item)
    return {'parsed': parsed, 'confirmed': confirmed, 'children': children,
            'labels': labels,
            'uploads': {k: v for k, v in (params.get('names') or {}).items()},
            'agent': params.get('agent') or '', 'case_no': params.get('case_no') or '',
            'has_opinion': bool((params.get('files') or {}).get('opinion') or params.get('opinion_text')),
            'opinion_text': params.get('opinion_text') or '',
            'mode': params.get('mode') or 'upload',
            'intranet_info': params.get('intranet_info') or None}

def DOC_ID(x):
    return isinstance(x, str) and re.fullmatch(r'[0-9a-f]{16}', x) is not None


# ----------------------------------------------------------------- 确认 → 子任务
def _clean(s, n):
    s = str(s or '').strip()
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', s):
        raise SuiteError('字段含不支持的控制字符')
    return s[:n]


def normalize_confirm(body):
    f = body.get('fields') if isinstance(body.get('fields'), dict) else {}
    out = {
        '申请号': _clean(f.get('申请号'), 20),
        '我方案号': _clean(f.get('我方案号'), 40),
        '对方案号': _clean(f.get('对方案号'), 60),
        '发明名称': _clean(f.get('发明名称'), 200),
        '申请人': _clean(f.get('申请人'), 200),
        '发文日': _clean(f.get('发文日'), 20),
        'oa_order': 0,
        '对比文件': [],
        '结论性意见': [],
        '指名代理人': _clean(f.get('指名代理人'), 40),
    }
    try:
        out['oa_order'] = max(0, min(9, int(f.get('oa_order') or 0)))
    except (TypeError, ValueError):
        raise SuiteError('OA 次数须为数字')
    if not re.fullmatch(r'\d{8,13}(\.[\dX])?', out['申请号']):
        raise SuiteError('申请号格式不对（如 202410091928.9）')
    cited = f.get('对比文件') if isinstance(f.get('对比文件'), list) else []
    if len(cited) > 20:
        raise SuiteError('对比文件最多 20 件')
    seen = set()
    for i, c in enumerate(cited, 1):
        if not isinstance(c, dict):
            raise SuiteError('对比文件格式错误')
        doc = re.sub(r'\s', '', _clean(c.get('文件号'), 40)).upper()
        if not doc:
            continue
        if not DOC_RE.fullmatch(doc):
            raise SuiteError('对比文件号格式不对：%s（如 CN102253611A、JP2007121425A）' % doc)
        if doc in seen:
            raise SuiteError('对比文件重复：%s' % doc)
        seen.add(doc)
        out['对比文件'].append({'编号': re.sub(r'\D', '', str(c.get('编号') or '')) or str(i),
                              '文件号': doc, '公开日期': _clean(c.get('公开日期'), 12)})
    for r in (f.get('结论性意见') if isinstance(f.get('结论性意见'), list) else [])[:30]:
        if isinstance(r, dict):
            out['结论性意见'].append({k: _clean(r.get(k), 60) for k in ('权利要求', '法条', '理由', '类别')})
    steps = [s for s in (body.get('steps') or ['S4']) if s in STEPS]
    if not steps:
        steps = ['S4']
    return out, sorted(set(steps))


def _get_s4_summary(parent_row, cfg):
    params = json.loads(parent_row["params"] or "{}")
    s4_cid = (params.get("children") or {}).get("S4")
    if not s4_cid or not DOC_ID(s4_cid):
        return ""
    c = db.task_get(s4_cid)
    if not c or c["status"] != "done":
        return ""
    out_dir = Path(cfg["work_root"]) / s4_cid / "out"
    raw_h = ""
    hp = out_dir / "result.html"
    if hp.is_file() and not hp.is_symlink():
        try:
            raw_h = hp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    data = _extract_s4_data(raw_h, out_dir)
    return (data.get("summary") or "").strip()


def _request(step, fields, has_claims, opinion_file, has_info=True, hint='', family_summary_file=''):
    cited = '、'.join('D%s %s' % (c['编号'], c['文件号']) for c in fields['对比文件']) or '（无）'
    app = fields['申请号']
    if step == 'S4':
        number = app.split('.')[0]
        return ('按本技能 SKILL.md 查询同族（本次只照会，不下载审查文件）。检索对象：CN ' + number +
                '\n\n执行约定：按 SKILL.md「门户执行速查」执行。检索对象是申请号，不能直接照会——必须先用工具 patsnap_call 的 search 动作，'
                'query_text 写「APN:(' + number + ')」并给齐 offset:0 与 limit（三者缺一会被拒），查出公开号（pn）后再执行；'
                '多个候选时取同国最早的公开文本，并在回复开头写明「申请号 → 公开号」的换号依据。'
                '然后写 out/query.txt，首行写「CN 公开号」，用工具动作 family_opd 照会（file 填 out/query.txt，不传 keywords＝只查文书清单、不下载，产出 out/download_report.json）；'
                '再 family_report 生成 out/同族一覧.md，按速查里的格式回复同族表、候选文件数和日语小结后直接结束。'
                'OPD 照会 0 件时，按速查「照会 0 件时」一行用智慧芽（patsnap_call 的 family、legal_status）兜底。'
                '不要下载、不要 OCR、不要做複雑模式审查经过分析，也不要用 request_input 询问是否下载——'
                '用户在结果页勾选地区点「确认下载」后会另发消息。脚本都是技能自带，不要自行重写抓取流程。')
    if step == 'S5':
        lead = (
            f'按 patent-office-action 技能处理上传的 OA 通知书（oa 附件）。用户已明确要求：{hint}。请严格按「用户需求优先于模式流程」原则直接围绕该要求推进（如拉取目标国授权权利要求、与本案对比文件逐项比对并给出对应修改方案与论证要点），不必再发 CP-0 模式菜单。'
            if hint else
            '按 patent-office-action 技能对话模式处理上传的 OA 通知书（oa 附件）。请严格按 SKILL.md 第一步用 request_input 发出 CP-0 四种工作模式菜单让用户选择，不要跳过模式选择直接输出全文。'
        )
        return (lead +
                '\n一站式 OA 面板 S1 已由用户确认：申请号 %s，第 %s 次 OA，对比文件 %s。案件字段见 suite-fields.json，以其为准，不要再另行识别对比文件。'
                '\n申请文件和上述全部对比文件的正文按技能「正文获取」规则优先通过智慧芽获取（run_checked_script 的 fetch_fulltext 等），不要使用对比文件下载技能。'
                % (app, fields['oa_order'] or '?', cited) +
                ('\n当前权利要求以上传的权利要求文件为准。' if has_claims else
                 '\n未上传当前权利要求：用智慧芽取本申请公开文本权利要求作为底本，并在「待核实」中写明权利要求可能已修改、需代理人核对当前版本。'))
    lines = ['请按 /skills/patent-oa-transfer-fill/SKILL.md 把 OA 审查意见通知书（oa 附件）的内容填入「转OA意见」模板，'
             + ('结合案件信息列表（info 附件）的案号等信息，' if has_info else
                '用户未上传案件信息列表：extract_fields/run.sh 的第二个参数传 -，页眉案号只用 suite-fields.json 里的值（空则留空），不要因此暂停，')
             + '生成「ＯＡに対する弊社のコメント」docx。',
             '一站式 OA 面板 S1 已由用户确认字段，见 suite-fields.json：对比文件、结论性意见、OA 次数、案号以其为准'
             '（写入 _oa_fields.json 时覆盖脚本提取结果中的对应字段）。']
    if fields.get('指名代理人'):
        lines.append('指名代理人：' + fields['指名代理人'])
    if opinion_file and family_summary_file:
        lines.append('具体意见：见附件 %s（中文或日文），同族分析小结（日语）：见附件 %s。按 SKILL.md「具体意见」一节写 out/opinion.md 并加 --opinion out/opinion.md 生成：具体意见按约定写入 [[2]]/[[3]]（中文忠实译成日文，日文原样整理，不扩写）；若具体意见未单独提供 [[4]]，务必将 %s 中的同族日语小结原样写入 [[4]] 节（「４、パテントファミリーの審査経緯」）。' % (opinion_file, family_summary_file, family_summary_file))
    elif opinion_file:
        lines.append('具体意见：见附件 %s（中文或日文）。按 SKILL.md「具体意见」一节写 out/opinion.md 并加 --opinion 生成；中文忠实译成日文，日文原样整理，不扩写。' % opinion_file)
    elif family_summary_file:
        lines.append('同族分析小结（日语，已自动附带）：见附件 %s。请务必将该日语小结原样写入 out/opinion.md 的 [[4]] 节（即「４、パテントファミリーの審査経緯」），并在生成 docx 时加 --opinion out/opinion.md；用户未提供其他具体意见，故 [[2]]、[[3]] 节留空，不要自行编写弊社意见。' % family_summary_file)
    else:
        lines.append('用户未提供具体意见：２、３、４节留空，不传 --opinion，不要自行编写意见。')
    lines.append('角色与路径：只处理上传的材料；落款按【当前门户账号】，填写了指名代理人的按指名；引例不补日文同族；'
                 '字段齐全时直接生成 docx，不逐项确认，仅在材料明显不符（如通知书与案件信息不是同一案）时暂停确认。')
    return '\n'.join(lines)


def _create_child(parent, username, step, fields, cfg, attachments, apply_chat, jobs_submit, log_line, hint=''):
    sid, label = STEPS[step]
    has_claims = any(a[0] == 'claims' for a in attachments)
    opinion = next((a[2] for a in attachments if a[0] == 'opinion'), '')
    fam_sum = next((a[2] for a in attachments if a[0] == 'family_summary'), '')
    has_info = any(a[0] == 'info' for a in attachments)
    params = skill_runtime.validate_request({'skill_id': sid, 'request': _request(step, fields, has_claims, opinion, has_info, hint=hint, family_summary_file=fam_sum)}, cfg)
    params = apply_chat(params)
    tid = uuid.uuid4().hex[:16]
    wd = Path(cfg['work_root']) / tid
    (wd / 'in').mkdir(parents=True)
    params['attachments'] = []
    wanted = {'S4': (), 'S5': ('oa', 'claims', 'fields'), 'S6': ('oa', 'info', 'opinion', 'fields', 'family_summary')}[step]
    for slot, src, name in attachments:
        if slot not in wanted:
            continue
        target = wd / 'in' / src.name
        shutil.copyfile(src, target)
        params['attachments'].append({'file': target.name, 'name': name})
    params['case_no'] = fields.get('我方案号') or parent['title'] or ''
    params['suite_parent'] = parent['id']
    params['suite_step'] = step
    title = '%s · %s' % (fields.get('我方案号') or fields['申请号'], label)
    try:
        db.task_add(tid, username, 'skill', title[:80], params, admission_skill_id=sid)
    except ValueError:
        shutil.rmtree(wd, ignore_errors=True)
        raise
    jobs_submit(tid, 'skill')
    log_line('TASK-NEW user=%s kind=skill id=%s suite=%s step=%s' % (username, tid, parent['id'], step))
    return tid


OPINION_EXTS = ('.pdf', '.docx', '.txt', '.md')


def _save_opinion(body, wd, params, files, names):
    """确认时可选附带具体意见：文件（name+b64）或粘贴文本，二选一。"""
    text = str(body.get('opinion_text') or '').strip()
    if len(text) > 20000:
        raise SuiteError('具体意见最多 20000 字')
    f = body.get('opinion')
    if f and text:
        raise SuiteError('具体意见请二选一：上传文件或粘贴文本')
    if f:
        if not isinstance(f, dict):
            raise SuiteError('具体意见附件格式错误')
        name = f.get('name') or ''
        if not isinstance(name, str) or not SAFE_NAME.fullmatch(name) or name in ('.', '..'):
            raise SuiteError('具体意见文件名非法')
        suffix = Path(name).suffix.lower()
        if suffix not in OPINION_EXTS:
            raise SuiteError('具体意见只支持 ' + '/'.join(OPINION_EXTS))
        try:
            raw = base64.b64decode(f.get('b64') or '', validate=True)
        except (ValueError, TypeError):
            raise SuiteError('具体意见附件损坏')
        if not raw:
            raise SuiteError('不能上传空文件：' + name)
        if len(raw) > 20 * 1024 * 1024:
            raise SuiteError('具体意见文件最多 20MB')
        (wd / 'in' / ('opinion' + suffix)).write_bytes(raw)
        files['opinion'] = 'opinion' + suffix
        names['opinion'] = name
        params['opinion_text'] = ''
    elif text:
        params['opinion_text'] = text


def confirm(row, body, cfg, apply_chat, jobs_submit, log_line):
    if row['status'] != 'paused':
        raise SuiteError('任务当前不在待确认状态')
    fields, steps = normalize_confirm(body)
    wd = Path(cfg['work_root']) / row['id']
    params = json.loads(row['params'] or '{}')
    files = params.setdefault('files', {})
    names = params.setdefault('names', {})
    _save_opinion(body, wd, params, files, names)
    suite = {'fields': fields, 'steps': steps, 'confirmed_at': db.now()}
    (wd / 'out' / 'suite.json').write_text(json.dumps(suite, ensure_ascii=False, indent=1), encoding='utf-8')
    fields_file = wd / 'in' / 'suite-fields.json'
    fields_file.write_text(json.dumps({'oa': {k: fields[k] for k in ('申请号', '发文日', '申请人', '发明名称', 'oa_order', '对比文件', '结论性意见')},
                                       'info': {'我方案号': fields['我方案号'], '对方案号': fields['对方案号']}},
                                      ensure_ascii=False, indent=1), encoding='utf-8')
    attachments = [(slot, wd / 'in' / fn, names.get(slot) or fn) for slot, fn in files.items() if fn]
    attachments.append(('fields', fields_file, 'suite-fields.json'))
    if params.get('opinion_text') and not files.get('opinion'):
        op = wd / 'in' / 'opinion.txt'
        op.write_text(params['opinion_text'], encoding='utf-8')
        attachments.append(('opinion', op, 'opinion.txt'))
    # 先占住状态，避免重复点击建两套子任务
    if not db.task_transition(row['id'], 'paused', 'running', params=json.dumps(params, ensure_ascii=False)):
        raise SuiteError('状态已变化，请刷新后重试')
    children, errors = {}, {}
    for step in steps:
        try:
            children[step] = _create_child(row, row['username'], step, fields, cfg, attachments, apply_chat, jobs_submit, log_line)
        except ValueError as e:
            errors[step] = str(e)[:200]
        except Exception as e:  # noqa: BLE001
            errors[step] = '子任务创建失败：' + type(e).__name__
    params['children'] = children
    params['child_errors'] = errors
    params['confirmed'] = True
    title = fields.get('我方案号') or fields['申请号']
    db.task_transition(row['id'], 'running', 'done', finished=db.now(), title=(title or '一站式 OA')[:80],
                       params=json.dumps(params, ensure_ascii=False),
                       result=json.dumps({'files': [], 'suite': {'children': children, 'errors': errors}}, ensure_ascii=False))
    return children, errors




def start_step(row, step, cfg, apply_chat, jobs_submit, log_line, hint='', opinion_text=None):
    """在已确认的一站式 OA 任务中，按用户点击单独启动某一步（如 S5 OA 辅助 / S6 Comment模版）。"""
    if step not in STEPS:
        raise SuiteError('不支持的步骤')
    wd = Path(cfg['work_root']) / row['id']
    params = json.loads(row['params'] or '{}')
    suite = _read_json(wd / 'out' / 'suite.json')
    if not suite or not isinstance(suite.get('fields'), dict):
        raise SuiteError('请先完成信息确认')
    children = params.setdefault('children', {})
    existing_cid = children.get(step)
    if existing_cid and DOC_ID(existing_cid):
        ec = db.task_get(existing_cid)
        if ec and ec['status'] in ('queued', 'running', 'paused'):
            raise SuiteError('该步骤正在运行中')
    fields = suite['fields']
    files = params.get('files') or {}
    names = params.get('names') or {}
    fields_file = wd / 'in' / 'suite-fields.json'
    if not fields_file.is_file():
        fields_file.write_text(json.dumps({
            'oa': {k: fields[k] for k in ('申请号', '发文日', '申请人', '发明名称', 'oa_order', '对比文件', '结论性意见')},
            'info': {'我方案号': fields.get('我方案号', ''), '对方案号': fields.get('对方案号', '')},
        }, ensure_ascii=False, indent=1), encoding='utf-8')
    attachments = [(slot, wd / 'in' / fn, names.get(slot) or fn) for slot, fn in files.items() if fn and (wd / 'in' / fn).is_file()]
    attachments.append(('fields', fields_file, 'suite-fields.json'))
    if step == 'S6' and opinion_text is not None:
        params['opinion_text'] = opinion_text
        op = wd / 'in' / 'opinion.txt'
        if opinion_text:
            op.write_text(opinion_text, encoding='utf-8')
            attachments = [a for a in attachments if a[0] != 'opinion']
            attachments.append(('opinion', op, 'opinion.txt'))
        else:
            if not files.get('opinion'):
                attachments = [a for a in attachments if a[0] != 'opinion']
                if op.is_file():
                    op.unlink(missing_ok=True)
    elif params.get('opinion_text') and not files.get('opinion'):
        op = wd / 'in' / 'opinion.txt'
        if not op.is_file():
            op.write_text(params['opinion_text'], encoding='utf-8')
        attachments.append(('opinion', op, 'opinion.txt'))
    if step == 'S6':
        s4_sum = _get_s4_summary(row, cfg)
        if s4_sum:
            fs_p = wd / 'in' / 'family-summary.txt'
            fs_p.write_text(s4_sum, encoding='utf-8')
            attachments = [a for a in attachments if a[0] != 'family_summary']
            attachments.append(('family_summary', fs_p, 'family-summary.txt'))
    cid = _create_child(row, row['username'], step, fields, cfg, attachments, apply_chat, jobs_submit, log_line, hint=hint)
    children[step] = cid
    (params.get('child_errors') or {}).pop(step, None)
    db.task_update(row['id'], params=json.dumps(params, ensure_ascii=False))
    return cid


# ----------------------------------------------------------------- 打包
def bundle(row, cfg, product_files, selected=None):
    params = json.loads(row['params'] or '{}')
    sel = set(selected) if selected else None
    buf = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for step, cid in (params.get('children') or {}).items():
            c = db.task_get(cid) if DOC_ID(cid) else None
            if not c or c['username'] != row['username']:
                continue
            sid, label = STEPS.get(step, ('', step))
            try:
                res = json.loads(c['result'] or '{}')
            except ValueError:
                continue
            base = (Path(cfg['work_root']) / cid / 'out').resolve()
            for f in product_files(res.get('files') or [], 'skill', sid):
                name = str(f.get('name') or '')
                if not SAFE_NAME.fullmatch(name) or name.startswith('.'):
                    continue
                if sel is not None and f"{step}/{name}" not in sel:
                    continue
                p = (base / name).resolve()
                try:
                    p.relative_to(base)
                except ValueError:
                    continue
                if p.is_file() and not (base / name).is_symlink():
                    z.write(p, '%s-%s/%s' % (step, label.replace(' ', ''), name))
                    count += 1
    if not count:
        raise SuiteError('暂无可打包的交付件')
    return buf.getvalue()
