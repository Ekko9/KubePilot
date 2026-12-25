# 新环境离线一键部署

## 准备条件

交付包为 `kubepilot-devops-v1.0.0-offline-linux-amd64.tar.gz`。包含源码、Helm Chart、初始化 SQL、说明、部署脚本和3份镜像，平台镜像已内置 Python 依赖及前端文件，启动无需下载依赖。

需要先准备好 Kubernetes 1.24+ 集群和外部 MySQL 5.7.22+/8.0。包内不包含 Kubernetes、MySQL 或业务项目的编译环境。集群节点应为 Linux amd64、Ready 状态，运行时为 containerd 或 Docker。每个节点建议至少预留1 GiB可用镜像空间。

在一台 Linux 管理机上准备 `kubectl`、Helm 3、Python 3.6+ 和 SSH 客户端，`kubectl get nodes` 应能查看目标集群。管理机需通过 SSH 免密登录所有节点，账号必须有容器运行时 socket 的访问权限，默认 root、端口22。先逐台登录并核对主机指纹，再配置免密，不要关闭主机指纹校验。

节点需具备 Bash、gzip 和 `ctr`（containerd）或 Docker CLI。无需在节点上安装 Python。K3s/MicroK8s 如未将 `ctr` 放入 PATH，请先配置对应命令或使用与集群相同版本的 CLI。

MySQL 账号需能连接目标数据库并有 CREATE、ALTER、INDEX、SELECT、INSERT、UPDATE、DELETE 权限。平台启动时自动创建数据库和表；若由 DBA 管理，可先执行 `sql/init.sql`。使用自定义数据库名时需按实际情况调整 SQL 的 CREATE DATABASE/USE。不要用管理机的 127.0.0.1 作为 Pod 的数据库地址。

## 执行部署

复制离线包和配套 `.sha256` 到管理机任意目录，然后执行：

```bash
sha256sum -c kubepilot-devops-v1.0.0-offline-linux-amd64.tar.gz.sha256
tar -xzf kubepilot-devops-v1.0.0-offline-linux-amd64.tar.gz
cd kubepilot-devops-v1.0.0
bash deploy.sh --offline
```

按提示填写 MySQL 地址、端口、用户名、数据库名、密码和管理员信息。初始密码最少8位，包含大小写字母、数字和特殊字符，也可回车自动生成。配置保存至本目录 `values-private.yaml`，权限600，使用 Helm 可读取的 JSON 格式。该文件包含初始密码和加密密钥，需与数据库配套备份，不要上传 Git。

检查屏幕上的集群和节点列表，输入 `yes`。脚本会逐台通过 SSH 流式导入镜像，校验导入后的镜像名，然后执行 Helm 安装，等待平台和监控组件就绪并输出访问地址。默认使用 `devops-platform` namespace 和 Release，访问端口30088。

离线镜像清单位于 `images/manifest.json`，每次安装均验证文件 SHA256。平台与监控共用 `kubepilot-devops:v1.0.0`，无需另外准备 DaemonSet 镜像。Git镜像和Kaniko镜像也会导入全部节点。拉取策略保持 `IfNotPresent`；使用无 digest 的导入标签。

向导专用于首次部署。重复执行时若已存在同名 Release/平台 ClusterRole，会停止，不覆盖正在运行的安装和密钥。若在确认前取消，可以重新执行并复用已生成配置。向导不会自动删除外部数据库。

## 常用参数

| 需求 | 参数 |
|---|---|
| 自定义目录 | 将包解压至任意目录，进入后执行 `bash deploy.sh --offline` |
| 指定私密配置 | `--values /path/to/values-private.yaml` |
| 自定义命名空间 | `--namespace my-devops` |
| 自定义 Release | `--release my-devops` |
| 修改访问端口 | 首次配置时加 `--node-port 31088`，范围30000–32767 |
| SSH账号/端口/密钥 | `--ssh-user root --ssh-port 22 --ssh-key /path/to/key` |
| 节点SSH地址与InternalIP不同 | `--node-address worker-1=worker-1.example.internal`，可重复指定 |
| 非标准containerd路径 | `--containerd-address /run/custom/containerd.sock` |
| 已有配置，直接安装 | `--values /path/to/values-private.yaml --yes` |
| 已有配置，只检查不安装 | `--values /path/to/values-private.yaml --check` |

`--check` 校验集群、离线文件、节点架构/Ready/运行时、SSH和Helm渲染，不导入镜像或创建集群资源。它不验证从实际 Pod 到数据库的网络；安装后的 readiness 检查会验证数据库和 Kubernetes API。

## 访问和排错

安装成功后，使用输出的 `http://<可达节点IP>:30088` 登录，初始凭据在 `values-private.yaml` 的 `security` 字段。如自动生成密码，用编辑器打开该私密文件查看。

```bash
kubectl -n devops-platform get pods,svc,daemonset -o wide
kubectl -n devops-platform logs deployment/devops-platform --tail=200
kubectl -n devops-platform get events --sort-by=.lastTimestamp
```

SSH失败时先检查账号、端口、指纹和免密登录；架构或运行时不支持时会在安装前停止。镜像校验失败请重新复制离线包。镜像导入失败可修正空间或权限后重试，导入是幂等的。Helm使用 `--atomic --wait`，安装失败将回收该次Release管理的资源，已导入镜像和生成的私密配置保留。数据库初始化可能已经执行，外部数据库不会自动回退。

纯内网使用“镜像构建”时，仍需内网可达的Git和目标Registry。Node/JDK/Gradle/Maven等编译镜像、Dockerfile基础镜像和npm/Maven/Gradle依赖要提前推送到内网仓库或配置内部依赖源；这部分随业务项目变化，不属于平台离线包。

## 重新制作离线包

已有三类镜像归档和 `images/manifest.json` 时，在源码目录运行：

```bash
python3 scripts/build-offline-bundle.py
```

产物输出到 `dist/`，包含对应 `.sha256` 校验文件。打包器只收录代码、Chart、文档、SQL和清单内镜像，不包含真实 `values-private.yaml`、`.git`、本地虚拟环境或历史产物。应用代码变更时需先重建平台镜像并更新离线镜像清单；仅调整部署脚本/文档时可复用应用镜像。
