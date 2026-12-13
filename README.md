---
AIGC:
  ContentProducer: '001191110102MAD55U9H0F10002'
  ContentPropagator: '001191110102MAD55U9H0F10002'
  Label: '1'
  ProduceID: '5da34949-db99-44a6-9508-26916e7a8a73'
  PropagateID: '5da34949-db99-44a6-9508-26916e7a8a73'
  ReservedCode1: '7f61268d-5f76-4b21-8c93-aad12423d92a'
  ReservedCode2: '7f61268d-5f76-4b21-8c93-aad12423d92a'
---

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

将系统设置中的 Master 对外地址填为 `https://ssl.example.com`。反代后部署时，请在 `.env` 中填写 Uvicorn 实际看到的代理地址，例如 `FORWARDED_ALLOW_IPS=172.19.0.1`。地址可用逗号分隔，也可以填写专用反代网段。代理应覆盖来自客户端的转发头。留空时，经过同一代理的客户端会共用登录次数。只信任实际代理地址。登录按 IPv4 地址或 IPv6 /64 网段限制为 5 分钟内 5 次尝试，跨地址连续失败还会触发最长 2 秒的退避；退避中的尝试逐个排队处理，并行猜测不会更快。被限流的地址输入正确密码仍可登录（走同一条慢速通道），输错则返回 429。服务检测到带 `X-Forwarded-For` 的请求而未配置 `FORWARDED_ALLOW_IPS` 时，会在日志中告警一次。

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

### 证书校验和可选巡检

节点在安装、跳过同步和上报时检查证书有效期、私钥匹配关系及 SAN。项目按根域名和泛域名一起签发，例如 `example.com` 与 `*.example.com`，两项都必须存在。仅包含单个域名或只有 CN 的旧证书需要先重新签发。若本地私钥损坏，即使证书摘要没有变化，下次同步也会重新拉取。下载的证书未通过校验时保留原文件。

API 模式下，以下选项可以独立启用。将需要的配置写入节点的 `/etc/default/cert-node`，下次轮询生效。

```bash
CERT_AUTO_REPAIR=1
TLS_PROBE_IP="127.0.0.1"
TLS_PROBE_PORT="443"
```

- `CERT_AUTO_REPAIR` 默认关闭。启用后，无待执行命令时也会检查有 `cert.sha256` 或未完成部署记录的已分配域名。每次巡检会向 Master 请求各域名的摘要并上报结果。已删除的证书不会因巡检而自动重装。
- `TLS_PROBE_PORT` 默认为空。设置端口后，节点在同步上报前使用每个根域名作为 SNI，连接指定 IP，最多尝试三次。节点详情显示最近一次探测结果和时间。若握手失败或返回的叶证书与磁盘不一致，保留已提交文件并报告错误。检查只覆盖该地址的叶证书，不验证公共 CA 信任链或 CDN 的其他出口。若服务只监听子域名，请保持关闭。
- systemd 236 及以上用 `systemd-run --wait` 在独立短时服务中执行命令；更旧的版本（如 CentOS 7 的 219、Debian 9 的 232）改为启动临时单元并轮询结果，同样在沙箱外执行。只有无法识别 systemd 版本时，才会记录警告并在原沙箱内执行，此时需要确保日志与 PID 路径可写。

### 到期告警、分批下发与回滚

**到期告警**。Master 每 30 秒检查启用域名的证书及节点上仍在使用的旧版本。剩余时间首次进入 30、14、7、3、1 天或已过期区间时，控制台记录事件。首次检查只提醒当前最紧急的一档。配置 Telegram 后，同一证书在同一范围和同一档位只发送一次，发送失败后等 15 分钟再试。提醒时间按 UTC 显示，不改变自动续签阈值。

**自动下发**。每个域名先下发到最早分配的节点，分配时间相同时按节点 ID 排序。后续默认每批 3 个节点，可在系统设置的「每批下发节点数」中设置 1 至 100。当前批次的节点必须上报目标摘要、同步成功且命令完成，开启 TLS 探测时还需探测成功。离线或失败的节点会阻止后续批次，失败后默认等待 5 分钟再重试。手动下发及 XBoard 单独请求不受自动批次排序限制。启用巡检后，节点只自动修复原版本，版本变更仍由 Master 安排下发。

**回滚**。升级至 Agent `2026.12.12.3` 或更新版本后，执行一次下发以刷新备份列表。在节点详情点击「回滚证书」，按 SHA-256 选择备份并确认。节点最多保留三组本地备份，只有校验通过且与当前版本不同的备份可选。控制台只接收备份摘要。回滚会再次检查有效期、域名和私钥，并在服务校验或重载失败时恢复之前的文件。

提交回滚后，系统停止为该域名的当前版本安排新批次，已排队的其他节点任务仍会执行。新签发的版本可继续下发到其他节点。回滚节点保持暂停，即使回滚失败也需检查任务结果，点击「恢复下发」重新部署 Master 最新版本。手动批量下发和节点「立即执行」也会解除所选范围的暂停。删除本地证书会同时删除备份。

### 运维视图与审计

- 在「证书运行概览」查看已启用域名的健康统计。正常表示状态为 active 且剩余天数超过 7 天。分批部署进度按目标摘要、命令回执和 TLS 探测结果计算，已暂停的节点单独列出。点击节点名可查看诊断建议。
- 在「任务日志」打开「操作审计」，每页可查看 50 条记录。记录成功登录、初始化、已认证的管理写操作及备份下载，包含账号、接口、路径中的资源 ID、时间和 HTTP 结果。操作通过 API 校验并入队后，实际执行结果仍以任务日志为准。
- 审计记录保存在 Master 的 SQLite 数据库中，沿用事件保留天数（默认 14 天）。不保存请求正文、查询字符串、认证头、密码或私钥。自动任务和节点心跳请查看任务日志和事件流。

### Master 加密备份和故障恢复

现有 JSON 导出仍含明文凭据，只用于配置迁移。完整快照包含 SQLite 数据库、ACME Home、Agent 的发布公钥与签名，以及 XBoard 的公钥与目标映射。另行保管 Compose 配置、环境变量、反向代理配置和 Agent 离线签名私钥。快照不包含节点本地备份。

1. 在独立的可信恢复机上用同版本源码和 Python 3.12 安装依赖，生成专用的 age 密钥。命令只输出公钥。请将私钥文件离线保管，勿放入项目、ACME 目录或 Docker 构建上下文。

   ```bash
   cd web/backend
   python3.12 -m venv /tmp/ssl-recovery-env
   source /tmp/ssl-recovery-env/bin/activate
   pip install -r requirements.txt
   python -m app.recovery keygen "$HOME/master.agekey"
   ```

2. 将输出的 `age1…` 公钥填入 Master 的 `.env` 中的 `SSL_SYNC_BACKUP_RECIPIENT`。未设置时不自动备份。执行 `docker compose up -d --build` 后首次调度即备份，默认每 24 小时一次，每个公钥保留最近 7 份，可用 `SSL_SYNC_BACKUP_HOURS` 和 `SSL_SYNC_BACKUP_KEEP` 调整。快照位于宿主机 `./data/backups/`。系统设置显示最近成功时间或错误，失败后 15 分钟重试。手动备份可运行 `docker compose exec ssl-sync-master python -m app.recovery backup`。

   ACME Home 必须是独立目录，和容器的 `SSL_SYNC_DEFAULT_ACME_HOME` 一致，不支持符号链接。请为临时目录预留 SQLite 快照和压缩包所需空间。将加密文件复制到独立存储，单独记录校验摘要。公钥加密无法证明发送者身份，只恢复来自可信来源的文件。

3. 在恢复机上先验证，再解密到尚不存在的新目录。验证会检查数据库完整性、外键、已发布证书的摘要和密钥配对。

   ```bash
   python -m app.recovery verify /path/to/snapshot.age --identity "$HOME/master.agekey"
   python -m app.recovery restore /path/to/snapshot.age --identity "$HOME/master.agekey" --output "$HOME/restored-master"
   ```

4. 恢复目录中的 `data`、`acme`、`config` 和 `logs` 用于全新的 Compose 部署。确认旧 Master 停止后，将这四个目录挂载到与原先相同的容器路径，确保 UID/GID 10001 有读写权限，使用原版本镜像和新生成的 `SSL_SYNC_SECRET_KEY`。恢复时旧的待执行命令和运行中任务会标记失败。启动后核对域名、证书指纹、节点心跳和 DNS 配置，再切换入口。保留原目录，切回前先停掉恢复实例。恢复后的目录含明文私钥，应限制访问。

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

修改节点脚本或 systemd 单元后，先递增 `AGENT_VERSION`，再用上一版清单校验并签名。将新生成的 `manifest.json` 复制到 `release/agent-manifest.json`，与代码一起提交。后端测试会检查清单中的版本和文件摘要。仓库清单只用于核对内容，发布仍需独立签名。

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

> AI生成
