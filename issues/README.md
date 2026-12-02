# 修复 Issue 列表

来源：2026-12-02 全项目代码审查（后端、前端、Shell 脚本、部署配置）。每个文件是一个独立的 issue，可以单独分配给 Agent。

## 给修复 Agent 的约定

- 一次只处理一个 issue 文件；完成后把该文件头部的 `状态` 改为 `已修复`，并附上 commit hash。
- 只改 issue 列出的文件及其直接相关的文件；发现新问题时新建 issue 文件，不要顺手扩大改动范围。
- 涉及同一文件的 issue 不要并行修复（见下方「冲突提示」）。
- 验证方式：后端 `cd web/backend && python -m pytest`；前端 `cd web/frontend && npx tsc -b --noEmit && npx eslint src && npx vite build`；Shell `bash -n <script>`，可用时加上 `shellcheck`。

## 冲突提示（同一文件，建议串行修复）

- `cert-node-agent.sh`：#4 #5 #9 #21 #22
- `cert-node-pull.sh`：#4 #6 #8 #10 #21 #25
- `cert-master-sync.sh`：#10 #11 #17 #21 #25 #26
- `cert-puller.service`：#4 #23
- `web/backend/app/live_ops.py`：#7 #14
- `web/backend/app/routers/admin.py`：#13 #15 #31
- `web/backend/app/security.py`：#1 #18 #19
- `web/frontend/src/lib/api.ts`：#2 #28

## 列表

### 🔴 P0 安全/必现 Bug

| # | 文件 | 范围 | 标题 | 状态 |
|---|---|---|---|---|
| 1 | [P0-01.md](P0-01.md) | backend/deploy | SECRET_KEY 默认值可被利用伪造管理员 token | 已修复 |
| 2 | [P0-02.md](P0-02.md) | frontend | 全局 401 处理导致输错当前密码即被登出 | 已修复 |
| 3 | [P0-03.md](P0-03.md) | frontend | Settings 加载失败时保存会用空值覆盖配置 | 已修复 |
| 4 | [P0-04.md](P0-04.md) | node-agent | 节点 agent 网络卡住会永久挂起，停止同步 | 已修复 |
| 5 | [P0-05.md](P0-05.md) | node-agent | resolve_domain_names_from_ids 空结果仍返回一个空元素 | 已修复 |
| 6 | [P0-06.md](P0-06.md) | node-agent | 备份清理会删掉所有 fullchain 备份 | 已修复 |
| 7 | [P0-07.md](P0-07.md) | backend | 域名与 DNS 凭据 key 缺少校验（路径穿越 / shell 注入） | 已修复 |

### 🟠 P1 可靠性/数据一致性

| # | 文件 | 范围 | 标题 | 状态 |
|---|---|---|---|---|
| 8 | [P1-08.md](P1-08.md) | node-agent | 节点写入证书非原子，nginx -t 失败时不回滚 | 已修复 |
| 9 | [P1-09.md](P1-09.md) | node-agent | 删除证书时先删文件再 nginx -t，失败无恢复 | 已修复 |
| 10 | [P1-10.md](P1-10.md) | scripts | 每次运行都会清空日志文件 | 已修复 |
| 11 | [P1-11.md](P1-11.md) | master-script | 证书目录 glob 会误匹配子域名证书 | 已修复 |
| 12 | [P1-12.md](P1-12.md) | backend | events / jobs 表无限增长 | 已修复 |
| 13 | [P1-13.md](P1-13.md) | backend | ACME 互斥检查存在竞态 | 已修复 |
| 14 | [P1-14.md](P1-14.md) | backend | 节点拉 bundle 时每次都运行 acme.sh --install-cert | 已修复 |
| 15 | [P1-15.md](P1-15.md) | frontend | 编辑 DNS 渠道切换 provider 后凭据被清空且不校验 | 已修复 |
| 16 | [P1-16.md](P1-16.md) | frontend | 域名批量操作部分失败后不刷新列表 | 已修复 |
| 17 | [P1-17.md](P1-17.md) | master-script | 上传失败时 master 不清理暂存私钥 | 已修复 |

### 🟡 P2 安全加固

| # | 文件 | 范围 | 标题 | 状态 |
|---|---|---|---|---|
| 18 | [P2-18.md](P2-18.md) | backend | 登录无限流；修改密码后旧 token 仍有效 | 已修复 |
| 19 | [P2-19.md](P2-19.md) | backend+frontend | SSE 通过 URL query 传递管理员 token | 已修复 |
| 20 | [P2-20.md](P2-20.md) | backend | 所有节点都拿到完整 WebDAV 读写凭据 | 已修复 |
| 21 | [P2-21.md](P2-21.md) | scripts | 密钥通过 curl 命令行参数传递，ps 可见 | 已修复 |
| 22 | [P2-22.md](P2-22.md) | node-agent/deploy | agent 升级包无签名，compose 默认明文 HTTP | 已修复 |
| 23 | [P2-23.md](P2-23.md) | deploy | 容器以 root 运行、acme.sh 版本未固定、systemd 加固不足 | 已修复 |
| 24 | [P2-24.md](P2-24.md) | backend | 心跳 IP 无条件信任 X-Forwarded-For | 已修复 |
| 33 | [P2-33.md](P2-33.md) | frontend/tooling | 前端依赖审计报告生产依赖高危告警 | 已修复 |

### ⚪ P3 小问题/体验

| # | 文件 | 范围 | 标题 | 状态 |
|---|---|---|---|---|
| 25 | [P3-25.md](P3-25.md) | scripts | ERR trap 缺少 set -E，函数内错误不会触发 | 已修复 |
| 26 | [P3-26.md](P3-26.md) | master-script | Telegram 错误消息中 \n 是字面字符 | 已修复 |
| 27 | [P3-27.md](P3-27.md) | frontend | 事件类型 node_notify_failed / node_token_rotated 未翻译 | 已修复 |
| 28 | [P3-28.md](P3-28.md) | frontend | 422 校验错误提示为空或笼统 | 已修复 |
| 29 | [P3-29.md](P3-29.md) | frontend | NodeDetail 任何错误都显示「节点不存在」 | 已修复 |
| 30 | [P3-30.md](P3-30.md) | frontend | Jobs 日志面板在任务被挤出前 200 条后自动关闭 | 已修复 |
| 31 | [P3-31.md](P3-31.md) | backend | 删除不存在的域名/节点仍返回 success | 已修复 |
| 32 | [P3-32.md](P3-32.md) | tooling | 本地开发环境：构建与测试无法直接运行 | 已修复 |
