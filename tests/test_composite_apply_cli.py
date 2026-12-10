"""Safety and reporting tests for the composite application CLI."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from converter.composite.apply import cli
from converter.composite.apply.verify import RenpyCompileResult


def _config(tmp_path: Path, live_game: Path) -> SimpleNamespace:
    return SimpleNamespace(
        game_folder=live_game,
        runtime_base=tmp_path / "runtime",
        runtime_executable=tmp_path / "runtime" / "python.exe",
        launcher_name="launcher.py",
    )


def _result(**overrides) -> SimpleNamespace:
    values = {
        "report_id": "report",
        "apply_ready": True,
        "written": False,
        "sources": (),
        "generated": (),
        "unchanged": (),
        "blockers": (),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _inputs(tmp_path: Path) -> tuple[Path, Path]:
    database = tmp_path / "run.sqlite"
    database.touch()
    game = tmp_path / "copy" / "game"
    game.mkdir(parents=True)
    return database, game


def test_cli_defaults_to_dry_run_and_reports_everything(tmp_path: Path, monkeypatch) -> None:
    database, game = _inputs(tmp_path)
    live = tmp_path / "live" / "game"
    monkeypatch.setattr(cli, "load_composite_config", lambda *_args, **_kwargs: _config(tmp_path, live))
    monkeypatch.setattr(cli, "apply_to_game", lambda *_args, **_kwargs: _result())

    result = CliRunner().invoke(
        cli.app,
        ["--database", str(database), "--run-id", "run", "--game-folder", str(game)],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["apply_ready"] is True
    assert payload["written"] is False
    assert payload["blockers"] == []


def test_cli_refuses_write_to_live_game(tmp_path: Path, monkeypatch) -> None:
    database, game = _inputs(tmp_path)
    monkeypatch.setattr(cli, "load_composite_config", lambda *_args, **_kwargs: _config(tmp_path, game))

    def forbidden(*_args, **_kwargs):
        raise AssertionError("live game application must not be called")

    monkeypatch.setattr(cli, "apply_to_game", forbidden)
    result = CliRunner().invoke(
        cli.app,
        ["--database", str(database), "--run-id", "run", "--game-folder", str(game), "--write"],
    )
    assert result.exit_code != 0
    assert "clean game copy" in result.output


def test_cli_write_compile_uses_clean_copy_runtime(tmp_path: Path, monkeypatch) -> None:
    database, game = _inputs(tmp_path)
    live = tmp_path / "live" / "game"
    monkeypatch.setattr(cli, "load_composite_config", lambda *_args, **_kwargs: _config(tmp_path, live))
    monkeypatch.setattr(
        cli,
        "apply_to_game",
        lambda *_args, **_kwargs: _result(written=True),
    )
    calls: list[Path] = []

    def fake_compile(project: Path, **_kwargs) -> RenpyCompileResult:
        calls.append(project)
        return RenpyCompileResult(0, "compiled", ())

    monkeypatch.setattr(cli, "compile_renpy_project", fake_compile)
    result = CliRunner().invoke(
        cli.app,
        [
            "--database",
            str(database),
            "--run-id",
            "run",
            "--game-folder",
            str(game),
            "--write",
            "--compile",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls == [game.parent]
    assert json.loads(result.output)["compile"]["returncode"] == 0


def test_cli_reports_blockers_and_fails_without_writing(tmp_path: Path, monkeypatch) -> None:
    database, game = _inputs(tmp_path)
    live = tmp_path / "live" / "game"
    monkeypatch.setattr(cli, "load_composite_config", lambda *_args, **_kwargs: _config(tmp_path, live))
    monkeypatch.setattr(
        cli,
        "apply_to_game",
        lambda *_args, **_kwargs: _result(
            apply_ready=False,
            blockers=("first blocker", "second blocker"),
        ),
    )
    result = CliRunner().invoke(
        cli.app,
        ["--database", str(database), "--run-id", "run", "--game-folder", str(game)],
    )
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["blockers"] == ["first blocker", "second blocker"]
    assert payload["written"] is False
