#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_template_render.py —— 报告模板渲染守卫（跨处统一条/参照形式）。

为什么：修订清单与段落对照两视图的「改后」重建是客户端 JS，Python 单测覆盖不到。
G82012900CNA 权10 实测：一致性条锚在已正确的参照形式、建议明说改他处时，旧渲染
凭空补字并标红参照形式。本守卫用 node 跑真实模板 JS（合成数据），锁住该行为。
node 不可用时跳过（退出 0）——回归集 regress/render.py 的浏览器渲染仍会兜底比对。
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
JS = os.path.join(HERE, "_web_layer", "test_unify_elsewhere.js")


def main():
    node = shutil.which("node")
    if not node:
        print("通过 0 例（node 不可用，跳过模板渲染守卫；回归渲染兜底）")
        return 0
    if not os.path.isfile(JS):
        print("通过 0 例（缺少 %s，跳过）" % JS)
        return 0
    p = subprocess.run([node, JS], capture_output=True, text=True)
    out = (p.stdout or "").strip()
    if out:
        print(out.splitlines()[-1])
    if p.returncode != 0:
        sys.stderr.write((p.stdout or "") + (p.stderr or ""))
        print("模板渲染守卫失败")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())