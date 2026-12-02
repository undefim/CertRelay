# SSL 证书跨服务器自动同步系统

一个面向自托管场景的 SSL 证书管理系统，核心链路是：

- Master 端统一申请 / 续签证书
- 证书落地到 WebDAV
- Node 端按分配关系拉取、校验、部署并重载服务
- Web 控制台负责管理域名、DNS 渠道、节点、任务、备份与恢复

当前仓库已经不是“演示骨架”，而是可以直接跑起来的一套可用系统。

## 当前能力

- 真实 DNS 渠道测试：调用 `acme.sh --staging`
- 真实 WebDAV 测试：执行 `PUT / GET / DELETE`
- 真实 Telegram 测试：直接调用 Telegram Bot API
- 域名单个 / 批量申请、续签、同步
- Master 端批量操作自动合并 Telegram 汇总消息
- Node 注册、分配域名、批量下发、批量删除节点本地证书
- Node API 模式轮询命令队列，并回传执行结果给 Master
- 受管节点通过 Master API 拉取已分配的证书，独立脚本模式支持 WebDAV
- 设置导出备份、上传备份恢复
- 设置页修改管理员账号密码
- 中英文界面切换
- 本地 Mock 模式前端联调

## 架构

```mermaid
flowchart LR
    subgraph MASTER["Master"]
        WEB["Web Console\nReact + Vite"]
        API["FastAPI + SQLite"]
        ACME["cert-master-sync.sh\nacme.sh"]
    end

    subgraph STORAGE["WebDAV / OpenList"]
        DAV["cert / key / sha256"]
    end

    subgraph NODE["Node x N"]
        AGENT["cert-node-agent.sh"]
        PULL["cert-node-pull.sh"]
        NGINX["nginx / openresty"]
    end

    WEB --> API
    API --> ACME
    ACME --> DAV
    AGENT --> API
    AGENT --> PULL
    PULL --> API
    PULL -. 独立模式 .-> DAV
    PULL --> NGINX
```

## 仓库结构

| 路径 | 说明 |
| --- | --- |
| `web/frontend` | Web 控制台前端 |
| `web/backend` | FastAPI 后端 |
| `cert-master-sync.sh` | Master 证书申请 / 续签 / 上传脚本 |
| `cert-node-agent.sh` | Node API 轮询代理 |
| `cert-node-pull.sh` | Node 实际拉取与部署脚本 |
| `install.sh` | 传统脚本模式的一键安装 / 更新 / 卸载 |
| `cert-puller.service` / `cert-puller.timer` | Node systemd 单元 |
| `etc_default_acme-master.conf` | Master 脚本配置模板 |
| `etc_default_cert-node.conf` | Node 脚本配置模板 |

## 推荐部署方式：Docker Compose（Master）

### 1. 准备

```bash
git clone <your-repo-url> ssl-sync
cd ssl-sync
cp .env.example .env
```

运行 `openssl rand -hex 32`，将输出填入 `.env` 的 `SSL_SYNC_SECRET_KEY`。首次部署需要为容器用户准备持久化目录。

```bash
sudo install -d -o 10001 -g 10001 -m 0750 data logs config acme
```

从旧版升级时，先把原 `~/.acme.sh` 的内容复制到 `./acme`，保留已有的 `data`、`logs` 和 `config`，并将这些部署目录的所有权交给 UID 和 GID 10001。也可用 `SSL_SYNC_ACME_HOST_DIR` 指定专用 ACME 数据目录。容器中的默认 ACME Home 会迁移到 `/var/lib/ssl-sync-acme`。

### 2. 启动

```bash
docker compose up -d --build
```

Compose 只在宿主机的 `127.0.0.1:8080` 发布 HTTP。对外部署时，可使用宿主机上的 Caddy 终止 TLS。

```caddyfile
ssl.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

将系统设置中的 Master 对外地址填为 `https://ssl.example.com`。反代后部署时，请在 `.env` 中填写 Uvicorn 实际看到的代理地址，例如 `FORWARDED_ALLOW_IPS=172.19.0.1`。地址可用逗号分隔，也可以填写专用反代网段。代理应覆盖来自客户端的转发头。留空时，经过同一代理的客户端会共用登录次数。

### 3. 首次进入 Web 后建议顺序

1. 首次进入时先完成管理员初始化向导
2. 打开“系统设置”
3. 配置：
   - WebDAV
   - Telegram
   - ACME Home / 默认 CA / 账户邮箱
   - Master 对外地址（如果你走反代或域名）
4. 新建 DNS 渠道
5. 新建域名
6. 执行申请 / 续签 / 同步
7. 添加节点并复制接入命令

说明：

- 全新安装且数据库为空时，Web 会先要求设置首个管理员账号密码
- 已有运行数据的升级场景，或你已经通过环境变量设置了非占位管理员密码时，系统会自动沿用现有管理员身份，不会强制弹出首次向导

## Node 接入（推荐走 Web 一键生成命令）

在 Web 后台“节点管理”里点击“添加节点”后，会生成一条可直接在 Node 机器执行的命令，例如：

```bash
curl --proto =https --proto-redir =https -fsSL https://ssl.example.com/api/agent.sh | bash -s -- \
  --token 'node_xxx' \
  --master-url 'https://ssl.example.com' \
  --cert-dir '/etc/nginx/ssl'
```

这条命令会自动：

- 安装 `cert-node-agent.sh` 和 `cert-node-pull.sh`
- 写入 `/etc/default/cert-node`
- 安装并启用 `cert-puller.service` / `cert-puller.timer`

修改证书、临时或日志目录后，运行 `sudo bash install.sh --configure-service`。通过 Web 安装的节点也可运行 `sudo /usr/local/bin/cert-node-agent.sh --configure-service`，再执行 `sudo systemctl daemon-reload`。

systemd 默认使用独立的短时服务执行校验和重载，支持宝塔、LNMP、OpenResty 的自定义日志及 PID 路径。请在节点配置中填写实际命令和绝对路径，例如 `SERVICE_TEST_CMD='/www/server/nginx/sbin/nginx -t'`。如果命令只需要默认白名单内的写入权限，可设置 `SERVICE_COMMANDS_IN_SANDBOX=1`。

安装后可在 Node 上检查：

```bash
systemctl start cert-puller.service
journalctl -u cert-puller -f
```

### 从旧版本升级

1. 为 Master 配置 HTTPS 反代，并在系统设置填写 HTTPS 对外地址。将当前发布包的公钥和签名放到 Master 的 `config/agent-signing/`。
2. 对已有验签公钥、且版本至少为 `2026.12.02.1` 的节点，可在控制台排队签名升级。其他节点在节点详情复制「更新现有节点」命令，或运行下面的命令。它会沿用现有令牌和自定义设置，将旧 HTTP 地址改为 HTTPS。

   ```bash
   curl --proto =https --proto-redir =https -fsSL https://ssl.example.com/api/agent.sh |
     sudo bash -s -- --preserve-config --master-url https://ssl.example.com
   ```

3. 没有 HTTPS 时，可通过可信渠道把发布源码和公钥复制到节点，再运行 `sudo bash install.sh update_config node --agent-public-key /path/to/public.pem`。仅本地测试可在 Web 安装器显式传 `--allow-insecure`，或在离线安装后手动设置 `ALLOW_INSECURE=1`。轮换已固定的公钥前，先通过可信渠道核对公钥，再加 `--rotate-pubkey`。

截至 **2027-03-02 00:00 UTC（北京时间 08:00）**，旧版受管节点可使用 Master 的临时兼容接口拉取自己已分配的证书。接口提供临时只读凭据，旧节点仍需在截止前更新。请轮换此前下发过的 WebDAV 读写凭据。

### 签名升级包

一键升级仅接受由节点预先信任的 Ed25519 公钥签名的发布包。在独立的签名主机上用 OpenSSL 3 生成并保管私钥，对与 Master 构建一致的源码签名。

```bash
umask 077
openssl genpkey -algorithm ED25519 -out agent-signing-private.pem
PYTHONPATH=web/backend python3 -m app.agent_release \
  --signing-key agent-signing-private.pem --output-dir /tmp/ssl-sync-agent-release
```

将生成的 `public.pem` 和 `manifest.sig` 放入 Master 的 `config/agent-signing/`。HTTPS 安装脚本会将公钥固定到节点的 `/etc/ssl-sync-agent.pub`。已有节点可从可信渠道安装相同公钥。后续版本继续使用同一私钥签名。请保留输出目录中的 `manifest.json`，签名时会检查节点文件修改后是否递增版本。使用全新输出目录时，可用 `--check-against /path/to/previous/manifest.json` 验证后再签名。只需向 Master 发布公钥和签名。

## 本地开发

### 前端

需要 Node.js 22.23.4+、24.22.1+ 或 26.12.1+（限定在对应主版本，包含 2026-10-21 安全修复）。使用 nvm 可在 `web/frontend` 运行 `nvm install && nvm use`。

```bash
cd web/frontend
npm install
VITE_USE_MOCKS=true npm run dev
```

默认开发地址：

```text
http://127.0.0.1:5173
```

### 后端

```bash
cd web/backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest
export SSL_SYNC_SECRET_KEY="$(openssl rand -hex 32)"
uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
```

## 传统脚本模式

如果你不走 Web 控制台，也可以继续使用脚本模式：

```bash
bash install.sh
```

支持：

- 安装 Master
- 安装 Node
- 更新脚本 / 配置
- 卸载

相关配置文件：

- `/etc/default/acme-master`
- `/etc/default/cert-node`

## 常用命令

### Master

```bash
docker compose logs -f ssl-sync-master
docker compose up -d --build
```

安全更新后应重新构建并替换运行中的容器，使运行时、系统证书库和应用依赖更新生效：

```bash
docker compose build --pull --no-cache ssl-sync-master
docker compose up -d --no-deps ssl-sync-master
```

前端构建阶段固定使用 Node.js 22.23.4；运行中的服务是 Python，生产镜像不包含 Node.js 或 PHP。项目里的 Node/节点指证书同步代理（Shell），不是 Node.js。

### Node

```bash
systemctl status cert-puller.timer --no-pager
systemctl start cert-puller.service
journalctl -u cert-puller -n 100 -f
```

### 前端校验

```bash
cd web/frontend
npm run check
```

### 后端校验

```bash
cd web/backend
python -m pytest
cd ../..
bash -n cert-master-sync.sh
bash -n cert-node-agent.sh
bash -n cert-node-pull.sh
bash -n install.sh
bash tests/node-domain-resolution.sh
bash tests/certificate-transactions.sh
```

## 存储与运行时目录

Docker Compose 默认挂载：

- `./data` -> `/var/lib/ssl-cert-sync`
- `./logs` -> `/var/log/ssl-cert-sync`
- `./config` -> `/etc/ssl-cert-sync`
- `./acme` -> `/var/lib/ssl-sync-acme`

后端镜像将固定版本的 `acme.sh 3.1.7` 安装到 `/opt/acme.sh`。如果挂载进来的 `ACME Home` 为空，系统会自动补齐，不需要先手工安装。

## 已知边界

- Node 端不是服务端主动推送，而是 `systemd timer` 轮询命令队列
- 默认轮询频率是 2 分钟一次，`Run Now / 下发 / 删除证书` 会在下一轮尽快落地
- 当前没有完整的自动化端到端测试，合并前建议至少跑一遍文末的校验命令

## 文档索引

- [前端说明](./web/frontend/README.md)
- [后端说明](./web/backend/README.md)
- [实现 walkthrough](./walkthrough.md)
