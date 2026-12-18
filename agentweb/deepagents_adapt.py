"""Read-time frontmatter adapter. Original SKILL.md body stays byte-for-byte.
No source files are changed; metadata comes from source text and enabled catalog.
"""
import pathlib
import re
import yaml

def normalized_skill(content, directory):
    if not content.startswith('---\n'): return content
    end = content.find('\n---',4)
    if end < 0: return content
    header = content[4:end]
    body = content[end+4:]
    try:
        old = yaml.safe_load(header)
        if not isinstance(old,dict): old = {}
    except yaml.YAMLError:
        old = {}
        # Preserve long single-line malformed descriptions as plain strings.
        m = re.search(r'^description:\s*(.*(?:\n[ \t]+.*)*)',header,re.M)
        if m: old['description'] = m.group(1).strip()
    description = str(old.get('description') or '原始skill '+directory+'；详情请读取SKILL.md正文。')
    metadata = {'name':directory,'description':description[:1024]}
    for k in ('version','license','author'):
        if k in old: metadata[k] = str(old[k])
    fixed = '---\n'+yaml.safe_dump(metadata,allow_unicode=True,sort_keys=False)+'---'+body
    assert fixed.split('\n---',1)[1] == content.split('\n---',1)[1]
    return fixed
