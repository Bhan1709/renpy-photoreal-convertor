from __future__ import annotations

from pathlib import Path

from converter.composite.consumption import consumption_names


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_display_screen_and_add_statements_are_consumption_roots(
    tmp_path: Path,
) -> None:
    scripts = [
        _write(
            tmp_path / "script.rpy",
            "label start:\n"
            "    scene bgSideDorm1 with fade\n"
            "    show deniseNude2 deneC denm2 at riL\n"
            "    show expression \"lolaIdle1\"\n"
            "    show screen interactUI\n"
            "    call screen gallery\n"
            "    hide old\n"
            "    show haTied:\n",
        ),
        _write(
            tmp_path / "screens.rpy",
            "screen makeupPanel():\n"
            "    add \"amXS1Makeup\"\n"
            "    add batteryEmpty xalign 0.95\n"
            "    use journal\n"
            "    # add \"commented\"\n",
        ),
        _write(
            tmp_path / "python.rpy",
            "python:\n    renpy.show(\"youOld\")\n    renpy.scene('bgIntro2')\n",
        ),
    ]

    names = consumption_names(scripts)

    assert {
        "bgSideDorm1",
        "deniseNude2",
        "lolaIdle1",
        "interactUI",
        "gallery",
        "haTied",
        "amXS1Makeup",
        "batteryEmpty",
        "journal",
        "youOld",
        "bgIntro2",
    } <= names
    # hide is not display evidence and comments are stripped
    assert "old" not in names
    assert "commented" not in names


def test_dialogue_mentions_are_not_consumption_evidence(tmp_path: Path) -> None:
    """A name inside spoken text or a define must never root a composite."""
    script = _write(
        tmp_path / "script.rpy",
        "define wardrobe_text = \"It is an old busted up wardrobe.\"\n"
        "label start:\n"
        "    y \"It is an old busted up wardrobe.\"\n",
    )

    assert consumption_names([script]) == set()
