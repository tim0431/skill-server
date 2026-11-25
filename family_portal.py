"""Portal-only two-stage family analysis. Upstream dry run never retrieves documents."""
import hashlib
import io
import json
import re
import zipfile

DOWNLOAD = ('JP', 'US', 'EP')
REGIONS = {'CN':'中国','JP':'日本','US':'美国','EP':'欧洲','WO':'国际申请','KR':'韩国','AU':'澳大利亚','CA':'加拿大','IN':'印度','NZ':'新西兰','TW':'中国台湾','HK':'中国香港','MO':'中国澳门','IL':'以色列','DE':'德国','GB':'英国','FR':'法国','RU':'俄罗斯','BR':'巴西','SG':'新加坡','MX':'墨西哥','IT':'意大利','ES':'西班牙','AT':'奥地利','CH':'瑞士','SE':'瑞典','NL':'荷兰','DK':'丹麦','FI':'芬兰','NO':'挪威','BE':'比利时','PL':'波兰','PT':'葡萄牙','EA':'欧亚专利','AP':'非洲地区知识产权组织','ZA':'南非'}
CATEGORIES = {'office':'审查意见','response':'意见陈述／答复','amendment':'补正／修改文件','other':'其他审查文件'}
ZIP_LIMIT=60*1024*1024

# J-PlatPat 返回的维护/停服公告；出现这些标记时上游不是“查无此号”，而是服务不可用。
SERVICE_DOWN = (
    'サービスを停止しております',
    'service is currently suspended',
    'メンテナンス情報',
    'temporarily unavailable',
)


def upstream_state(text):
    """区分上游页面：维护中 / 正常（有无结果由 rows 判断）。"""
    if not isinstance(text,str):return 'unknown'
    probe=text[:6000]
    if any(k in probe for k in SERVICE_DOWN):return 'maintenance'
    return 'ok'



def identifier(value):
    if not isinstance(value,str):return ''
    return re.sub(r'[\s.,/\-]','',value.upper())


def field(value,limit=150):
    return ''.join(c for c in value[:limit] if c >= ' ' and c != '\x7f').strip() if isinstance(value,str) else ''


def symbols(row):
    return {identifier(x) for x in [row['app_no'],row['pub_no'],row['reg_no'],*row['other_publications']] if x}


def _public_symbols(row):
    return {identifier(x) for x in [row['pub_no'],row['reg_no'],*row['other_publications']] if x}


def shape(result, country, number, *, query):
    if not isinstance(result,dict):raise ValueError('上游未返回同族数据')
    table=result.get('familiesTable') or {}
    raw=table.get('rows') if isinstance(table,dict) else None
    if not isinstance(raw,list) or not raw or len(raw)>1200:raise ValueError('没有可核验的同族清单，未生成小结或文书')
    rows=[];keys=set()
    for item in raw:
        if not isinstance(item,dict):raise ValueError('同族清单结构异常')
        cc=field(item.get('cc'),8).upper()
        if not re.fullmatch('[A-Z]{2}',cc):continue
        row={k:field(item.get(k),100) for k in ('app_no','app_date','pub_no','reg_no')}
        extra=item.get('extra_pubs',[])
        if isinstance(extra,str):
            try:extra=json.loads(extra) if len(extra)<=8192 else []
            except ValueError:extra=[]
        row['other_publications']=list(dict.fromkeys(field(x,100) for x in extra[:25] if field(x,100))) if isinstance(extra,list) else []
        key=(cc,*[identifier(row[k]) for k in ('app_no','pub_no','reg_no')])
        if not any(key[1:]) or key in keys:continue
        keys.add(key);rows.append({'code':cc,'region':REGIONS.get(cc,'其他地区（'+cc+'）'),**row})
    if not rows:raise ValueError('同族清单缺少有效书目号码')
    expect=identifier(number)
    if expect and expect[0].isdigit():expect=country+expect
    if re.fullmatch(r'[A-Z]{2}\d{6,}[A-Z]\d{0,2}',expect):
        relevant=set.union(set(),*(_public_symbols(r) for r in rows if r['code']==country))
        forms={expect}
        if country=='JP' and re.fullmatch(r'JP\d{10}A1?',expect):
            core=expect[:13];forms.update((core,core+'1'))
        if not (forms & relevant):raise ValueError('同族结果与提交的公开号不一致或无法核验')
    files=result.get('files',[]); stats=result.get('stats') or {}
    if query and (not isinstance(files,list) or not isinstance(stats,dict) or stats.get('downloaded') not in (0,None) or result.get('downloadedFiles') or any(isinstance(f,dict) and (f.get('kind')=='pdf' or field(f.get('name')).lower().endswith(('.pdf','.zip','.html'))) for f in files)):
        raise ValueError('仅查询请求返回了文书，停止交付')
    doc_source=result.get('documentsByFamily') or {}
    timeline={}; totals={}; wanted=result.get('wantedByFamily') or {}; codes=list(dict.fromkeys(r['code'] for r in rows)); truncated=False
    for cc in codes:
        raw_docs=doc_source.get(cc,[]) if isinstance(doc_source,dict) else []
        if not isinstance(raw_docs,list):continue
        docs=[]
        for d in raw_docs[:200]:
            if not isinstance(d,dict):continue
            name=field(d.get('name'),160);cat=field(d.get('cat'),32)
            docs.append({'date':field(d.get('date'),32),'category':CATEGORIES.get(cat,'其他文书'),'original_name':name,'eligible':d.get('wanted') is True})
        if docs:timeline[cc]=docs
        if len(raw_docs)>200:truncated=True
        count=wanted.get(cc,0) if isinstance(wanted,dict) else 0
        if cc in DOWNLOAD and type(count) is int and count>0:totals[cc]=min(count,10000)
    return {'members':rows,'documents':timeline,'eligible':totals,'truncated':truncated,
            'summaries':summaries(rows,timeline,docs_known=True),'summary_note':''}


# 技能 SKILL.md「同族状态日语小结（必须输出）」是唯一的判定与措辞来源。
# 中/英/德只做该日语小结的逐句对照，不新增任何事实或判定。
SUMMARY_COUNTRIES = ('JP', 'US', 'EP')
SUMMARY_LANGS = ('ja', 'zh', 'en', 'de')
SUMMARY_LABEL = {
    'ja': {'JP': '本願の対応日本出願', 'US': '本願の対応米国出願', 'EP': '本願の対応欧州出願'},
    'zh': {'JP': '本申请对应的日本申请', 'US': '本申请对应的美国申请', 'EP': '本申请对应的欧洲申请'},
    'en': {'JP': 'The corresponding Japanese application', 'US': 'The corresponding US application',
           'EP': 'The corresponding European application'},
    'de': {'JP': 'Die entsprechende japanische Anmeldung', 'US': 'Die entsprechende US-Anmeldung',
           'EP': 'Die entsprechende europäische Anmeldung'},
}
SUMMARY_LINE = {
    'ja': '{label}（{num}）は、{status}',
    'zh': '{label}（{num}）：{status}',
    'en': '{label} ({num}): {status}',
    'de': '{label} ({num}): {status}',
}
SUMMARY_STATUS = {
    'granted_date': {
        'ja': '既に特許査定（{date}）により登録されています（{reg}）。',
        'zh': '已通过特许查定（{date}）并完成注册（{reg}）。',
        'en': 'Granted (decision to grant dated {date}) and registered ({reg}).',
        'de': 'Erteilt (Erteilungsentscheidung vom {date}) und eingetragen ({reg}).',
    },
    'granted': {
        'ja': '既に登録されています（{reg}）。',
        'zh': '已完成注册（{reg}）。',
        'en': 'Already registered ({reg}).',
        'de': 'Bereits eingetragen ({reg}).',
    },
    'rejected': {
        'ja': '拒絶査定されています。',
        'zh': '已被拒絶査定（驳回决定）。',
        'en': 'A decision of rejection has been issued.',
        'de': 'Es erging eine Zurückweisungsentscheidung.',
    },
    'unknown': {
        'ja': '状態は未判定です（最終処分データ未取得）。',
        'zh': '状态未判定（未取得最终处分数据）。',
        'en': 'Status undetermined (no final-disposition data available).',
        'de': 'Status nicht bestimmt (keine Daten zur endgültigen Entscheidung).',
    },
    'pending_oa': {
        'ja': '現在審査中です（{date}に拒絶理由通知書あり）。',
        'zh': '现处于审查中（{date} 有拒絶理由通知书）。',
        'en': 'Currently under examination (office action dated {date}).',
        'de': 'Derzeit in Prüfung (Prüfungsbescheid vom {date}).',
    },
    'pending': {
        'ja': '現在審査中です。',
        'zh': '现处于审查中。',
        'en': 'Currently under examination.',
        'de': 'Derzeit in Prüfung.',
    },
}
_FW = str.maketrans('0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz()',
                    '０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ（）')
_GRANT = re.compile(r'特許査定|登録査定|Decision to grant|Notice of allowance|Decision of grant', re.I)
_FINAL = re.compile(r'拒絶査定|Decision of rejection|Final Rejection', re.I)
_OA = re.compile(r'拒絶理由|Non-Final|Office Action|審査意見|Examination opinion|Communication from the Examining', re.I)


def _num(value, lang):
    """技能要求日语小结用全角且无符号；其他语言保持无符号的常规表记。"""
    text = identifier(value) if isinstance(value, str) else ''
    return text.translate(_FW) if lang == 'ja' else text


def _dates(docs, pattern):
    return sorted(d['date'] for d in docs if pattern.search(d.get('original_name') or '') and d.get('date'))


def _status(member, docs, docs_known):
    """按技能规定的顺序判定：最终处分优先，其次关键文件日期，不作仅凭阶段标记的推断。"""
    reg = identifier(member.get('reg_no') or '')
    reg = '' if reg in ('', '－', '—') else reg
    grants, finals, oa = _dates(docs, _GRANT), _dates(docs, _FINAL), _dates(docs, _OA)
    if reg:
        return ('granted_date', {'date': grants[-1], 'reg': reg}) if grants else ('granted', {'reg': reg})
    if finals:
        return 'rejected', {}
    if not docs_known:
        return 'unknown', {}
    if oa:
        return 'pending_oa', {'date': oa[-1]}
    return 'pending', {}


def summaries(rows, timeline, docs_known=True):
    """日语按技能模板；中/英/德是该模板的逐句对照，行数与号码完全一致。"""
    entries = []
    for code in SUMMARY_COUNTRIES:
        member = next((r for r in rows if r['code'] == code), None)
        if not member or not member.get('pub_no'):
            continue
        docs = (timeline.get(code) or []) if docs_known else []
        entries.append((code, member, *_status(member, docs, docs_known)))
    out = {}
    for lang in SUMMARY_LANGS:
        lines = []
        for code, member, key, args in entries:
            status = SUMMARY_STATUS[key][lang].format(**{k: (_num(v, lang) if k == 'reg' else v)
                                                         for k, v in args.items()})
            lines.append(SUMMARY_LINE[lang].format(label=SUMMARY_LABEL[lang][code],
                                                   num=_num(member['pub_no'], lang), status=status))
        out[lang] = '\n'.join(lines)
    return out


def requested_regions(body, analysis):
    if not isinstance(body,dict) or set(body)!={'regions','confirm'} or body.get('confirm') is not True:
        raise ValueError('请先选择地区并确认下载；可能产生查询或下载费用')
    regions=body['regions']
    if not isinstance(regions,list) or not 1<=len(regions)<=3 or not all(isinstance(x,str) and x in DOWNLOAD and x in analysis['eligible'] for x in regions) or len(set(regions))!=len(regions):
        raise ValueError('请选择清单中可下载的地区')
    return [x for x in DOWNLOAD if x in regions]


def download_id(parent,regions):
    return hashlib.sha256(('family-download-v1:'+parent+':'+','.join(regions)).encode()).hexdigest()[:16]


def verify_download(parent,current,regions,raw):
    for cc in regions:
        expected=set.union(set(),*(symbols(r) for r in parent['members'] if r['code']==cc))
        returned=[symbols(r) for r in current['members'] if r['code']==cc]
        if not expected or not returned or not all(r & expected for r in returned):
            raise ValueError('下载结果与已确认的同族清单不一致，未交付')
    good=set(); names=set(); prepared=io.BytesIO()
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive, zipfile.ZipFile(prepared,'w',compression=zipfile.ZIP_DEFLATED) as deliver:
            entries=archive.infolist()
            if len(entries)>360 or sum(f.file_size for f in entries)>ZIP_LIMIT:raise ValueError('归档超过安全限制')
            for f in entries:
                name=f.filename.rsplit('/',1)[-1]
                if f.is_dir() or not name.lower().endswith(('.pdf','_viewer.html')):continue
                m=re.match(r'^([A-Z]{2})_',name)
                if not m or m[1] not in regions:raise ValueError('归档包含未确认地区的文书，未交付')
                if not name.lower().endswith('.pdf'):continue  # Do not redistribute HTML viewers or auxiliary logs.
                if name in names or len(name)>160 or '\\' in name or ':' in name or any(ord(x)<32 for x in name):
                    raise ValueError('归档的文书文件名无效')
                blob=archive.read(f)
                if not blob.startswith(b'%PDF-'):raise ValueError('归档含无效的 PDF 文书')
                deliver.writestr(name,blob);names.add(name);good.add(m[1])
    except (zipfile.BadZipFile,OSError,RuntimeError) as exc:raise ValueError('归档无法核验，未交付') from exc
    if not good:raise ValueError('所选地区没有成功获取 PDF 文书，未生成下载包')
    return prepared.getvalue(),[cc for cc in regions if cc not in good]
