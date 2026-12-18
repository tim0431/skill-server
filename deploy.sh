#!/usr/bin/env bash
# 门户总仓库发布：把仓库里的技能 / 门户代码发布到测试或生产线上目录。
#   deploy.sh status [test|prod]                         各组件线上是否被手改（漂移）、是否落后于分支
#   deploy.sh test|prod <组件...>|--all [--rev REV] [--dry-run] [--force]
# 组件写技能名（如 patent-drawing-translate）或 agentweb。test 默认发 test 分支，prod 默认发 main；
# --rev 可指定 tag/commit（回滚用）。校对技能与门户 skill_worker.py/proofread_*.py 由 patent-proofreading-skill 仓库发布。
set -euo pipefail
S=/opt/skill-server
R=$(cd "$(dirname "$0")" && pwd)
STATE=$R/.git/deploy

env_paths(){ case $1 in
  test) BRANCH=test; SK=$S/skills-test; AW=$S/agentweb-test;;
  prod) BRANCH=main; SK=$S/skills; AW=$S/agentweb;;
  *) echo "未知环境: $1" >&2; exit 2;; esac; }
live_dir(){ [ "$1" = agentweb ] && echo "$AW" || echo "$SK/$1"; }
repo_dir(){ [ "$1" = agentweb ] && echo agentweb || echo "skills/$1"; }
components(){ git -C "$R" ls-tree -d --name-only "$1" skills/ | sed 's#^skills/##'; echo agentweb; }

# 仓库根下的过滤规则改写成组件目录下的规则
filter_for(){ local c=$1 f=$STATE/filter.$c
  if [ "$c" = agentweb ]; then sed -n -e 's#^- /agentweb/#- /#p' -e '/^- [^/]/p' "$R/deploy-excludes.txt" >"$f"
  else sed -n '/^- [^/]/p' "$R/deploy-excludes.txt" >"$f"; fi; echo "$f"; }
export_rev(){ rm -rf "$2"; mkdir -p "$2"; git -C "$R" archive "$1" | tar -x -C "$2"; }
last_rev(){ cat "$STATE/$1/$2.rev" 2>/dev/null || git -C "$R" rev-parse "$1-20261218-import"; }
# $1 源 $2 目标：列出让目标与源一致需要改动的文件
diff_list(){ mkdir -p "$1"; rsync -rlcn --delete --out-format='%i %n' --filter="merge $(filter_for "$3")" "$1/" "$2/" | grep -v '/$' | sed -e 's/^\*deleting /  删除 /' -e 's/^[^ ]* /  /' || true; }

drift(){ local env=$1 c=$2 tmp d; local last; last=$(last_rev "$env" "$c")
  tmp=$(mktemp -d); export_rev "$last" "$tmp"
  d=$(diff_list "$tmp/$(repo_dir "$c")" "$(live_dir "$c")" "$c"); rm -rf "$tmp"
  [ -z "$d" ] && return 0
  echo "[$env] $c 线上与 $(git -C "$R" log -1 --format=%h "$last") 不一致（左为线上需变成仓库版本的操作）:"; echo "$d" | head -30; return 1; }

checks(){ local dir=$1 c=$2 p; p=$dir/$(repo_dir "$c")
  find "$p" -name '*.py' -print0 | xargs -0 -r python3 -m py_compile
  find "$p" -name '*.sh' -print0 | xargs -0 -r -n1 bash -n; }

# 只做记录的文件（旧 skill-server、systemd 配置）：线上与 main 不一致时提示，需手工收进仓库
record_check(){ local f live n=0
  while read -r f; do case $f in skill-server/*) live=$S/${f#skill-server/};; ops/systemd/*) live=/etc/systemd/system/${f#ops/systemd/};; *) continue;; esac
    [ -L "$live" ] && [ "$(git -C "$R" show "main:$f")" = "$(readlink "$live")" ] && continue
    git -C "$R" show "main:$f" | cmp -s - "$live" || { echo "[记录] $f 与线上 $live 不一致"; n=1; }
  done < <(git -C "$R" ls-tree -r --name-only main skill-server ops)
  [ $n = 0 ] && echo "[记录] 旧 skill-server 与 systemd 配置：线上与仓库一致"; return 0; }

[ $# -ge 1 ] || { sed -n 2,6p "$0"; exit 2; }
mkdir -p "$STATE/test" "$STATE/prod"
git -C "$R" diff --quiet HEAD || { echo "仓库有未提交改动，先提交"; exit 1; }

if [ "$1" = status ]; then
  for env in ${2:-test prod}; do env_paths "$env"
    for c in $(components "$BRANCH"); do
      last=$(last_rev "$env" "$c"); head=$(git -C "$R" rev-parse "$BRANCH")
      behind=""; git -C "$R" diff --quiet "$last" "$head" -- "$(repo_dir "$c")" || behind="  分支上有未发布的改动"
      drift "$env" "$c" >/tmp/.drift.$$ && echo "[$env] $c 一致$behind" || { cat /tmp/.drift.$$; [ -n "$behind" ] && echo "$behind"; }
    done; done; rm -f /tmp/.drift.$$; record_check; exit 0; fi

ENV=$1; shift; env_paths "$ENV"; REV=$BRANCH; DRY=0; FORCE=0; COMPS=()
while [ $# -gt 0 ]; do case $1 in --rev) REV=$2; shift;; --dry-run) DRY=1;; --force) FORCE=1;;
  --all) mapfile -t COMPS < <(components "$BRANCH");; -*) echo "未知参数 $1"; exit 2;; *) COMPS+=("$1");; esac; shift; done
[ ${#COMPS[@]} -gt 0 ] || { echo "要指定组件（技能名 / agentweb）或 --all"; exit 2; }
for c in "${COMPS[@]}"; do [ "$c" != patent-proofreading ] || { echo "校对技能请用 patent-proofreading-skill 仓库发布"; exit 2; }; done
SHA=$(git -C "$R" rev-parse --verify "$REV^{commit}")
TS=$(date +%Y%m%d%H%M%S); TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
export_rev "$SHA" "$TMP/new"
echo "发布 $ENV ← $(git -C "$R" log -1 --format='%h %s' "$SHA")"
BK=$S/backup/portal-$ENV-$TS; CHANGED=(); RESTART=()
for c in "${COMPS[@]}"; do
  [ -d "$TMP/new/$(repo_dir "$c")" ] || { echo "$REV 里没有组件 $c"; exit 2; }
  if ! drift "$ENV" "$c"; then [ $FORCE = 1 ] || { echo "线上被手改过：先把改动收进仓库再发布（确认可覆盖时加 --force）"; exit 1; }; fi
  checks "$TMP/new" "$c"
  d=$(diff_list "$TMP/new/$(repo_dir "$c")" "$(live_dir "$c")" "$c")
  [ -n "$d" ] || { echo "[$c] 无变化"; continue; }
  echo "[$c] 将变更:"; echo "$d"; CHANGED+=("$c")
  [ "$c" = agentweb ] && echo "$d" | grep -qE '\.py$' && RESTART+=("$c")
done
[ $DRY = 1 ] && { echo "（预演，未发布）"; exit 0; }
for c in "${CHANGED[@]}"; do L=$(live_dir "$c"); f=$(filter_for "$c")
  mkdir -p "$BK/$c"; [ -d "$L" ] && rsync -a --filter="merge $f" "$L/" "$BK/$c/"
  mkdir -p "$L"; rsync -a --delete --filter="merge $f" "$TMP/new/$(repo_dir "$c")/" "$L/"
done
for c in "${COMPS[@]}"; do echo "$SHA" >"$STATE/$ENV/$c.rev"; done
[ ${#CHANGED[@]} -gt 0 ] && { git -C "$R" tag -f "$ENV-deploy-$TS" "$SHA" >/dev/null; echo "已发布: ${CHANGED[*]}；备份 $BK"; } || echo "没有需要变更的组件"
[ ${#RESTART[@]} -gt 0 ] && echo "注意：门户 .py 有变动，需在没有运行中任务时重启 agentweb$([ "$ENV" = test ] && echo -test).service 才生效（脚本不自动重启）"
git -C "$R" push -q origin main test --tags 2>/dev/null && echo "已推送 GitHub" || echo "推送 GitHub 失败（不影响发布），稍后手动 git push origin main test --tags"
