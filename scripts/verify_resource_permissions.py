#!/usr/bin/env python3
"""Verify resource role/menu permissions using isolated fixtures and temporary users.

Requires kubectl access and KUBEPILOT_PASSWORD in the environment. Creates a
dedicated namespace and removes it along with all temporary users on exit.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid


BASE_URL = os.environ.get("KUBEPILOT_URL", "http://127.0.0.1:30088").rstrip("/")


def call(method, path, body=None, token="", expected=200):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    if status != expected:
        raise AssertionError(f"{method} {path}: expected HTTP {expected}, got {status}")
    return json.loads(raw) if raw else None


def kubectl(*args, manifest=None):
    result = subprocess.run(
        ["kubectl", *args], input=None if manifest is None else json.dumps(manifest),
        text=True, capture_output=True, check=True,
    )
    return result.stdout


def main():
    suffix = uuid.uuid4().hex[:12]
    namespace = f"kubepilot-permission-{suffix}"
    admin = call("POST", "/api/auth/login", {
        "username": os.environ.get("KUBEPILOT_USERNAME", "admin"),
        "password": os.environ["KUBEPILOT_PASSWORD"],
    })["access_token"]
    users = []
    created_namespace = False
    try:
        kubectl("create", "namespace", namespace)
        created_namespace = True
        for kind, name in (("ConfigMap", "permission-smoke"), ("Secret", "permission-secret")):
            kubectl("create", "-f", "-", manifest={
                "apiVersion": "v1", "kind": kind,
                "metadata": {"name": name, "namespace": namespace}, "data": {},
            })

        def path(kind="ConfigMap", action=""):
            query = urllib.parse.urlencode({
                "namespace": namespace, "api_version": "v1", "kind": kind,
                "name": "permission-smoke" if kind == "ConfigMap" else "permission-secret",
            })
            return "/api/k8s/resource" + action + "?" + query

        operator_id = None
        operator_token = None
        operator_username = None
        for role in ("tester", "developer", "operator"):
            username = f"permission-{role}-{suffix}"
            initial = "Initial9!" + secrets.token_urlsafe(16)
            changed = "Changed9!" + secrets.token_urlsafe(16)
            user = call("POST", "/api/users", {
                "username": username, "display_name": f"权限验收-{role}-{suffix}",
                "email": f"{username}@example.com", "phone": "13800138000",
                "role": role, "password": initial,
            }, admin)
            users.append(user["id"])
            token = call("POST", "/api/auth/login", {
                "username": username, "password": initial,
            })["access_token"]
            call("POST", "/api/auth/change-password", {
                "current_password": initial, "new_password": changed,
            }, token)
            detail = call("GET", path(), token=token)
            assert detail["editable"] is (role == "operator")
            if role == "operator":
                operator_id, operator_token, operator_username = user["id"], token, username
                manifest = json.loads(kubectl(
                    "get", "configmap", "permission-smoke", "-n", namespace, "-o", "json",
                ))
                manifest["data"] = {"permission": "operator-updated"}
                saved = call("PUT", path(), {"content": json.dumps(manifest)}, token)
                assert saved["editable"] and saved["can_rollback"]
                assert "operator-updated" in saved["content"]
                difference = call("POST", path(action="/diff"), {"content": saved["content"]}, token)
                assert difference["rows"]
                rolled = call("POST", path(action="/rollback"), {"version": None}, token)
                assert rolled["editable"] and "operator-updated" not in rolled["content"]
                assert len(rolled["history"]) >= 3
            else:
                call("PUT", path(), {"content": detail["content"]}, token, expected=403)
                call("POST", path(action="/rollback"), {"version": None}, token, expected=403)
            assert all(item["kind"] != "Secret" for item in call("GET", "/api/k8s/resource-types", token=token))
            call("GET", path("Secret"), token=token, expected=403)
            call("PUT", path("Secret"), {"content": "{}"}, token, expected=403)
            call("POST", path("Secret", "/rollback"), {"version": None}, token, expected=403)
            call("GET", "/api/permissions/catalog", token=token, expected=403)
            print(f"PASS {role}: resource access, write policy, Secret and permission boundaries", flush=True)

        audit_logs = call("GET", "/api/audit-logs?limit=500", token=admin)
        for action in ("k8s_resource.update", "k8s_resource.rollback"):
            assert any(
                item["username"] == operator_username and item["action"] == action
                for item in audit_logs
            ), f"missing operator audit: {action}"
        assert call("GET", path("Secret"), token=admin)["editable"]
        print("PASS administrator Secret access and operator update/rollback audit", flush=True)

        call("PUT", f"/api/users/{operator_id}/menu-permissions", {"menu_permissions": []}, admin)
        call("GET", path(), token=operator_token, expected=403)
        call("PUT", path(), {"content": "{}"}, operator_token, expected=403)
        call("POST", path(action="/rollback"), {"version": None}, operator_token, expected=403)
        print("PASS revoked operator menu blocks reads, saves and rollbacks with existing token", flush=True)
        print("RESOURCE_PERMISSION_REGRESSION=passed", flush=True)
    finally:
        errors = []
        for user_id in reversed(users):
            try:
                call("DELETE", f"/api/users/{user_id}", token=admin)
            except Exception as exc:
                errors.append(str(exc))
        if created_namespace:
            try:
                kubectl("delete", "namespace", namespace, "--wait=false")
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise RuntimeError("Fixture cleanup failed: " + "; ".join(errors))


if __name__ == "__main__":
    main()
