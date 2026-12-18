"""门户启动自检。

fatal：环境串用（目录或端口指到另一个环境），直接拒绝启动。
warn：关键开关或能力被旧文件覆盖；写 access.log，并在管理页概览标红。
环境专属项（env/port/work_root/upstream/skills_dir）放在 config.local.json，
不随 config.json 复制；启动时覆盖 config.json 里的同名项。
"""
import json
from pathlib import Path

LOCAL_NAME = "config.local.json"
PROD_PORT, PROD_UPSTREAM_PORT = 52742, 52741


def _load(p):
    try:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def apply_local(here, cfg):
    p = Path(here) / LOCAL_NAME
    if not p.exists():
        return {}
    local = _load(p)
    if local is None:
        raise SystemExit("%s 不是合法的 JSON 对象" % p)
    cfg.update(local)
    return local


def _port(url):
    try:
        return int(str(url).rsplit(":", 1)[1].split("/")[0])
    except (IndexError, ValueError):
        return None


def _effective(env_dir):
    cfg = _load(Path(env_dir) / "config.json")
    if cfg is None:
        return None
    cfg.update(_load(Path(env_dir) / LOCAL_NAME) or {})
    return cfg


def fatal(here, cfg):
    here = Path(here)
    errs = []
    wr = Path(str(cfg.get("work_root") or "")).resolve()
    if wr != (here / "work").resolve():
        errs.append("work_root=%s 不是本环境目录 %s" % (wr, here / "work"))
    env, port, up = cfg.get("env"), int(cfg.get("port") or 0), _port(cfg.get("upstream"))
    if env == "test" and (port == PROD_PORT or up == PROD_UPSTREAM_PORT):
        errs.append("测试环境指向生产端口（port=%s upstream=%s）" % (port, cfg.get("upstream")))
    if env == "prod" and (port != PROD_PORT or up != PROD_UPSTREAM_PORT):
        errs.append("生产环境端口异常（port=%s upstream=%s）" % (port, cfg.get("upstream")))
    return errs


def _has(path, needle):
    try:
        return needle in Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def warnings(here, cfg):
    here = Path(here)
    w = []
    if not (here / LOCAL_NAME).exists():
        w.append("缺少 %s，端口和目录跟着 config.json 走，复制配置时容易串环境" % LOCAL_NAME)
    backend = str(cfg.get("proofread_backend") or "sdk")
    if backend != "sdk":
        w.append("首页译文校对没有走校对 skill（proofread_backend=%s）" % backend)
    worker = here / "skill_worker.py"
    if not (_has(worker, "mineru-flash") and _has(worker, "rapid_cli")):
        w.append("skill_worker.py 缺少扫描 PDF / 附图 OCR，可能被旧版本覆盖")
    if _has(here / "server.py", "扫描OCR暂未接入"):
        w.append("server.py 仍有「扫描OCR暂未接入」，图片上传可能被旧版本覆盖")
    sd = cfg.get("skills_dir")
    if sd:
        fs = sorted(f for f in Path(sd).rglob("patsnap_fallback.py") if ".backups" not in f.parts)
        if not fs:
            w.append("技能目录 %s 里找不到智慧芽兜底脚本" % sd)
        elif not all(_has(f, "PATSNAP_CONFIG") for f in fs):
            w.append("智慧芽兜底脚本不读门户注入的凭据，可能被旧版本覆盖")
    other = here.parent / ("agentweb-test" if here.name == "agentweb" else "agentweb")
    oc = _effective(other)
    if oc and oc.get("work_root"):
        if Path(str(oc["work_root"])).resolve() == (here / "work").resolve():
            w.append("另一个环境（%s）的 work_root 指向本环境目录" % other.name)
    return w


def run(here, cfg, log):
    errs = fatal(here, cfg)
    for e in errs:
        log("SELFCHECK-FATAL " + e)
    if errs:
        raise SystemExit("启动自检失败：" + "；".join(errs))
    w = warnings(here, cfg)
    for x in w:
        log("SELFCHECK-WARN " + x)
    if not w:
        log("SELFCHECK-OK")
    return w
