# Skill Server（远程 Skill 共享服务）

零依赖（仅 Python 3 标准库）的 skill 共享服务，让多台电脑 / 多个 agent 共用同一份 skill。

## 目录结构

```
~/.workbuddy/skill-server/
├── server.py            # 服务端（唯一需要部署的文件）
├── keys.json            # API key 管理
├── access.log           # 访问日志（自动生成）
├── README.md
└── skills/              # skill 仓库（每个子目录是一个 skill）
    ├── summarize/
    └── patent-oa-translation/
```

## 启动

```bash
python3 ~/.workbuddy/skill-server/server.py --port 8899
# 监听所有网卡（部署到云服务器时）：
python3 ~/.workbuddy/skill-server/server.py --host 0.0.0.0 --port 8899
```

## API

| 接口 | 说明 | 鉴权 |
|---|---|---|
| `GET /api/health` | 健康检查 | 不需要 |
| `GET /api/skills` | 列出所有 skill（id/版本/大小/hash） | Bearer key |
| `GET /api/skills/<name>` | skill 元数据 + 文件清单 | Bearer key |
| `GET /api/skills/<name>/file/<path>` | 下载单个文件 | Bearer key |
| `GET /api/skills/<name>/package` | 打包下载 zip | Bearer key |

## 密钥管理

编辑 `keys.json`，每个 key 对应一个用户：

```json
{
  "sk-xxxx": { "user": "同事A", "expires": "2027-12-31" }
}
```

- **发 key**：加一行，把 key 发给同事
- **吊销**：删掉那一行，立即生效
- **过期**：到 `expires` 日期后自动拒绝

## 客户端（每台使用的电脑）

客户端只有 `~/.workbuddy/skills/remote-loader/` 一个目录（SKILL.md + loader.py + config.json）。
同事拿到后只需改 `config.json` 里的 `api_key` 为自己的 key。

```bash
# 查看服务器上有哪些 skill
python3 ~/.workbuddy/skills/remote-loader/loader.py list
# 拉取 skill（之后自动走缓存，服务端有更新会自动重新下载）
python3 ~/.workbuddy/skills/remote-loader/loader.py fetch <skill-name>
```

## 更新 skill 的流程（管理员）

1. 直接改 `skills/<name>/` 下的文件
2. 不用重启服务，不用通知同事
3. 同事下次 fetch 时 hash 对比不一致 → 自动拉新版

## 部署到云服务器时的注意

1. `server.py` + `keys.json` + `skills/` 三个上传即可
2. **务必配 HTTPS**（API key 是明文 Bearer token，HTTP 会被中间人看到）
3. 建议用 systemd 挂成开机自启 + 崩溃自动重启
4. `keys.json` 权限设为 600：`chmod 600 keys.json`
