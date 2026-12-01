"""Offline checks for the one-page UI bridge and launcher."""

import pytest
import os
import sqlite3
import subprocess
import sys
import shutil
from pathlib import Path

from media_review import app


def test_check_command_calls_out_optional_ollama(monkeypatch, capsys):
    monkeypatch.setattr(app, "preflight", lambda: [])
    assert app.main(["--check"]) == 0
    assert "Ollama와 로컬 모델은 선택 사항" in capsys.readouterr().out


def test_check_reports_optional_pdf_parser_and_java(monkeypatch, capsys):
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(app.shutil, "which", lambda _name: None)
    monkeypatch.setattr(app, "_models", lambda: (_ for _ in ()).throw(OSError("offline")))
    assert app.main(["--check"]) == 0
    output = capsys.readouterr().out
    assert "Java 없음, opendataloader-pdf 설치됨" in output
    assert "pypdf" in output and "Ollama와 로컬 모델은 선택 사항" in output


def test_preflight_accepts_ollama_latest_tag(monkeypatch):
    original = app.importlib.util.find_spec
    monkeypatch.setattr(app.importlib.util, "find_spec",
                        lambda name: object() if name == "media_review.api_server" else original(name))
    monkeypatch.setattr(app, "_models", lambda: {"qwen2.5:3b", "bge-m3:latest"})
    assert app.preflight() == []


def test_preflight_allows_missing_ollama_and_warns(monkeypatch, capsys):
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda _: object())
    monkeypatch.setattr(app, "_models", lambda: (_ for _ in ()).throw(OSError("offline")))
    assert app.preflight() == []
    assert "선택 사항" in capsys.readouterr().out


def test_empty_library_makes_missing_embedding_optional(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda _: object())
    monkeypatch.setattr(app, "_models", lambda: {"qwen2.5:3b"})
    monkeypatch.setattr(app, "_library_has_papers", lambda: False)
    assert app.preflight() == []
    assert "opendataloader-pdf" in capsys.readouterr().out
    assert not (tmp_path / "literature.sqlite3").exists()


def test_populated_library_missing_embedding_is_warning_only(monkeypatch, capsys):
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda _: object())
    monkeypatch.setattr(app, "_models", lambda: {"qwen2.5:3b"})
    monkeypatch.setattr(app, "_library_has_papers", lambda: True)
    assert app.preflight() == []
    assert "bge-m3" in capsys.readouterr().out


def test_library_probe_reads_existing_db_without_creating_one(tmp_path):
    assert app._library_has_papers(tmp_path) is False
    assert not (tmp_path / "literature.sqlite3").exists()
    with sqlite3.connect(str(tmp_path / "literature.sqlite3")) as connection:
        connection.execute("CREATE TABLE papers (id TEXT)")
        connection.execute("INSERT INTO papers VALUES ('one')")
    assert app._library_has_papers(tmp_path) is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")
@pytest.mark.parametrize("python_ready,expected", [(False, "py -3.11"), (True, "python")])
def test_launcher_selects_an_interpreter_with_ui_packages(tmp_path, python_ready, expected):
    marker = tmp_path / "selected.txt"
    (tmp_path / "python.cmd").write_text(
        '@echo off\r\n'
        + f'if "%1"=="-c" exit /b {0 if python_ready else 1}\r\n'
        + 'if "%1"=="-m" (echo python>"%MPR_TEST_MARKER%" & exit /b 0)\r\n'
        + 'exit /b 1\r\n', encoding="ascii")
    (tmp_path / "py.cmd").write_text(
        '@echo off\r\n'
        'if not "%1"=="-3.11" exit /b 1\r\n'
        'if "%2"=="-c" exit /b 0\r\n'
        'if "%2"=="-m" (echo py -3.11>"%MPR_TEST_MARKER%" & exit /b 0)\r\n'
        'exit /b 1\r\n', encoding="ascii")
    env = os.environ.copy()
    env["PATH"] = str(tmp_path) + os.pathsep + env["PATH"]
    env["MPR_TEST_MARKER"] = str(marker)
    launcher = tmp_path / "launch.bat"
    shutil.copyfile(next(Path(__file__).resolve().parents[1].glob("*.bat")), launcher)
    result = subprocess.run(["cmd", "/d", "/c", str(launcher)],
                            env=env, capture_output=True, timeout=15)
    assert result.returncode == 0
    assert marker.read_text(encoding="utf-8").strip() == expected


