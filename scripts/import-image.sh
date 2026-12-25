#!/usr/bin/env bash
set -Eeuo pipefail
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ARCHIVE=""
RUNTIME="${CONTAINER_RUNTIME:-auto}"
ADDRESS="${CONTAINERD_ADDRESS:-}"
EXPECTED_IMAGE=""
CHECK_ONLY=0

die() { echo "镜像导入失败：$*" >&2; exit 1; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --runtime|--address|--image)
      [[ $# -ge 2 && -n "$2" ]] || die "$1 缺少参数"
      case "$1" in
        --runtime) RUNTIME="$2" ;;
        --address) ADDRESS="${2#unix://}" ;;
        --image) EXPECTED_IMAGE="$2" ;;
      esac
      shift 2 ;;
    --check) CHECK_ONLY=1; shift ;;
    --help|-h)
      echo "用法：bash scripts/import-image.sh [镜像.tar.gz] [--runtime containerd|docker] [--address socket] [--image 完整镜像名] [--check]"
      exit 0 ;;
    -*) die "未知参数 $1" ;;
    *) [[ -z "$ARCHIVE" ]] || die "只能指定一个归档"; ARCHIVE="$1"; shift ;;
  esac
done

if [[ "$RUNTIME" == auto ]]; then
  if command -v crictl >/dev/null 2>&1; then
    info="$(crictl version 2>/dev/null || true)"
    case "$info" in
      *RuntimeName:*containerd*) RUNTIME=containerd ;;
      *RuntimeName:*docker*) RUNTIME=docker ;;
    esac
  fi
  if [[ "$RUNTIME" == auto ]]; then
    if [[ -S /run/containerd/containerd.sock || -S /run/k3s/containerd/containerd.sock || -S /var/snap/microk8s/common/run/containerd.sock ]]; then
      RUNTIME=containerd
    elif command -v docker >/dev/null 2>&1; then RUNTIME=docker
    else die "无法识别运行时，请通过 --runtime 指定"; fi
  fi
fi

if [[ "$RUNTIME" == containerd ]]; then
  command -v ctr >/dev/null 2>&1 || die "缺少 ctr，请使用集群自带的 ctr 并加入 PATH"
  if [[ -z "$ADDRESS" ]]; then
    sockets=()
    for socket in /run/containerd/containerd.sock /run/k3s/containerd/containerd.sock /var/snap/microk8s/common/run/containerd.sock; do
      [[ ! -S "$socket" ]] || sockets+=("$socket")
    done
    [[ ${#sockets[@]} -eq 1 ]] || die "发现零个或多个 containerd socket，请使用 --address 指定 kubelet 使用的 socket"
    ADDRESS="${sockets[0]}"
  fi
  ctr_cmd=(ctr --address "$ADDRESS" --namespace k8s.io)
  "${ctr_cmd[@]}" version >/dev/null || die "无法连接 containerd $ADDRESS，需要 root 或对应 socket 权限"
elif [[ "$RUNTIME" == docker ]]; then
  command -v docker >/dev/null 2>&1 || die "未找到 docker"
  docker info >/dev/null 2>&1 || die "无法连接 Docker，需要 root 或 Docker 权限"
else
  die "暂不支持 $RUNTIME，只支持 containerd 和 Docker"
fi
[[ "$CHECK_ONLY" != 1 ]] || { echo "运行时检查通过：$RUNTIME ${ADDRESS:-}"; exit 0; }

ARCHIVE="${ARCHIVE:-$ROOT_DIR/dist/kubepilot-devops-v1.0.0.tar.gz}"
if [[ "$ARCHIVE" != /dev/stdin ]]; then
  [[ -f "$ARCHIVE" ]] || die "归档不存在 $ARCHIVE"
fi
if [[ "$ARCHIVE" == *.gz || "$ARCHIVE" == /dev/stdin ]]; then reader=(gzip -dc "$ARCHIVE"); else reader=(cat "$ARCHIVE"); fi
if [[ "$RUNTIME" == containerd ]]; then
  "${reader[@]}" | "${ctr_cmd[@]}" images import -
  if [[ -n "$EXPECTED_IMAGE" ]]; then
    # containerd canonicalizes Docker's unqualified image references.
    canonical="$EXPECTED_IMAGE"
    first="${canonical%%/*}"
    if [[ "$canonical" != */* ]]; then
      canonical="docker.io/library/$canonical"
    elif [[ "$first" != *.* && "$first" != *:* && "$first" != localhost ]]; then
      canonical="docker.io/$canonical"
    fi
    names="$("${ctr_cmd[@]}" images list -q)"
    printf '%s\n' "$names" | grep -Fx -- "$canonical" >/dev/null || die "导入后未找到 $canonical"
  fi
else
  "${reader[@]}" | docker load
  [[ -z "$EXPECTED_IMAGE" ]] || docker image inspect "$EXPECTED_IMAGE" >/dev/null
fi
echo "镜像导入完成：${EXPECTED_IMAGE:-$ARCHIVE}（$RUNTIME）"
