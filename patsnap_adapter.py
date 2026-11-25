"""宿主适配器：让技能自带脚本走门户受控智慧芽通道。

设计边界
--------
* **不改技能源码**。技能目录只读，脚本、SKILL.md 一律不动。
* **只替换网络层**：装载技能自己的 `patsnap_common` 模块，仅把 `api_request`
  指向受控通道；`search` / `semantic_search` / `bibliography_batch` / `family` /
  `legal_status` 与 `norm_date` / `extract_dates` / `compose_pn` / `normalize_pubno`
  全部沿用技能源码——模块内的函数在调用时才查全局，替换 `api_request` 即生效，
  不会出现第二份实现。
* **密钥不进子进程**：子进程拿到的只是一个已连接的 socket fd，真正的 API 密钥
  在门户父进程的 broker 里，由 broker 统一鉴权、记账、限次。

调用方式（由 skill_worker 在子进程里注入环境变量）
--------------------------------------------------
    PATSNAP_HOST       本目录
    PATSNAP_COMMON     技能 scripts/patsnap_common.py 的绝对路径
    PATSNAP_SCRIPT     要运行的技能脚本绝对路径
    PATSNAP_ARGS       脚本参数 JSON 数组
    PATSNAP_WORK       任务工作目录
    PATSNAP_SCRIPT_FD  与 broker 的 socket fd
"""
import importlib.util
import json
import os
import pathlib
import socket
import sys
import time

_ERR = RuntimeError
_SOCK = None
_MODULE = None
_WORK = pathlib.Path(os.environ.get('PATSNAP_WORK', '.'))
_FD = int(os.environ.get('PATSNAP_SCRIPT_FD', '0') or 0)

# 技能脚本会用到的路径 → 受控操作名。未列出的路径一律拒绝，不做隐式透传。
_PATHS = {
    'search/patent/query-search-patent/v2': 'search',
    'search/patent/semantic-search-patent/v2': 'semantic',
    'basic-patent-data/bibliography': 'bibliography',
    'basic-patent-data/simple-bibliography': 'simple_bibliography',
    'basic-patent-data/patent-family': 'family',
    'basic-patent-data/legal-status': 'legal_status',
}
_SEARCH_KEYS = ('query_text', 'offset', 'limit', 'stemming', 'collapse_type')
_SEMANTIC_KEYS = ('text', 'offset', 'limit', 'pbd_to', 'pbd_from', 'apd_from', 'apd_to')


def _send(obj):
    raw = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
    if not 1 <= len(raw) <= 65536:
        raise ValueError('请求过大')
    _SOCK.sendall(len(raw).to_bytes(4, 'big') + raw)


def _recv():
    def exact(n):
        parts = []
        while n > 0:
            b = _SOCK.recv(n)
            if not b:
                raise EOFError()
            parts.append(b)
            n -= len(b)
        return b''.join(parts)
    n = int.from_bytes(exact(4), 'big')
    if not 1 <= n <= 65536:
        raise ValueError('响应过大')
    obj = json.loads(exact(n))
    if not isinstance(obj, dict):
        raise ValueError('响应无效')
    return obj


def _call(operation, params):
    """发一次受控请求，返回供应商 data（broker 落盘的大响应从文件读回）。"""
    _send({'script': True, 'request': {'operation': operation, 'params': params}})
    res = _recv()
    if not res.get('ok'):
        raise _ERR(res.get('error') or '智慧芽调用失败')
    rel = res.get('file')
    if not rel:
        return res.get('data')
    payload = json.loads((_WORK / rel).read_text(encoding='utf-8'))
    data = payload.get('data') if isinstance(payload, dict) else payload
    if _MODULE is not None:
        # 技能脚本用模块级 _call_count / _last_call_ts 做审计与限速，
        # 网络层被替换后必须由我们回写，否则审计里的 queries_sent 恒为 0。
        _MODULE._call_count = getattr(_MODULE, '_call_count', 0) + 1
        _MODULE._last_call_ts = time.time()
        _MODULE._consecutive_failures = 0
    return data


def _api_request(method, path, **kwargs):
    """替换技能模块里的同名函数；签名与技能保持一致（method, path, **kwargs）。"""
    key = str(path).lstrip('/')
    operation = _PATHS.get(key)
    if operation is None:
        raise _ERR('该接口未接入受控通道：' + key)
    body = kwargs.get('json') or {}
    query = kwargs.get('params') or {}
    if operation == 'search':
        params = {k: body[k] for k in body if k in _SEARCH_KEYS}
    elif operation == 'semantic':
        params = {k: body[k] for k in body if k in _SEMANTIC_KEYS}
    else:
        pn = query.get('patent_number') or body.get('patent_number')
        if operation in ('bibliography', 'simple_bibliography'):
            # 技能侧按逗号批量传；受控通道一次一个公开号，逐条取后合并。
            numbers = [x.strip() for x in str(pn or '').split(',') if x.strip()]
            if not numbers:
                raise _ERR('缺少公开号')
            merged = []
            for number in numbers:
                got = _call(operation, {'patent_number': number})
                if isinstance(got, list):
                    merged.extend(got)
                elif got:
                    merged.append(got)
            return merged
        params = {'patent_number': pn}
    return _call(operation, params)


def install():
    """装载技能模块并只替换其网络层；返回被替换后的模块。"""
    global _SOCK, _ERR, _MODULE
    if _FD <= 0:
        raise RuntimeError('未提供受控智慧芽通道')
    origin = os.environ.get('PATSNAP_COMMON')
    if not origin or not pathlib.Path(origin).is_file():
        raise RuntimeError('找不到技能 patsnap_common')
    _SOCK = socket.socket(fileno=os.dup(_FD))
    _SOCK.settimeout(300)
    spec = importlib.util.spec_from_file_location('patsnap_common', origin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _ERR = getattr(module, 'ApiError', RuntimeError)
    module.api_request = _api_request
    sys.modules['patsnap_common'] = module
    _MODULE = module
    return module


def main():
    """以 runpy 运行技能脚本，argv 由 PATSNAP_ARGS 提供。"""
    install()
    target = os.environ['PATSNAP_SCRIPT']
    sys.argv = [target] + json.loads(os.environ.get('PATSNAP_ARGS') or '[]')
    import runpy
    runpy.run_path(target, run_name='__main__')


if __name__ == '__main__':
    main()
