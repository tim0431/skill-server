"""功能管道：每个入口对应一条**固定**命令序列（工具白名单）。

门户不提供自由工具调用 —— 用户只能选这三条管道之一，参数由表单限定。
上游是同一台机上的 skill-server（127.0.0.1:52741），已有任务队列与产物管理，
这里只做身份、配额与产物收纳，不重复实现业务。
"""
import base64
import io
import json
import os
import re
import shutil
import time
import zipfile
import urllib.error
import urllib.request
from pathlib import Path

from cited_worker import archive_prefix

CFG = {}
HEAVY = ("proofread", "oa")

KINDS = {
    "proofread": {
        "label": "专利翻译校对",
        "desc": "上传原文与译文（docx），跑完整校对链路，输出 HTML 报告",
        "fields": ["src", "trans", "case_no", "term"],
        "heavy": True,
    },
    "family": {
        "label": "检索与同族",
        "desc": "按公开号/申请号查同族，可下载各国审查文件",
        "fields": ["country", "number"],
        "heavy": False,
    },
    'skill': {'label':'通用技能运行','desc':'选择启用技能，上传材料，运行、补充确认并下载产物','fields':['skill_id','request','attachments'],'heavy':True},
    "oasuite": {
        "label": "一站式 OA",
        "desc": "上传 OA 通知书：解析确认后并行同族照会、答复分析、Comment，汇总打包",
        "fields": ["oa", "info", "claims", "opinion"],
        "heavy": False,
    },
    "oa": {
        "label": "OA 答复辅助",
        "desc": "上传 OA 通知书与权利要求，生成特征对比表与论证要点",
        "fields": ["oa", "claims", "case_no"],
        "heavy": True,
    },
}


class UserError(Exception):
    """可直接展示给用户的失败原因（不算程序缺陷）。"""


def configure(cfg):
    CFG.clear()
    CFG.update(cfg)


def _headers():
    h = {"Content-Type": "application/json"}
    key = (CFG.get("upstream_key") or "").strip()
    if key:
        h["Authorization"] = "Bearer " + key
    return h


def _post_json(path, payload, timeout=120):
    url = CFG["upstream"].rstrip("/") + path
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=_headers(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        try:
            msg = json.loads(body).get("error") or body
        except Exception:
            msg = body or str(e)
        raise UserError("上游拒绝：%s" % (msg or e.code))
    except urllib.error.URLError as e:
        raise UserError("上游不可达（%s）" % e.reason)


def _get_json(path, timeout=30):
    url = CFG["upstream"].rstrip("/") + path
    req = urllib.request.Request(url, headers=_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UserError("上游任务不存在或已过期")
        raise UserError("上游返回 %d" % e.code)
    except urllib.error.URLError as e:
        raise UserError("上游不可达（%s）" % e.reason)


def _get_bytes(path, timeout=180, *, limit=None):
    url = CFG["upstream"].rstrip("/") + path
    req = urllib.request.Request(url, headers=_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data=r.read() if limit is None else r.read(limit+1)
            if limit is not None and len(data)>limit:raise UserError('下载包超过大小限制，未交付')
            return data
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UserError("产物不存在或已被清理")
        raise UserError("产物下载失败（%d）" % e.code)
    except urllib.error.URLError as e:
        raise UserError("上游不可达（%s）" % e.reason)


def _walk_tokens(obj):
    """从任意嵌套结构里累计 prompt/completion/total tokens。"""
    ti = to = 0
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k in ("prompt_tokens", "input_tokens") and isinstance(v, int):
                    ti += v
                elif k in ("completion_tokens", "output_tokens") and isinstance(v, int):
                    to += v
                elif isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(cur, list):
            stack.extend(x for x in cur if isinstance(x, (dict, list)))
    return ti, to


def _is_peak(at=None):
    """DeepSeek 峰谷判定：工作日 9-12、14-18 为高峰，周末与其余时段为低谷。"""
    t = time.localtime(at) if at else time.localtime()
    if t.tm_wday >= 5:
        return False
    return (9 <= t.tm_hour < 12) or (14 <= t.tm_hour < 18)


def compute_cost(cfg, ti, to, cache=0, at=None, model=None):
    """按峰谷 + 缓存三档算费用（元）。

    DeepSeek 缓存命中价是未命中的 1/30，同一份 prompt 反复调用的任务（校对类）
    命中率很高，用固定单价会把成本高估数倍。旧结构（in_cny_per_mtok）仍兼容。
    """
    p = (cfg.get('price') if isinstance(cfg, dict) else None) or {}
    if 'in_cny_per_mtok' in p:
        return round(int(ti) / 1e6 * float(p.get('in_cny_per_mtok', 0)) +
                     int(to) / 1e6 * float(p.get('out_cny_per_mtok', 0)), 4)
    tier = p.get(model or (cfg.get('model') if isinstance(cfg, dict) else None) or 'deepseek-flash') \
        or p.get('deepseek-flash') or {}
    rate = tier.get('peak' if _is_peak(at) else 'offpeak') or {}
    c = max(0, min(int(cache), int(ti)))
    return round((int(ti) - c) / 1e6 * float(rate.get('cache_miss', 0)) +
                 c / 1e6 * float(rate.get('cache_hit', 0)) +
                 int(to) / 1e6 * float(rate.get('out', 0)), 4)


def _cost(ti, to, cache=0):
    return compute_cost(CFG, ti, to, cache, model=CFG.get("model"))


def _b64(p: Path):
    return base64.b64encode(p.read_bytes()).decode()


def _task_cancelled(tid):
    """任务记录缺失或已取消时视为取消，供长耗时步骤及时止损。"""
    import db
    row = db.task_get(tid)
    return not row or row['status'] == 'canceled'


# ------------------------------------------------------------------ 校对

def _run_proofread(tid, params, workdir, log):
    src = workdir / "in" / params["src_file"]
    trans = workdir / "in" / params["trans_file"]
    term = None
    if params.get("term_file"):
        term = workdir / "in" / params["term_file"]

    mode = params.get('mode', 'full')
    scope = params.get('scope', 'full')
    if mode not in ('full', 'fast') or scope not in ('full', 'claim'):
        raise UserError('校对模式或范围无效')
    from proofread_input import prepare_pair
    from proofread_languages import LANGS, PAIRS
    direction, texts = {}, {}
    log('正在识别原文和译文语言')
    try:
        original, translation = prepare_pair(
            src, trans, scope, cancelled=lambda: _task_cancelled(tid), direction=direction, extracted=texts)
    except ValueError as exc:
        raise UserError(str(exc)) from None
    pair = direction.get('src'), direction.get('tgt')
    if any(lang not in LANGS for lang in pair):
        missing = '和'.join(role for role, lang in zip(('原文', '译文'), pair) if lang not in LANGS)
        raise UserError('无法可靠识别%s语言。请上传内容清晰、主体为中文、日文、英文或德文的单语文档。' % missing)
    if pair not in PAIRS:
        raise UserError('原文和译文均检测为%s。请选择两种不同语言的文件。' % LANGS[pair[0]])
    if _task_cancelled(tid):
        raise UserError('任务已取消，未提交校对')
    log('已识别：%s原文 → %s译文' % (LANGS[pair[0]], LANGS[pair[1]]))
    effective = texts.pop('scope', scope)
    if effective == 'claim' and scope != effective:
        log('检测到独立权利要求稿，本次只校对两份文件中的权利要求')
    del texts
    # 英文→中文：走技能树的本地只读副本（该副本没有权利要求范围概念，故只接全文）。
    if pair == ('en', 'zh') and effective == 'full':
        import english_proofread_runtime
        # 组件缺失/模型未配置/任务取消都以可读中文提示呈现，不落成通用任务失败。
        try:
            return english_proofread_runtime.run(tid,params,workdir,log,original,translation,term)
        except ValueError as exc:
            raise UserError(str(exc)) from None
    # 门户不再保留自研校对实现：其余方向一律交给技能本体。
    # 技能未登记该方向、或包装层未放行时，由上游按自身契约拒绝，错误原样报出，
    # 不在门户里补一份流程或降级成“看起来跑通了”。
    src_b64, trans_b64 = (base64.b64encode(data).decode('ascii') for data in (original, translation))
    del original, translation
    if len(src_b64) + len(trans_b64) + (4 * ((term.stat().st_size + 2) // 3) if term else 0) > 44 * 1024 * 1024:
        raise UserError('转换后文件过大，请缩小校对材料后重试')
    body = {
        "src_b64": src_b64,
        "trans_b64": trans_b64,
        "src_name": 'src.docx',
        "trans_name": 'trans.docx',
        "case_no": params.get("case_no") or archive_prefix('', tid),
        "mode": mode,
    }
    if term:
        body["term_b64"] = _b64(term)
        body["term_name"] = term.name
    # prepare_pair 可能耗时数分钟；即使其间任务被取消，也绝不能再把请求发往上游。
    if _task_cancelled(tid):
        raise UserError("任务已取消，未提交上游校对")
    log("提交上游校对任务 case=%s" % body["case_no"])
    r = _post_json("/api/proofread/task", body, timeout=300)
    up = r.get("id")
    if not up:
        raise UserError("上游未返回任务号")
    db_update(tid, upstream_id=up)
    log("上游任务 %s 已受理" % up)

    deadline = time.time() + 90 * 60
    ai = None
    while time.time() < deadline:
        time.sleep(4)
        # 门户侧取消必须传到上游：否则被取消的任务仍占着上游单人队列，
        # 后面的任务会一直显示“排队中”（2026-11-22 实例）。
        if _task_cancelled(tid):
            try:
                _post_json("/api/proofread/cancel/%s" % up, {}, timeout=10)
                log("已通知上游终止 %s" % up)
            except Exception:
                log("上游终止请求失败（任务仍会被放弃）")
            raise UserError("任务已取消，已通知上游停止校对")
        st = _get_json("/api/proofread/status/%s" % up)
        state = st.get("state")
        log("上游状态 %s · %s" % (state, st.get("stage") or ""))
        if state == "failed":
            raise UserError("校对失败：%s" % (st.get("error") or "未给出原因"))
        if state == "done":
            ai = st.get("ai")
            break
    else:
        raise UserError("校对超时（90 分钟未完成）")

    html = _get_bytes("/api/proofread/report/%s" % up, timeout=300)
    out = workdir / "out"
    out.mkdir(parents=True, exist_ok=True)
    name = "%s-report.html" % tid
    (out / name).write_bytes(html)
    log("报告已取回 %d 字节" % len(html))

    ti, to = _walk_tokens(ai)
    return {
        "files": [{"name": name, "size": len(html)}],
        "tokens_in": ti, "tokens_out": to, "cost": _cost(ti, to),
        "note": "pipeline=%s" % ((ai or {}).get("mode") or mode),
    }


# ------------------------------------------------------------------ 检索/同族

def _verify_jp_family_publication(country, number, data):
    """Fail closed if an explicit JP A publication is resolved as a different application.

    Read the publication column of the upstream family table, not the input
    echo, application column, or a matching substring elsewhere in the ZIP.
    Other existing family queries retain their original behavior.
    """
    requested = re.sub(r'[\s,\-/]', '', number.upper())
    if country != 'JP' or not re.fullmatch(r'JP\d{10}A\d?', requested):
        return
    if len(data) > 60 * 1024 * 1024:
        raise UserError('同族结果过大，无法核对公开号，未登记下载文件')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            candidates = [x for x in archive.infolist()
                          if x.filename.endswith('/同族一覧.md') and not x.is_dir()]
            if len(candidates) != 1 or candidates[0].file_size > 1024 * 1024:
                raise ValueError('family report missing or oversized')
            text = archive.read(candidates[0]).decode('utf-8')
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, UnicodeError) as exc:
        raise UserError('同族结果缺少可核验的公开编号清单，未登记下载文件') from exc
    section = text.split('## 1. 同族構成', 1)
    if len(section) != 2:
        raise UserError('同族结果缺少可核验的公开编号清单，未登记下载文件')
    table = section[1].split('\n## ', 1)[0]
    publications = set()
    for line in table.splitlines():
        if not line.strip().startswith('|'):
            continue
        cells = [part.strip() for part in line.strip().strip('|').split('|')]
        if len(cells) < 6 or not cells[0].isdigit():
            continue
        for token in re.findall(r'JP[\s\-/]*\d{4}[\s\-/]*\d{6}[\s\-/]*A\d?', cells[4].upper()):
            publications.add(re.sub(r'[\s\-/]', '', token))
    if not publications:
        raise UserError('同族结果无法提取可核验的公开编号，未登记下载文件')
    if requested not in publications:
        raise UserError('同族结果的公开号与提交号码不一致，可能被当作申请号检索；未登记下载文件，请核对号码')


def _family_upstream_reason(up):
    """Read the upstream generated document list to tell maintenance apart from an empty result."""
    import family_portal as family
    for name in ('document_list_expanded.txt','document_list.txt'):
        try:
            raw=_get_bytes('/api/family/file/'+up+'/'+name,timeout=20,limit=262144)
        except (UserError,OSError,ValueError):
            continue
        if family.upstream_state(raw.decode('utf-8','replace'))=='maintenance':
            return 'maintenance'
    return ''


def _write_family_notice(workdir, kind):
    """把同族任务的来源状态写进任务目录，供任务页高亮提示（不改任务参数）。"""
    try:
        state = workdir / 'state'
        state.mkdir(parents=True, exist_ok=True)
        (state / 'family_notice.json').write_text(json.dumps({'kind': kind}, ensure_ascii=False), encoding='utf-8')
    except OSError:
        pass


def _run_family_split(tid, params, workdir, log, phase):
    import family_portal as family
    import db
    country,number=params['country'],params['number']
    regions=params.get('regions',[])
    parent_view=None
    body={'country':country,'number':number,'dry_run':phase=='analysis'}
    if phase=='download':
        parent=db.task_get(params.get('family_parent'))
        row=db.task_get(tid)
        try:
            if not parent or not row or parent['kind']!='family' or parent['status']!='done' or parent['username']!=row['username']:
                raise ValueError('parent unavailable')
            pp=json.loads(parent['params']); parent_view=json.loads(parent['result'])['family_analysis']
            if (pp.get('family_phase')!='analysis' or (pp.get('country'),pp.get('number'))!=(country,number)
                or family.requested_regions({'confirm':True,'regions':regions},parent_view)!=regions
                or family.download_id(parent['id'],regions)!=tid):raise ValueError('download binding invalid')
        except (ValueError,KeyError,TypeError):
            raise UserError('同族下载授权或上次查询结果不可用，请重新查询') from None
        body.update(families=','.join(regions),max_docs=30)
    if _task_cancelled(tid):raise UserError('同族任务已取消')
    log('查询同族书目与文书清单，不下载文件' if phase=='analysis' else '按已确认的地区获取同族审查文书')
    response=_post_json('/api/family/task',body,timeout=180)
    up=response.get('task_id') if isinstance(response,dict) else None
    if not isinstance(up,str) or not re.fullmatch(r'fam_[0-9]{8}_[0-9]{6}_[0-9a-f]{6}',up):raise UserError('上游未返回有效同族任务号')
    db_update(tid,upstream_id=up)
    deadline=time.monotonic()+40*60
    while time.monotonic()<deadline:
        if _task_cancelled(tid):
            try:_post_json('/api/family/cancel',{'task_id':up},timeout=10)
            except (ValueError,OSError,UserError):pass
            raise UserError('同族任务已取消')
        current=_get_json('/api/family/task/'+up)
        status=current.get('status')
        if status=='done':break
        if status in ('failed','cancelled','canceled'):raise UserError('同族查询或文书获取未成功：'+family.field(current.get('error'),220))
        time.sleep(3)
    else:raise UserError('同族任务超时')
    try:
        upstream_params=current.get('params')
        if not isinstance(upstream_params,dict) or upstream_params.get('dry_run') is not (phase=='analysis'):
            raise ValueError('上游同族任务模式不一致，未交付')
        result=current.get('result')
        table=result.get('familiesTable') if isinstance(result,dict) else None
        rows=table.get('rows') if isinstance(table,dict) else None
        if not isinstance(rows,list) or not rows:
            if _family_upstream_reason(up)=='maintenance':
                log('外部检索源 J-PlatPat 维护中，转入智慧芽 P014/P012 同源互核兜底')
                _write_family_notice(workdir, 'jplatpat-maintenance')
                import family_patsnap_runtime as fpr
                return fpr.run(tid, params, workdir, log)
            if phase=='analysis' and params.get('patsnap_fallback'):
                log('上游未返回同族清单，转入智慧芽 P014/P012 同源互核兜底')
                import family_patsnap_runtime as fpr
                return fpr.run(tid, params, workdir, log)
            if phase=='download':
                raise UserError('重新查询未返回同族清单，请先重新查询确认后再下载')
            raise UserError('未检索到该号码的同族记录，请核对公开号是否完整（含文献种类代码），或改用申请号再试')
        view=family.shape(result,country,number,query=phase=='analysis')
        if phase=='analysis':
            log('同族分析完成；未获取文书')
            return {'family_analysis':view,'note':'family-analysis','files':[]}
        if _task_cancelled(tid):raise ValueError('同族下载已取消，未交付')
        data=_get_bytes('/api/family/zip/'+up,timeout=300,limit=family.ZIP_LIMIT)
        _verify_jp_family_publication(country,number,data)
        data,missing=family.verify_download(parent_view,view,regions,data)
    except ValueError as e:
        raise UserError(str(e)) from None
    if _task_cancelled(tid):raise UserError('同族下载已取消，未交付')
    out=workdir/'out';out.mkdir(exist_ok=True)
    name=tid+'-同族文书.zip'
    with (out/name).open('xb') as f:f.write(data)
    import hashlib
    return {'note':'family-download','files':[{'name':name,'size':len(data)}],'family_missing':missing,
            'family_archive_sha256':hashlib.sha256(data).hexdigest()}


def _run_family(tid, params, workdir, log):
    # A resumed PatSnap fallback is mid-state-machine; never re-query J-PlatPat.
    if params.get('_patsnap_stage') in ('confirm','ask_family','ask_biblio'):
        import family_patsnap_runtime as fpr
        return fpr.run(tid, params, workdir, log)
    phase=params.get('family_phase')
    if phase in ('analysis','download'):
        return _run_family_split(tid,params,workdir,log,phase)
    country = (params.get("country") or "JP").strip().upper()
    number = (params.get("number") or "").strip()
    if not number:
        raise UserError("请填写公开号或申请号")
    log("提交同族检索 %s %s" % (country, number))
    r = _post_json("/api/family/task", {"country": country, "number": number}, timeout=180)
    up = r.get("task_id")
    if not up:
        raise UserError("上游未返回任务号")
    db_update(tid, upstream_id=up)

    deadline = time.time() + 40 * 60
    last = None
    while time.time() < deadline:
        time.sleep(3)
        t = _get_json("/api/family/task/%s" % up)
        last = t
        st = t.get("status")
        log("上游状态 %s · %s %s%%" % (st, t.get("stage") or "", t.get("progress")))
        if st == "failed":
            raise UserError("检索失败：%s" % (t.get("error") or "未给出原因"))
        if st == "cancelled":
            raise UserError("检索已取消")
        if st == "done":
            break
    else:
        raise UserError("检索超时（40 分钟未完成）")

    data = _get_bytes("/api/family/zip/%s" % up, timeout=300)
    _verify_jp_family_publication(country, number, data)
    out = workdir / "out"
    out.mkdir(parents=True, exist_ok=True)
    name = "%s-同族.zip" % tid
    (out / name).write_bytes(data)
    log("产物已取回 %d 字节" % len(data))
    return {
        "files": [{"name": name, "size": len(data)}],
        "tokens_in": 0, "tokens_out": 0, "cost": 0.0,
        "note": "families=%s" % len((last or {}).get("result") or []),
    }


# ------------------------------------------------------------------ OA

OA_SYS = """你是专利审查意见答复的**分析助手**。只做两件事：把特征对比做扎实，把论证要点列清楚。
硬性纪律：
1. 只依据给你的 OA 文本与权利要求文本；**不得引入任何未出现的事实**。
2. 每个论点必须能指回 OA 的段落号或权利要求的项号；指不回去的一律标「待核实」。
3. 新颖性与创造性**分开**判，不得混谈。
4. 不写客套话、不写结论性担保；不确定就写不确定。
5. 只输出 Markdown，结构固定为四节：`## 特征对比`、`## 争议焦点`、`## 论证要点`、`## 待核实`。
   `## 特征对比` 必须是三列表格：`对比文件特征 | 本申请特征 | 结论(相同/不同/部分相同)`。
"""


def _skill_root():
    return Path(CFG.get("skill_server") or "/opt/skill-server")


def _read_doc(p: Path) -> str:
    """复用 skill 侧的 docx/pdf 抽取（同一条实现，不另写一套）。"""
    import sys
    root = _skill_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import family_refs
    return family_refs.read_text(p) or ""


def _md_to_html(md: str, title: str) -> str:
    """极简 Markdown → HTML：标题、表格、列表、粗体、段落。"""
    import html as _h
    out = []
    lines = md.splitlines()
    i = 0
    in_list = False

    def close_list():
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if not s:
            close_list()
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and set(lines[i + 1].strip()) <= set("|-: "):
            close_list()
            head = [c.strip() for c in s.strip("|").split("|")]
            i += 2
            body = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                body.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            out.append("<table><thead><tr>" + "".join("<th>%s</th>" % _h.escape(c) for c in head)
                       + "</tr></thead><tbody>")
            for row in body:
                out.append("<tr>" + "".join("<td>%s</td>" % _h.escape(c) for c in row) + "</tr>")
            out.append("</tbody></table>")
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m:
            close_list()
            lv = min(len(m.group(1)) + 1, 5)
            out.append("<h%d>%s</h%d>" % (lv, _h.escape(m.group(2)), lv))
            i += 1
            continue
        if re.match(r"^[-*]\s+", s):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>%s</li>" % _h.escape(re.sub(r"^[-*]\s+", "", s)))
            i += 1
            continue
        close_list()
        out.append("<p>%s</p>" % _h.escape(s))
        i += 1
    close_list()
    body = "\n".join(out)
    return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<title>%s</title><style>body{max-width:860px;margin:40px auto;padding:0 20px;"
            "font-family:-apple-system,'PingFang SC',system-ui,sans-serif;font-size:14px;"
            "line-height:1.75;color:#2C2C2A}h2{font-size:16px;font-weight:500;margin-top:28px;"
            "border-bottom:1px solid #E3E3DE;padding-bottom:6px}h3{font-size:14px;font-weight:500}"
            "table{border-collapse:collapse;width:100%%;margin:12px 0;font-size:13px}"
            "th,td{border:1px solid #E3E3DE;padding:8px 10px;text-align:left;vertical-align:top}"
            "th{background:#FAFAF7;font-weight:500}ul{padding-left:20px}li{margin:4px 0}"
            "</style></head><body><h2>%s</h2>%s</body></html>"
            % (_h.escape(title), _h.escape(title), body))


def _run_oa_legacy(tid, params, workdir, log):
    import sys
    root = _skill_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import llm

    if not llm.available():
        raise UserError("模型未配置，无法运行 OA 分析")

    oa = workdir / "in" / params["oa_file"]
    claims = workdir / "in" / params["claims_file"]
    oa_text = _read_doc(oa)
    claims_text = _read_doc(claims)
    log("OA 文本 %d 字 / 权利要求 %d 字" % (len(oa_text), len(claims_text)))
    if len(oa_text) < 200:
        raise UserError("OA 通知书抽不出文字（可能是扫描件，需先 OCR）")
    if len(claims_text) < 100:
        raise UserError("权利要求抽不出文字")

    md = workdir / "in" / "claims.md"
    md.write_text(claims_text, encoding="utf-8")
    split = root / "skills" / "patent-office-action" / "scripts" / "split_claims.py"
    if split.exists():
        try:
            import subprocess
            subprocess.run([sys.executable, str(split), str(md), "--outdir", str(workdir / "in")],
                           cwd=str(workdir), capture_output=True, timeout=120,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
            log("权利要求拆分脚本已执行")
        except Exception as e:                              # noqa: BLE001
            log("权利要求拆分失败（不影响分析）：%s" % e)

    user = ("【审查意见通知书】\n%s\n\n【权利要求】\n%s\n\n"
            "请按约定四节输出。特征对比逐项列，不要合并；论证要点每条注明依据位置。"
            % (oa_text[:120000], claims_text[:80000]))
    log("调用模型分析…")
    r = llm.chat([{"role": "system", "content": OA_SYS},
                  {"role": "user", "content": user}], temperature=0.2)
    content = (r.get("content") or "").strip()
    if not content:
        raise UserError("模型未返回内容：%s" % (r.get("finish_reason") or "未知原因"))

    out = workdir / "out"
    out.mkdir(parents=True, exist_ok=True)
    case = params.get("case_no") or tid
    md_name = "%s-oa分析.md" % case
    html_name = "%s-oa分析.html" % case
    (out / md_name).write_text(content, encoding="utf-8")
    (out / html_name).write_text(_md_to_html(content, "%s OA 答复分析" % case), encoding="utf-8")
    log("分析已生成 %d 字" % len(content))

    u = r.get("usage") or {}
    ti = int(u.get("prompt_tokens") or 0)
    to = int(u.get("completion_tokens") or 0)
    return {
        "files": [{"name": html_name, "size": (out / html_name).stat().st_size},
                  {"name": md_name, "size": (out / md_name).stat().st_size}],
        "tokens_in": ti, "tokens_out": to, "cost": _cost(ti, to),
        "note": "model=%s" % r.get("model", ""),
    }


# ------------------------------------------------------------------ 分派

def db_update(tid, **kw):
    import db
    db.task_update(tid, **kw)


def _run_skill(tid,params,workdir,log):
    import skill_runtime
    return skill_runtime.run(tid,params,workdir,CFG,log)

def _run_oa(tid,params,workdir,log):
    _atts=[{'name':params['oa_file'],'file':params['oa_file']},
           {'name':params['claims_file'],'file':params['claims_file']}]
    # 2026-11-25：相关资料（对比文件/审查指南/客户指示）一并交给技能，供其核对与引用；
    # 缺省不影响原有两件材料的流程。
    _refs=list(params.get('refs') or [])
    for _r in _refs:
        _atts.append({'name':_r,'file':_r})
    _req=('分析上传的OA和权利要求。按原技能执行，缺材料或遇到确认节点先暂停。'
          '最后输出特征对比、争议焦点、论证要点、待核实四节。未记载的事实标待核实，不提交答复。')
    if _refs:
        _req+=('\n另附相关资料 %d 份：%s —— 需要时可调用 parse_document / read_file 查阅，'
               '引用其内容时须给出文件名与原文片段，不得凭印象引用。' % (len(_refs), '、'.join(_refs)))
    # 2026-11-27：原先 request 是写死的，用户除了传文件什么都不能提。
    _note=str(params.get('note') or '').strip()
    if _note:
        _req+='\n\n补充说明（用户填写，优先于上面的通用要求）：'+_note[:2000]
    converted={**params,'skill_id':'patent-office-action','request':_req,'attachments':_atts}
    _res=_run_skill(tid,converted,workdir,log)
    # 2026-11-27（用户要求）：OA 任务不自动判定结束。结果出来就停在「待收尾」，
    # 用户点「结束任务」才真正结束；期间可以继续追问。
    if isinstance(_res,dict) and _res.get('status')=='done' and not _res.get('pending'):
        _res['status']='paused'
        _res['pending']={'question':'结果已生成。可以继续追问，或点「结束任务」收尾。','kind':'oa_finished'}
    return _res

DISPATCH = {
    'skill':_run_skill,
    "proofread": _run_proofread,
    "family": _run_family,
    "oa": _run_oa,
    "oasuite": lambda tid, params, workdir, log: __import__('oasuite').run(tid, params, workdir, log, CFG),
}


def run(kind, tid, username, params, workdir, log):
    fn = DISPATCH.get(kind)
    if not fn:
        raise UserError("未知功能：%s" % kind)
    workdir.mkdir(parents=True, exist_ok=True)
    return fn(tid, params, workdir, log)
