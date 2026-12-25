#!/usr/bin/env python3
"""Build a self-contained offline delivery, excluding all environment secrets."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import time

from deploy import ROOT, InstallError, load_manifest


def build(root, images_dir, output):
    images = load_manifest(images_dir)
    architectures = {entry["architecture"] for entry in images}
    if len(architectures) != 1:
        raise InstallError("镜像架构必须一致。")
    architecture = next(iter(architectures))
    output.mkdir(parents=True, exist_ok=True)
    target = output / ("kubepilot-devops-v1.0.0-offline-linux-" + architecture + ".tar.gz")
    temporary = target.with_suffix(target.suffix + ".partial")
    prefix = "kubepilot-devops-v1.0.0"
    source_files = []
    for directory in ("app", "chart", "scripts", "sql", "docs", "tests"):
        for path in (root / directory).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                source_files.append(path)
    for name in ("deploy.sh", "README.md", "Dockerfile", "requirements.txt", "requirements-dev.txt",
                 "values-private.example.yaml", ".dockerignore", ".gitignore", ".gitattributes"):
        source_files.append(root / name)
    source_manifest = {}
    with tarfile.open(str(temporary), "w:gz", compresslevel=1) as archive:
        for path in sorted(source_files):
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or any(word in path.name.lower() for word in (".backup", ".bak", ".env")):
                raise InstallError("拒绝打包未知文件：" + relative)
            data = path.read_bytes().replace(b"\r\n", b"\n")
            source_manifest[relative] = hashlib.sha256(data).hexdigest()
            info = tarfile.TarInfo(prefix + "/" + relative)
            info.size = len(data)
            info.mode = 0o755 if path.suffix == ".sh" else 0o644
            info.mtime = int(path.stat().st_mtime)
            archive.addfile(info, io.BytesIO(data))
        for name in ["manifest.json"] + [entry["file"] for entry in images]:
            archive.add(str(images_dir / name), arcname=prefix + "/images/" + name, recursive=False)
        data = json.dumps({"schema_version": 1, "files": source_manifest}, indent=2).encode("utf-8")
        info = tarfile.TarInfo(prefix + "/source-manifest.json")
        info.size, info.mode = len(data), 0o644
        info.mtime = int(time.time())
        archive.addfile(info, io.BytesIO(data))
    os.replace(str(temporary), str(target))
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    checksum = target.with_name(target.name + ".sha256")
    # GNU sha256sum treats a Windows CR as part of the archive filename.
    checksum.write_bytes((digest.hexdigest() + "  " + target.name + "\n").encode("ascii"))
    print(str(target))
    print("SHA256=" + digest.hexdigest())
    print("SOURCE_FILES=" + str(len(source_manifest)))
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images-dir", type=Path, default=ROOT / "images")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    build(ROOT, args.images_dir, args.output)
