# PR8 服务器沙箱部署与验收

更新日期：2026-10-29。本文针对服务器 `192.168.3.221`。状态：正式镜像、mTLS Runner、本机与 LAN 合成验收、隔离子 Runner 的崩溃恢复验收均已由用户在真实环境执行通过。用户另已确认 systemctl enable 成功、is-enabled=enabled、is-active=active。服务器沙箱已具备接入条件；控制面真实任务接入与集群 validator 仍待实施。集群 validator 不属于本服务。

## 1. 已验证的基础环境

用户输出确认：Ubuntu 22.04.5、kernel 6.8、nerdctl 2.1.1、containerd 2.1.0、runc 1.1.15；cgroup v2/systemd，AppArmor `nerdctl-default` enforce，seccomp 生效。

专用 containerd namespace 为 `pr8-sandbox`，端点 `/run/containerd/containerd.sock`。namespace 只是对象管理边界，不隔离同一宿主内核和运行时管理权限。

BusyBox 探针镜像摘要为 `sha256:bdf57e528e45e4433820e045b29b4597825a1c9e38353532d90a01445013f82e`。按摘要运行前，需要把完整摘要引用 pull 到该 namespace；只有标签及 RepoDigests 显示不一定能满足 `--pull=never` 查找。

已验证 UID/GID 65534、全部 capabilities 为零、NoNewPrivs=1、Seccomp=2、只读根目录、16 MiB nosuid/nodev/noexec tmpfs、仅 lo、无外部路由、cpu.max=50000/100000、memory.max=134217728、pids.max=32，以及指定凭据/socket 路径不存在。

宿主 timeout 探针返回 137，而非预期的 124，表示等待 CLI 被二级强杀；EXIT trap 后用户确认 `nerdctl ps -a` 与 `ctr tasks list` 均空。本次清理成功，不代表已验证 Runner 崩溃恢复、完整资源攻击隔离或所有凭据路径。

## 2. 本地交付文件

| 文件 | 用途 |
| --- | --- |
| `server/pr8_sandbox/runner.py` | Python 标准库 mTLS HTTPS 服务、持久幂等账本、受限启动、超时和清理 |
| `server/pr8_sandbox/offline.py` | 镜像内固定校验程序，重建规范请求并检查实际容器限制 |
| `deploy/pr8-sandbox/Dockerfile` | 最小工具镜像，仅包含 schema、动作注册表和离线程序 |
| `deploy/pr8-sandbox/runner.example.json` | 配置模板，默认仅监听回环地址 |
| `deploy/pr8-sandbox/pr8-sandbox.service` | systemd 服务模板 |
| `tests/test_sandbox_runner.py` | 纯逻辑与故障路径测试，不代替 Linux 验收 |

宿主 Runner 不需要安装项目全部依赖，仅需 Python 3.10+、nerdctl、ctr。镜像使用 Python 3.12 和固定版本 pydantic。镜像内不包含数据库、模型客户端或 Kubernetes 凭据。

## 3. 先做构建准备检查

在服务器执行：

```bash
python3 --version
openssl version
command -v buildctl
sudo buildctl debug workers
sudo nerdctl --address /run/containerd/containerd.sock --namespace pr8-sandbox images
```

buildctl 客户端存在不等于 BuildKit daemon 可用。若 debug workers 失败，先根据错误配置独立构建环境或在其他机器构建后导入，不能为此调整 kubelet/containerd 服务。沙箱运行不需要 BuildKit 常驻。

需要把本轮源码同步到服务器上的专用源码目录；仅传 Git 仓库代码和部署文件，不传实际 `.env`、数据库文件或证书私钥。没有提交到远端的代码不能通过一次普通 git pull 获得。源码应保持同一版本，尤其是 registry、schema 和 offline 程序。

## 4. 正式工具镜像构建

先选择经审核的 Python 3.12 slim 基础镜像，并取得完整 RepoDigest。以下命令中的占位符必须替换，不能照抄执行：

```bash
# 在项目源码根目录执行；BASE_IMAGE 使用实际镜像摘要。
sudo nerdctl --address /run/containerd/containerd.sock --namespace pr8-sandbox build \
  --build-arg BASE_IMAGE='docker.io/library/python@sha256:REPLACE_WITH_APPROVED_DIGEST' \
  -f deploy/pr8-sandbox/Dockerfile \
  -t pr8-offline:1 .

sudo nerdctl --address /run/containerd/containerd.sock --namespace pr8-sandbox \
  image inspect --format '{{json .RepoDigests}}' pr8-offline:1
```

本地 build 的镜像可能没有可运行的 RepoDigest。此时需要推送至受控镜像仓库，再在 `pr8-sandbox` 按摘要 pull；或者使用经过验证、能够保留摘要引用的 OCI 导出/导入流程。不能用镜像 ID 或随意拼接摘要冒充可运行的仓库摘要，也不能回退到可变标签。

配置仍必须填写完整 `repository@sha256:...` 引用。用户实测出现 ctr 已登记本地 Docker manifest 的摘要引用，但 nerdctl image inspect 对同名引用报 no such image；因此 Runner 读取 ctr images list 的实际 DIGEST，要求该引用的 target 与配置摘要一致，然后创建含完整摘要的专用本地标签并再次核对实际 DIGEST，供 nerdctl 启动。已存在标签若指向错误内容直接拒绝，不覆盖、不回退到 `:1`；每次新执行前重检。该标签不是不可变机制，保护来自内容核对、root 所有配置及受控运行时访问。正式镜像摘要不等于 BusyBox 探针摘要。

## 5. 身份和 TLS 准备

接口只支持双向 TLS，不支持明文 HTTP 或跳过证书校验。准备：

1. 服务器证书及私钥，SAN 包含实际调用的 DNS/IP；证书允许 serverAuth。
2. 专用客户端 CA 公共证书；它只签发给获准调用此 Runner 的控制面客户端，不能直接使用签发大量其他身份的通用 CA。
3. 控制面客户端证书及私钥，允许 clientAuth；客户端还需要信任服务器证书的 CA。

CA 私钥不能部署到 Runner；客户端私钥不能放进沙箱；服务器私钥仅由 root 读取。可使用现有内部 PKI，也可以在下一部署步骤生成专用测试证书。证书内容不应通过聊天传递私钥。

初期监听 `127.0.0.1:9443`，先在服务器本机完成认证拒绝与合法请求测试。需要局域网联调时再改成服务器 LAN IP，先限制防火墙仅允许控制面来源，再启动监听；不直接绑定所有公网接口。

## 6. 安装 Runner

将已同步源码中的 `server/` 目录放到 `/opt/pr8-sandbox/server/`，使用 root 所有、普通用户不可写的文件。Runner 只依赖该目录中的标准库服务代码。随后：

```bash
sudo install -d -m 0755 /opt/pr8-sandbox
sudo install -d -m 0700 /etc/pr8-sandbox /var/lib/pr8-sandbox
sudo install -m 0600 deploy/pr8-sandbox/runner.example.json /etc/pr8-sandbox/runner.json
```

编辑 `/etc/pr8-sandbox/runner.json`：填入与控制面一致的 cluster_id、正式镜像完整摘要、TLS 路径；namespace 初期仅 `k8sagentsystem`。不要把占位符当作实际配置。数据库及锁文件由服务写入 `/var/lib/pr8-sandbox`，不能放到共享可写目录。

安装证书后先验证配置、镜像引用、目录权限，再安装 unit：

```bash
sudo install -m 0644 deploy/pr8-sandbox/pr8-sandbox.service /etc/systemd/system/pr8-sandbox.service
sudo systemctl daemon-reload
sudo systemctl start pr8-sandbox
sudo systemctl status pr8-sandbox --no-pager -l
```

初次验收通过后可执行 `sudo systemctl enable pr8-sandbox`，并以 `sudo systemctl is-enabled pr8-sandbox` 确认开机启用。该 unit 只启动新服务，不重启 containerd/kubelet；enable 不等于已经验证整机重启后的行为。

Runner 当前使用 root 访问已有运行时，这是强宿主管理权限；安全边界依赖固定代码、root 所有配置、专用客户端 CA 和网络访问控制。不能把 root/containerd socket 访问授予 Agent 或接口调用者；namespace 不会缩小 socket 权限。需要更强宿主隔离时应使用独立 VM/主机或另行设计受限执行代理。

## 7. 协议、幂等和超时

`POST /v1/sandbox/validate`，`Content-Type: application/json`，最大 64 KiB，正文为现有 ValidationInput：validation_id、attempt、stage=sandbox、binding。不存在提交自定义命令、镜像、挂载或运行参数的字段。

Runner 重新校验 binding_hash；按 validation_id 持久记录，不同绑定复用同 ID 被拒绝。相同绑定重试返回原阶段结果，并使用当前 attempt 封装，避免重复运行。缓存返回前仍检查当前 scope。重启遇到 RUNNING 先清理，不自动重做；返回 previous_attempt_interrupted，需控制面明确撤回并提交新的任务。

正常执行最长 20 秒；CLI 输出限制 64 KiB。CLI 超时后终止其进程组，再独立删除容器并查询状态；若发现容器，获取 ID 并检查对应 task 已消失。最终还要求该专用 namespace 的 task 列表为空，防止元数据已删但仍有运行任务；因此部署后 namespace 必须专供串行 Runner，不能同时手动运行探针。清理失败返回 unavailable，服务停止接受新任务，RUNNING 记录保留供重启处理；不能返回 passed。数据库及响应失败同样不会作为通过交付。

运行加清理的最坏耗时可能超过控制面当前默认 30 秒，因此此次不改现有 Worker 默认配置或接通 CLI。后续客户端接入应显式匹配预算，例如 HTTP 总调用约 60 秒、Worker timeout 70 秒、lease 100 秒，并实测排队/网络预算；不能只改某一处。服务串行执行，调用端初期并发必须为 1。

报告继续使用 StageResult，含输入绑定、工具版本、正式镜像摘要、实际隔离 checks 和固定请求摘要。程序只做离线结构/请求重建与容器检查，不证明 Kubernetes 接纳、业务健康、策略实时有效或生产执行安全。外部环境变化与报告期限仍由控制面判断。

## 8. 真实验收记录（截至 2026-10-29）

以下为用户提供的真实服务器与 Windows 输出；不把本地单元测试视为真实环境验收。

| 项目 | 结果与边界 |
| --- | --- |
| 正式镜像与隔离自检 | 已通过。固定镜像与 registry 摘要见下表；全部隔离 checks=true。指定凭据路径区分 absent/inaccessible，不能据此推断所有路径均无凭据。 |
| 本机直接执行 | `SMOKE_ALL_PASSED`；扩容/重启、幂等、哈希篡改、额外补丁拒绝与最终清理通过。 |
| 本机 HTTPS | `HTTPS_SMOKE_ALL_PASSED`；合法动作、幂等、篡改/越界拒绝、持久账本及最终 containers/tasks 空表通过。无客户端证书收到 TLS certificate required，合法客户端空 JSON 收到 HTTP 400。 |
| LAN 服务与防火墙 | 已监听 `192.168.3.221:9443`，服务 active；ExecStartPre 成功，专用链允许 loopback 和 `192.168.3.0/24` 继续通过已有策略，其余 DROP。原 Calico/Kubernetes 链保留，mTLS 身份要求不变。 |
| Windows 远程合成调用 | `REMOTE_HTTPS_SMOKE_ALL_PASSED`；mTLS 请求门禁、扩容/重启、幂等、哈希篡改、额外补丁、幂等冲突及越范围拒绝通过。尚非控制面真实工单的自动调用。 |
| 子 Runner 崩溃恢复 | 2026-10-29 用户确认 `RECOVERY_SMOKE_ALL_PASSED`：受限容器启动、强杀测试进程后存在遗留容器、新 Runner 启动清理并标记 INTERRUPTED、同一任务拒绝自动重跑、最终清理全部通过。 |

当前接入参数：

| 参数 | 值 |
| --- | --- |
| 接口 | `https://192.168.3.221:9443/v1/sandbox/validate` |
| 网络来源范围 | `192.168.3.0/24`；仍需获准的客户端证书 |
| cluster_id | `cluster-192-168-3-221` |
| namespace 范围 | `k8sagentsystem` |
| 正式镜像 | `docker.io/library/pr8-offline@sha256:d01f8b872299fad354932451fea7aaf22f8e9283b6b019e57081df5626b3554f` |
| registry_digest | `56f02112d9768623464f2ee89a679bfdbd9282c0f7c2e7474d1a2fe6ef5b35b6` |
| capability_version / tool_version | `pr8-sandbox-runner-1` / `pr8-offline-1` |
| 服务配置 / 账本 | `/etc/pr8-sandbox/runner.json` / `/var/lib/pr8-sandbox/jobs.sqlite3` |
| Windows 客户端凭据目录 | `C:/Users/25189/.k8sagent/pr8-sandbox`；仅当前用户和 SYSTEM 可访问 |
| 测试叶证书到期 | `2026-11-11 20:25:43 Asia/Shanghai`，到期前需要轮换并复验 |

崩溃恢复脚本 `deploy/pr8-sandbox/recovery-smoke.py` 使用独立临时账本和子 Runner，不停止已安装 HTTPS 服务。仅在测试子进程内把离线计算替换为固定 60 秒 sleep，保留镜像和全部启动隔离参数；确认实际遗留容器后，由新 Runner 实例执行恢复。测试不开放自定义命令接口，也不修改实际服务账本。本次留存状态为 `/var/lib/pr8-sandbox/recovery-probe-g28xft0b`，可保留作为验收记录。执行该脚本时不得并发调用沙箱。它验证进程丢失后的恢复核心路径；尚未验证整机重启或真实 systemd 在途崩溃的全部行为。

历史构建问题已解决：旧镜像 `sha256:abc6d21cc37d9db79066113d2f7bd5ab1bf430df8b105b673a5c5184b420f5fc` 因 `/root/.kube` PermissionError 未通过，已由上述正式镜像替代。nerdctl 无法直接解析已导入的摘要引用的问题，通过 Runner 的 ctr 实际摘要核对及专用本地标签桥接解决，不回退到可变 `:1`。

服务器沙箱准备已具备接入条件。剩余事项需分别跟踪：

- 服务开机启用已确认（enabled/active）；整机重启后的服务、防火墙与恢复行为未实测。
- 独立的不受信任客户端证书拒绝，以及真实 Linux 下过大输出、执行超时、清理失败停止接单等故障注入，尚无完整验收记录；已有成功路径不能代替这些检查。
- 控制面远程 adapter、超时/租约预算和真实任务/UI 联调待实现；当前 Worker 默认仍为不可用适配器。
- 集群 validator、受限身份、dry-run 准入和真实集群验收待实施。沙箱通过不等于整个 PR8 完成，PR8 仍不启用实际修复。

## 9. 停止与维护

停止新服务使用 `sudo systemctl stop pr8-sandbox`。进程退出不保证容器已消失，随后必须检查专用 namespace 的 containers/tasks，按账本中具体容器名定点处理；禁止全局 prune 或清理 `k8s.io` / `k8sagent-infra`。

账本包含诊断输入的哈希与脱敏结果，应限制读取并规划保留期，不自动删除以免破坏幂等。证书轮换、镜像/registry 升级需停单、处理在途任务、更新版本并重新验收；不在任务中途切换镜像标签。
