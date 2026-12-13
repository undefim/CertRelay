---
AIGC:
  ContentProducer: '001191110102MAD55U9H0F10002'
  ContentPropagator: '001191110102MAD55U9H0F10002'
  Label: '1'
  ProduceID: '6575d1c9-6aed-4cb0-a30e-7223bedec4c4'
  PropagateID: '6575d1c9-6aed-4cb0-a30e-7223bedec4c4'
  ReservedCode1: 'c0852fa4-1e98-4f4a-a572-64ecc48943f5'
  ReservedCode2: 'c0852fa4-1e98-4f4a-a572-64ecc48943f5'
---

# SSL Sync Master Backend

`web/backend` 是 Master Web 控制台的后端，基于 FastAPI + SQLite。

## 当前后端能力

- 首次安装初始化与 JWT 登录认证
- 域名、DNS 渠道、节点、任务、事件、分配关系持久化
- 真实执行链路：
  - DNS 渠道测试
  - WebDAV 测试
  - Telegram 测试
  - 域名申请 / 续签 / 同步
- Node API 模式：
  - 心跳
  - assignments 下发
  - command queue 轮询
  - 执行结果 ACK / report
  - 通过 Node API 读取节点已获分配的证书包
- 配置备份导出与恢复

## 本地启动

使用 Python 3.12。`requirements.txt` 自动加载 `constraints.txt` 中审计过的依赖版本；升级时一起更新版本约束并运行 `pip-audit -r requirements.txt`。

```bash
cd web/backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
export SSL_SYNC_SECRET_KEY="$(openssl rand -hex 32)"
uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
```

默认文档地址：

- `/api/docs`
- `/api/redoc`

本地回归测试（在后端虚拟环境中执行）：

```bash
python -m pytest
```

静态文件服务仅允许读取前端构建目录内的文件，拒绝编码的父目录路径、绝对路径及指向目录外的符号链接；前端 SPA 路由仍回退到 `index.html`。

## 首次安装与登录

- 全新安装且数据库为空时，访问 Web 会先进入首次初始化向导，要求设置首个管理员账号密码
- 已有运行数据的升级场景，或你已经通过环境变量提供了非占位管理员密码时，后端会自动初始化管理员信息，不会阻塞在首次向导
- 首次初始化相关接口：
  - `GET /api/auth/status`
  - `POST /api/auth/bootstrap`
  - `POST /api/auth/login`
  - `GET /api/auth/account`
  - `PATCH /api/auth/account`

## 关键环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SSL_SYNC_DATA_DIR` | `web/backend/.data` | SQLite 数据目录 |
| `SSL_SYNC_DB_PATH` | `$SSL_SYNC_DATA_DIR/ssl-sync.db` | SQLite 文件路径 |
| `SSL_SYNC_LOG_DIR` | `web/backend/.logs` | 日志目录 |
| `SSL_SYNC_FRONTEND_DIST` | `web/frontend/dist` | 前端构建产物目录 |
| `SSL_SYNC_SECRET_KEY` | 必填 | 至少 32 字符的随机签名密钥，用 `openssl rand -hex 32` 生成 |
| `SSL_SYNC_ADMIN_USERNAME` | `admin` | 管理员用户名 |
| `SSL_SYNC_ADMIN_PASSWORD` | `admin` | 管理员密码。全新空库且仍为占位值时，不会直接激活登录，而是进入首次初始化向导 |
| `SSL_SYNC_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | 本地开发 CORS |
| `SSL_SYNC_MASTER_SCRIPT` | `/usr/local/bin/cert-master-sync.sh` | Master 脚本路径 |
| `SSL_SYNC_RUNTIME_CONFIG_DIR` | `$SSL_SYNC_DATA_DIR/runtime-config` | Compose 使用 `/etc/ssl-cert-sync` |
| `SSL_SYNC_RUNTIME_TMP_DIR` | `$SSL_SYNC_DATA_DIR/runtime-tmp` | Compose 使用 `/tmp/ssl-sync-runtime` |
| `SSL_SYNC_EVENT_RETENTION_DAYS` | `14` | 普通事件保留天数，心跳保留 1 天 |
| `SSL_SYNC_JOB_RETENTION_DAYS` | `30` | 已完成任务保留天数 |
| `FORWARDED_ALLOW_IPS` | Compose 中为空 | Uvicorn 信任的反代 IP 或网段 |
| `SSL_SYNC_BUNDLED_ACME_HOME` | `/opt/acme.sh` | 内置 acme.sh 目录 |

## Node 相关接口

Node 轮询模式接口如下：

- `POST /api/node/v1/heartbeat`
- `GET /api/node/v1/assignments`
- `GET /api/node/v1/commands`
- `GET /api/node/v1/certificates/{domain}/sha256`
- `GET /api/node/v1/certificates/{domain}/bundle`
- `POST /api/node/v1/reports`
- `POST /api/node/v1/commands/{command_id}/ack`

Web 控制台通过后台接口向节点排队命令：

- `POST /api/admin/nodes/{node_id}/run-now`
- `POST /api/admin/nodes/{node_id}/deploy`
- `POST /api/admin/nodes/{node_id}/delete-certs`

## 说明

- 后端镜像会在构建时克隆官方 `acme.sh` 到 `/opt/acme.sh`
- 如果运行时 `ACME Home` 目录为空，系统会自动补齐
- Node API 模式下，节点执行摘要会回传给 Master，由 Master 统一写任务日志并推送 Telegram
- 受管节点从 Master API 获取证书。传统独立节点使用本机配置的 WebDAV 只读凭据

> AI生成
