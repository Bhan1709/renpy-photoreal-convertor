from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from converter.composite.__main__ import app
from converter.composite.config import CompositeConfig
from converter.composite.generator import CompositeGenerator
from converter.composite.workflow import ReplaySources

runner = CliRunner()


class FakeGenerator:
    def __init__(self, root: Path) -> None:
        output = root / "composites"
        self.config = CompositeConfig(
            config_path=root / "config.json",
            game_folder=root,
            source_path=root,
            runtime_base=root,
            runtime_executable=None,
            runtime_version="",
            launcher_name="",
            active_script_set=(),
            output_dir=output,
            report_dir=output / "reports",
            raw={},
        )
        self.calls: list[dict[str, Any]] = []

    def run(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if kwargs.get("bench"):
            return {
                "engine": "runtime-bench",
                "bench": [],
                "webp_profile": {"quality": 75, "effort": 0},
            }
        return {"engine": "runtime", "composites_errored": 0}


def _generator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGenerator:
    gen = FakeGenerator(tmp_path)
    monkeypatch.setattr(
        CompositeGenerator,
        "from_config",
        lambda _config=None: gen,
    )
    return gen


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (["--runtime-probe"], {"runtime_probe": True}),
        (["--format", "png"], {"output_format": "png"}),
        (["--no-clean"], {"clean": False}),
        (["--mode", "static"], {"mode": "static"}),
        (["--workers", "4"], {"workers": 4}),
        (["--no-playthrough"], {"playthrough": False}),
        (["--playthrough-strict"], {"playthrough_strict": True}),
        (["--max-interactions", "17"], {"max_interactions": 17}),
        (["--playtime", "12.5"], {"playthrough_timeout": 12.5}),
        (["--quality", "81"], {"quality": 81}),
        (["--effort", "3"], {"effort": 3}),
        (["--enumerate-unobserved"], {"enumerate_unobserved": True}),
        (["--introspect-timeout", "123"], {"introspect_timeout": 123.0}),
        (["--export-json"], {"export_json": True}),
        (["--allow-static-fallback"], {"allow_static_fallback": True}),
    ],
)
def test_generation_option_is_forwarded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    expected: dict[str, Any],
) -> None:
    gen = _generator(tmp_path, monkeypatch)
    result = runner.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    assert len(gen.calls) == 1
    assert gen.calls[0] | expected == gen.calls[0]


def test_config_path_is_forwarded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gen = FakeGenerator(tmp_path)
    seen: list[Path | None] = []
    monkeypatch.setattr(
        CompositeGenerator,
        "from_config",
        lambda config=None: seen.append(config) or gen,
    )
    config = tmp_path / "custom.json"
    result = runner.invoke(app, ["--config", str(config)])
    assert result.exit_code == 0, result.output
    assert seen == [config]


def test_target_and_shard_options_are_forwarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = _generator(tmp_path, monkeypatch)
    result = runner.invoke(
        app,
        [
            "--target-label",
            "start",
            "--target-label",
            "q21Skip1",
            "--target-set",
            "q21Skip1:reformPoints=150",
            "--target-set",
            "q21Skip1:enabled=true",
            "--playthrough-shard",
            "first.ndjson",
            "--playthrough-shard",
            "second.ndjson",
            "--introspection-shard",
            "introspect.ndjson",
        ],
    )
    assert result.exit_code == 0, result.output
    call = gen.calls[0]
    assert call["playthrough_targets"] == ("start", "q21Skip1")
    assert call["playthrough_target_stores"] == {
        "q21Skip1": {"reformPoints": 150, "enabled": True}
    }
    assert call["playthrough_shards"] == (
        Path("first.ndjson"),
        Path("second.ndjson"),
    )
    assert call["introspection_shard"] == Path("introspect.ndjson")


@pytest.mark.parametrize("mode", ["all", "assets", "standard", "engine", "off"])
def test_each_gui_filter_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    gen = _generator(tmp_path, monkeypatch)
    result = runner.invoke(app, ["--gui-filter", mode])
    assert result.exit_code == 0, result.output
    assert gen.calls[0]["gui_filter"] == mode


def test_bench_option_returns_benchmark_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = _generator(tmp_path, monkeypatch)
    result = runner.invoke(app, ["--bench", "2"])
    assert result.exit_code == 0, result.output
    assert gen.calls[0]["bench"] == 2


def test_runtime_bench_does_not_take_runtime_failure_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = FakeGenerator(tmp_path)
    real = CompositeGenerator(gen.config)
    monkeypatch.setattr(
        real,
        "_run_runtime",
        lambda **_kwargs: {"engine": "runtime-bench", "bench": []},
    )
    errors: list[str] = []
    monkeypatch.setattr(
        "converter.composite.generator.error",
        lambda message: errors.append(str(message)),
    )

    summary = real.run(mode="both")

    assert summary["engine"] == "runtime-bench"
    assert errors == []


def test_introspect_mode_uses_runtime_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = _generator(tmp_path, monkeypatch)
    calls: list[dict[str, Any]] = []

    def fake_introspection(_gen: Any, **kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(
        "converter.composite.__main__._run_introspection",
        fake_introspection,
    )
    result = runner.invoke(
        app,
        ["--mode", "introspect", "--introspect-timeout", "12", "--enumerate-unobserved"],
    )
    assert result.exit_code == 0, result.output
    assert calls == [{"enumerate_unobserved": True, "timeout": 12.0}]
    assert gen.calls == []


def test_review_reads_current_run_without_generating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = _generator(tmp_path, monkeypatch)
    reviewed: list[Path] = []
    monkeypatch.setattr(
        "converter.composite.__main__.print_run_review",
        lambda path: reviewed.append(path),
    )
    result = runner.invoke(app, ["--review"])
    assert result.exit_code == 0, result.output
    assert reviewed == [gen.config.report_dir / "matrix.sqlite"]
    assert gen.calls == []


def test_resume_supplies_preserved_shards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = _generator(tmp_path, monkeypatch)
    introspection = tmp_path / "introspect.ndjson"
    witnesses = (tmp_path / "one.ndjson", tmp_path / "two.ndjson")
    monkeypatch.setattr(
        "converter.composite.__main__.replay_sources",
        lambda _config: ReplaySources(introspection, witnesses),
    )
    result = runner.invoke(app, ["--resume"])
    assert result.exit_code == 0, result.output
    call = gen.calls[0]
    assert call["introspection_shard"] == introspection
    assert call["playthrough_shards"] == witnesses
    assert call["playthrough"] is False


@pytest.mark.parametrize(
    ("arguments", "include_cache", "generates"),
    [
        (["--clean-only"], False, False),
        (["--clean-only", "--cold"], True, False),
        (["--cold"], True, True),
    ],
)
def test_cleanup_and_cold_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    include_cache: bool,
    generates: bool,
) -> None:
    gen = _generator(tmp_path, monkeypatch)
    cleanup: list[bool] = []
    monkeypatch.setattr(
        "converter.composite.__main__.clean_generated",
        lambda _config, include_cache=False: cleanup.append(include_cache) or [],
    )
    result = runner.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    assert cleanup == [include_cache]
    assert bool(gen.calls) is generates


@pytest.mark.parametrize(
    "arguments",
    [
        ["--resume", "--cold"],
        ["--resume", "--introspection-shard", "x.ndjson"],
        ["--resume", "--playthrough-shard", "x.ndjson"],
        ["--cold", "--introspection-shard", "x.ndjson"],
        ["--cold", "--playthrough-shard", "x.ndjson"],
        ["--review", "--clean-only"],
    ],
)
def test_conflicting_options_are_rejected(arguments: list[str]) -> None:
    result = runner.invoke(app, arguments)
    assert result.exit_code != 0


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--gui-filter", "invalid"], "--gui-filter must be one of"),
        (["--mode", "invalid"], "--mode must be one of"),
        (["--target-set", "invalid"], "--target-set must be LABEL:NAME=JSON_VALUE"),
        (
            ["--mode", "introspect", "--introspection-shard", "x.ndjson"],
            "--introspection-shard requires --mode both",
        ),
    ],
)
def test_invalid_options_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    message: str,
) -> None:
    _generator(tmp_path, monkeypatch)
    result = runner.invoke(app, arguments)
    assert result.exit_code != 0
    assert message in result.output


def test_help_lists_task_and_generation_options() -> None:
    """The CLI exposes the workflow and evidence options users need.

    The rendered help ellipsizes the options column at some terminal
    widths (rich truncates long names such as --playthrough-shard), so
    presence is asserted on the registered command's options rather than
    on width- and version-dependent rendering; the rendered help itself
    is still smoke-checked.
    """
    result = runner.invoke(app, ["--help"], env={"COLUMNS": "240"})
    assert result.exit_code == 0
    command = typer.main.get_command(app)
    registered = {opt for param in command.params for opt in param.opts}
    for option in (
        "--resume",
        "--review",
        "--clean-only",
        "--cold",
        "--gui-filter",
        "--playthrough-shard",
        "--introspection-shard",
    ):
        assert option in registered


def _interactive_generator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> FakeGenerator:
    return _generator(tmp_path, monkeypatch)


def test_interactive_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = _interactive_generator(tmp_path, monkeypatch)
    introspection = tmp_path / "introspect.ndjson"
    witnesses = (tmp_path / "witness.ndjson",)
    answers = ["resume", "assets"]
    monkeypatch.setattr(
        "converter.composite.__main__.select",
        lambda *_args, **_kwargs: answers.pop(0),
    )
    monkeypatch.setattr(
        "converter.composite.__main__.replay_sources",
        lambda _config: ReplaySources(introspection, witnesses),
    )
    from converter.composite.__main__ import _interactive

    assert _interactive(None) == 0
    call = gen.calls[0]
    assert call["gui_filter"] == "assets"
    assert call["playthrough"] is False
    assert call["introspection_shard"] == introspection
    assert call["playthrough_shards"] == witnesses


@pytest.mark.parametrize(("choice", "gui"), [("warm", "standard"), ("cold", "engine")])
def test_interactive_warm_and_cold_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
    gui: str,
) -> None:
    gen = _interactive_generator(tmp_path, monkeypatch)
    answers = [choice, gui]
    monkeypatch.setattr(
        "converter.composite.__main__.select",
        lambda *_args, **_kwargs: answers.pop(0),
    )
    cleanup: list[bool] = []
    monkeypatch.setattr(
        "converter.composite.__main__.confirm",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "converter.composite.__main__.clean_generated",
        lambda _config, include_cache=False: cleanup.append(include_cache) or [],
    )
    from converter.composite.__main__ import _interactive

    assert _interactive(None) == 0
    assert gen.calls[0]["gui_filter"] == gui
    assert gen.calls[0]["playthrough"] is True
    assert cleanup == ([True] if choice == "cold" else [])


def test_interactive_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = _interactive_generator(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "converter.composite.__main__.select",
        lambda *_args, **_kwargs: "review",
    )
    reviewed: list[Path] = []
    monkeypatch.setattr(
        "converter.composite.__main__.print_run_review",
        lambda path: reviewed.append(path),
    )
    from converter.composite.__main__ import _interactive

    assert _interactive(None) == 0
    assert reviewed == [gen.config.report_dir / "matrix.sqlite"]
    assert gen.calls == []


@pytest.mark.parametrize("approved", [True, False])
def test_interactive_clean_and_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approved: bool
) -> None:
    gen = _interactive_generator(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "converter.composite.__main__.select",
        lambda *_args, **_kwargs: "clean",
    )
    monkeypatch.setattr(
        "converter.composite.__main__.confirm",
        lambda *_args, **_kwargs: approved,
    )
    cleaned: list[bool] = []
    monkeypatch.setattr(
        "converter.composite.__main__.clean_generated",
        lambda _config, include_cache=False: cleaned.append(include_cache) or [],
    )
    from converter.composite.__main__ import _interactive

    assert _interactive(None) == 0
    assert cleaned == ([False] if approved else [])
    assert gen.calls == []


@pytest.mark.parametrize("choice", ["quit", None])
def test_interactive_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, choice: str | None
) -> None:
    gen = _interactive_generator(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "converter.composite.__main__.select",
        lambda *_args, **_kwargs: choice,
    )
    from converter.composite.__main__ import _interactive

    assert _interactive(None) == 0
    assert gen.calls == []


def test_error_exit_prints_no_empty_error_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """composites_errored exits 1 without a bare '[ERROR]' line: the
    deliberate typer.Exit must not be swallowed and re-printed empty by
    the broad except."""
    gen = _generator(tmp_path, monkeypatch)
    monkeypatch.setattr(
        gen,
        "run",
        lambda **_kwargs: {"engine": "runtime", "composites_errored": 3},
    )
    result = runner.invoke(app, ["--no-clean"])
    assert result.exit_code == 1
    assert "[ERROR]" not in result.output
