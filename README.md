# skill-server

门户 agentweb 与全部技能（校对技能除外）的版本库。`main` = 生产，`test` = 测试。

- 改动：先在 `test` 分支提交并 `./deploy.sh test <组件>`，验证后合入 `main` 再 `./deploy.sh prod <组件>`。
- 不要直接改线上目录；发布前脚本会检查线上是否被手改，有差异就停止。
- 密钥、数据库、任务数据等见 `deploy-excludes.txt`，不进仓库，发布也不会覆盖或删除。
- 校对技能 `patent-proofreading` 与门户 `skill_worker.py`、`proofread_*.py` 由 patent-proofreading-skill 仓库管理。
- 门户 `.py` 改动发布后需在空闲时重启 `agentweb(-test).service`，脚本只提示不自动重启。
- `skill-server/`：旧 skill 共享服务（/opt/skill-server 根目录，端口 52741/52744，systemd skill-server[-test]），`ops/systemd/`：4 个服务的启动配置。这两处只做记录，不经 deploy.sh 发布；手改线上后把文件拷回仓库提交，`./deploy.sh status` 会提示不一致。
