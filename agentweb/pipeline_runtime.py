"""固定流水线执行器（host 侧）。

设计边界
--------
* **不改技能源码**：流水线只声明"按什么顺序、用技能的哪个脚本/哪段 SKILL.md"。
* **指令取自技能**：模型阶段（kind=llm）的 system 提示由 SKILL.md 的对应章节**原文**切片，
  不是门户另写一套规则；脚本阶段（kind=script）直接调技能自带 scripts/*.py。
* **中途不打断**：没有 request_input，没有确认；需要用户拍板的都前置到提交表单。
* **可复现**：阶段顺序、参数、输出文件名写死在 pipelines/<skill_id>.json。

流水线定义（pipelines/<skill_id>.json）
--------------------------------------
{
  "skill_id": "patent-family-claim-translation",
  "stages": [
    {"id": "parse", "title": "文档解析", "kind": "builtin", "op": "parse",
     "inputs": ["in/file1.docx"], "output": "out/file1.txt"},
    {"id": "terms", "title": "术语映射", "kind": "script",
     "script": "map_foreign_terms.py",
     "args": ["--parent-cn", "{out}/parent.txt", "--foreign-claims", "{out}/claims.txt",
              "--lang", "JP", "-o", "{out}/term_mapping.csv"]},
    {"id": "translate", "title": "约束翻译", "kind": "llm",
     "skill_section": "### Phase 3", "inputs": ["{out}/claims.txt", "{out}/term_mapping.csv"],
     "output": "out/claims-zh.md"},
    {"id": "check", "title": "新增特征检测", "kind": "script",
     "script": "detect_new_features.py",
     "args": ["--claims-cn", "{out}/claims-zh.md", "--parent-cn", "{out}/parent.txt",
              "-o", "{out}/new_features.csv"]}
  ]
}
"""
import json
import os
import pathlib
import re
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SKILLS = pathlib.Path('/opt/skill-server/skills')
TOOL_TIMEOUT = 1800


def _skill_section(skill_id, prefix):
    """取 SKILL.md 中某个标题下的原文（到下一个同级或更高级标题为止）。"""
    path = SKILLS / skill_id / 'SKILL.md'
    text = path.read_text(encoding='utf-8', errors='replace')
    lines = text.splitlines()
    start = None
    level = 0
    for i, line in enumerate(lines):
        if line.strip().startswith(prefix.strip()):
            start = i
            level = len(line) - len(line.lstrip('#'))
            break
    if start is None:
        raise ValueError('SKILL.md 缺少章节：' + prefix)
    out = [lines[start]]
    for line in lines[start + 1:]:
        m = re.match(r'^(#{1,6})\s', line)
        if m and len(m.group(1)) <= level:
            break
        out.append(line)
    return '\n'.join(out).strip()


def _llm(conf):
    sys.path.insert(0, str(ROOT))
    import llm as llm_mod
    return llm_mod, {'key': conf['key'], 'base': conf['base'], 'model': conf['model']}


def _run_script(skill_id, script, args, work, env):
    path = SKILLS / skill_id / 'scripts' / script
    if not path.is_file():
        raise ValueError('技能脚本缺失：' + script)
    started = time.monotonic()
    done = subprocess.run([sys.executable, '-B', str(path)] + args, cwd=str(path.parent),
                          capture_output=True, text=True, timeout=TOOL_TIMEOUT, env=env)
    return {
        'rc': done.returncode,
        'stdout': done.stdout[-8000:],
        'stderr': done.stderr[-4000:],
        'elapsed': round(time.monotonic() - started, 2),
    }


def load_spec(skill_id):
    path = HERE / 'pipelines' / (skill_id + '.json')
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding='utf-8'))


def run(tid, params, work, cfg, log, llm_cfg):
    """按 pipelines/<skill_id>.json 顺序执行；返回 pipes 需要的 outcome。"""
    import db
    import skill_runtime
    skill_id = params['skill_id']
    spec = load_spec(skill_id)
    if not spec:
        raise ValueError('缺少流水线定义：' + skill_id)
    work = pathlib.Path(work).resolve()
    out = work / 'out'
    out.mkdir(exist_ok=True)
    (work / 'state').mkdir(exist_ok=True)
    tokens_in = tokens_out = cost = 0.0
    stages_done = []
    env = {
        'PATH': '/opt/node20/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': str(work),
        'TMPDIR': str(out), 'PYTHONDONTWRITEBYTECODE': '1',
        'PATSNAP_API_KEY': os.environ.get('PATSNAP_API_KEY', ''),
        'PLAYWRIGHT_BROWSERS_PATH': '/opt/skill-server/ms-playwright',
        'NODE_PATH': '/opt/skill-server/node-deps/node_modules',
    }
    if not env['PATSNAP_API_KEY']:
        try:
            env['PATSNAP_API_KEY'] = json.loads(pathlib.Path(
                '/opt/skill-server/skills/patsnap-search/config.json').read_text())['api_key']
        except Exception:
            pass

    def fmt(value):
        return str(value).format(work=work, out=out, in_=work / 'in', tid=tid)

    for index, stage in enumerate(spec['stages'], 1):
        title = stage.get('title') or stage.get('id') or ('阶段%d' % index)
        log('流水线 %d/%d：%s' % (index, len(spec['stages']), title))
        kind = stage.get('kind')
        if kind == 'builtin' and stage.get('op') == 'parse':
            for slot in stage.get('inputs', []):
                found = sorted((work / 'in').glob(slot + '.*'))
                if not found:
                    if stage.get('skip_if_missing'):
                        stages_done.append({'stage': title, 'skipped': slot})
                        continue
                    raise ValueError('缺少输入文件：' + slot)
                text = read_doc(found[0])
                target = out / (slot + '.txt')
                target.write_text(text, encoding='utf-8')
                stages_done.append({'stage': title, 'file': str(target.relative_to(work)),
                                    'chars': len(text)})
        elif kind == 'script':
            args = [fmt(a) for a in stage.get('args', [])]
            if stage.get('skip_if_missing') and any(
                    a.startswith('{out}') and not pathlib.Path(fmt(a)).exists()
                    for a in stage.get('args', []) if a.endswith(('.txt', '.md', '.csv'))):
                stages_done.append({'stage': title, 'skipped': 'missing input'})
                log('阶段跳过（输入缺失）：' + title)
                continue
            result = _run_script(skill_id, stage['script'], args, work, env)
            stages_done.append({'stage': title, **result})
            if result['rc'] != 0:
                log('阶段失败：%s (rc=%s)' % (title, result['rc']))
        elif kind == 'llm':
            section = stage.get('skill_section')
            system = _skill_section(skill_id, section) if section else ''
            parts = []
            for rel in stage.get('inputs', []):
                p = pathlib.Path(fmt(rel))
                if p.is_file():
                    parts.append('## 输入：%s\n\n%s' % (p.name, p.read_text(encoding='utf-8', errors='replace')[:120000]))
            prompt = (stage.get('instruction') or '按上述 SKILL.md 章节的规则完成本阶段。') + '\n\n' + '\n\n'.join(parts)
            llm_mod, conf = _llm(llm_cfg)
            reply = llm_mod.chat([{'role': 'system', 'content': system},
                                  {'role': 'user', 'content': prompt}],
                                 model=conf['model'], key=conf['key'], base=conf['base'],
                                 max_tokens=32000)
            text = reply.get('content') or ''
            usage = reply.get('usage') or {}
            tokens_in += int(usage.get('prompt_tokens') or 0)
            tokens_out += int(usage.get('completion_tokens') or 0)
            target = pathlib.Path(fmt(stage['output']))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8')
            stages_done.append({'stage': title, 'file': str(target.relative_to(work)), 'chars': len(text)})
        else:
            raise ValueError('未知阶段类型：' + str(kind))
        budget_path = work / 'state' / 'pipeline.json'
        budget_path.write_text(json.dumps({'tid': tid, 'skill_id': skill_id,
                                           'stages': stages_done}, ensure_ascii=False, indent=2), encoding='utf-8')

    files = [{'name': p.name, 'size': p.stat().st_size} for p in sorted(out.iterdir())
             if p.is_file() and p.stat().st_size <= 25 * 1024 * 1024]
    return {'status': 'done', 'files': files, 'stages': stages_done,
            'tokens_in': int(tokens_in), 'tokens_out': int(tokens_out), 'cost': cost,
            'note': 'pipeline:%s; stages=%d' % (skill_id, len(spec['stages']))}


def read_doc(path):
    path = pathlib.Path(path)
    suffix = path.suffix.lower()
    if suffix in ('.txt', '.md'):
        return path.read_text(encoding='utf-8', errors='replace')
    if suffix == '.docx':
        import zipfile
        import xml.etree.ElementTree as ET
        with zipfile.ZipFile(path) as z:
            xml = z.read('word/document.xml')
        root = ET.fromstring(xml)
        ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
        paras = []
        for p in root.iter(ns + 'p'):
            text = ''.join(node.text or '' for node in p.iter(ns + 't'))
            if text.strip():
                paras.append(text)
        return '\n\n'.join(paras)
    if suffix == '.pdf':
        import json as _json
        done = subprocess.run([sys.executable, '-B', str(HERE / 'skillflow_parse.py'),
                               '--work', str(path.parent.parent), '--file', 'in/' + path.name,
                               '--out', 'out/' + path.stem + '-parsed.json'],
                              capture_output=True, text=True, timeout=300)
        parsed = path.parent.parent / 'out' / (path.stem + '-parsed.json')
        if parsed.is_file():
            obj = _json.loads(parsed.read_text(encoding='utf-8'))
            return '\n\n'.join(seg['text'] for seg in obj['segments'])
        raise ValueError('PDF 解析失败：' + done.stdout[-400:] + done.stderr[-400:])
    raise ValueError('不支持的文档类型：' + suffix)
