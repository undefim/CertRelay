# 修复 Issue 列表

每个文件是一个独立的 issue，可以单独分配给 Agent。待修复的 issue 放在本目录，已修复的移到 [`done/`](done/)。

- 第一轮（#1–#33）：2026-12-02 全项目代码审查，已全部修复，存放在 `done/`。
- 第二轮（#34–#40）：2026-12-02 修复复核时发现的回归和遗留问题，已全部修复。
- 第三轮（#41–#46）：2026-12-03 第二轮修复复核时发现的遗留问题，待修复。

## 给修复 Agent 的约定

- 一次只处理一个 issue 文件；完成后把文件头部的 `状态` 改为 `已修复`，加一行 `- 修复提交：<hash>`，再用 `git mv` 把文件移到 `done/`，并更新本页的两张表。
- 只改 issue 列出的文件及其直接相关的文件；发现新问题时新建 issue 文件（编号从 #47 起），不要顺手扩大改动范围。
- 涉及同一文件的 issue 不要并行修复（见下方「冲突提示」）。
- 验证方式：后端 `cd web/backend && python -m pytest`（依赖见 `requirements-dev.txt`）；前端 `cd web/frontend && npm run check`；Shell 先 `bash -n <script>` 和 `shellcheck`，再运行 `tests/*.sh`。

## 冲突提示（待修复 issue 中改同一文件的，建议串行）

- `cert-node-pull.sh`：#42 #43 #45（三者都改部署和提交流程，建议同一个 Agent 按 #43 → #42 → #45 的顺序修复）
- `cert-node-agent.sh`：#42
- 改动 agent 或 pull 脚本的 issue（#42 #43 #45）合入后，要递增 `AGENT_VERSION` 并重新签名；如果 #44 先合入，还要同时更新提交到仓库的 manifest。
- `web/backend/app/agent_release.py`：#44
- `web/backend/app/routers/auth.py`、`docker-compose.yml`：#41
- `web/frontend/src/pages/NodeDetail.tsx`、`package.json`：#46

建议顺序：#44 先修（以后忘记递增版本会被测试拦下）→ #43 → #42 → #45；#41、#46 与上述 issue 不冲突，可以并行。

## 待修复

### 🟠 P1 可靠性/数据一致性

| # | 文件 | 范围 | 标题 | 状态 |
|---|---|---|---|---|
| 41 | [P1-41.md](P1-41.md) | backend/deploy | 反向代理后登录限流仍会全员共享，且没有账号维度和 IPv6 聚合 | 待修复 |
| 42 | [P1-42.md](P1-42.md) | node-agent | systemd-run --service-type=exec 在 systemd < 240 上失败，证书停止更新 | 待修复 |
| 43 | [P1-43.md](P1-43.md) | node-agent | 提交中断后 .deploy-completed.* 目录残留旧私钥且从不清理 | 待修复 |

### 🟡 P2 安全加固 / 工程

| # | 文件 | 范围 | 标题 | 状态 |
|---|---|---|---|---|
| 44 | [P2-44.md](P2-44.md) | release/tooling | AGENT_VERSION 是否递增没有自动检查；CRLF 检出会误报 | 待修复 |

### ⚪ P3 小问题/体验

| # | 文件 | 范围 | 标题 | 状态 |
|---|---|---|---|---|
| 45 | [P3-45.md](P3-45.md) | node-agent | 逐域名提交后每个域名都会 reload 一次 nginx；CERT_SYNC_CHANGED_DOMAINS 语义变了 | 待修复 |
| 46 | [P3-46.md](P3-46.md) | frontend | 节点在详情页打开时被删除，后台刷新 404 后仍显示旧数据；前端无测试 | 待修复 |

## 已修复（`done/`）

| # | 优先级 | 文件 | 标题 | 修复提交 |
|---|---|---|---|---|
| 1 | P0 | [P0-01.md](done/P0-01.md) | SECRET_KEY 默认值可被利用伪造管理员 token | `f848a32` |
| 2 | P0 | [P0-02.md](done/P0-02.md) | 全局 401 处理导致输错当前密码即被登出 | `4ec7924` |
| 3 | P0 | [P0-03.md](done/P0-03.md) | Settings 加载失败时保存会用空值覆盖配置 | `db2cd1e` |
| 4 | P0 | [P0-04.md](done/P0-04.md) | 节点 agent 网络卡住会永久挂起，停止同步 | `f7c51da`、`cb202af` |
| 5 | P0 | [P0-05.md](done/P0-05.md) | resolve_domain_names_from_ids 空结果仍返回一个空元素 | `3e80aaa`、`6986662` |
| 6 | P0 | [P0-06.md](done/P0-06.md) | 备份清理会删掉所有 fullchain 备份 | `fa1386f`、`6986662` |
| 7 | P0 | [P0-07.md](done/P0-07.md) | 域名与 DNS 凭据 key 缺少校验（路径穿越 / shell 注入） | `7f5c5d5`、`cb202af`、`e1818d7` |
| 8 | P1 | [P1-08.md](done/P1-08.md) | 节点写入证书非原子，nginx -t 失败时不回滚 | `9a4b845`、`ff4c9c7`、`6986662`、`18236cd` |
| 9 | P1 | [P1-09.md](done/P1-09.md) | 删除证书时先删文件再 nginx -t，失败无恢复 | `ff4c9c7`、`6986662` |
| 10 | P1 | [P1-10.md](done/P1-10.md) | 每次运行都会清空日志文件 | `ee270f1` |
| 11 | P1 | [P1-11.md](done/P1-11.md) | 证书目录 glob 会误匹配子域名证书 | `3a307f6` |
| 12 | P1 | [P1-12.md](done/P1-12.md) | events / jobs 表无限增长 | `026781d` |
| 13 | P1 | [P1-13.md](done/P1-13.md) | ACME 互斥检查存在竞态 | `b20f97a` |
| 14 | P1 | [P1-14.md](done/P1-14.md) | 节点拉 bundle 时每次都运行 acme.sh --install-cert | `84f125f` |
| 15 | P1 | [P1-15.md](done/P1-15.md) | 编辑 DNS 渠道切换 provider 后凭据被清空且不校验 | `0424c15`、`fe86762` |
| 16 | P1 | [P1-16.md](done/P1-16.md) | 域名批量操作部分失败后不刷新列表 | `4567ba4` |
| 17 | P1 | [P1-17.md](done/P1-17.md) | 上传失败时 master 不清理暂存私钥 | `4128ae3`、`6986662` |
| 18 | P2 | [P2-18.md](done/P2-18.md) | 登录无限流；修改密码后旧 token 仍有效 | `32b98ca`、`e1818d7` |
| 19 | P2 | [P2-19.md](done/P2-19.md) | SSE 通过 URL query 传递管理员 token | `c73cfab`、`e1818d7` |
| 20 | P2 | [P2-20.md](done/P2-20.md) | 所有节点都拿到完整 WebDAV 读写凭据 | `26f44b5` |
| 21 | P2 | [P2-21.md](done/P2-21.md) | 密钥通过 curl 命令行参数传递，ps 可见 | `1fb3781`、`6986662` |
| 22 | P2 | [P2-22.md](done/P2-22.md) | agent 升级包无签名，compose 默认明文 HTTP | `44ee6ad`、`e1818d7`、`be2c7ec`、`abddc66` |
| 23 | P2 | [P2-23.md](done/P2-23.md) | 容器以 root 运行、acme.sh 版本未固定、systemd 加固不足 | `5c8667c`、`18236cd`、`abddc66` |
| 24 | P2 | [P2-24.md](done/P2-24.md) | 心跳 IP 无条件信任 X-Forwarded-For | `33c2bcd`、`e1818d7` |
| 25 | P3 | [P3-25.md](done/P3-25.md) | ERR trap 缺少 set -E，函数内错误不会触发 | `e8dfff5` |
| 26 | P3 | [P3-26.md](done/P3-26.md) | Telegram 错误消息中 \n 是字面字符 | `f3fd11a` |
| 27 | P3 | [P3-27.md](done/P3-27.md) | 事件类型 node_notify_failed / node_token_rotated 未翻译 | `faebe0b` |
| 28 | P3 | [P3-28.md](done/P3-28.md) | 422 校验错误提示为空或笼统 | `1352da6` |
| 29 | P3 | [P3-29.md](done/P3-29.md) | NodeDetail 任何错误都显示「节点不存在」 | `17fada4`、`e1818d7` |
| 30 | P3 | [P3-30.md](done/P3-30.md) | Jobs 日志面板在任务被挤出前 200 条后自动关闭 | `3c1fd10`、`e1818d7` |
| 31 | P3 | [P3-31.md](done/P3-31.md) | 删除不存在的域名/节点仍返回 success | `fe56dfa` |
| 32 | P3 | [P3-32.md](done/P3-32.md) | 本地开发环境：构建与测试无法直接运行 | `f30ced9`、`abddc66` |
| 33 | P2 | [P2-33.md](done/P2-33.md) | 前端依赖审计报告生产依赖高危告警 | `9796616` |
| 34 | P1 | [P1-34.md](done/P1-34.md) | ACME 写锁不等待，节点拉取证书时签发/续期立即失败 | `bac12b6` |
| 35 | P1 | [P1-35.md](done/P1-35.md) | 登录限流可被利用把管理员锁在门外；代理 IP 配置缺省导致全员共享限流 | `7ca7ad1` |
| 36 | P0 | [P0-36.md](done/P0-36.md) | systemd ProtectSystem=strict 导致非标准 nginx 环境证书悄悄停止更新 | `10781c7` |
| 37 | P3 | [P3-37.md](done/P3-37.md) | 后台刷新失败一次就把已加载的页面替换成错误页 | `2559839` |
| 38 | P1 | [P1-38.md](done/P1-38.md) | AGENT_VERSION 未递增，已部署节点收不到后续 agent 修复；工作区还有未提交的脚本改动 | `f50f17d` |
| 39 | P2 | [P2-39.md](done/P2-39.md) | 旧节点迁移路径不完整（无 WebDAV 回退、http master 无法手动更新、公钥未下发） | `8d9b0e4` |
| 40 | P3 | [P3-40.md](done/P3-40.md) | 节点同步 15 分钟超时预算偏紧，慢 master 下可能无限回滚 | `c4d4c0b` |
