#!/usr/bin/env python3
"""Online API regression suite for a disposable KubePilot test namespace.

The caller supplies credentials through environment variables and prepares an
isolated Kubernetes namespace plus a ConfigMap and a single-replica Deployment.
The suite changes both fixtures. The caller removes the namespace afterwards.
Temporary business objects are removed in finally blocks. Audit, release and
resource version history are retained.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone


BASE_URL = os.environ.get("KUBEPILOT_URL", "http://127.0.0.1:30088").rstrip("/")
USERNAME = os.environ.get("KUBEPILOT_USERNAME", "admin")
TEST_NAMESPACE = os.environ.get("KUBEPILOT_TEST_NAMESPACE", "kubepilot-regression")
TEST_DEPLOYMENT = os.environ.get("KUBEPILOT_TEST_DEPLOYMENT", "release-smoke")
TEST_CONFIGMAP = os.environ.get("KUBEPILOT_TEST_CONFIGMAP", "resource-smoke")
CURRENT_IMAGE = os.environ.get("KUBEPILOT_CURRENT_IMAGE", "").strip()
SUFFIX = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
TOKEN = ""
RESULTS: list[dict] = []
CREATED: dict[str, list[int]] = {
    "subscriptions": [], "rules": [], "rule_templates": [], "channels": [],
    "notification_templates": [], "shifts": [], "users": [], "build_configs": [],
    "builds": [],
}


def request(method: str, path: str, body=None, expected=(200, 201)):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            raw = response.read()
            payload = json.loads(raw) if raw else None
            if response.status not in expected:
                raise AssertionError(f"{method} {path}: HTTP {response.status}")
            return payload
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise AssertionError(f"{method} {path}: HTTP {exc.code} {detail}") from exc


def request_error(method: str, path: str, body, expected_status: int) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE_URL + path, data=data, headers={"Content-Type": "application/json"}, method=method,
    )
    try:
        urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read().decode("utf-8", "replace"))
        assert exc.code == expected_status, payload
        return payload
    raise AssertionError(f"{method} {path}: expected HTTP {expected_status}")


def check(name: str, callback):
    started = time.monotonic()
    try:
        detail = callback()
        RESULTS.append({"name": name, "status": "passed", "seconds": round(time.monotonic() - started, 2), "detail": detail})
        print(f"PASS {name}: {detail}", flush=True)
    except Exception as exc:
        RESULTS.append({"name": name, "status": "failed", "seconds": round(time.monotonic() - started, 2), "detail": str(exc)})
        print(f"FAIL {name}: {exc}", flush=True)


def cleanup(method: str, path: str):
    # Keep cleaning up the remaining objects even if one deletion fails.
    started = time.monotonic()
    try:
        response = request(method, path)
        if not response or response.get("deleted") != int(path.rsplit("/", 1)[1]):
            raise AssertionError("API did not confirm deletion of the requested ID")
    except Exception as exc:
        RESULTS.append({
            "name": f"cleanup {method} {path}", "status": "failed",
            "seconds": round(time.monotonic() - started, 2), "detail": str(exc),
        })
        print(f"FAIL cleanup {method} {path}: {exc}", flush=True)


def wait_release(execution_id: int, timeout=180):
    deadline = time.monotonic() + timeout
    latest = None
    while time.monotonic() < deadline:
        latest = request("GET", f"/api/deployment-history/{execution_id}/status")
        if latest["status"] in {"succeeded", "failed"}:
            return latest
        time.sleep(2)
    raise AssertionError(f"release #{execution_id} timed out: {latest}")


def get_test_deployment():
    deployments = request("GET", f"/api/deployments?namespace={TEST_NAMESPACE}")
    for item in deployments:
        if item["namespace"] == TEST_NAMESPACE and item["name"] == TEST_DEPLOYMENT:
            return item
    raise AssertionError(f"missing test Deployment {TEST_NAMESPACE}/{TEST_DEPLOYMENT}")


def ready_test_pods():
    return [
        pod for pod in request("GET", f"/api/pods?namespace={TEST_NAMESPACE}")
        if pod["namespace"] == TEST_NAMESPACE and pod["name"].startswith(TEST_DEPLOYMENT + "-")
        and pod["phase"] == "Running" and pod["ready"] == "1/1"
    ]


def wait_ready_test_pod(previous_names=(), timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pods = [pod for pod in ready_test_pods() if pod["name"] not in previous_names]
        if pods:
            return max(pods, key=lambda item: item["created_at"])
        time.sleep(2)
    raise AssertionError("no new ready single-container test pod")


def wait_deployment(image: str, min_revision: int, replicas: int = 1, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        latest = get_test_deployment()
        if (
            latest["image"] == image and latest["revision"] >= min_revision
            and all(latest[key] == replicas for key in (
                "replicas", "updated_replicas", "ready_replicas", "available_replicas",
            ))
        ):
            return latest
        time.sleep(2)
    raise AssertionError(f"{TEST_DEPLOYMENT} did not reach revision >= {min_revision} "
                         f"with {replicas} ready replica(s) of {image}")


def upgrade_and_rollback():
    before = get_test_deployment()
    if not CURRENT_IMAGE or before["image"] == CURRENT_IMAGE:
        raise AssertionError("KUBEPILOT_CURRENT_IMAGE must differ from the initial fixture image")
    if before["replicas"] != 1 or before["ready_replicas"] != 1 or before["revision"] < 1:
        raise AssertionError("test Deployment must start with one ready replica and a revision")
    base = f"/api/deployments/{TEST_NAMESPACE}/{TEST_DEPLOYMENT}"
    run = request("POST", "/api/deployments", {
        "namespace": TEST_NAMESPACE, "name": TEST_DEPLOYMENT, "image": CURRENT_IMAGE,
    })
    completed = wait_release(run["execution_id"])
    assert completed["status"] == "succeeded", "upgrade did not succeed"
    assert completed["image"] == CURRENT_IMAGE, "upgrade returned the wrong image"
    assert completed["events"], "rollout must expose Kubernetes events"
    assert "container_logs" in completed, "rollout status must expose the container log stream"
    upgraded = wait_deployment(CURRENT_IMAGE, before["revision"] + 1)
    revisions = request("GET", base + "/revisions")
    assert revisions["current_revision"] == upgraded["revision"]
    target = next((item for item in revisions["items"]
                   if item["revision"] == before["revision"] and item["image"] == before["image"]), None)
    if not target:
        raise AssertionError("original image and revision missing from rollback candidates")
    rollback = request("POST", base + "/rollback", {"revision": target["revision"]})
    assert rollback["target_image"] == before["image"]
    assert rollback["target_revision"] == before["revision"]
    rolled_back = wait_release(rollback["execution_id"])
    assert rolled_back["status"] == "succeeded", "rollback did not succeed"
    assert rolled_back["image"] == before["image"], "rollback returned the wrong image"
    restored = wait_deployment(before["image"], upgraded["revision"] + 1)
    return {
        "upgrade_execution": run["execution_id"], "rollback_execution": rollback["execution_id"],
        "initial_revision": before["revision"], "upgrade_revision": upgraded["revision"],
        "rollback_revision": restored["revision"], "restored_image": restored["image"],
    }


def verify_configmap_rollback(detail_query: str):
    rolled = request("POST", "/api/k8s/resource/rollback?" + detail_query, {"version": None})
    assert rolled["history"] and rolled["history"][0]["action"] == "rollback"
    assert rolled["manifest"]["data"]["regression"] == "first", "rollback returned incorrect data"
    live = request("GET", "/api/k8s/resource?" + detail_query)
    assert live["manifest"]["data"]["regression"] == "first", "ConfigMap was not restored"
    return len(rolled["history"])


def main() -> int:
    global TOKEN
    if not __debug__:
        raise SystemExit("Run the regression suite with Python assertions enabled")
    if not CURRENT_IMAGE:
        raise SystemExit("Set KUBEPILOT_CURRENT_IMAGE to a different, pullable test image")
    login = request("POST", "/api/auth/login", {"username": USERNAME, "password": os.environ["KUBEPILOT_PASSWORD"]})
    TOKEN = login["access_token"]
    print(f"Authenticated as {login['username']} (admin={login['is_admin']})", flush=True)

    check("health and readiness", lambda: (
        request("GET", "/healthz"), request("GET", "/readyz")
    ))
    check("current user", lambda: request("GET", "/api/me"))
    check("overview", lambda: request("GET", "/api/overview"))
    check("namespaces", lambda: {"count": len(request("GET", "/api/namespaces"))})
    check("nodes, cpu, memory and disks", lambda: {
        "count": len(request("GET", "/api/nodes")),
        "disk_paths": request("GET", "/api/node-disk-config")["paths"],
    })
    check("pods and resource metrics", lambda: {"count": len(request("GET", "/api/pods"))})
    check("deployments", lambda: {"count": len(request("GET", "/api/deployments"))})
    check("release history", lambda: {"count": len(request("GET", "/api/deployment-history?limit=500"))})
    check("roles", lambda: request("GET", "/api/roles"))
    check("audit logs", lambda: {"count": len(request("GET", "/api/audit-logs?limit=20"))})
    check("notification records", lambda: {"count": len(request("GET", "/api/notification-records?limit=20"))})
    check("alert events and incidents", lambda: {
        "all": len(request("GET", "/api/alerts?limit=50")),
        "firing": len(request("GET", "/api/alerts?status=firing&limit=50")),
    })
    check("prometheus metrics", lambda: urllib.request.urlopen(BASE_URL + "/metrics", timeout=60).status)

    def release_flow():
        result = upgrade_and_rollback()
        base = f"/api/deployments/{TEST_NAMESPACE}/{TEST_DEPLOYMENT}"
        revision = result["rollback_revision"]
        for count in (2, 1):
            request("POST", base + "/scale", {"replicas": count})
            wait_deployment(result["restored_image"], revision, count)
        previous_names = {pod["name"] for pod in ready_test_pods()}
        request("POST", base + "/restart", {})
        wait_deployment(result["restored_image"], revision + 1)
        pod = wait_ready_test_pod(previous_names)
        logs = request("GET", f"/api/pods/{TEST_NAMESPACE}/{pod['name']}/logs?tail_lines=20")
        assert "logs" in logs
        return result

    check("rolling upgrade, live status, rollback, scale, restart and pod logs", release_flow)

    def terminal_audit_flow():
        pod = wait_ready_test_pod()
        target = f"{TEST_NAMESPACE}/{pod['name']}"
        logs = request("GET", f"/api/pods/{target}/logs?tail_lines=1")
        container = next(c["name"] for c in logs["containers"] if c["type"] == "container")
        marker = f"regression-{SUFFIX}"
        command = f"TEST_TOKEN=sample-{SUFFIX} printf {marker}"
        result = request("POST", f"/api/pods/{target}/exec", {
            "container": container, "command": command,
        })
        assert result["output"] == marker and not result["truncated"]
        audits = request("GET", "/api/audit-logs?action=pod.exec&limit=20")
        entry = next(item for item in audits if item["resource"] == target and item["username"] == USERNAME)
        detail = entry["detail"]
        assert detail["command"] == f"TEST_TOKEN=[REDACTED] printf {marker}"
        assert detail["container"] == container and detail["result"] == "success"
        assert "output" not in detail and f"sample-{SUFFIX}" not in str(detail)
        return {"audit_id": entry["id"], "redaction_checked": True}

    check("single-command pod.exec, audit identity and credential masking", terminal_audit_flow)

    def resource_flow():
        types = request("GET", "/api/k8s/resource-types")
        assert any(item["kind"] == "ConfigMap" for item in types)
        query = urllib.parse.urlencode({"namespace": TEST_NAMESPACE, "api_version": "v1", "kind": "ConfigMap"})
        resources = request("GET", "/api/k8s/resources?" + query)
        assert any(item["name"] == TEST_CONFIGMAP for item in resources)
        base = {"namespace": TEST_NAMESPACE, "api_version": "v1", "kind": "ConfigMap", "name": TEST_CONFIGMAP}
        detail_query = urllib.parse.urlencode(base)
        request("GET", "/api/k8s/resource?" + detail_query)
        for value in ("first", "second"):
            content = (
                "apiVersion: v1\nkind: ConfigMap\nmetadata:\n"
                f"  name: {TEST_CONFIGMAP}\n  namespace: {TEST_NAMESPACE}\n"
                f"data:\n  regression: {value}\n"
            )
            saved = request("PUT", "/api/k8s/resource?" + detail_query, {"content": content})
            assert saved["manifest"]["data"]["regression"] == value
        diff = request("POST", "/api/k8s/resource/diff?" + detail_query, {"content": content})
        assert "regression" in diff["diff"]
        return {"types": len(types), "history": verify_configmap_rollback(detail_query)}

    check("resource list, view, edit, diff and rollback", resource_flow)

    user_id = None
    template_id = None
    rule_template_id = None
    channel_ids: list[int] = []
    rule_id = None
    subscription_id = None
    shift_id = None
    temporary_password = "Test9!" + secrets.token_urlsafe(18)
    try:
        user = request("POST", "/api/users", {
            "username": f"regression-{SUFFIX}", "password": temporary_password,
            "display_name": "回归测试用户", "phone": "13800138000",
            "email": f"regression-{SUFFIX}@example.com", "role": "operator",
        })
        user_id = user["id"]
        CREATED["users"].append(user_id)
        for _ in range(2):
            failed = request_error("POST", "/api/auth/login", {
                "username": user["username"], "password": "Wrong9!Password",
            }, 401)
            assert "用户名或密码错误" in failed["detail"]
        third = request_error("POST", "/api/auth/login", {
            "username": user["username"], "password": "Wrong9!Password",
        }, 401)
        assert "锁定 30 分钟" in third["detail"]
        locked = request_error("POST", "/api/auth/login", {
            "username": user["username"], "password": temporary_password,
        }, 423)
        assert "临时锁定" in locked["detail"]
        unlocked = request("POST", f"/api/users/{user_id}/unlock", {})
        assert unlocked["login_lock_state"] == "normal"
        assert unlocked["failed_login_attempts"] == 0
        relogin = request("POST", "/api/auth/login", {
            "username": user["username"], "password": temporary_password,
        })
        assert relogin["username"] == user["username"]
        check("login failure lockout and administrator unlock", lambda: {
            "user_id": user_id, "lock_state": unlocked["login_lock_state"],
        })
        updated_user = request("PUT", f"/api/users/{user_id}", {
            "display_name": "回归测试用户已更新", "email": f"updated-{SUFFIX}@example.com",
            "phone": "13900139000", "password": None, "role": "operator", "is_active": True,
        })
        check("user create, edit and list", lambda: {
            "id": user_id, "email": updated_user["email"],
            "listed": any(item["id"] == user_id for item in request("GET", "/api/users")),
        })

        notification_template = request("POST", "/api/notification-templates", {
            "name": f"regression-email-{SUFFIX}", "channel_type": "email",
            "title_template": "[Regression] {title}", "message_template": "{message}",
        })
        template_id = notification_template["id"]
        CREATED["notification_templates"].append(template_id)
        channel_specs = {
            "email": {"host": "smtp.invalid", "from": "regression@example.com", "to": "one@example.com,two@example.com"},
            "feishu": {"url": "https://example.invalid/feishu"},
            "dingtalk": {"url": "https://example.invalid/dingtalk"},
            "wecom": {"url": "https://example.invalid/wecom"},
            "phone_webhook": {"url": "https://example.invalid/phone", "phones": "13800000000,13900000000"},
        }
        template_ids = {"email": template_id}
        for channel_type in ("feishu", "dingtalk", "wecom", "phone_webhook"):
            item = request("POST", "/api/notification-templates", {
                "name": f"regression-{channel_type}-{SUFFIX}", "channel_type": channel_type,
                "title_template": "[Regression] {title}", "message_template": "{message}",
            })
            template_ids[channel_type] = item["id"]
            CREATED["notification_templates"].append(item["id"])
        for channel_type, config in channel_specs.items():
            config = {**config, "notification_template_id": template_ids[channel_type]}
            channel = request("POST", "/api/channels", {
                "name": f"regression-{channel_type}-{SUFFIX}", "channel_type": channel_type,
                "config": config, "enabled": False,
            })
            channel_ids.append(channel["id"])
            CREATED["channels"].append(channel["id"])
            returned = request("GET", f"/api/channels/{channel['id']}/config")
            request("PUT", f"/api/channels/{channel['id']}", {
                "name": returned["name"], "channel_type": returned["channel_type"],
                "config": returned["config"], "enabled": False,
            })
        check("notification templates and all five channel types", lambda: {
            "templates": len(template_ids), "channels": len(channel_ids),
        })

        rule_template = request("POST", "/api/alert-rule-templates", {
            "name": f"regression-rule-template-{SUFFIX}", "description": "online regression",
            "metric": "node_cpu_percent", "operator": ">", "threshold": 99,
            "duration_seconds": 60, "repeat_interval_minutes": 30,
            "severity": "warning", "namespace": "_cluster", "target_pattern": "regression-none",
        })
        rule_template_id = rule_template["id"]
        CREATED["rule_templates"].append(rule_template_id)
        rule_payload = {
            "name": f"regression-rule-{SUFFIX}", "metric": "node_cpu_percent",
            "operator": ">", "threshold": 99, "duration_seconds": 60,
            "repeat_interval_minutes": 30, "severity": "warning",
            "namespace": "_cluster", "target_pattern": "regression-none",
            "template_id": rule_template_id, "channel_ids": [channel_ids[0]], "enabled": False,
        }
        rule = request("POST", "/api/alert-rules", rule_payload)
        rule_id = rule["id"]
        CREATED["rules"].append(rule_id)
        rule_payload["threshold"] = 98
        request("PUT", f"/api/alert-rules/{rule_id}", rule_payload)
        subscription = request("POST", "/api/alert-subscriptions", {
            "name": f"regression-subscription-{SUFFIX}", "user_id": user_id,
            "rule_id": rule_id, "channel_ids": [channel_ids[0]], "enabled": True,
        })
        subscription_id = subscription["id"]
        CREATED["subscriptions"].append(subscription_id)
        check("rule template, alert rule edit and subscription", lambda: {
            "rule_template": rule_template_id, "rule": rule_id, "subscription": subscription_id,
        })

        starts_at = datetime.now(timezone.utc) + timedelta(days=1)
        shift = request("POST", "/api/on-call-shifts", {
            "user_id": user_id, "starts_at": starts_at.isoformat(),
            "ends_at": (starts_at + timedelta(hours=8)).isoformat(), "note": "online regression",
        })
        shift_id = shift["id"]
        CREATED["shifts"].append(shift_id)
        check("on-call create and list", lambda: {
            "id": shift_id,
            "listed": any(item["id"] == shift_id for item in request("GET", "/api/on-call-shifts")),
        })
    finally:
        if shift_id:
            cleanup("DELETE", f"/api/on-call-shifts/{shift_id}")
        if subscription_id:
            cleanup("DELETE", f"/api/alert-subscriptions/{subscription_id}")
        if rule_id:
            cleanup("DELETE", f"/api/alert-rules/{rule_id}")
        if rule_template_id:
            cleanup("DELETE", f"/api/alert-rule-templates/{rule_template_id}")
        for channel_id in reversed(channel_ids):
            cleanup("DELETE", f"/api/channels/{channel_id}")
        for item_id in reversed(CREATED["notification_templates"]):
            cleanup("DELETE", f"/api/notification-templates/{item_id}")
        if user_id:
            cleanup("DELETE", f"/api/users/{user_id}")

    def build_config_flow():
        build_steps = [{
            "name": "frontend", "image": "registry.example.com/build/node:20-alpine",
            "working_dir": "frontend", "command": "npm ci && npm run build",
            "env": {"NPM_CONFIG_REGISTRY": "http://npm.example.internal/repository/npm-group/"},
        }, {
            "name": "backend", "image": "registry.example.com/build/gradle:8-jdk17",
            "working_dir": ".", "command": "./gradlew :backend:bootJar --no-daemon",
            "env": {},
        }]
        script = request("POST", "/api/build-scripts", {
            "name": f"回归构建脚本-{SUFFIX}",
            "description": "online regression",
            "steps": build_steps,
        })
        config = None
        try:
            assert script["steps"] == build_steps
            config = request("POST", "/api/build-configs", {
                "name": f"regression-build-{SUFFIX}", "description": "online regression",
                "enabled": False, "git_url": "https://example.invalid/repository.git",
                "git_ref": "main", "context_dir": ".", "dockerfile": "Dockerfile",
                "destination": f"registry.invalid/regression/app:{SUFFIX}",
                "namespace": TEST_NAMESPACE, "git_secret_name": "", "registry_secret_name": "",
                "git_username": "", "git_password": "", "registry_username": "", "registry_password": "",
                "clear_git_credentials": False, "clear_registry_credentials": False,
                "build_script_id": script["id"], "build_steps": [],
                "build_args": {"REGRESSION": "true"}, "timeout_seconds": 60,
                "allow_concurrent": False, "retention_count": 2,
            })
            CREATED["build_configs"].append(config["id"])
            assert config["build_script_id"] == script["id"]
            assert config["build_script_name"] == script["name"]
            updated_script = request("PUT", f"/api/build-scripts/{script['id']}", {
                "name": script["name"], "description": "online regression updated",
                "steps": build_steps[:1],
            })
            assert updated_script["steps"] == build_steps[:1]
            listed = next(item for item in request("GET", "/api/build-configs") if item["id"] == config["id"])
            assert listed["build_script_id"] == script["id"]
            assert listed["build_script_name"] == script["name"]
            assert any(item["id"] == script["id"] for item in request("GET", "/api/build-scripts"))
            return {"config_id": config["id"], "script_id": script["id"], "steps": len(updated_script["steps"])}
        finally:
            if config:
                cleanup("DELETE", f"/api/build-configs/{config['id']}")
            cleanup("DELETE", f"/api/build-scripts/{script['id']}")

    check("build script and referenced configuration create, edit, list and delete", build_config_flow)
    def build_history_flow():
        history = request("GET", "/api/builds?limit=500")
        if not history:
            return {"count": 0, "latest": None, "detail_checked": False}
        latest = request("GET", f"/api/builds/{history[0]['id']}")
        return {"count": len(history), "latest": latest["status"], "detail_checked": True}

    check("build history list and optional log endpoint", build_history_flow)

    passed = sum(item["status"] == "passed" for item in RESULTS)
    failed = len(RESULTS) - passed
    print("REGRESSION_SUMMARY=" + json.dumps({
        "passed": passed, "failed": failed, "results": RESULTS,
    }, ensure_ascii=False), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
