from __future__ import annotations

from pathlib import Path

from converter.composite.parser import parse_script


def test_parse_layeredimage_and_character(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    script = game / "characters.rpy"
    script.write_text(
        """
define e = Character("Eileen", image="eileen")

layeredimage eileen:
    always:
        "chars/eileen/base.png"
    if happy:
        "chars/eileen/happy.png"
    group outfit:
        attribute uniform default:
            "chars/eileen/uniform.png"
""".lstrip(),
        encoding="utf-8",
    )

    result = parse_script(script, game_root=game)
    assert len(result.characters) == 1
    c = result.characters[0]
    assert c.variable == "e"
    assert c.display_name == "Eileen"
    assert c.image_tag == "eileen"

    assert len(result.images) == 1
    img = result.images[0]
    assert img.name == "eileen"
    assert img.kind == "layeredimage"
    sources = {(comp.source, comp.condition, comp.group, comp.attribute) for comp in img.components}
    assert ("chars/eileen/base.png", None, None, None) in sources
    assert ("chars/eileen/happy.png", "happy", None, None) in sources
    assert ("chars/eileen/uniform.png", None, "outfit", "uniform") in sources


def test_parse_conditionswitch_and_usages(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    script = game / "script.rpy"
    script.write_text(
        '''
image bob = ConditionSwitch("flag", "a.png", "True", "b.png")
label start:
    show bob happy
    e "Hello"
'''.lstrip(),
        encoding="utf-8",
    )
    result = parse_script(script, game_root=game)
    assert result.images[0].kind == "conditionswitch"
    assert any(v["image"] == "a.png" for v in result.images[0].variants)
    show = next(u for u in result.usages if u.statement == "show")
    assert show.composite_name == "bob"
    dlg = next(u for u in result.usages if u.statement == "dialogue")
    assert dlg.speaker == "e"
