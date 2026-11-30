"""CLI-level regression tests for reliable exit codes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Self

from typer.testing import CliRunner

from cli import Choice
from converter import pipeline
from converter.compose import cli as compose_cli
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


def test_pipeline_command_rejects_mutually_exclusive_modes() -> None:
    result = runner.invoke(
        pipeline.app,
        ["--compose-only", "--apply-only"],
    )

    assert result.exit_code == 2


def test_pipeline_command_propagates_run_exit_code(monkeypatch) -> None:
    monkeypatch.setattr(pipeline, "run_pipeline", lambda **_kwargs: 7)

    result = runner.invoke(pipeline.app, [])

    assert result.exit_code == 7


def test_compose_root_opens_interactive_menu(monkeypatch) -> None:
    monkeypatch.setattr(compose_cli, "is_interactive", lambda: True)
    monkeypatch.setattr(compose_cli, "select", lambda *_args, **_kwargs: "quit")

    result = runner.invoke(compose_cli.app, [])

    assert result.exit_code == 0
    assert "Missing command" not in result.output
    assert "Exiting the compose menu." in result.output


def test_compose_menu_runs_selected_compose_action(monkeypatch) -> None:
    observed: dict[str, object] = {}
    monkeypatch.setattr(compose_cli, "is_interactive", lambda: True)
    monkeypatch.setattr(compose_cli, "select", lambda *_args, **_kwargs: "compose")
    monkeypatch.setattr(compose_cli, "_require_config", lambda _path: object())

    def fake_compose_game(_config: object, **kwargs: object) -> SimpleNamespace:
        observed.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(compose_cli, "compose_game", fake_compose_game)
    monkeypatch.setattr(
        compose_cli,
        "print_review_instructions",
        lambda *_args, **_kwargs: observed.update({"reviewed": True}),
    )

    result = runner.invoke(compose_cli.app, [])

    assert result.exit_code == 0
    assert observed["dry_run"] is False
    assert observed["clean"] is False
    assert observed["reviewed"] is True


def test_compose_menu_cleans_generated_output(monkeypatch) -> None:
    observed: list[object] = []
    menu_values: list[str] = []

    def fake_select(_title: str, *, choices: list[Choice], **_kwargs: object) -> str:
        menu_values.extend(str(item.value) for item in choices)
        return "clean-output"

    monkeypatch.setattr(compose_cli, "is_interactive", lambda: True)
    monkeypatch.setattr(compose_cli, "select", fake_select)
    monkeypatch.setattr(compose_cli, "confirm", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        compose_cli,
        "_clean_compose_output",
        lambda path: observed.append(path),
    )

    result = runner.invoke(compose_cli.app, [])

    assert result.exit_code == 0
    assert "clean-output" in menu_values
    assert observed == [compose_cli.CONFIG_PATH]
    assert "Generated compose output removed; render cache preserved." in result.output


def test_compose_menu_cleans_output_without_config(monkeypatch, tmp_path) -> None:
    observed: list[tuple[object, object | None, bool]] = []

    monkeypatch.setattr(compose_cli, "is_interactive", lambda: True)
    monkeypatch.setattr(compose_cli, "select", lambda *_args, **_kwargs: "clean-output")
    monkeypatch.setattr(compose_cli, "confirm", lambda *_args, **_kwargs: True)

    def fake_clean_dir(
        game_root: object,
        output_dir: object | None = None,
        *,
        preserve_cache: bool = False,
    ) -> None:
        observed.append((game_root, output_dir, preserve_cache))

    monkeypatch.setattr(compose_cli, "clean_generated_output_dir", fake_clean_dir)
    missing_config = tmp_path / "missing-config.json"

    result = runner.invoke(compose_cli.app, ["--config", str(missing_config)])

    assert result.exit_code == 0, result.output
    assert observed == [
        (compose_cli.PROJECT_ROOT / compose_cli.GAME_FOLDER, None, True)
    ]
    assert "Generated compose output removed; render cache preserved." in result.output
    assert "No game configuration was found" not in result.output


def test_compose_game_wires_progress_display(monkeypatch) -> None:
    observed: dict[str, object] = {}

    class FakeComposer:
        def __init__(self, config: object) -> None:
            self.config = config

        def compose(self, **kwargs: object) -> SimpleNamespace:
            observed.update(kwargs)
            progress = kwargs["progress"]
            assert callable(progress)
            progress("probe", 0, 1)
            progress("probe", 1, 1)
            return SimpleNamespace(recipes=(), rewrites=())

    monkeypatch.setattr(compose_cli, "Composer", FakeComposer)

    compose_cli.compose_game(object())

    assert observed["dry_run"] is False
    assert observed["clean_output"] is False
    assert observed["clean_cache"] is False
    assert callable(observed["progress"])


def test_compose_cli_wires_clean_cache_option(monkeypatch) -> None:
    observed: dict[str, object] = {}

    monkeypatch.setattr(compose_cli, "_require_config", lambda _path: object())
    monkeypatch.setattr(
        compose_cli,
        "compose_game",
        lambda _config, **kwargs: observed.update(kwargs),
    )
    monkeypatch.setattr(
        compose_cli, "print_review_instructions", lambda *_args: None
    )

    result = runner.invoke(compose_cli.app, ["compose", "--clean-cache"])

    assert result.exit_code == 0, result.output
    assert observed["clean"] is False
    assert observed["clean_cache"] is True


def test_probe_stage_uses_a_progress_bar(monkeypatch) -> None:
    created: list[FakeBar] = []

    class FakeBar:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs
            self.n = 0
            created.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def update(self, amount: int) -> None:
            self.n += amount

    monkeypatch.setattr(compose_cli, "is_interactive", lambda: True)
    monkeypatch.setattr(compose_cli, "progress_bar", lambda *_args, **kwargs: FakeBar(**kwargs))

    with compose_cli.ComposeProgressDisplay() as display:
        display("probe", 0, 100)
        display("probe", 40, 100)
        display("probe", 100, 100)

    assert len(created) == 1
    assert created[0].kwargs == {
        "total": 100,
        "desc": "Probing Ren'Py runtime",
        "unit": "step",
    }
    assert created[0].n == 100


def test_compose_dry_run_does_not_print_review_instructions(monkeypatch) -> None:
    def fail_review(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("dry-run must not publish or review configured output")

    monkeypatch.setattr(compose_cli, "_require_config", lambda _path: object())
    monkeypatch.setattr(
        compose_cli,
        "compose_game",
        lambda _config, **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(compose_cli, "print_review_instructions", fail_review)

    result = runner.invoke(compose_cli.app, ["compose", "--dry-run"])

    assert result.exit_code == 0

