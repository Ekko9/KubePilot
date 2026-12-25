import hashlib
import json
from pathlib import Path
import runpy
import tarfile
from types import SimpleNamespace

import pytest

from scripts import deploy


def manifest_for(directory):
    images = []
    for role, image in (
        ("platform", "kubepilot-devops:v1.0.0"),
        ("git", "alpine/git:2.49.1"),
        ("kaniko", "gcr.io/kaniko-project/executor:v1.24.0-debug"),
    ):
        filename = role + ".tar.gz"
        content = (role + "-archive").encode()
        (directory / filename).write_bytes(content)
        images.append({
            "role": role, "image": image, "file": filename,
            "os": "linux", "architecture": "amd64",
            "sha256": hashlib.sha256(content).hexdigest(),
        })
    (directory / "manifest.json").write_text(json.dumps({
        "schema_version": 1, "images": images,
    }), encoding="utf-8")
    return images


def test_offline_manifest_is_verified_and_drives_chart_values(tmp_path):
    manifest_for(tmp_path)

    images = deploy.load_manifest(tmp_path)
    values = deploy.offline_overrides(images)

    assert values["image"] == {
        "repository": "kubepilot-devops", "tag": "v1.0.0",
        "digest": "", "pullPolicy": "IfNotPresent",
    }
    assert values["kaniko"]["gitCloneImage"] == "alpine/git:2.49.1"
    assert values["kaniko"]["image"] == "gcr.io/kaniko-project/executor:v1.24.0-debug"


def test_offline_manifest_rejects_modified_archive(tmp_path):
    manifest_for(tmp_path)
    (tmp_path / "platform.tar.gz").write_bytes(b"tampered")

    with pytest.raises(deploy.InstallError, match="校验失败"):
        deploy.load_manifest(tmp_path)


def test_private_values_are_exclusive_and_keep_special_characters(tmp_path):
    output = tmp_path / "values-private.yaml"
    values = {"database": {"password": 'A!b:c"d\\e'}}

    deploy.write_private(output, values)

    assert json.loads(output.read_text(encoding="utf-8")) == values
    with pytest.raises(deploy.InstallError, match="拒绝覆盖"):
        deploy.write_private(output, values)


def test_cluster_nodes_requires_ready_supported_nodes():
    images = [{"architecture": "amd64"}]
    node = {
        "metadata": {"name": "worker-1"},
        "status": {
            "nodeInfo": {
                "operatingSystem": "linux", "architecture": "amd64",
                "containerRuntimeVersion": "containerd://1.7.0",
            },
            "conditions": [{"type": "Ready", "status": "True"}],
            "addresses": [{"type": "InternalIP", "address": "10.0.0.11"}],
        },
    }

    assert deploy.cluster_nodes([node], images) == [{
        "name": "worker-1", "host": "10.0.0.11", "runtime": "containerd",
    }]
    node["status"]["conditions"][0]["status"] = "False"
    with pytest.raises(deploy.InstallError, match="未 Ready"):
        deploy.cluster_nodes([node], images)


def test_importer_command_quotes_remote_values():
    args = SimpleNamespace(containerd_address="/run/containerd/containerd.sock")
    node = {"runtime": "containerd"}

    command = deploy.importer_command(
        "/tmp/kubepilot-import.123", node, args,
        ["/dev/stdin", "--image", "registry.example/team/app:v1"],
    )

    assert "--address /run/containerd/containerd.sock" in command
    assert command.endswith("--image registry.example/team/app:v1")


def test_password_and_argument_validation():
    assert deploy.strong_password("ValidPass1!")
    assert not deploy.strong_password("NoSpecial1")
    assert deploy.parse_args(["--offline", "--node-port", "30088"]).offline
    with pytest.raises(SystemExit):
        deploy.parse_args(["--node-port", "8080"])


def test_existing_release_is_rejected_before_import_or_install(monkeypatch, tmp_path):
    monkeypatch.setattr(deploy.shutil, "which", lambda tool: "/mock/" + tool)
    monkeypatch.setattr(deploy, "run", lambda command, **kwargs: SimpleNamespace(
        stdout="v3.17.0" if command[:2] == ["helm", "version"] else "test-context", returncode=0,
    ))
    monkeypatch.setattr(deploy, "json_output", lambda command: [{"name": "devops-platform"}])
    with pytest.raises(deploy.InstallError, match="已存在"):
        deploy.main(["--online", "--values", str(tmp_path / "never-created.yaml"), "--yes"])
    assert not list(tmp_path.iterdir())


def test_bundle_is_portable_verified_and_excludes_private_values(monkeypatch, tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    for directory in ("app", "chart", "scripts", "sql", "docs", "tests"):
        (root / directory).mkdir()
    for name in ("deploy.sh", "README.md", "Dockerfile", "requirements.txt", "requirements-dev.txt",
                 "values-private.example.yaml", ".dockerignore", ".gitignore", ".gitattributes"):
        (root / name).write_bytes(b"example\r\n")
    (root / "values-private.yaml").write_text("must-not-ship", encoding="utf-8")
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    manifest_for(images_dir)
    monkeypatch.syspath_prepend(str(deploy.ROOT / "scripts"))
    packager = runpy.run_path(str(deploy.ROOT / "scripts" / "build-offline-bundle.py"))

    output = packager["build"](root, images_dir, tmp_path / "output")

    checksum = output.with_name(output.name + ".sha256").read_bytes()
    assert b"\r" not in checksum
    assert checksum == (hashlib.sha256(output.read_bytes()).hexdigest() + "  " + output.name + "\n").encode("ascii")
    prefix = "kubepilot-devops-v1.0.0/"
    with tarfile.open(output) as archive:
        assert prefix + "values-private.yaml" not in archive.getnames()
        assert archive.extractfile(prefix + "deploy.sh").read() == b"example\n"
        assert archive.getmember(prefix + "deploy.sh").mode == 0o755
        assert archive.getmember(prefix + "deploy.sh").mtime > 0
        manifest = json.load(archive.extractfile(prefix + "source-manifest.json"))
        for name, digest in manifest["files"].items():
            assert hashlib.sha256(archive.extractfile(prefix + name).read()).hexdigest() == digest
        images = json.load(archive.extractfile(prefix + "images/manifest.json"))["images"]
        for entry in images:
            assert hashlib.sha256(archive.extractfile(prefix + "images/" + entry["file"]).read()).hexdigest() == entry["sha256"]
