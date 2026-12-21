"""Acceptance checks for the interactive Pod terminal.

These checks intentionally inspect the shipped contract as well as the UI.  A
terminal regression can otherwise look like a normal command-exec regression
while silently dropping stdin, TTY resize, or the zoom controls required by
Vim and shell completion.
"""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_interactive_terminal_contract_keeps_stdin_tty_and_resize():
    k8s = (ROOT / "app" / "k8s.py").read_text(encoding="utf-8")
    main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")

    assert "def open_pod_terminal" in k8s
    assert "stdin=True" in k8s
    assert "stdout=True" in k8s
    assert "tty=True" in k8s
    assert "binary=True" in k8s
    assert 'command=["/bin/sh", "-c", shell]' in k8s
    assert '"write_channel",' in main
    assert 'event.get("type") == "resize"' in main
    assert "/terminal/containers" in main


def test_terminal_ui_has_zoom_maximize_and_lifecycle_controls():
    template = (ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
    javascript = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

    for element_id in (
        "pod-terminal-font-down",
        "pod-terminal-font-reset",
        "pod-terminal-font-up",
        "pod-terminal-maximize",
        "pod-terminal-clear",
        "pod-terminal-disconnect",
        "pod-terminal-reconnect",
    ):
        assert f'id="{element_id}"' in template
    assert "xterm-5.5.0.js" in template
    assert "xterm-addon-fit-0.10.0.js" in template
    assert "terminalEmulator.onData" in javascript
    assert 'type: \'resize\'' in javascript
    assert "terminalEmulator.options.fontSize" in javascript
    assert "is-terminal-maximized" in javascript


def test_terminal_documentation_explains_image_dependencies_and_audit_scope():
    docs = (ROOT / "docs" / "FUNCTIONS.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    for text in (docs, readme):
        assert "bash-completion" in text
        assert "Vim" in text
        assert "pods/exec" in text
        assert "不会记录原始按键" in text or "不记录原始按键" in text
