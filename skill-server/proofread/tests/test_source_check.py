#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""薄壳：转调 skill 包里那份 `test_source_check.py`（唯一实现）。

本文件在 v3.4.0 是**全文副本**（22,738 字节，与 skill 包内那份逐字节相同）——
改一处要改两处，是典型的多副本漂移：本次改夹具依赖时，副本就因为
`_HERE/fixtures` 不存在而报 FileNotFoundError，本体却已经跑绿。

**唯一实现在**（按序找第一个存在的）：
  1. `/opt/skill-server/skills/patent-proofreading/scripts/_web_layer/test_source_check.py`
  2. `~/.workbuddy/skills/patent-proofreading/scripts/_web_layer/test_source_check.py`

用法与参数见本体文件的 docstring（`PF_HARNESS` / `PF_SRV` 两个环境变量）。
"""
import runpy
import sys
from pathlib import Path

# ⚠️ 必须在本体被 exec **之前**关掉字节码写入：本 shim 转调的 `_web_layer/test_source_check.py`
# 本体在 **skill 包内**，而 `proofread/scripts` 现在是指向 skill 包的软链 —— 本体 import
# `claim_mark` / `para_mark` / `verify_src_text` 等兄弟模块时，会在
# `skills/patent-proofreading/scripts/` 下写 `__pycache__`（实测 5 个 .pyc），
# 把编排方的跑批痕迹留在被分发的 skill 包里。`runner.py` 里那道同名保险管不到这里
# （那是 runner 自己的模块级语句，本 shim 不经过它）。
# 注：skill 自带的三套闸门（`scripts/test_fill_source_context.py` / `regress_align.py` /
# `test_para_align.py`）是 skill 自己的文件、由 skill 自己运行，其字节码属正常行为；
# 网页层跑它们时用 `python3 -B` 即可。
sys.dont_write_bytecode = True

CANDIDATES = (
    Path("/opt/skill-server/skills/patent-proofreading/scripts/_web_layer/test_source_check.py"),
    Path.home() / ".workbuddy" / "skills" / "patent-proofreading" / "scripts" / "_web_layer" / "test_source_check.py",
)

for _p in CANDIDATES:
    if _p.is_file():
        # runpy 会把 __file__ 设成本路径，故本体里的 _HERE / fixtures 解析到 skill 包内
        sys.argv[0] = str(_p)
        runpy.run_path(str(_p), run_name="__main__")
        break
else:
    raise SystemExit("找不到 test_source_check.py 本体，试过："
                     + "".join("\n  " + str(c) for c in CANDIDATES))
