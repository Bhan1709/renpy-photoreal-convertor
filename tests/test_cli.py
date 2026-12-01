"""CLI-level regression tests for reliable exit codes."""

from __future__ import annotations

from typer.testing import CliRunner

from converter.decompile import decompile

runner = CliRunner()


def test_decompile_command_returns_nonzero_for_failed_run(monkeypatch) -> None:
    monkeypatch.setattr(
        decompile,
        "process_game",
        lambda **_kwargs: {
            "success": False,
            "game_folder": None,
            "config": None,
        },
    )

    result = runner.invoke(decompile.app, ["decompile"])

    assert result.exit_code == 1


def test_root_dry_run_option_is_forwarded_to_decompile_subcommand(
    monkeypatch,
) -> None:
    received: dict[str, bool] = {}

    def fake_process_game(**kwargs) -> dict[str, object]:
        received.update(kwargs)
        return {"success": True, "game_folder": "game", "config": "config.json"}

    monkeypatch.setattr(decompile, "process_game", fake_process_game)

    result = runner.invoke(decompile.app, ["--dry-run", "decompile"])

    assert result.exit_code == 0
    assert received["dry_run"] is True


def test_decompile_command_reports_success(monkeypatch) -> None:
    monkeypatch.setattr(
        decompile,
        "process_game",
        lambda **_kwargs: {
            "success": True,
            "game_folder": "game",
            "source_game": "Example",
            "copied": 3,
            "extracted_archives": [],
            "decompiled": 2,
            "config": "config.json",
        },
    )

    result = runner.invoke(decompile.app, ["decompile"])

    assert result.exit_code == 0
    assert "Decompile summary" in result.output
