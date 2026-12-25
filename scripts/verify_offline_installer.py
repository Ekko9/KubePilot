#!/usr/bin/env python3
"""Exercise the actual offline CLI with real Helm rendering and mocked cluster tools.

No Kubernetes resources are created and no real runtime imports are performed.
Requires Linux, Bash, Helm 3 and an existing complete offline image directory.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from deploy import ROOT, load_manifest


MOCK = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, tarfile
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
state = Path(os.environ['KP_TEST_STATE'])
node = os.environ.get('KP_TEST_NODE', 'manager')
with (state / 'calls.jsonl').open('a') as handle:
    handle.write(json.dumps([node, tool, args]) + '\n')

def read_tar():
    images = []
    with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as archive:
        for member in archive:
            if member.name == 'manifest.json':
                images = [tag for entry in json.load(archive.extractfile(member)) for tag in entry.get('RepoTags', [])]
    path = state / (node + '.images.json')
    previous = json.loads(path.read_text()) if path.exists() else []
    path.write_text(json.dumps(sorted(set(previous + images))))

def canonical(image):
    first = image.split('/')[0]
    if '/' not in image:
        return 'docker.io/library/' + image
    if '.' not in first and ':' not in first and first != 'localhost':
        return 'docker.io/' + image
    return image

if tool == 'ssh':
    env = dict(os.environ, KP_TEST_NODE=args[-2].split('@')[-1])
    sys.exit(subprocess.run(['bash', '-c', args[-1]], env=env).returncode)
if tool in ('ctr', 'docker'):
    if 'import' in args or 'load' in args:
        if os.environ.get('KP_IMPORT_FAIL'):
            sys.exit(31)
        read_tar()
    elif 'list' in args:
        path = state / (node + '.images.json')
        print('\n'.join(canonical(image) for image in json.loads(path.read_text())))
    elif 'inspect' in args:
        path = state / (node + '.images.json')
        sys.exit(0 if path.exists() and args[-1] in json.loads(path.read_text()) else 32)
    sys.exit(0)
if tool == 'helm':
    if args[0] == 'version':
        print('v3.17.0')
    elif args[0] == 'list':
        print(json.dumps([{'name': 'install-smoke'}] if os.environ.get('KP_EXISTS') else []))
    elif args[0] in ('lint', 'template'):
        sys.exit(subprocess.run([os.environ['KP_REAL_HELM']] + args).returncode)
    elif args[0] == 'install':
        if os.environ.get('KP_HELM_FAIL'):
            sys.exit(42)
        if '--atomic' not in args or '--wait' not in args:
            sys.exit(43)
        command = [os.environ['KP_REAL_HELM'], 'template', args[1], args[2], '-n', args[args.index('-n')+1]]
        for index, value in enumerate(args):
            if value == '-f':
                command += ['-f', args[index+1]]
        rendered = subprocess.check_output(command).decode()
        if 'image: "kubepilot-devops:v1.0.0"' not in rendered or 'imagePullPolicy: Always' in rendered:
            sys.exit(44)
        (state / 'installed').touch()
    else:
        sys.exit(45)
    sys.exit(0)
if tool == 'kubectl':
    if args[:2] == ['config', 'current-context']:
        print('isolated-offline-test')
    elif args[:3] == ['get', 'nodes', '-o']:
        nodes = []
        for index, runtime in enumerate(('containerd', 'docker'), 1):
            nodes.append({'metadata': {'name': 'worker-' + str(index)}, 'status': {
                'nodeInfo': {'operatingSystem': 'linux', 'architecture': 'amd64', 'containerRuntimeVersion': runtime + '://1.0'},
                'conditions': [{'type': 'Ready', 'status': 'True'}],
                'addresses': [{'type': 'InternalIP', 'address': 'worker-' + str(index) + '.example.test'}],
            }})
        print(json.dumps({'items': nodes}))
    elif args[:2] == ['get', 'clusterrole,clusterrolebinding']:
        print('{"items": []}')
    elif 'deployment,daemonset,service' in args:
        print(json.dumps({'items': [
            {'kind': 'Deployment', 'metadata': {'name': 'devops-platform'}},
            {'kind': 'DaemonSet', 'metadata': {'name': 'devops-platform-monitor'}},
            {'kind': 'Service', 'metadata': {'name': 'devops-platform'}, 'spec': {'ports': [{'nodePort': 30088}]}},
        ]}))
    elif 'rollout' in args and not (state / 'installed').exists():
        sys.exit(46)
    sys.exit(0)
sys.exit(99)
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images-dir", type=Path, default=ROOT / "images")
    args = parser.parse_args()
    real_helm = shutil.which("helm")
    if os.name != "posix" or not real_helm:
        raise SystemExit("Run on Linux with Helm 3 installed.")
    images = load_manifest(args.images_dir)
    with tempfile.TemporaryDirectory(prefix="kubepilot-installer-smoke-") as temp:
        temp = Path(temp)
        mocks = temp / "bin"
        mocks.mkdir()
        for name in ("kubectl", "helm", "ssh", "ctr", "docker"):
            file = mocks / name
            file.write_text(MOCK, encoding="utf-8")
            file.chmod(0o755)
        values = temp / "values-private.yaml"
        values.write_text(json.dumps({
            "database": {"host": "mysql.example.test", "password": 'Fixture!\"abc:123'},
            "security": {"secretKey": "a" * 64, "encryptionKey": "A" * 43 + "=", "adminPassword": "Fixture1!"},
        }), encoding="utf-8")
        results = []
        for name, flags, variables in (
            ("offline-install-two-runtimes", ["--yes"], {}),
            ("read-only-check", ["--check"], {}),
            ("existing-release-protected", ["--yes"], {"KP_EXISTS": "1"}),
            ("import-failure-stops-install", ["--yes"], {"KP_IMPORT_FAIL": "1"}),
            ("helm-failure-not-reported-success", ["--yes"], {"KP_HELM_FAIL": "1"}),
        ):
            state = temp / name
            state.mkdir()
            env = dict(os.environ, PATH=str(mocks) + ":" + os.environ["PATH"],
                       KP_TEST_STATE=str(state), KP_REAL_HELM=real_helm, PYTHONIOENCODING="utf-8")
            env.update(variables)
            command = [sys.executable, str(ROOT / "scripts" / "deploy.py"), "--offline",
                       "--images-dir", str(args.images_dir.resolve()), "--values", str(values),
                       "--release", "install-smoke", "--namespace", "install-smoke",
                       "--containerd-address", "/test/containerd.sock"] + flags
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    universal_newlines=True, env=env, timeout=120)
            journal = state / "calls.jsonl"
            calls = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
            imports = [call for call in calls if call[1] in ("ctr", "docker") and
                       ("import" in call[2] or "load" in call[2])]
            installs = [call for call in calls if call[1] == "helm" and call[2][0] == "install"]
            expected_code = 0 if not variables else 1
            assert result.returncode == expected_code, (name, result.stderr)
            if name == "offline-install-two-runtimes":
                assert len(imports) == 6 and len(installs) == 1
                for host in ("worker-1.example.test", "worker-2.example.test"):
                    imported = json.loads((state / (host + ".images.json")).read_text())
                    assert set(imported) == {image["image"] for image in images}
                assert "部署成功" in result.stdout
            elif name in ("read-only-check", "existing-release-protected"):
                assert not imports and not installs
            elif name == "import-failure-stops-install":
                assert imports and not installs
            elif name == "helm-failure-not-reported-success":
                assert "部署成功" not in result.stdout
            assert 'Fixture!\\"abc:123' not in result.stdout + result.stderr
            results.append({"case": name, "passed": True, "runtime_imports": len(imports), "helm_installs": len(installs)})
        print(json.dumps({"real_cluster_changes": False, "results": results}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
