"""Confirmed PatSnap fallback for a family analysis task.

New tasks use one confirmation for a fixed batch: one grant authorizes P014
family lookup and P012 bibliography lookup, each executed exactly once. Tasks
paused before this upgrade (two single-use stages) remain resumable through the
legacy path below. The skill source and 52741 are never touched.

State lives in task params:
  _patsnap_stage     'confirm' | 'ask_family' | 'ask_biblio' | 'done'
  _patsnap_requests  batch requests awaiting execution (new tasks)
  _patsnap_request   one request awaiting execution (legacy tasks)
  _patsnap_family_file / _patsnap_biblio_file  result artifacts (out/...)
  skill_id           fixed to family_patsnap.AUTH_SID for validate_resume
"""
import sys
sys.dont_write_bytecode = True
import json
from pathlib import Path

import db
import patsnap_api as api
import patsnap_broker as broker
import skill_runtime
import family_patsnap as fp

OUTCOME_NAME = "state/outcome.json"


def _read_artifact(work, rel):
    """Read a broker artifact from a fixed, validated relative path."""
    if not isinstance(rel, str) or not rel.startswith("out/patsnap-") or not rel.endswith(".json"):
        raise ValueError("智慧芽结果文件标识无效")
    p = Path(work) / rel
    try:
        p.resolve().relative_to(Path(work).resolve())
    except ValueError:
        raise ValueError("智慧芽结果路径越界")
    try:
        raw = p.read_bytes()
    except OSError:
        raise ValueError("智慧芽结果文件不存在")
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("智慧芽结果文件过大")
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise ValueError("智慧芽结果文件无法解析")


def _write_outcome(work, outcome):
    p = Path(work) / OUTCOME_NAME
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(outcome, ensure_ascii=False))
    return p


def _ensure_outdir(work):
    # pending_digest hashes the out directory; it must exist before hashing.
    outdir = Path(work) / "out"
    if not outdir.exists():
        outdir.mkdir()


def _publish_pending(tid, params, work, username, pending, log, log_msg):
    """Bind a durable confirmation and persist the paused outcome."""
    _ensure_outdir(work)
    digest = skill_runtime.pending_digest(
        {"interrupt_id": pending["interrupt_id"], "question": pending["question"]}, Path(work))
    pending["digest"] = digest
    broker.bind_digest(tid, digest)
    db.task_update(tid, params=json.dumps(params, ensure_ascii=False))
    outcome = {
        "status": "paused", "pending": pending,
        "note": "family-patsnap-fallback", "files": [], "tokens_in": 0, "tokens_out": 0, "cost": 0,
    }
    _write_outcome(work, outcome)
    log(log_msg)
    return outcome


def _pause_batch(tid, params, work, username, requests, log):
    """One confirmation authorizes both P014 and P012, each executed once."""
    pending = {
        "interrupt_id": "patsnap-family-confirm-v1",
        "kind": "patsnap_api",
        "api_requests": list(requests),
    }
    pending = broker.register_pending(tid, fp.AUTH_SID, username, pending)
    pending["question"] += (
        " 本次为同族维护兜底查询；确认一次后将连续执行 P014 同族与 P012 著录两项计费调用，"
        "每项各一次，不下载文书。如不需要，请取消任务。"
    )
    params["_patsnap_stage"] = "confirm"
    params["_patsnap_requests"] = list(pending["api_requests"])
    params.pop("_patsnap_request", None)
    params.pop("_patsnap_biblio_request", None)
    params["skill_id"] = fp.AUTH_SID
    return _publish_pending(
        tid, params, work, username, pending, log,
        "等待用户一次确认智慧芽同族与著录两项计费调用")


def _pause_single(tid, params, work, username, stage, request, log):
    """Legacy path for tasks already paused at the old two-stage checkpoint."""
    pending = {
        "interrupt_id": "patsnap-family-" + stage + "-v1",
        "question": api.question(request)
        + " 本次为同族维护兜底查询；确认后执行此一项调用，随后可能还需确认另一项调用。回复“确认调用”后执行；如不需要，请取消任务。",
        "kind": "patsnap_api",
        "api_request": request,
    }
    pending = broker.register_pending(tid, fp.AUTH_SID, username, pending)
    params["_patsnap_stage"] = stage
    params["_patsnap_request"] = request
    params["skill_id"] = fp.AUTH_SID
    return _publish_pending(
        tid, params, work, username, pending, log,
        "等待用户确认智慧芽" + ("同族" if stage == "ask_family" else "著录") + "计费调用")


def _execute_requests(tid, params, work, username, requests, log):
    """Execute previously confirmed requests in one broker session."""
    approval = params.get("_patsnap_approval")
    if not isinstance(approval, dict) or not approval.get("grant"):
        raise ValueError("缺少本次智慧芽确认授权，请重新确认")
    if not isinstance(requests, list) or not requests:
        raise ValueError("待执行的智慧芽请求无效")

    def canceled():
        row = db.task_get(tid)
        return (not row) or row["status"] == "canceled" or (Path(work) / "state/cancel").exists()

    entry = broker.Broker(tid, params, work, username, canceled)
    files = []
    entry.start()
    try:
        for request in requests:
            response = entry.call({"request": request})
            if not isinstance(response, dict) or not response.get("file"):
                raise ValueError("智慧芽调用未返回可核验结果")
            files.append(response["file"])
        usage = entry.usage()
    finally:
        entry.close()
    return files, usage


def _complete(tid, params, work, family_file, biblio_file, usage, log):
    family_payload = _read_artifact(work, family_file)
    biblio_payload = _read_artifact(work, biblio_file)
    view = fp.shape(family_payload, biblio_payload, params.get("country", ""), params.get("number", ""))
    params["_patsnap_stage"] = "done"
    db.task_update(tid, params=json.dumps(params, ensure_ascii=False))
    outcome = {
        "status": "done", "family_analysis": view, "note": "family-patsnap-fallback",
        "files": [], "tokens_in": 0, "tokens_out": 0, "cost": 0,
        "api_usage": usage,
    }
    _write_outcome(work, outcome)
    log("智慧芽 P014/P012 同源互核通过，未下载文书")
    return outcome


def run(tid, params, work, log):
    """Drive the fallback state machine. Returns an outcome dict."""
    work = Path(work).resolve()
    row = db.task_get(tid)
    if not row or row["kind"] != "family":
        raise ValueError("同族兜底任务不存在")
    username = row["username"]
    stage = params.get("_patsnap_stage")

    # Fresh fallback: both requests are built from the exact confirmed number.
    # 用户已明确要求智慧芽计费调用不再询问，直接执行；授权仍是一次性、按清单逐项。
    if not stage:
        fam_req, bib_req = fp.requests_for(params.get("country", ""), params.get("number", ""))
        requests = [fam_req, bib_req]
        params["_patsnap_approval"] = broker.auto_approve_batch(
            tid, fp.AUTH_SID, username, requests, "patsnap-family-auto-v1")
        params["_patsnap_stage"] = "confirm"
        params["_patsnap_requests"] = list(requests)
        params["skill_id"] = fp.AUTH_SID
        db.task_update(tid, params=json.dumps(params, ensure_ascii=False))
        log("J-PlatPat 维护兜底：直接执行智慧芽 P014 同族与 P012 著录两项计费调用")
        files, usage = _execute_requests(tid, params, work, username, requests, log)
        return _complete(tid, params, work, files[0], files[1], usage, log)

    if stage == "confirm":
        requests = params.get("_patsnap_requests")
        if (not isinstance(requests, list) or len(requests) != 2
                or any(not isinstance(r, dict) for r in requests)
                or [r.get("operation") for r in requests] != [fp.OP_FAMILY, fp.OP_BIBLIO]):
            raise ValueError("待执行的智慧芽请求清单无效")
        files, usage = _execute_requests(tid, params, work, username, requests, log)
        return _complete(tid, params, work, files[0], files[1], usage, log)

    if stage not in ("ask_family", "ask_biblio"):
        raise ValueError("同族兜底阶段无效")

    # Legacy two-stage tasks: keep the old one-grant-per-call semantics.
    request = params.get("_patsnap_request")
    if not isinstance(request, dict):
        raise ValueError("待执行的智慧芽请求无效")
    bib_req = params.get("_patsnap_biblio_request")
    files, usage = _execute_requests(tid, params, work, username, [request], log)
    artifact = files[0]

    if stage == "ask_family":
        if not isinstance(bib_req, dict):
            raise ValueError("待确认的著录请求无效")
        params["_patsnap_family_file"] = artifact
        return _pause_single(tid, params, work, username, "ask_biblio", bib_req, log)

    fam_file = params.get("_patsnap_family_file")
    return _complete(tid, params, work, fam_file, artifact, usage, log)
