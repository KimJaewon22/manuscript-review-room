import hashlib
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from media_review import app
from media_review.cli_setup import _command_script, start_setup
from media_review.cli_status import KEY_ENV_VARS
from tools import build_portable


def _zip_bytes(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.mark.parametrize("backend,install,login", [
    ("claude", "https://claude.ai/install.ps1", "auth login"),
    ("codex", "https://chatgpt.com/codex/install.ps1", "login"),
])
def test_setup_starts_visible_subscription_login_console_and_scrubs_keys(
        backend, install, login):
    calls = []
    parent_env = {"PATH": "safe", "ANTHROPIC_API_KEY": "never-pass", "OPENAI_API_KEY": "never-pass"}
    result = start_setup(backend, popen=lambda *a, **kw: calls.append((a, kw)),
                         logged_in=lambda _backend: False, env=parent_env,
                         platform="win32")
    args, kwargs = calls[0]
    command = args[0]
    assert result == {"state": "started", "backend": backend}
    assert command[0] == "powershell.exe" and "-NoExit" in command
    assert install in command[-1] and login in command[-1]
    assert kwargs["creationflags"] and kwargs["close_fds"] is True
    assert all(name not in kwargs["env"] for name in KEY_ENV_VARS)
    assert "--with-api-key" not in command[-1]
    assert parent_env["OPENAI_API_KEY"] == "never-pass"  # copy was scrubbed, parent untouched


def test_setup_skips_when_already_logged_in():
    result = start_setup("claude", popen=lambda *_a, **_kw: pytest.fail("must skip"),
                         logged_in=lambda _backend: True, platform="win32")
    assert result == {"state": "available", "backend": "claude"}


@pytest.mark.parametrize("backend,expected", [
    ("claude", "claude"), ("codex", "codex"),
])
def test_login_command_installs_if_missing_then_checks_status(backend, expected):
    command = _command_script(backend)
    assert expected in command and "-ErrorAction SilentlyContinue" in command
    assert "auth status" in command if backend == "claude" else "login status" in command
    assert "if ($LASTEXITCODE -ne 0)" in command


def test_portable_builder_vendors_embedded_python_and_verified_pypdf(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (root / "media_review").mkdir()
    (root / "media_review" / "__init__.py").write_text("", encoding="utf-8")
    (root / "docs").mkdir()
    for name in build_portable.APP_FILES:
        if name != "media_review":
            (root / name).write_text("fixture", encoding="utf-8")
    python_zip = _zip_bytes({"python314._pth": b"python314.zip\n.\n#import site\n"})
    wheel = _zip_bytes({"pypdf/__init__.py": b"__version__ = '6.21.1'\n"})
    metadata = {"info": {"version": "6.21.1"}, "urls": [{
        "packagetype": "bdist_wheel", "filename": "pypdf-6.21.1-py3-none-any.whl",
        "url": "https://test.invalid/pypdf.whl",
        "digests": {"sha256": hashlib.sha256(wheel).hexdigest()},
    }]}
    responses = {
        build_portable.PYTHON_EMBED: python_zip,
        build_portable.PYPDF_JSON: json.dumps(metadata).encode(),
        "https://test.invalid/pypdf.whl": wheel,
    }
    output = build_portable.build_portable(
        tmp_path / "portable", root=root,
        downloader=lambda url: responses[url])
    pth = (output / "runtime" / "python314._pth").read_text(encoding="utf-8")
    assert "import site" in pth and "Lib\\site-packages" in pth
    assert ".." in pth.splitlines()  # app folder on sys.path for the embedded runtime
    assert (output / "runtime" / "Lib" / "site-packages" / "pypdf" / "__init__.py").is_file()
    assert (output / "실행.bat").is_file()
    for name in ("journal_catalog.json", "LICENSE.txt", "THIRD_PARTY.md", "SECURITY.md",
                 "docs/START_HERE_ko.md"):
        assert (output / name).is_file(), name
    assert "3.14.8" in (output / "PORTABLE_RUNTIME.txt").read_text(encoding="utf-8")


def test_portable_builder_rejects_wheel_hash_mismatch(tmp_path):
    metadata = {"info": {"version": "6.21.1"}, "urls": [{
        "packagetype": "bdist_wheel", "filename": "pypdf-6.21.1-py3-none-any.whl",
        "url": "https://test.invalid/pypdf.whl", "digests": {"sha256": "bad"},
    }]}
    responses = {
        build_portable.PYTHON_EMBED: _zip_bytes({"python314._pth": b"#import site\n"}),
        build_portable.PYPDF_JSON: json.dumps(metadata).encode(),
        "https://test.invalid/pypdf.whl": b"not a wheel",
    }
    with pytest.raises(ValueError, match="hash mismatch"):
        build_portable.build_portable(
            tmp_path / "portable", root=tmp_path,
            downloader=lambda url: responses[url])


def test_launcher_checks_system_versions_before_embedded_runtime():
    launcher = (app.ROOT / "실행.bat").read_text(encoding="utf-8")
    assert launcher.index("for %%V in (3.14 3.13 3.12 3.11 3.10 3.9)") < launcher.index("runtime\\python.exe")
    assert "import sys,pypdf; assert sys.version_info.major==3 and sys.version_info.minor in {9,10,11,12,13,14}" in launcher
    assert "SmartScreen" in launcher and "추가 정보" in launcher


def test_cli_status_only_uses_supported_python_versions(monkeypatch):
    monkeypatch.setattr(app.sys, "version_info", (3, 15, 0))
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda _name: object())
    assert any("3.9~3.14" in error for error in app.preflight())
