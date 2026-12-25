# KubePilot DevOps v1.0.0

KubePilot DevOps 是面向 Kubernetes 集群的轻量化自动发布与运维平台，提供资源监控、Kubernetes 资源管理、镜像构建、滚动发布与回滚、告警通知、人员和值班管理、操作审计等能力。平台通过 Helm 部署到 Kubernetes，后端使用 Python/FastAPI，持久化数据存储在 MySQL。

人员资料支持维护中文名、登录用户名、邮箱和手机号；新增人员时上述字段、角色及初始密码均为必填，邮箱和手机号会进行格式校验。手机号采用中国大陆常用规则 `^1[3-9][0-9]{9}$`：11 位数字、以 1 开头、第二位为 3–9，不接受区号、空格、括号或连字符。编辑历史未填写手机号的人员时可留空，填写后必须满足同一规则。用户使用用户名登录，页面、操作记录和值班信息优先显示中文名，并保留登录用户名便于审计追溯。值班日程按月展示轮班覆盖，并在当天详情中提供值班人员手机号和直接拨号入口。

详细业务能力请阅读 [docs/FUNCTIONS.md](docs/FUNCTIONS.md)。

人员邮箱支持 `.com`、`.cn`、`.com.cn` 等多级域名，例如 `user@example.com.cn`；校验的是邮箱格式，不验证邮箱是否真实存在。新增和编辑人员共用格式校验。

## 1. 交付物

```text
devops/
├── app/                         # Python 后端与前端静态资源
├── chart/devops-platform/       # Helm Chart 源码
├── dist/                        # 本地离线交付物（不提交 Git）
│   ├── kubepilot-devops-v1.0.0.tar.gz
│   ├── devops-platform-1.0.0.tgz
│   └── kubepilot-devops-v1.0.0-offline-linux-amd64.tar.gz
├── deploy.sh                    # 新环境一键部署入口
├── images/                      # 离线包内的3类镜像及校验清单（不提交 Git）
├── docs/FUNCTIONS.md            # 详细功能说明
├── scripts/                     # 配置生成、安装、导入镜像等脚本
├── sql/init.sql                 # MySQL 5.7.22+/8.0 初始化结构
├── tests/                       # 自动化测试
├── Dockerfile
├── requirements.txt
├── values-private.example.yaml  # 私密配置模板，不含真实密码
└── README.md
```

平台显示版本和镜像标签为 `v1.0.0`；Helm Chart 包版本遵循 SemVer，使用 `1.0.0`。

## 1.1 新手一键部署

新环境推荐使用完整离线包。将 `kubepilot-devops-v1.0.0-offline-linux-amd64.tar.gz` 复制到能管理目标集群的 Linux 管理机，放置目录可以自行选择。解压后只需运行一个部署命令：

```bash
tar -xzf kubepilot-devops-v1.0.0-offline-linux-amd64.tar.gz
cd kubepilot-devops-v1.0.0
bash deploy.sh --offline
```

向导会校验镜像包、识别集群的全部节点和容器运行时，通过 SSH 导入镜像，再创建 namespace、Secret、平台 Deployment 和节点监控 DaemonSet，等待就绪后显示访问地址。仅适用于新环境首次安装；发现已有同名 Release 或平台 ClusterRole 时停止，避免修改已有安装。已有私密配置可以复用，不会重新生成密钥。

按提示填写即可：

1. 数据库地址、端口、用户名、数据库名和密码。
2. 管理员邮箱及初始密码。密码至少 8 位，必须包含大写字母、小写字母、数字和特殊字符；直接回车可自动生成。
3. 确认目标集群和节点清单，输入 `yes` 开始部署。离线模式无需填写镜像仓库或 Registry Secret。

部署完成后默认访问 `http://<任一可达节点IP>:30088`。初始用户名和密码保存在生成的 `values-private.yaml` 的 `security` 字段中；文件使用 JSON 格式保存，Helm 可直接将其作为 YAML 读取。向导本身只使用 Python 标准库，无需 pip、npm 或公网。

先准备好 Kubernetes、`kubectl`、Helm 3、Python 3.6+、外部 MySQL，以及管理机到全部节点的 SSH 免密登录。需事先通过 SSH 确认每台节点的主机指纹；默认使用 root、22 端口。节点需要 Bash、gzip，以及其 Kubelet 实际使用的 `ctr` 或 Docker CLI。脚本不会安装或替换这些工具，也不会创建 MySQL 账号。MySQL 账号需具备建库/建表权限，或请 DBA 按第4节提前准备数据库和账号。

离线包包含平台及监控共用的 `kubepilot-devops:v1.0.0`、`alpine/git:2.49.1` 和 `gcr.io/kaniko-project/executor:v1.24.0-debug`，适用于 Linux amd64 节点。数据库、K8S 基础设施及业务项目使用的 Node/JDK/Maven 等编译镜像和依赖不在包内。详细步骤和参数见 [新环境离线部署](docs/OFFLINE_INSTALL.md)。

若使用已有私有仓库，可运行 `bash deploy.sh --online`，按提示填写实际镜像地址和可选仓库账号密码；Chart 自动创建并关联镜像拉取 Secret。示例镜像地址不能直接使用。

## 2. 系统架构

```text
浏览器 -> Service/Ingress -> KubePilot Deployment -> MySQL 5.7.22+/8.0
                              │
                              ├─ Kubernetes API：资源、发布、构建、监控
                              └─ 通知网关：邮件/飞书/钉钉/企业微信/电话

每个 Kubernetes 节点：devops-platform-monitor DaemonSet
                      └─ CPU、内存、指定挂载路径磁盘使用率
```

平台 Pod 使用 ServiceAccount 访问 Kubernetes API。节点监控使用 DaemonSet，不依赖 metrics-server；若集群具备 metrics-server，Pod 资源指标也可由 Kubernetes Metrics API 提供。

## 3. 环境要求

- Kubernetes 1.24 或更高版本。
- `kubectl` 已配置并能访问目标集群。
- Helm 3 已安装；本项目不会安装或替换 Helm。
- 一键向导使用 Python 3.6+ 标准库；不需要在管理机安装平台的 requirements.txt。
- MySQL 5.7.22+ 或 8.0，平台 Pod 到数据库地址和端口网络可达。初始化 SQL 使用两者通用的 `utf8mb4_unicode_ci` 排序规则。
- 构建镜像时，构建 Pod 能访问 Git、基础镜像仓库和目标私有镜像仓库。
- 在线部署需要集群能拉取你自己的私有仓库镜像（例如 `registry.example.com/team/kubepilot-devops:v1.0.0`），或提前创建私有仓库 Secret。
- 离线部署需要将镜像导入每个可能调度平台 Deployment/DaemonSet 的节点。
- 建议至少预留 2 CPU、2 GiB 内存；实际 requests/limits 可在 values 中调整。

## 4. 数据库初始化

`sql/init.sql` 与当前数据模型一致，兼容 MySQL 5.7.22+/8.0 和 UTF8MB4。使用具备建库建表权限的账号执行：

```bash
mysql -h <数据库地址> -P <端口> -u <用户名> -p < sql/init.sql
```

脚本默认创建 `kubepilot_devops`。平台启动时仍会执行幂等的建表检查；生产环境建议由 DBA 预先执行 SQL 并留档。初始化 SQL 不含真实密码、管理员明文密码或通知密钥；平台首次启动会根据 Helm 私密配置创建管理员和内置通知模板。管理员后续创建的新用户会标记为“待首次改密”，用户完成改密前不能访问业务接口。初始密码、管理员重置密码和用户首次登录设置的新密码均须至少 8 位，并同时包含大写字母、小写字母、数字和特殊字符（空格不算特殊字符）。已有数据库升级时，平台会自动增加首次改密状态字段，历史账号保持可正常登录。

首次初始化的 `admin` 是系统保护管理员：允许更新邮箱和密码，但不能删除、停用或取消管理员权限。平台提供测试、研发、运维、管理员四种角色；管理员可在“系统管理 → 权限管理”按用户覆盖角色默认菜单。权限管理页面、权限目录和权限修改接口仅管理员可访问，管理员账号固定拥有全部权限。操作审计仅管理员可见，并支持单条删除、勾选批量删除和清空全部；所有清理操作本身也会继续留下一条审计记录。

建议创建独立应用账号而非长期使用 root：

```sql
CREATE USER 'kubepilot'@'%' IDENTIFIED BY '<强密码>';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX
  ON kubepilot_devops.* TO 'kubepilot'@'%';
FLUSH PRIVILEGES;
```

## 5. 生成私密配置

不要把密码和密钥写入公开 values，也不要提交 `values-private.yaml`：

```bash
export PROJECT_DIR=/path/to/kubepilot
cd "$PROJECT_DIR"
export DB_PASSWORD='<数据库密码>'
export ADMIN_PASSWORD='<初始管理员密码>'   # 省略时自动生成
bash scripts/generate-values.sh
chmod 600 values-private.yaml
```

根据环境补充完整配置：

```yaml
database:
  host: db.example.internal
  port: 3306
  user: kubepilot
  name: kubepilot_devops
  password: "REPLACE_ME"

security:
  secretKey: "REPLACE_WITH_RANDOM_SECRET"
  encryptionKey: "REPLACE_WITH_FERNET_KEY"
  adminUsername: admin
  adminPassword: "REPLACE_ME"
  adminEmail: admin@example.com

image:
  repository: registry.example.com/team/kubepilot-devops
  tag: v1.0.0
  pullPolicy: IfNotPresent

imagePullSecrets:
  - name: registry-pull-secret

app:
  displayTimezone: Asia/Shanghai
```

`encryptionKey` 用于加密 Git、Harbor、邮件和 Webhook 敏感配置，投入使用后不能随意更换。数据库备份与该密钥必须配套保管。

创建私有仓库拉取 Secret：

```bash
kubectl -n devops-platform create secret docker-registry registry-pull-secret \
  --docker-server=registry.example.com \
  --docker-username='<Registry 用户>' \
  --docker-password='<Registry 密码或令牌>'
```

## 6. 在线部署

部署前检查：

```bash
helm lint chart/devops-platform -f values-private.yaml
helm template devops-platform chart/devops-platform \
  -n devops-platform -f values-private.yaml > /tmp/devops-rendered.yaml
```

安装或升级：

```bash
export PROJECT_DIR=/path/to/kubepilot
cd "$PROJECT_DIR"
NAMESPACE=devops-platform \
RELEASE=devops-platform \
VALUES_FILE="$PWD/values-private.yaml" \
bash scripts/install.sh
```

也可使用打包 Chart：

```bash
helm upgrade --install devops-platform ./dist/devops-platform-1.0.0.tgz \
  --namespace devops-platform --create-namespace \
  --values ./values-private.yaml --wait --timeout 10m
```

检查状态：

```bash
kubectl -n devops-platform get deployment,pods,svc,daemonset
kubectl -n devops-platform rollout status deployment/devops-platform --timeout=5m
kubectl -n devops-platform logs deployment/devops-platform --tail=200
```

## 7. 离线镜像部署

推荐直接使用第1.1节的完整离线包，在管理机执行以下命令，自动把全部3类镜像导入每个节点：

```bash
bash deploy.sh --offline
```

如果需要手动导入，`scripts/import-image.sh` 支持 containerd 和 Docker。containerd 导入至 `k8s.io` namespace。示例：

```bash
bash scripts/import-image.sh images/platform.tar.gz --runtime containerd --image kubepilot-devops:v1.0.0
bash scripts/import-image.sh images/git.tar.gz --runtime containerd --image alpine/git:2.49.1
bash scripts/import-image.sh images/kaniko.tar.gz --runtime containerd --image gcr.io/kaniko-project/executor:v1.24.0-debug
```

默认 containerd socket 为 `/run/containerd/containerd.sock`；也支持检测 K3s、MicroK8s 的 socket。发现多个 socket 时须用 `--address` 指定 Kubelet 实际使用的路径。离线向导根据 Kubernetes 节点信息选择运行时，并对每个镜像执行校验。它固定使用 `IfNotPresent` 和空 `image.digest`，不依赖公网仓库；平台和节点监控共用同一平台镜像。手工导入后也应保证镜像名称与 Chart 中的一致。

## 8. 服务访问与 Ingress

默认 Service 是 NodePort `30088`，访问 `http://<可达节点IP>:30088`。平台容器监听 8080 不会修改任何业务应用端口；发布功能只更新业务 Deployment 镜像。

生产建议启用 TLS Ingress：

```yaml
ingress:
  enabled: true
  className: nginx
  hosts:
    - host: devops.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: devops-platform-tls
      hosts: [devops.example.com]
```

## 9. 关键 Helm 参数

| 参数 | 默认值 | 说明 |
|---|---:|---|
| `replicaCount` | `1` | 平台副本数 |
| `image.repository` | `kubepilot-devops` | 平台镜像仓库 |
| `image.tag` | `v1.0.0` | 平台镜像版本 |
| `image.pullPolicy` | `IfNotPresent` | 节点缺少镜像时才拉取。可同时设置 `image.digest` 将发布锁定到 registry digest，复用标签时不会误用节点中的旧镜像。 |
| `image.digest` | 空 | 可选 OCI 镜像摘要，例如 `sha256:...`。设置后平台和节点监控 DaemonSet 都使用 `repository:tag@digest`。 |
| `imagePullSecrets` | `[]` | 私有仓库拉取 Secret |
| `service.nodePort` | `30088` | 默认节点端口 |
| `database.*` | - | MySQL 连接参数 |
| `security.*` | - | 登录、签名、敏感信息加密配置 |
| `app.pollIntervalSeconds` | `30` | 监控/告警轮询间隔 |
| `app.corsOrigins` | `*` | CORS 来源，生产应收敛 |
| `diskMonitor.enabled` | `true` | 节点监控 DaemonSet 开关 |
| `diskMonitor.imagePullPolicy` | `IfNotPresent` | 节点监控镜像拉取策略；与平台镜像策略分开，避免 Harbor 临时不可达时影响已有监控 |
| `diskMonitor.updateStrategy.maxUnavailable` | `25%` | 节点监控滚动升级时允许同时不可用的最大比例 |
| `diskMonitor.paths` | `/` | 节点磁盘采集路径 |
| `kaniko.image` | Kaniko v1.24 | 镜像构建器 |
| `kaniko.registryInsecure` | `true` | 是否允许不安全 Registry；生产建议关闭 |
| `resources` | 见 values | 平台 Pod requests/limits |

## 10. 镜像构建配置

每次执行创建独立 Kubernetes Job：Git init container 拉取代码，可选的编译 init containers 按顺序完成前后端编译，Kaniko 再根据 Dockerfile 构建、缓存并推送镜像，平台实时采集各阶段状态和日志。

平台按“构建脚本 → 构建配置 → 执行历史”组织：先用结构化表单维护可复用编译步骤，再由构建配置关联 Git、脚本、Dockerfile 和目标镜像。执行时会保存步骤快照，后续修改脚本不会改变历史记录。

新建构建脚本时可直接套用 Java 前后端、Node 前端、Gradle 后端或 Maven 后端样例。样例会填写编译镜像、工作目录、环境变量和命令；套用后只需按仓库实际目录调整。工作目录始终相对 Git 仓库根目录，编译产物必须保留在仓库目录内供 Dockerfile 使用。

脚本显示名称支持中文；步骤标识会成为 Kubernetes init container 名称，因此只支持小写英文字母、数字和短横线，例如 `frontend`、`backend`。

- Git 支持 HTTP/HTTPS 账号密码，也支持 SSH Secret。
- Harbor 账号密码用于推送构建产物；平台 Pod 拉取自身镜像使用 `imagePullSecrets`，两者不同。
- `Git ref` 可以是分支、Tag 或可检出的提交引用。
- 构建目录相对仓库根目录；Dockerfile 路径相对构建目录。
- 若文件是 `repo/devops/Dockerfile`，常规配置为构建目录 `devops`、Dockerfile `Dockerfile`。
- 若构建上下文为仓库根目录，则配置 `.` 和 `devops/Dockerfile`。
- 构建参数对应 Dockerfile `ARG`，不是运行时环境变量。
- 构建脚本通过结构化表单添加步骤，每步包含名称、编译镜像、工作目录、执行命令和环境变量，可用于设置内网 npm、Gradle 或 Maven 参数。构建配置中的 Harbor 凭据也用于拉取同一 Registry 下的私有编译镜像。
- 目标镜像需包含仓库、项目、名称和 Tag。

每次构建会新建 Pod；合理的 Dockerfile 分层和 Kaniko 远端缓存可避免完整重复下载依赖。超过保留数量或手工删除历史时，会同步清理关联 Job/Pod。

## 11. 发布与资源管理

发布管理只修改 Deployment 指定容器的镜像，不修改端口、资源限制、探针、环境变量或卷。这些配置应先在资源管理中编辑。

发布时选择命名空间、Deployment 和镜像，实时查看 rollout、事件和 Pod 日志。选择手工镜像地址会自动带出当前运行镜像并选中 Tag，一般只需输入新 Tag，无需重复填写 Registry、项目和镜像名。发布历史记录操作人、镜像、状态和 Revision。回滚使用下拉框选择可用 Revision，并同时显示镜像和创建时间。

资源管理支持 Pod、Deployment、StatefulSet、DaemonSet、Service、Ingress、ConfigMap、Secret、PVC、Job、CronJob。保存前记录旧 YAML，可比较差异和回退历史版本。Pod 支持实时日志。

### Pod 交互终端

管理员及同时拥有“Pod 监控”和“资源管理”菜单权限的运维人员可在“Pod 监控”中选择运行中的容器，打开终端。命令以容器自身的权限运行，同一会话会保留工作目录和环境变量。平台 ServiceAccount 需要 `pods/exec` 的 `get` 和 `create` 权限。使用反向代理时请启用 WebSocket 转发。

工具栏可调整或重置字体大小、最大化或还原终端、清屏、断开和重连。终端会把窗口尺寸和按键传给容器。使用 Vim 或 vi 前请确认镜像已安装对应编辑器。Bash 支持常用的 Tab 补全，命令参数补全可能需要安装 `bash-completion`。

仅管理员可在“系统管理 → 日志审计”查看会话起止和已识别的 Bash 命令。后端根据 Bash 返回的提示符识别命令，不记录原始按键、Vim 编辑内容或终端输出。常见敏感参数会脱敏，请勿在命令中输入凭据。审计范围见 [功能说明](docs/FUNCTIONS.md#9-操作审计)。

### 资源权限验收

管理员和拥有“资源管理”菜单权限的运维用户可以编辑、保存和回退配置；测试、研发用户拥有该菜单时仅可查看和比较版本。Secret 的查看、保存和回退仍仅限管理员。权限同时在页面和后端接口校验，无需修改数据库或执行 SQL 迁移。

需要验收资源权限时，可在已配置 `kubectl` 的管理机运行以下脚本。它会创建独立临时命名空间和测试账号，验证各角色读写、Secret 限制、运维保存/回退审计以及撤销菜单权限后的接口拒绝，结束时自动清理测试账号和 Kubernetes 资源：

```bash
export KUBEPILOT_URL=http://127.0.0.1:30088
export KUBEPILOT_USERNAME=admin
read -rsp '管理员密码: ' KUBEPILOT_PASSWORD; echo
export KUBEPILOT_PASSWORD
python3 scripts/verify_resource_permissions.py
unset KUBEPILOT_PASSWORD
```

## 12. 服务器监控、告警和通知

节点 DaemonSet 读取宿主机 `/proc` 和挂载路径，直接采集 CPU、内存和磁盘，不依赖 metrics-server。使用者可在服务器监控页面维护挂载目录。

告警支持 Pod/节点 CPU、内存、磁盘、节点健康、Pod 重启和状态等指标。节点规则不关联命名空间；节点健康规则可识别 Ready 非 True、Ready 缺失、节点删除中，以及 NetworkUnavailable、MemoryPressure、DiskPressure、PIDPressure、OutOfDisk 等异常 Condition，Unschedulable 只作为上下文展示；Pod 异常状态可识别非 Running、容器等待/异常终止、镜像拉取失败及 Running 但未就绪，事件和通知会给出命名空间、Pod、节点、容器及异常原因，并排除 Job 正常完成的 Succeeded/Completed Pod。状态类指标阈值由系统固定，无需手工填写，只需设置异常持续时间。持续告警按 `repeat_interval_minutes` 重复通知。

登录安全策略：失败 3 次临时锁定 30 分钟，第 4 次失败锁定 1 小时，第 5 次及以上永久锁定；管理员可在“系统管理 → 人员管理”查看失败次数和锁定状态，并使用“恢复账号”清零。登录成功会自动清零历史失败次数。升级已有安装时，平台启动会自动为 `users` 表补充锁定字段并保留现有账号数据；`sql/init.sql` 同步包含全新安装所需字段。

通知支持邮件、飞书、钉钉、企业微信和电话网关。邮件收件人、电话号码均可按界面提示使用逗号、分号或换行分隔。推荐配置顺序：人员 → 通知模板 → 通知渠道 → 规则模板 → 告警规则/订阅 → 测试发送。

## 13. 升级、回滚和卸载

升级前备份数据库和私密配置：

```bash
mysqldump -h <host> -P <port> -u <user> -p \
  --single-transaction kubepilot_devops > kubepilot_devops-backup.sql
cp values-private.yaml values-private.yaml.backup
```

```bash
helm upgrade devops-platform ./dist/devops-platform-1.0.0.tgz \
  -n devops-platform -f values-private.yaml --wait --timeout 10m
helm history devops-platform -n devops-platform
helm rollback devops-platform <REVISION> -n devops-platform --wait
helm uninstall devops-platform -n devops-platform
```

卸载不会删除外部 MySQL 数据库。删除 namespace 会删除平台 Secret、ConfigMap 和构建资源，执行前必须确认影响。

## 14. 部署验证

```bash
kubectl -n devops-platform get pods -o wide
kubectl -n devops-platform get svc devops-platform
kubectl -n devops-platform get ds devops-platform-monitor
curl -fsS http://<节点IP>:30088/healthz
curl -fsS http://<节点IP>:30088/readyz
```

`healthz` 验证进程存活，`readyz` 同时验证数据库和 Kubernetes API 依赖。上线后按 `docs/FUNCTIONS.md` 的验收清单检查登录、资源、构建、发布、回滚和通知。

### 在线 API 回归

在已配置 `kubectl` 的管理机上，先确认当前集群与待测平台一致。以下 Bash 示例使用独立的测试命名空间。请将两处示例镜像改成集群可以拉取的两个不同版本，两者都需要提供 `/bin/sh` 和 `sleep`。私有仓库需要在测试命名空间内配置拉取权限。

```bash
kubectl config current-context
# 在单独的终端运行，测试结束后按 Ctrl+C 停止
kubectl -n devops-platform port-forward svc/devops-platform 30088:8080
```

在项目根目录执行以下命令。脚本会更新测试 Deployment 的镜像、回滚、扩缩容并重启，还会覆盖并回退测试 ConfigMap。请只使用专用测试资源。

```bash
(
  set -eu
  export KUBEPILOT_URL=http://127.0.0.1:30088
  export KUBEPILOT_USERNAME=admin
  export KUBEPILOT_TEST_NAMESPACE="kubepilot-regression-$(date +%s)"
  export KUBEPILOT_TEST_DEPLOYMENT=release-smoke
  export KUBEPILOT_TEST_CONFIGMAP=resource-smoke
  initial_image=registry.example.com/team/smoke:v1
  export KUBEPILOT_CURRENT_IMAGE=registry.example.com/team/smoke:v2
  ns="$KUBEPILOT_TEST_NAMESPACE"
  kubectl create namespace "$ns"
  trap 'unset KUBEPILOT_PASSWORD; kubectl delete namespace "$ns" --wait=true --timeout=120s || exit 1' EXIT
  kubectl -n "$ns" create configmap "$KUBEPILOT_TEST_CONFIGMAP" --from-literal=regression=initial
  kubectl -n "$ns" create deployment "$KUBEPILOT_TEST_DEPLOYMENT" --image="$initial_image" \
    -- /bin/sh -c 'echo smoke-ready && exec sleep 3600'
  kubectl -n "$ns" rollout status deployment/"$KUBEPILOT_TEST_DEPLOYMENT" --timeout=120s
  read -rsp '管理员密码: ' KUBEPILOT_PASSWORD
  echo
  export KUBEPILOT_PASSWORD
  python3 scripts/online_regression.py
)
```

`KUBEPILOT_CURRENT_IMAGE` 是升级目标。测试要求初始 Deployment 有一个已就绪的单容器副本并保留至少一个历史 Revision。成功时 `REGRESSION_SUMMARY` 中 `failed` 为 0，升级和回滚均有执行 ID。清理临时业务对象失败会返回非零退出码，请根据输出中的对象 ID 核查。示例退出时删除本次创建的命名空间，平台会保留发布历史、资源版本和审计记录。

脚本验证单次命令执行、构建配置和五种通知渠道的配置，不执行真实镜像构建或对外发送通知。交互终端、实际构建及通知投递请按[功能验收清单](docs/FUNCTIONS.md#12-验收清单)单独验证。

### 演示数据

需要在验收环境查看多人排班、故障流转和通知记录的完整展示效果时，可在已配置数据库连接的源码目录执行：

```bash
python scripts/seed_demo_data.py
```

该脚本可重复执行，只会重建带 `[演示]` / `demo:` 标识的数据，不会修改真实业务记录和构建配置。生产环境不需要演示数据时，不要执行该脚本。

## 15. 常见故障

### ImagePullBackOff

检查镜像名称/Tag、离线镜像是否导入、拉取 Secret 是否存在：

```bash
kubectl -n devops-platform describe pod <pod>
kubectl -n devops-platform get secret harbor-pull-secret
```

### readyz 失败或无法登录

```bash
kubectl -n devops-platform logs deployment/devops-platform --tail=300
nc -vz <数据库地址> <端口>
```

核对数据库网络、账号权限和数据库名，不要把真实密码粘贴到公共日志。

### 构建无日志或失败

```bash
kubectl -n devops-platform get jobs,pods
kubectl -n devops-platform describe job <build-job>
kubectl -n devops-platform logs job/<build-job> --all-containers --tail=300
```

检查 Git URL/ref、认证、构建目录、Dockerfile 相对路径、基础镜像、Harbor 推送权限和 Kaniko 缓存权限。

### 节点指标无数据

```bash
kubectl -n devops-platform get ds devops-platform-monitor
kubectl -n devops-platform logs ds/devops-platform-monitor --tail=200
kubectl -n devops-platform get configmap devops-platform-monitor -o yaml
```

### 发布未完成

```bash
kubectl -n <业务命名空间> rollout status deployment/<应用> --timeout=5m
kubectl -n <业务命名空间> describe deployment <应用>
kubectl -n <业务命名空间> get events --sort-by=.lastTimestamp
```

平台不会替业务应用修改端口、探针或资源限制；需要时先在资源管理修正配置。

## 16. 安全建议

- 数据库使用独立最小权限账号并限制来源网段。
- 生产关闭 `registryInsecure`，为 Harbor/Git 使用可信 TLS。
- 收敛 `corsOrigins`，使用 Ingress TLS。
- 定期轮换管理员、Git、Harbor、SMTP 和电话网关凭据。
- 不提交 `values-private.yaml`、`.env`、镜像归档和数据库备份。
- 数据库与 `encryptionKey` 配套备份。
- 定期检查操作审计、失败通知和遗留构建 Job。

