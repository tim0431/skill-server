#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告版面回归闸门（HTML 报告模板 `assets/report_template.html` 专用）。

为什么需要它：报告的**版面**是硬需求而不是审美偏好 ——
  · 第 2 列「译文」与第 3 列「修改后的译文」是给人**左右并排逐行比对**的，
    两列不等宽会让同一段文字的**换行位置不同**，眼睛对不上行；
  · 四列**首行必须齐平**，否则同一行内三列文字高低错落、也是没法并排看；
  · 左侧导航要能收起，且**收起后开关必须仍可达**（收起来就展不开＝死锁）。
这些性质**没有任何单元测试覆盖**（都是浏览器布局结果），故用无头浏览器实测固化为闸门。

三组断言：
  A. 齐平 —— 每个有问题行（`tr[data-has-issue="1"]`）的 4 个 `<td>`，各自
     **首个正文文本节点**的行盒顶边必须相等（容差 0.75px）。
     取**文本节点**而非元素盒子：块级元素（如 `.nitem-head` 徽标行）的盒子横跨整行，
     它的顶边不代表文字墨迹位置；`.pt-no` 段号胶囊是行内装饰、`vertical-align: 2px`
     会让它的文本节点偏离基线，故**跳过胶囊内的文本节点**。
  B. 等宽 —— 第 2 列 vs 第 3 列，**三处交叉自证**：`<col>` 声明宽、`<thead>` 的 `<th>`
     实际占位、首个数据行 `<td>` 实际占位。声明若未生效，另两处会当场暴露
     （`table-layout: fixed` 下列宽**只由 colgroup 决定**，所以不能只看 col）。
  C. 侧栏收起 —— 11 项，且**按布局分支**：横向（`body` 为 `row`）断言「正文变宽」，
     竖排（`column`）断言「侧栏高度塌陷」；竖排时侧栏占高不占宽、正文宽度本就不变，
     用同一判据会**误判失败**。
  D. 页面完整性 —— 侧栏导航里不得出现 `undefined` / `NaN`（v3.3.1 修过的坏标签）；
     开关的**文字墨迹**不得压住侧栏标题（不能用盒子判：块级 h2 横跨整行、
     右端必然与按钮的盒子相交，那叫盒模型重叠，不叫看得见的重叠）；
     开关不得被祖先的 `overflow` 裁掉（`getBoundingClientRect()` **不反映裁切**，
     被裁光的元素照样返回一个「在视口内」的矩形 —— 这是本探针踩过的假绿）。

用法：
    python3 scripts/probe_align.py <报告.html>
    python3 scripts/probe_align.py <报告.html> --win 1600,1000     # 换视口
    PROBE_WIN=1600,1000 python3 scripts/probe_align.py <报告.html>  # 等价写法
退出码：0 = 全通过 / 1 = 有失败 / 2 = 环境缺失（未装 playwright，非报告缺陷）

⚠️ 默认视口是 **1440x900 + 800x900 两个**。无头浏览器默认视口只有 800px，
   会落进模板 `@media (max-width:900px)` 的竖排布局 —— 只跑默认值会把
   「正文变宽」误判成失败，故必须**显式给桌面宽度**。
"""
import os
import sys
from pathlib import Path

DEFAULT_WINS = [(1440, 900), (800, 900)]
TOL = 0.75  # px


# --------------------------------------------------------------- 浏览器内取数的 JS
# ⚠️ 拆成「静态量测 / 快照 / 点击」三块，**不在一次 evaluate 里点完就量**：
#    侧栏有 `transition: width .18s ease`，点完立刻读 `getBoundingClientRect()`
#    拿到的是**过渡起点值**（340px 看着像「没生效」），而 `min-height` 没有过渡、
#    竖排那条又会正常通过 —— 一个只在横排复现的假失败。故点击与量测必须分开，
#    中间轮询等到尺寸稳定。
JS_STATIC = r"""
(() => {
  const px = v => Math.round(parseFloat(v) * 100) / 100;

  /* 某格首个「正文」文本节点的行盒顶边。
     跳过 .pt-no（段号/权项号胶囊，行内装饰，会因 vertical-align 偏离基线）。
     取**文本节点**而非元素盒子：块级元素（如徽标行）的盒子横跨整行，
     其顶边不代表文字墨迹位置。 */
  function firstContentTop(td) {
    const w = document.createTreeWalker(td, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = w.nextNode())) {
      if (!n.nodeValue || !n.nodeValue.trim()) continue;
      if (n.parentElement && n.parentElement.closest('.pt-no')) continue;
      const r = document.createRange();
      r.selectNodeContents(n);
      for (const rc of r.getClientRects()) {
        if (rc.width > 0 && rc.height > 0) return px(rc.top);
      }
    }
    return null;
  }

  /* 文字墨迹包围盒（Range 拼出来），用于判「开关压标题」。 */
  function inkBox(el) {
    if (!el) return null;
    const r = document.createRange();
    r.selectNodeContents(el);
    const rects = [...r.getClientRects()].filter(x => x.width > 0 && x.height > 0);
    if (!rects.length) return null;
    return {
      top: px(Math.min(...rects.map(x => x.top))),
      bottom: px(Math.max(...rects.map(x => x.bottom))),
      left: px(Math.min(...rects.map(x => x.left))),
      right: px(Math.max(...rects.map(x => x.right))),
    };
  }

  /* 逐级取祖先裁切矩形求交 —— getBoundingClientRect 不反映 overflow 裁切，
     被 overflow:hidden 裁光的元素照样返回一个「在视口内」的矩形（假绿）。 */
  function clippedOut(el) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return true;
    let p = el.parentElement, box = {l: r.left, t: r.top, r: r.right, b: r.bottom};
    while (p && p !== document.documentElement) {
      const cs = getComputedStyle(p);
      if (cs.overflow !== 'visible' || cs.overflowX !== 'visible' || cs.overflowY !== 'visible') {
        const pr = p.getBoundingClientRect();
        box.l = Math.max(box.l, pr.left);  box.t = Math.max(box.t, pr.top);
        box.r = Math.min(box.r, pr.right); box.b = Math.min(box.b, pr.bottom);
      }
      p = p.parentElement;
    }
    return (box.r - box.l) <= 0.5 || (box.b - box.t) <= 0.5;
  }

  const visible = el => {
    if (!el) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    return !clippedOut(el);
  };

  /* ---- A. 齐平 ---- */
  const rows = [];
  document.querySelectorAll('tr[data-has-issue="1"]').forEach(tr => {
    const tds = [...tr.children];
    if (tds.length !== 4) return;
    rows.push({id: tr.id, tops: tds.map(firstContentTop)});
  });

  /* ---- B. 等宽 ---- */
  const tables = [...document.querySelectorAll('table.ptable')].map((tbl, ti) => {
    const cols = [...tbl.querySelectorAll('colgroup col')].map(c => px(getComputedStyle(c).width));
    const ths  = [...tbl.querySelectorAll('thead th')].map(c => px(c.getBoundingClientRect().width));
    const firstTr = tbl.querySelector('tbody tr');
    const tds  = firstTr ? [...firstTr.children].map(c => px(c.getBoundingClientRect().width)) : [];
    return {i: ti, cols, ths, tds};
  });

  /* ---- D. 完整性 ---- */
  const btn = document.getElementById('sidebar-toggle'),
        sb = document.querySelector('.sidebar'),
        nav = document.getElementById('sidebar-nav'),
        h2 = document.querySelector('.sidebar-header h2');
  const bi = inkBox(btn), hi = inkBox(h2);
  const btnInSidebar = (() => {
    if (!btn || !sb) return false;
    const b = btn.getBoundingClientRect(), s = sb.getBoundingClientRect();
    return b.left >= s.left - 1 && b.right <= s.right + 1 &&
           b.top >= s.top - 1 && b.bottom <= s.bottom + 1;
  })();
  const navText = nav ? nav.innerText : '';

  return {
    win: {w: innerWidth, h: innerHeight},
    layout: getComputedStyle(document.body).flexDirection,
    rows, tables,
    issueRows: document.querySelectorAll('tr[data-has-issue="1"]').length,
    btnExists: !!btn, navExists: !!nav,
    toggleFn: typeof toggleSidebar === 'function',
    btnInSidebar,
    /* 墨迹重叠：只在两框真的相交时才算「看得见地压住」。 */
    inkOverlap: !!(bi && hi && bi.left < hi.right && bi.right > hi.left &&
                   bi.top < hi.bottom && bi.bottom > hi.top),
    placeholders: ['undefined', 'NaN'].filter(w => navText.includes(w)),
    navTextLen: navText.length,
  };
})()
"""

JS_SNAP = r"""
(() => {
  const px = v => Math.round(parseFloat(v) * 100) / 100;
  const sb = document.querySelector('.sidebar'),
        btn = document.getElementById('sidebar-toggle'),
        nav = document.getElementById('sidebar-nav'),
        main = document.querySelector('.main');
  /* 元素缺失时**不要抛异常**：旧模板（4col-v4 及更早）就没有收起开关，
     探针的职责是**把「这份报告用的旧模板」报成一条可读的失败**，
     而不是丢一个 JS traceback 让人去猜。 */
  if (!sb || !main) return {missing: 'sidebar 或 main 元素不存在'};
  /* v4.2.6：只查 CSS 属性不足以判「可见」——被祖先 overflow 完全裁掉的元素，
     display/visibility/opacity 全部正常，但用户根本看不见（正是本文件头要防的假绿）。
     这里补一层祖先裁切除。 */
  const v = el => {
    if (!el) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return false;
    for (let p = el.parentElement; p && p !== document.documentElement; p = p.parentElement) {
      const ps = getComputedStyle(p);
      const clipped = ps.overflow === 'hidden' || ps.overflow === 'clip' ||
                      ps.overflowX === 'hidden' || ps.overflowY === 'hidden';
      if (!clipped) continue;
      const pr = p.getBoundingClientRect();
      if (r.right <= pr.left || r.left >= pr.right || r.bottom <= pr.top || r.top >= pr.bottom) return false;
    }
    return true;
  };
  return {
    missing: null,
    sbW: px(sb.getBoundingClientRect().width),
    sbH: px(sb.getBoundingClientRect().height),
    mainW: px(main.getBoundingClientRect().width),
    navVisible: v(nav),
    btnVisible: v(btn),
    aria: btn ? btn.getAttribute('aria-expanded') : null,
    title: btn ? btn.title : null,
    collapsed: document.body.classList.contains('sidebar-collapsed'),
  };
})()
"""

JS_CLICK = "document.getElementById('sidebar-toggle').click()"


class Probe:
    def __init__(self):
        self.pass_ = 0
        self.fail = 0
        self.detail = []

    def check(self, ok, name, extra=""):
        if ok:
            self.pass_ += 1
            print("  ✅ %s%s" % (name, ("  " + extra) if extra else ""))
        else:
            self.fail += 1
            print("  ❌ %s%s" % (name, ("  " + extra) if extra else ""))
        self.detail.append((bool(ok), name, extra))
        return ok


def eq(a, b, tol=TOL):
    return a is not None and b is not None and abs(a - b) <= tol


def settle(page, rounds=60):
    """轮询到布局稳定再取快照。

    侧栏的 `transition: width .18s ease, min-width .18s ease` 决定了
    「点完立刻读」= 读到过渡起点值。等连续两次读数完全一致，或最多等 rounds*30ms。
    """
    prev = None
    for _ in range(rounds):
        cur = page.evaluate(JS_SNAP)
        if prev is not None and cur == prev:
            return cur
        prev = cur
        page.wait_for_timeout(30)
    return prev


def run_one(page, url, w, h, p):
    print("\n" + "=" * 78)
    print("视口 %dx%d" % (w, h))
    print("=" * 78)
    page.set_viewport_size({"width": w, "height": h})
    page.goto(url)
    page.wait_for_timeout(700)
    m = page.evaluate(JS_STATIC)

    # ---------------- A. 齐平 ----------------
    print("A. 齐平（每行 4 格首行顶边）")
    bad = []
    for r in m["rows"]:
        tops = r["tops"]
        if any(t is None for t in tops):
            bad.append((r["id"], tops, "某格无正文文本"))
            continue
        if max(tops) - min(tops) > TOL:
            bad.append((r["id"], tops, ""))
    total_rows = len(m["rows"])
    if m["issueRows"] == 0:
        p.check(True, "无「有问题行」可测（跳过齐平）", "issueRows=0")
    elif not bad:
        p.check(True, "全部有问题行四列齐平", "%d 行 · 容差 %.2fpx" % (total_rows, TOL))
    else:
        p.check(False, "存在不齐平的行", "%d/%d 行" % (len(bad), total_rows))
        for rid, tops, why in bad[:8]:
            print("        %s tops=%s %s" % (rid, tops, why))

    # ---------------- B. 等宽 ----------------
    print("B. 等宽（第 2 列 vs 第 3 列，三处交叉自证）")
    if not m["tables"]:
        p.check(True, "无对照表（跳过等宽）", "")
    for t in m["tables"]:
        tag = "表%d" % t["i"]
        cols, ths, tds = t["cols"], t["ths"], t["tds"]
        p.check(len(cols) == 4 and len(ths) == 4 and len(tds) == 4,
                "%s 列数=4（col/th/td 三处）" % tag,
                "col=%d th=%d td=%d" % (len(cols), len(ths), len(tds)))
        if len(cols) < 4 or len(ths) < 4 or len(tds) < 4:
            continue
        p.check(eq(cols[1], cols[2]), "%s <col> 声明宽 译文==修改后译文" % tag,
                "%.2f / %.2f" % (cols[1], cols[2]))
        p.check(eq(ths[1], ths[2]), "%s <th> 实际宽 译文==修改后译文" % tag,
                "%.2f / %.2f" % (ths[1], ths[2]))
        p.check(eq(tds[1], tds[2]), "%s <td> 实际宽 译文==修改后译文" % tag,
                "%.2f / %.2f" % (tds[1], tds[2]))
        # 声明宽必须真的生效：col 与 th 应一致（否则说明 colgroup 被忽略）
        p.check(all(eq(cols[i], ths[i], 1.5) for i in range(4)),
                "%s 声明宽已生效（col≈th）" % tag,
                "col=%s th=%s" % (cols, ths))

    # ---------------- C. 侧栏收起 ----------------
    print("C. 侧栏收起（11 项 · 布局分支=%s）" % m["layout"])
    if not m["btnExists"]:
        # 旧模板缺该功能：报一条可读的失败并跳过整组，不丢 traceback。
        p.check(False, "本报告没有收起开关（模板过旧，不含左侧导航收起功能）",
                "未找到 #sidebar-toggle —— 该报告不是用当前 report_template.html 生成的")
        print("  · 跳过侧栏收起其余断言")
    else:
        b = page.evaluate(JS_SNAP)
        page.evaluate(JS_CLICK)
        a = settle(page)
        page.evaluate(JS_CLICK)
        r = settle(page)
        p.check(m["toggleFn"], "toggleSidebar 可调用", "fn=%s" % m["toggleFn"])
        p.check(b["btnVisible"], "初始开关可见（未被 overflow 裁掉）", "")
        p.check(m["btnInSidebar"], "初始开关几何位于侧栏内", "")
        p.check(b["navVisible"], "初始导航可见", "")
        p.check(b["aria"] == "true", "初始 aria-expanded=true", "aria=%s" % b["aria"])
        p.check(a["collapsed"] and not a["navVisible"], "点击后：已收起且导航隐藏",
                "collapsed=%s nav=%s" % (a["collapsed"], a["navVisible"]))
        p.check(a["btnVisible"], "点击后：开关仍可见（收起后仍可达）", "")
        if m["layout"] == "column":
            p.check(a["sbH"] < 100, "竖排：侧栏高度塌陷",
                    "%.2f → %.2f" % (b["sbH"], a["sbH"]))
            p.check(eq(a["mainW"], b["mainW"], 1.0), "竖排：正文宽度不变（正确）",
                    "%.2f → %.2f" % (b["mainW"], a["mainW"]))
        else:
            p.check(a["mainW"] > b["mainW"] + 1, "横排：正文变宽（收起才有意义）",
                    "%.2f → %.2f" % (b["mainW"], a["mainW"]))
            p.check(a["sbW"] < b["sbW"] - 1, "横排：侧栏变窄",
                    "%.2f → %.2f" % (b["sbW"], a["sbW"]))
        p.check(a["aria"] == "false" and "展开" in (a["title"] or ""),
                "点击后：aria/title 同步为展开态",
                "aria=%s title=%s" % (a["aria"], a["title"]))
        p.check(not r["collapsed"] and r["aria"] == "true" and eq(r["mainW"], b["mainW"], 1.0)
                and eq(r["sbW"], b["sbW"], 1.0),
                "再点一次：完全可逆",
                "sbW %.2f→%.2f mainW %.2f→%.2f" % (b["sbW"], r["sbW"], b["mainW"], r["mainW"]))

    # ---------------- D. 完整性 ----------------
    print("D. 页面完整性")
    p.check(not m["placeholders"], "侧栏导航无占位词（undefined/NaN）",
            "命中=%s" % (m["placeholders"] or "无"))
    if m["btnExists"]:
        p.check(not m["inkOverlap"], "开关文字墨迹未压住侧栏标题", "")
        p.check(b["btnVisible"] and a["btnVisible"], "开关在两种状态下都未被裁切", "")
    else:
        p.check(True, "无开关可测（跳过开关相关的两项）", "")
    print("  · 统计：有问题行 %d · 对照表 %d 张 · 导航文本 %d 字"
          % (m["issueRows"], len(m["tables"]), m["navTextLen"]))


def _launch(pw):
    """按「自带 chromium → 系统 Chrome → 缓存的任意 chromium」依次试。

    为什么要回退：playwright 的 python 包与已下载的浏览器**版本号是绑死的**
    （包要 chromium-1208、缓存里只有 1226/1234 就会 launch 失败），而各人机器上
    装的是什么全是历史遗留。探针的作用是验版面，不该因为浏览器版本号对不上就罢工。
    """
    tries = []
    try:
        return pw.chromium.launch(), "bundled chromium"
    except Exception as e:                                            # noqa: BLE001
        tries.append("bundled: %s" % str(e).splitlines()[0][:90])
    for ch in ("chrome", "msedge"):
        try:
            return pw.chromium.launch(channel=ch), "system %s" % ch
        except Exception as e:                                        # noqa: BLE001
            tries.append("%s: %s" % (ch, str(e).splitlines()[0][:90]))
    # 兜底：扫 playwright 缓存目录里任意一个 chromium 可执行文件
    roots = []
    if sys.platform == "darwin":
        roots.append(Path.home() / "Library/Caches/ms-playwright")
    elif sys.platform.startswith("win"):
        roots.append(Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright")
    else:
        roots.append(Path.home() / ".cache/ms-playwright")
    pats = ["chromium-*/chrome-*/**/chrome", "chromium-*/chrome-*/**/Google Chrome for Testing",
            "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
            "chromium-*/chrome-win/chrome.exe",
            "chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"]
    cands = []
    for root in roots:
        for pat in pats:
            cands += [str(p) for p in root.glob(pat) if p.is_file()]
    for exe in sorted(cands, reverse=True):
        try:
            return pw.chromium.launch(executable_path=exe), "cached %s" % Path(exe).parts[-3]
        except Exception as e:                                        # noqa: BLE001
            tries.append("%s: %s" % (exe, str(e).splitlines()[0][:60]))
    raise RuntimeError("无法启动 chromium：\n  " + "\n  ".join(tries))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    report = Path(sys.argv[1]).resolve()
    if not report.is_file():
        print("找不到报告文件：%s" % report)
        return 2

    wins = DEFAULT_WINS
    if "--win" in sys.argv:
        spec = sys.argv[sys.argv.index("--win") + 1]
        w, h = spec.split(",")
        wins = [(int(w), int(h))]
    elif os.environ.get("PROBE_WIN"):
        w, h = os.environ["PROBE_WIN"].split(",")
        wins = [(int(w), int(h))]

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("⚠️ 未安装 playwright，跳过版面探针（这不是报告缺陷）。")
        print("   安装：pip install playwright && playwright install chromium")
        return 2

    url = report.as_uri()
    p = Probe()
    print("探针目标：%s" % report.name)
    print("视口：%s" % ", ".join("%dx%d" % t for t in wins))
    with sync_playwright() as pw:
        browser, how = _launch(pw)
        print("浏览器：%s" % how)
        page = browser.new_page()
        errs = []
        page.on("console", lambda msg: errs.append(msg.text) if msg.type == "error" else None)
        for w, h in wins:
            run_one(page, url, w, h, p)
        if errs:
            print("\n⚠️ 控制台错误 %d 条：" % len(errs))
            for e in errs[:5]:
                print("   " + e[:140])
        browser.close()

    print("\n" + "=" * 78)
    print("结果：%d 通过 / %d 失败" % (p.pass_, p.fail))
    print("=" * 78)
    return 0 if p.fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
