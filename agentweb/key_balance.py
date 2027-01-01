"""Admin-only DeepSeek API key balance fetcher, 15-min scheduler (06:00-23:45), and history store."""
import concurrent.futures
import datetime
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import db

_STARTED = False
_LOCK = threading.Lock()
RETENTION_DAYS = 90


def _mask(k: str) -> str:
    return (k[:6] + "…" + k[-4:]) if len(k) > 12 else ("已设置" if k else "")


def init_table():
    db.x(
        "CREATE TABLE IF NOT EXISTS key_balance_history ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "ts INTEGER NOT NULL,"
        "hint TEXT NOT NULL,"
        "label TEXT NOT NULL DEFAULT \x27\x27,"
        "total_balance REAL,"
        "topped_up_balance REAL,"
        "granted_balance REAL,"
        "currency TEXT NOT NULL DEFAULT \x27CNY\x27,"
        "ok INTEGER NOT NULL DEFAULT 1)"
    )
    db.x("CREATE INDEX IF NOT EXISTS idx_kbh_ts ON key_balance_history(ts)")
    db.x("CREATE INDEX IF NOT EXISTS idx_kbh_hint_ts ON key_balance_history(hint, ts)")


def _load_labels() -> dict:
    try:
        lp = Path(__file__).resolve().parent / "key_labels.json"
        if lp.is_file():
            d = json.loads(lp.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
    except Exception:
        pass
    return {}


def _load_default_key():
    def_key, def_base = "", "https://api.deepseek.com"
    q = chr(39) + chr(34)
    try:
        sp = Path("/opt/skill-server/.secrets.env")
        if sp.is_file():
            for ln in sp.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = ln.strip()
                if ln.startswith("DEEPSEEK_API_KEY="):
                    def_key = ln.split("=", 1)[1].strip().strip(q)
                elif ln.startswith("DEEPSEEK_BASE_URL="):
                    def_base = (ln.split("=", 1)[1].strip().strip(q) or def_base).rstrip("/")
    except Exception:
        pass
    return def_key, def_base


def fetch_balances(record: bool = False) -> dict:
    labels = _load_labels()
    def_key, def_base = _load_default_key()
    groups = {}
    if def_key:
        groups[(def_key, def_base)] = {"is_default": True, "users": []}
    rows = db.q(
        "SELECT k.username, COALESCE(u.display_name, \x27\x27) AS dn, k.api_key, COALESCE(k.base_url, \x27\x27) AS bu "
        "FROM user_model_keys k LEFT JOIN users u ON u.username=k.username "
        "WHERE k.api_key != \x27\x27 ORDER BY k.username"
    )
    for r in rows:
        ak = (r["api_key"] or "").strip()
        bu = ((r["bu"] or "").strip() or def_base).rstrip("/")
        if not ak:
            continue
        g = groups.setdefault((ak, bu), {"is_default": ak == def_key, "users": []})
        g["users"].append(r["dn"] or r["username"])

    def _query_one(item):
        (ak, bu), meta = item
        hint = _mask(ak)
        out = {
            "hint": hint,
            "label": labels.get(hint, ""),
            "is_default": bool(meta["is_default"]),
            "users_count": len(meta["users"]),
            "users": meta["users"],
            "ok": False,
            "is_available": False,
            "total_balance": None,
            "topped_up_balance": None,
            "granted_balance": None,
            "currency": "CNY",
            "error": "",
        }
        try:
            req = urllib.request.Request(
                bu + "/user/balance",
                headers={"Authorization": "Bearer " + ak, "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            out["is_available"] = bool(data.get("is_available"))
            infos = data.get("balance_infos") or []
            b = next((x for x in infos if x.get("currency") == "CNY"), infos[0] if infos else {})
            out["currency"] = b.get("currency") or "CNY"
            out["total_balance"] = str(b.get("total_balance", "0.00"))
            out["topped_up_balance"] = str(b.get("topped_up_balance", "0.00"))
            out["granted_balance"] = str(b.get("granted_balance", "0.00"))
            out["ok"] = True
        except urllib.error.HTTPError as e:
            out["error"] = f"HTTP {e.code}"
        except Exception as e:
            out["error"] = type(e).__name__
        return out

    items_in = list(groups.items())
    results = []
    if items_in:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(items_in))) as ex:
            results = list(ex.map(_query_one, items_in))
    results.sort(key=lambda x: (not x["is_default"], x["label"] or x["hint"]))

    if record and results:
        now_ts = int(time.time())
        try:
            init_table()
            for it in results:
                if not it["ok"]:
                    continue
                try:
                    tb = float(it["total_balance"])
                    tu = float(it["topped_up_balance"])
                    gr = float(it["granted_balance"])
                except (TypeError, ValueError):
                    continue
                db.x(
                    "INSERT INTO key_balance_history(ts, hint, label, total_balance, topped_up_balance, granted_balance, currency, ok) "
                    "VALUES (?,?,?,?,?,?,?,1)",
                    (now_ts, it["hint"], it["label"], tb, tu, gr, it["currency"]),
                )
            cutoff = now_ts - RETENTION_DAYS * 86400
            db.x("DELETE FROM key_balance_history WHERE ts < ?", (cutoff,))
        except Exception:
            pass

    return {
        "ok": True,
        "checked_at": time.strftime("%H:%M:%S"),
        "items": results,
    }


def history(days: int = 7) -> dict:
    init_table()
    if days not in (1, 7, 30):
        days = 7
    since = int(time.time()) - days * 86400
    labels = _load_labels()
    rows = db.q(
        "SELECT ts, hint, label, total_balance, currency FROM key_balance_history "
        "WHERE ts >= ? AND ok = 1 ORDER BY ts ASC",
        (since,),
    )
    by_hint = {}
    for r in rows:
        h = r["hint"]
        s = by_hint.setdefault(
            h,
            {
                "hint": h,
                "label": labels.get(h) or r["label"] or "",
                "currency": r["currency"] or "CNY",
                "points": [],
            },
        )
        s["points"].append([int(r["ts"]), round(float(r["total_balance"]), 2)])
    series = []
    for s in by_hint.values():
        pts = s["points"]
        s["delta"] = round(pts[-1][1] - pts[0][1], 2) if len(pts) >= 2 else 0.0
        s["latest"] = pts[-1][1] if pts else None
        series.append(s)
    series.sort(key=lambda x: x["label"] or x["hint"])
    return {"ok": True, "days": days, "series": series}


def _loop():
    # On boot, record once immediately if in 06:00-23:59 and no sample in last 14 min
    try:
        init_table()
        now = datetime.datetime.now()
        if 6 <= now.hour <= 23:
            last = db.q("SELECT MAX(ts) AS m FROM key_balance_history")
            last_ts = (last[0]["m"] or 0) if last else 0
            if int(time.time()) - last_ts >= 840:
                fetch_balances(record=True)
    except Exception:
        pass

    while True:
        try:
            now_ts = time.time()
            # Sleep until next 15-minute mark (:00, :15, :30, :45)
            next_slot = ((int(now_ts) // 900) + 1) * 900
            wait = max(5.0, next_slot - now_ts + 1.0)
            time.sleep(wait)
            dt = datetime.datetime.now()
            if 6 <= dt.hour <= 23:
                fetch_balances(record=True)
        except Exception:
            time.sleep(60)


def start_scheduler():
    global _STARTED
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True
    try:
        init_table()
    except Exception:
        pass
    t = threading.Thread(target=_loop, name="key-balance-scheduler", daemon=True)
    t.start()
