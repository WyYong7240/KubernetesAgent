# PR7：本地单账号身份、权限与审计

日期：2026-10-24。部署目标为单人本机／局域网使用，无 OIDC、无多租户。PR6/PR6A 基线为本地 `dev` 的 `bf4319c`。本轮不实现 PR8 校验、PR9 审批业务、集群写执行或 RAG。

代码已提交到本地 `dev`：`8021a85`（未推送远端）。2026-10-27 更新：当前环境已完成正式账号初始化、业务库迁移与运行账号切换，工作台真实登录、Chat 和只读采集通过；新环境工单全链路、局域网 HTTPS 工作台及真实 DAGGER 发送联调尚待验证。下一开发阶段为 PR8。下文 2026-10-24 隔离验收记录保留为历史证据，不代表本轮重新运行。

## 2026-10-27 当前环境启用记录

- PostgreSQL 16 已迁至 `192.168.3.221:5432`，由独立 containerd namespace `k8sagent-infra` 中的 nerdctl 容器运行，使用持久数据卷；本机应用通过局域网直连。新库未恢复旧 WSL 历史数据。
- 用户提供业务库 `20261024_0010 (head)` 与 Checkpoint 准备成功输出，完成 `local-owner` 密码初始化；本机实查控制面、Agent 和 Checkpoint 的受限运行身份安全检查通过。四张审计/计划/策略表可读且无 UPDATE 权限。
- 用户授权、采集和 Agent 白名单均包含 `social-network,k8sagentsystem`。用户确认工作台真实登录、Chat 列出测试 Deployment/Pod；只读采集返回 `completeness=complete`、`errors=[]`。
- 排查并解决配置未同步重启造成的 Chat 401：旧控制面签发的会话版本与新 Agent 配置不一致，重启控制面后认证检查通过；临时验证会话已清理，未调用模型进行认证探针。后续用户再次确认 Chat 查询成功。
- 当前工作台使用本机回环入口，未部署或验收跨设备 HTTPS 登录。事件入库、采集、诊断与候选展示在新库上的完整链路尚待复验，DAGGER 正式发送端未建设。本轮未重跑历史全量回归或全部浏览器用例。

## 交付内容

- 默认 `AUTH_MODE=local`：单个本地账号，scrypt 密码哈希、随机服务端会话、数据库仅存 Cookie token 的 SHA-256；HttpOnly / SameSite=Strict Cookie、CSRF、精确 Origin 校验、退出撤销、过期、密码/权限配置变更使旧会话失效。五次失败后全局锁定一分钟，跨进程共享限速事实。
- `AUTH_MODE=development` 需显式设置，只接受回环连接及允许的 Host/Origin；不再以 APP_ENV 代替身份认证。开发模式也使用后端固定 actor，不信任 `X-Actor-Id`。
- viewer 读取，operator 操作工单与 Chat，admin 管理处理策略；approver 作为 PR9 的角色基础，本轮没有审批入口。角色按显式配置组合，admin 不隐式绕过所有检查。
- 授权绑定单个 cluster 及明确 namespace 白名单。工单列表、目录和总数在 SQL 分页前过滤；没有有效范围或包含越范围事件的工单不可见。越范围和不存在的工单统一 404；无身份 401，无动作权限 403。
- 所有 PR6A 阶段动作复用认证与范围检查。人工决策审计 actor 从可信主体产生，审计详情包含服务端 request ID；处理策略追加独立安全事件，与配置同事务持久化。登录、退出及 DAGGER 接收也保留安全事件。
- Agent 内部接口在 local 模式强制独立服务 token，解析为 `control-plane` 服务主体，按 submit/read/cancel/ensure 授权；提交范围和持久 Session/Run 范围再次校验。服务凭据不能访问个人 Chat，不能替代用户登录或未来审批身份。
- 普通 Chat 增加服务端 `owner_id`，唯一索引改为 owner/thread；同名客户端 thread 不能读取他人或未认领旧会话。只读工具同时检查部署白名单与用户范围。工单 Session 继续按工单授权，不改成个人私有会话。
- DAGGER 新签名协议绑定单一来源、key ID、时间戳、请求 UUID 与原始请求体；支持密钥重叠轮换、时间窗、持久去重和事件幂等重试。提供独立测试发送器，不宣称已经完成正式 DAGGER 发送机制。
- 新增迁移 `20261024_0010`：auth_sessions、login_throttles、security_events、ingress_receipts，以及 AgentSession 归属和范围。既有消息原样保留，旧工单 Session 从既有 Run 回填范围，普通 Chat 不自动认领。有身份记录时拒绝有损降级。
- 审计、处理策略和安全事件具有 PostgreSQL 追加保护；部署 SQL 收回运行角色对审计/计划/策略的修改权限。local 模式 API、Worker、Dispatcher 和 Runner 启动校验运行账号，拒绝 superuser、表 owner、owner 角色成员、CREATE/审计改删权限或临时 SET ROLE 冒充的账号。
- Alembic 支持独立 `MIGRATION_DATABASE_URL`。local 模式的 LangGraph 不再运行建表 setup，需先以迁移凭据准备 Checkpoint，再授权运行账号。
- 请求实际字节数限制、结构化请求日志及响应 request ID；日志不记录 Cookie、token、完整 URL/查询参数或请求体。CORS 使用显式来源，允许凭据与 CSRF 头。
- 前端登录/退出、401/403、角色动作提示、账号分区的本地历史、多标签退出通知；不再填写操作者。旧浏览器会话仅在用户明确确认归属后导入，保留原键和值。

## 首次启用本机账号

本轮没有覆盖现有 `.env`、替你选择正式密码、变更现有业务库账号或重启现有服务。以下步骤用于正式切换；隔离验收已验证同样的运行账号及认证链路。

1. 停止旧 API、Worker、Agent、Runner 和 Dispatcher，保留现有 `.env` 和数据库备份。
2. 在 `.env` 配置 `MIGRATION_DATABASE_URL` 为现有专用迁移／数据库 owner 连接。运行 `python -m alembic upgrade head`。
3. 使用 LangGraph Checkpointer 时，运行 `python -m app.security.prepare_checkpoints`，用迁移凭据准备原 schema 的 Checkpoint 表。
4. 数据库管理者创建独立的 LOGIN 运行角色，使用私有密码；不能授予 owner/superuser 或迁移角色成员关系。随后执行 `deploy/pr7-runtime-grants.sql`，指定 schema 和运行角色。数据库管理员自身的管理操作由 PostgreSQL/运维日志留存，不视为应用审计不可变权限的一部分。
5. 将 `DATABASE_URL` 与可选 `AGENT_DATABASE_URL` 改成运行角色连接，保持迁移连接单独配置。Agent、控制面在本轮共享同一 PostgreSQL schema，以便使用持久登录会话；拆成独立数据库需要另做可信用户会话交换协议。`AGENT_SERVICE_CHECKPOINT_DSN` 为空时从运行连接推导；不能在其中保留迁移/owner 凭据。
6. 在本机终端执行 `python -m app.security.bootstrap`，交互设置至少 12 字符的密码。工具只将哈希和随机服务凭据写入已忽略的 `.env`，不打印秘密。默认用户名 `local-owner`。密码轮换用 `--rotate-password`。
7. 核对 cluster/namespace 与现有 CONTEXT 白名单一致。回环开发入口默认 `http://127.0.0.1:5173` / `http://localhost:5173`，`AUTH_COOKIE_SECURE=false`；后端继续绑定 127.0.0.1。按 README 启动原有五个后台进程和前端，在登录页输入本地账号。

修改 `.env` 中账号、密码哈希、角色或 cluster/namespace 后，必须同步重启控制面 API 和 Agent API，以及使用这些配置的后台进程，再重新登录。这些配置参与会话版本校验，且各进程在启动时加载配置；仅重启 Agent 会造成旧控制面仍能登录、Chat 却返回 401 并回到登录页。不要通过禁用认证或忽略 401 处理此问题。

角色准备示例（以数据库 owner 执行，密码通过数据库客户端的安全交互设置）：

```sql
CREATE ROLE k8s_agent_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
-- 在 psql 使用 \password k8s_agent_runtime 交互设置密码。
```

```powershell
psql <迁移连接> -v schema_name=public -v runtime_role=k8s_agent_runtime -f deploy/pr7-runtime-grants.sql
```

公开端口与账号密码不是同一配置：跨设备局域网访问需配置 HTTPS 同源反向代理，转发 `/api/v1` 到控制面、`/api/chat` 到 Agent，并将准确 HTTPS 来源加入 AUTH_ALLOWED_ORIGINS、设置 AUTH_COOKIE_SECURE=true。不要向局域网开放 development 身份。后端默认保持回环；确需跨域构建时，控制面 CORS_ORIGINS 也必须显式允许前端来源，Cookie 仍受浏览器 SameSite 规则约束，推荐同源入口。

## 历史迁移与会话约定

- 工单历史通过既有工单绑定与范围访问，无需认领。没有 Run 的旧空 Session 在授权 ensure/首次分析时补齐范围。
- 普通 Chat 的旧 owner_id 保持 NULL。确认旧会话均属于当前单人账号后，运维可运行 `python -m app.security.bootstrap --claim-legacy-chat local-owner --confirm-owned-history`，在同事务绑定并记录安全事件。同名新会话冲突会使整个迁移回滚，不合并或覆盖内容。
- 浏览器旧 localStorage 键原样保留；对话设置中有明确确认归属的导入按钮，仅复制到账号分区，不自动读入其他账号。此操作不代替服务端历史认领。
- 退出后所有工作台组件卸载，其他标签页通过 BroadcastChannel 隐藏工作台；已保存的浏览器历史仍留在当前账号分区，服务器授权仍是访问数据库历史的依据。此功能不等同于防止拥有本机文件/开发者工具访问权的人读取浏览器存储。

## DAGGER 接收协议 v1

`POST /api/v1/root-cause-events`，Content-Type 为 application/json，事件 source 必须为 dagger，scope 必须在接收端授权范围内。

| 请求头 | 值 |
| --- | --- |
| X-Dagger-Key-Id | 配置中的 key ID |
| X-Dagger-Timestamp | 十位 Unix UTC 秒，默认允许与接收端相差 300 秒 |
| X-Dagger-Request-Id | 小写规范 UUID，每个 HTTP 尝试新生成 |
| X-Dagger-Signature | `v1=` 加 HMAC-SHA256 小写十六进制 |

签名消息是以下 UTF-8 前缀后直接拼接**原始请求体字节**；每个换行均为 LF，body 后不额外添加换行：

```text
v1\n{key_id}\n{timestamp}\n{request_id}\ndagger\n{raw_body_bytes}
```

`DAGGER_SIGNING_KEYS=新key:secret,旧key:secret` 可重叠轮换，接收端接受所有已配置 key；窗口结束后移除旧 key。重复 HTTP request ID 返回 409；有效重试需新 timestamp/request ID/签名，并保持相同 external_event_id，既有事件仍返回同一工单及 deduplicated=true。

持久 receipt 表示“已通过入口认证的 HTTP 尝试”，不表示事件业务插入一定成功。后续格式校验/业务失败也应使用新请求 ID 重试。receipt 保留至少两倍签名窗口再加一分钟；过期签名始终先拒绝。该窗口不以事件 occurred_at 判定，历史告警也可以通过当前时间签名提交。

测试发送器：`python -m app.security.send_event examples/root-cause-event.json`。发送器从本地环境读取 key，不打印密钥。真实 DAGGER 发送联调尚未进行，因为其发送机制尚未建设。

## 验收与限制

- 真实 PostgreSQL 全量回归 **317 passed**（200.19 秒）；PR7 配置、认证及上下文定向回归 33 passed。覆盖从 PR6A 迁移保留旧个人会话和消息，空库迁移以及 ORM 一致性。
- 四进程 HTTP 验收通过：独立 LOGIN 运行角色、标准应用启动权限检查、录制分析 DIAGNOSED、工单会话代理、新签名事件和重复幂等、登录/退出。私有 schema、角色和子进程均清理。
- 无头 Chrome 真实后端登录联调通过：错误密码、正确登录、刷新保持会话、带真实 Cookie/CSRF 的 Chat、退出、多标签同步退出、旧浏览器会话确认导入及刷新后的不可见性；1440×1000 桌面与 390×844 手机检查，页面脚本错误为 0。
- 既有 PR6 计划页面及 PR6A 三轮会话浏览器回归通过（合成 API 替身、桌面/手机、刷新保留历史和脚本注入净化）；原交付截图保持不变。前端生产构建通过。
- 合成上下文、录制诊断及明确标识的 Chat 测试替身验证协议，不代表真实模型诊断质量或 DAGGER 生产发送链路。没有调用真实模型、访问集群或执行候选。
- 独立真实 LOGIN 运行角色验证能够追加安全事件、不能 UPDATE/DELETE/TRUNCATE 审计，owner 成员关系会被启动检查拒绝。空库升级和 ORM 一致性纳入现有 PostgreSQL 回归。
- 2026-10-24 隔离验收时，本地正式账号初始化、业务库迁移/账号切换及局域网 HTTPS 入口尚未完成；2026-10-27 的账号与数据库切换进展以本文开头的当前环境启用记录为准，局域网 HTTPS 工作台仍待部署验收。

截图：[登录桌面](images/pr7-login.png)、[登录手机](images/pr7-login-mobile.png)、[认证后 Chat](images/pr7-session.png)。

复验命令：

```powershell
python -m pytest -q  # PostgreSQL 项需 TEST_DATABASE_URL；角色权限测试需测试库管理能力
npm run build --prefix k8sAgentUI
python tests/pr7_process_smoke.py --browser  # NODE_PATH 中需 playwright，系统安装 Chrome
```

PR7 浏览器/进程脚本使用随机私有 schema 和临时运行角色，不修改既有业务工单、当前 .env 或常驻进程。历史 PR5/PR6A 的真实模型脚本须显式 AUTH_MODE=development 并保持回环运行；它们不是 PR7 身份边界的验收。
