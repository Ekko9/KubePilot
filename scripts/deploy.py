#!/usr/bin/env python3
"""KubePilot first-install wizard, including multi-node offline image import."""
import argparse
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent.parent


class InstallError(Exception):
    pass


def run(command, capture=False, input_text=None, timeout=120, check=True):
    try:
        result = subprocess.run(
            [str(item) for item in command],
            input=input_text,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
            universal_newlines=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise InstallError("无法运行 {} 或执行超时，请检查环境和连接。".format(command[0]))
    if check and result.returncode:
        # Captured Helm output may contain rendered Secrets; never echo it here.
        raise InstallError("{} 执行失败（退出码 {}），请检查配置、权限和服务日志。".format(
            command[0], result.returncode))
    return result


def json_output(command):
    result = run(command, capture=True)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise InstallError("{} 返回了无效 JSON。".format(command[0]))


def strong_password(value):
    return (len(value) >= 8 and bool(re.search(r"[A-Z]", value))
            and bool(re.search(r"[a-z]", value)) and bool(re.search(r"[0-9]", value))
            and any(not char.isalnum() and not char.isspace() for char in value))


def ask(label, default=None, secret=False):
    message = label + (" [{}]".format(default) if default is not None else "") + ": "
    try:
        value = getpass.getpass(message) if secret else input(message)
    except (EOFError, KeyboardInterrupt):
        raise InstallError("输入已取消，未继续部署。")
    return value if value else (default if default is not None else "")


def ask_port(label, default):
    while True:
        value = ask(label, str(default))
        if value.isdigit() and 1 <= int(value) <= 65535:
            return int(value)
        print("端口必须在 1–65535 之间。")


def write_private(path, values):
    """JSON is YAML-compatible; exclusive creation protects existing encryption keys."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise InstallError("配置已存在，拒绝覆盖密钥：{}。请复用或用 --values 指定新文件。".format(path))
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(values, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def wizard(offline, node_port):
    print("\n填写新环境配置。外部 MySQL 需已部署，并允许平台 Pod 连接。")
    host = ask("MySQL 地址（必填，支持集群内 DNS）").strip()
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        raise InstallError("请填写 Pod 能访问的数据库地址，不能使用本机回环地址。")
    port = ask_port("MySQL 端口", 3306)
    user = ask("MySQL 用户", "kubepilot").strip()
    name = ask("数据库名", "kubepilot_devops").strip()
    if not user or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise InstallError("数据库用户名不能为空，数据库名仅允许字母、数字、下划线。")
    password = ask("MySQL 密码", secret=True)
    if not password:
        raise InstallError("数据库密码不能为空。")
    username = ask("管理员用户名", "admin").strip()
    email = ask("管理员邮箱", "admin@example.com").strip()
    if not username or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise InstallError("请填写管理员用户名及有效邮箱。")
    while True:
        admin_password = ask("管理员初始密码（含大小写/数字/特殊字符，至少8位；回车生成）", secret=True)
        if not admin_password:
            admin_password = secrets.token_hex(16) + "Aa1!"
            print("已生成初始密码，将保存至私密配置文件。")
        if strong_password(admin_password):
            break
        print("密码不符合强密码要求，请重新输入。")
    image = {
        "repository": "kubepilot-devops", "tag": "v1.0.0",
        "digest": "", "pullPolicy": "IfNotPresent",
    }
    if not offline:
        image["repository"] = ask("平台镜像仓库地址（必填，不含 tag）").strip()
        image["tag"] = ask("镜像标签", "v1.0.0").strip()
        if not image["repository"] or "example." in image["repository"] or "://" in image["repository"]:
            raise InstallError("请提供实际可拉取的镜像仓库地址。")
    values = {
        "database": {"host": host, "port": port, "user": user, "name": name, "password": password},
        "security": {
            "secretKey": secrets.token_hex(32),
            "encryptionKey": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
            "adminUsername": username, "adminEmail": email, "adminPassword": admin_password,
        },
        "image": image,
        "diskMonitor": {"imagePullPolicy": "IfNotPresent"},
        "service": {"nodePort": node_port},
    }
    if not offline and ask("私有镜像仓库是否需要账号密码？y/N", "N").lower() == "y":
        registry = image["repository"].split("/", 1)[0]
        registry_user = ask("镜像仓库用户名").strip()
        registry_password = ask("镜像仓库密码或机器人令牌", secret=True)
        if not registry_user or not registry_password:
            raise InstallError("镜像仓库用户名和密码不能为空。")
        values["imageCredentials"] = {
            "registry": registry, "username": registry_user, "password": registry_password,
        }
    return values


def load_manifest(directory):
    directory = Path(directory).resolve()
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        images = manifest["images"]
        if manifest["schema_version"] != 1 or not isinstance(images, list):
            raise ValueError()
        if sorted(entry["role"] for entry in images) != ["git", "kaniko", "platform"]:
            raise ValueError()
        for entry in images:
            name = entry["file"]
            image = entry["image"]
            if Path(name).name != name or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise ValueError()
            if not re.fullmatch(r"[a-f0-9]{64}", entry["sha256"]):
                raise ValueError()
            if entry["os"] != "linux" or entry["architecture"] not in ("amd64", "arm64"):
                raise ValueError()
            if not isinstance(image, str) or not re.fullmatch(r"[A-Za-z0-9_./:-]+:[A-Za-z0-9_.-]+", image):
                raise ValueError()
            digest = hashlib.sha256()
            with (directory / name).open("rb") as handle:
                for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != entry["sha256"]:
                raise InstallError("离线镜像校验失败：{}，请重新复制离线包。".format(name))
    except (OSError, ValueError, KeyError, TypeError):
        raise InstallError("离线包不完整，请检查 {}/manifest.json 和全部镜像文件。".format(directory))
    return images


def offline_overrides(images):
    platform = next(entry["image"] for entry in images if entry["role"] == "platform")
    repository, tag = platform.rsplit(":", 1)
    return {
        "image": {"repository": repository, "tag": tag, "digest": "", "pullPolicy": "IfNotPresent"},
        "diskMonitor": {"imagePullPolicy": "IfNotPresent"},
        "kaniko": {
            "gitCloneImage": next(entry["image"] for entry in images if entry["role"] == "git"),
            "image": next(entry["image"] for entry in images if entry["role"] == "kaniko"),
        },
    }


def cluster_nodes(items, images, addresses=None):
    nodes = []
    addresses = addresses or {}
    for item in items:
        name = item["metadata"]["name"]
        info = item.get("status", {}).get("nodeInfo", {})
        if info.get("operatingSystem") != "linux":
            raise InstallError("当前离线包仅支持 Linux，节点 {} 不受支持。".format(name))
        if any(entry["architecture"] != info.get("architecture") for entry in images):
            raise InstallError("节点 {} 的架构 {} 与离线包不一致。".format(name, info.get("architecture")))
        if not any(c.get("type") == "Ready" and c.get("status") == "True"
                   for c in item.get("status", {}).get("conditions", [])):
            raise InstallError("节点 {} 未 Ready，请恢复后重试，避免监控组件缺少镜像。".format(name))
        runtime = info.get("containerRuntimeVersion", "").split(":", 1)[0]
        if runtime not in ("containerd", "docker"):
            raise InstallError("节点 {} 的运行时 {} 暂不支持自动导入。".format(name, runtime))
        host = addresses.get(name) or next((a["address"] for a in item["status"].get("addresses", [])
                                            if a["type"] == "InternalIP"), name)
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", host) or host.startswith("-"):
            raise InstallError("节点 {} 的 SSH 地址无效。".format(name))
        nodes.append({"name": name, "host": host, "runtime": runtime})
    if not nodes:
        raise InstallError("集群没有可用节点。")
    return nodes


def remote_command(node, args, command, capture=False, input_text=None, timeout=120, check=True):
    return run(
        ssh_base(node, args) + [command], capture=capture,
        input_text=input_text, timeout=timeout, check=check,
    )


def ssh_base(node, args):
    command = [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
        "-p", str(args.ssh_port),
    ]
    if args.ssh_key:
        command += ["-i", str(args.ssh_key)]
    return command + [args.ssh_user + "@" + node["host"]]


def importer_command(script_path, node, args, extra):
    command = ["bash", script_path, "--runtime", node["runtime"]]
    if args.containerd_address and node["runtime"] == "containerd":
        command += ["--address", args.containerd_address]
    return " ".join(shlex.quote(part) for part in command + extra)


def remote_import(node, args, images):
    """Stream checked archives over SSH; no image archive remains on the node."""
    print("\n导入节点 {} ({})，运行时 {}".format(node["name"], node["host"], node["runtime"]))
    importer = (ROOT / "scripts" / "import-image.sh").read_text(encoding="utf-8")
    setup = "set -eu; p=$(mktemp /tmp/kubepilot-import.XXXXXXXX); cat >\"$p\"; chmod 700 \"$p\"; printf '%s' \"$p\""
    script_path = remote_command(node, args, setup, capture=True, input_text=importer).stdout.strip()
    if not re.fullmatch(r"/tmp/kubepilot-import\.[A-Za-z0-9]+", script_path):
        raise InstallError("节点 {} 未返回有效的临时脚本路径。".format(node["name"]))
    try:
        remote_command(node, args, importer_command(script_path, node, args, ["--check"]))
        for image in images:
            source = Path(args.images_dir) / image["file"]
            command = importer_command(script_path, node, args, ["/dev/stdin", "--image", image["image"]])
            process = None
            try:
                # Keep the gzip stream intact. import-image.sh performs the
                # decompression on the node and feeds the tar to its runtime.
                with source.open("rb") as handle:
                    process = subprocess.Popen(ssh_base(node, args) + [command], stdin=handle)
                    code = process.wait(timeout=600)
            except (OSError, subprocess.TimeoutExpired):
                if process is not None:
                    process.kill()
                    process.wait()
                raise InstallError("节点 {} 镜像流传输失败，请检查磁盘空间和 SSH。".format(node["name"]))
            if code:
                raise InstallError("节点 {} 导入 {} 镜像失败，尚未执行安装。".format(node["name"], image["role"]))
    finally:
        try:
            remote_command(node, args, "rm -f -- " + shlex.quote(script_path), capture=True, check=False)
        except InstallError:
            print("请手工清理节点 {} 上的临时脚本 {}。".format(node["name"], script_path), file=sys.stderr)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="KubePilot 新环境一键部署，支持无公网环境，无需安装 Python 依赖。")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--offline", action="store_true", help="使用离线镜像包，自动导入全部节点")
    modes.add_argument("--online", action="store_true", help="使用已推送到私有仓库的镜像")
    parser.add_argument("--values", type=Path, default=Path(os.environ.get("VALUES_FILE", str(ROOT / "values-private.yaml"))))
    parser.add_argument("--images-dir", type=Path, help="含 manifest.json 的离线镜像目录")
    parser.add_argument("--namespace", default=os.environ.get("NAMESPACE", "devops-platform"))
    parser.add_argument("--release", default=os.environ.get("RELEASE", "devops-platform"))
    parser.add_argument("--ssh-user", default="root", help="离线导入所用 SSH 账号，需要运行时权限")
    parser.add_argument("--ssh-port", type=int, default=22)
    parser.add_argument("--ssh-key", type=Path)
    parser.add_argument("--node-address", action="append", default=[], metavar="节点名=SSH地址")
    parser.add_argument("--containerd-address", default="", help="所有节点自定义 containerd socket，可省略")
    parser.add_argument("--node-port", type=int, default=30088)
    parser.add_argument("--yes", action="store_true", help="使用已有私密配置并跳过最终确认")
    parser.add_argument("--check", action="store_true", help="只校验环境、镜像包、SSH和Helm渲染，不导入或安装")
    args = parser.parse_args(argv)
    if not args.images_dir:
        args.images_dir = next((p for p in (ROOT / "images", ROOT / "dist" / "images")
                                if (p / "manifest.json").exists()), ROOT / "images")
    args.offline = args.offline or (not args.online and (args.images_dir / "manifest.json").is_file())
    for label, name in (("命名空间", args.namespace), ("Release", args.release)):
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,51}[a-z0-9])?", name):
            parser.error(label + " 必须为小写字母、数字、短横线，长度不超过53。")
    if not 1 <= args.ssh_port <= 65535 or not 30000 <= args.node_port <= 32767:
        parser.error("SSH端口需为1–65535，NodePort需为30000–32767。")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", args.ssh_user):
        parser.error("SSH用户名格式无效。")
    return args


def verify_runtime(node, args):
    importer = (ROOT / "scripts" / "import-image.sh").read_text(encoding="utf-8")
    command = ["bash", "-s", "--", "--check", "--runtime", node["runtime"]]
    if args.containerd_address and node["runtime"] == "containerd":
        command += ["--address", args.containerd_address]
    remote_command(node, args, " ".join(shlex.quote(part) for part in command), input_text=importer)


def main(argv=None):
    args = parse_args(argv)
    for tool in ["kubectl", "helm"] + (["ssh"] if args.offline else []):
        if not shutil.which(tool):
            raise InstallError("未找到 {}，请先准备好；脚本不会安装或替换系统工具。".format(tool))
    run(["kubectl", "cluster-info"], capture=True)
    version = run(["helm", "version", "--short"], capture=True).stdout
    if not re.match(r"v3\.", version.strip()):
        raise InstallError("需要 Helm 3。")
    context = run(["kubectl", "config", "current-context"], capture=True).stdout.strip()
    print("集群：{}\n命名空间：{}   Release：{}\n模式：{}".format(
        context, args.namespace, args.release, "离线" if args.offline else "在线"))
    releases = json_output(["helm", "list", "--all", "-n", args.namespace, "-o", "json"])
    if any(item.get("name") == args.release for item in releases):
        raise InstallError("目标 Release 已存在。此向导用于新环境首次部署，未改动现有安装。")
    collisions = json_output(["kubectl", "get", "clusterrole,clusterrolebinding", "-o", "json"])
    if any(item["metadata"]["name"] == "devops-platform" for item in collisions["items"]):
        raise InstallError("集群已有 devops-platform ClusterRole/Binding，请清理旧安装后重试。")
    images = load_manifest(args.images_dir) if args.offline else []
    node_items = json_output(["kubectl", "get", "nodes", "-o", "json"])["items"]
    addresses = {}
    for value in args.node_address:
        if "=" not in value:
            raise InstallError("--node-address 格式为 节点名=SSH地址。")
        name, address = value.split("=", 1)
        addresses[name] = address
    if set(addresses) - {item["metadata"]["name"] for item in node_items}:
        raise InstallError("--node-address 指定了集群不存在的节点。")
    nodes = cluster_nodes(node_items, images, addresses) if args.offline else []
    if args.offline:
        print("离线文件校验通过。将为 {} 个节点导入平台、Git 和 Kaniko 镜像。".format(len(nodes)))
        for node in nodes:
            print("  {} -> {} ({})".format(node["name"], node["host"], node["runtime"]))
            try:
                verify_runtime(node, args)
            except InstallError:
                raise InstallError("节点 {} 的 SSH 或运行时检查失败。请先执行 ssh {}@{}，确认主机指纹、免密登录和运行时权限。".format(
                    node["name"], args.ssh_user, node["host"]))
    if not args.values.exists():
        if args.yes or args.check:
            raise InstallError("未找到私密配置，请先运行交互向导，或用 --values 指定配置文件。")
        write_private(args.values, wizard(args.offline, args.node_port))
        print("配置已保存至 {}（权限600），包含初始管理员密码，请妥善保管。".format(args.values))
    else:
        print("复用私密配置 {}，保留原有密钥。".format(args.values))
    with tempfile.TemporaryDirectory(prefix="kubepilot-deploy-") as temp_dir:
        extra = []
        if args.offline:
            overrides = Path(temp_dir) / "offline.json"
            offline_values = offline_overrides(images)
            # Preloaded images use no registry authentication.
            offline_values.update({"imageCredentials": None, "imagePullSecrets": []})
            write_private(overrides, offline_values)
            extra = ["-f", str(overrides)]
        chart = ROOT / "chart" / "devops-platform"
        value_args = ["-f", str(args.values)] + extra
        run(["helm", "lint", str(chart)] + value_args, capture=True)
        run(["helm", "template", args.release, str(chart), "-n", args.namespace] + value_args, capture=True)
        if args.check:
            print("检查通过，未导入镜像，未创建或修改集群资源。")
            return 0
        if not args.yes and ask("确认在上述集群首次部署？输入 yes 继续") != "yes":
            raise InstallError("已取消，未执行镜像导入和 Helm 安装。")
        for node in nodes:
            remote_import(node, args, images)
        print("\n安装平台并等待就绪（最长10分钟）……")
        run([
            "helm", "install", args.release, str(chart), "-n", args.namespace,
            "--create-namespace", "--atomic", "--wait", "--timeout", "10m",
        ] + value_args, capture=True, timeout=660)
    objects = json_output([
        "kubectl", "-n", args.namespace, "get", "deployment,daemonset,service", "-o", "json",
        "-l", "app.kubernetes.io/instance=" + args.release,
    ])["items"]
    for item in objects:
        if item["kind"] in ("Deployment", "DaemonSet"):
            resource = item["kind"].lower() + "/" + item["metadata"]["name"]
            run(["kubectl", "-n", args.namespace, "rollout", "status", resource, "--timeout=120s"], timeout=150)
    run(["kubectl", "-n", args.namespace, "get", "deployment,pods,svc,daemonset", "-o", "wide"])
    service = next((item for item in objects if item["kind"] == "Service"), None)
    if service is None:
        raise InstallError("未找到本次部署的 Service，请检查 Helm 资源。")
    node_port = next((port.get("nodePort") for port in service["spec"]["ports"] if port.get("nodePort")), None)
    print("\n部署成功。初始账号/密码保存在 {} 的 security 字段。".format(args.values))
    if node_port:
        ip = next((address["address"] for node in node_items for address in node["status"].get("addresses", [])
                   if address["type"] == "InternalIP"), "<节点IP>")
        print("访问地址：http://{}:{}".format(ip, node_port))
    print("离线镜像已包含全部 Python/前端依赖，平台启动无需联网安装。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (InstallError, KeyboardInterrupt) as error:
        print("\n部署停止：{}".format(error), file=sys.stderr)
        sys.exit(1)
