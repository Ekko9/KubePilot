"""Run the exact two-stage /bin/sh -> Bash audit hook with a real shell."""

import base64
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from app.k8s import _pod_terminal_shell


def _run_shell(commands, tmp_path):
    if os.name == "nt":
        git = shutil.which("git")
        if not git:
            pytest.skip("Git Bash is required on Windows")
        tools = Path(git).resolve().parents[1] / "usr" / "bin"
        shell, path = tools / "sh.exe", str(tools)
    else:
        shell, path = Path("/bin/sh"), os.defpath
    if not shell.exists() or not shutil.which("bash", path=path) or not shutil.which("base64", path=path):
        pytest.skip("requires sh, Bash and base64")
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
    env.update(PATH=path, HOME=str(tmp_path), LANG="C.UTF-8", HISTTIMEFORMAT="%T ")
    return subprocess.run(
        [str(shell), "-c", _pod_terminal_shell()],
        input=("\n".join(commands) + "\nexit\n").encode(),
        capture_output=True,
        cwd=tmp_path,
        env=env,
        timeout=20,
        check=True,
    )


def test_prompt_reports_each_command_once_with_intact_base64(tmp_path):
    # "echo ping" includes a literal n in its base64, and the long command
    # forces coreutils to wrap its encoded output over multiple lines.
    commands = ["echo ping", "", "echo ping", "echo '中文 $HOME'", "echo " + "x" * 2200, "echo done"]
    result = _run_shell(commands, tmp_path)
    frames = re.findall(rb"\x1b]777;KubePilot;(.*?)\x07", result.stdout, re.DOTALL)
    assert [base64.b64decode(frame, validate=True).decode() for frame in frames] == [
        command[:2000] for command in commands if command
    ]
    assert b"history expansion failed" not in result.stderr


def test_missing_base64_keeps_shell_usable(tmp_path):
    result = _run_shell(["PATH=/nonexistent", "echo available"], tmp_path)
    assert b"available" in result.stdout
    assert b"777;KubePilot;" not in result.stdout
    assert b"base64: command not found" not in result.stderr
