"""Interaction-preserving screen wrapper emission tests."""

from __future__ import annotations

import pytest

from converter.composite.apply.dispatch import DispatchState, state_image_name
from converter.composite.apply.screens import (
    emit_screen_wrapper,
    emit_screen_wrapper_from_body,
    extract_interaction_body,
)


def _states() -> tuple[DispatchState, ...]:
    return (
        DispatchState("s0", "out/screen0.webp", {"frame": "0"}),
        DispatchState("s1", "out/screen1.webp", {"frame": "1"}),
    )


def test_dynamic_screen_wrapper_preserves_signature_scope_and_interactions() -> None:
    states = _states()
    body = """
        if photoUIActive:
            imagebutton:
                idle "gui/button.png"
                hover "gui/button-hover.png"
                action SetVariable("frame", 1)
        timer 0.1 action Return("finished")
    """
    text = emit_screen_wrapper("screen ghXS1(photoUIActive=True):", body, states)

    assert "screen ghXS1(photoUIActive=True):" in text
    assert "screen ce_ghXS1_interactions:\n" in text
    assert "screen ce_ghXS1_interactions(photoUIActive=True)" not in text
    assert "if str(frame) == '0':" in text
    assert "elif str(frame) == '1':" in text
    assert f'add "{state_image_name(states[0])}"' in text
    assert f'add "{state_image_name(states[1])}"' in text
    assert "else:\n        $ ce_unmapped_screen_" in text
    assert '        imagebutton:\n            idle "gui/button.png"' in text
    assert 'hover "gui/button-hover.png"' in text
    assert 'action SetVariable("frame", 1)' in text
    assert 'timer 0.1 action Return("finished")' in text
    assert text.index(f'add "{state_image_name(states[0])}"') < text.index(
        "use ce_ghXS1_interactions"
    )


def test_static_screen_wrapper_supports_one_grounded_output() -> None:
    state = DispatchState("static", "out/static.webp")
    text = emit_screen_wrapper(
        "screen inventory:",
        '    key "game_menu" action ShowMenu("preferences")',
        (state,),
    )
    assert f'add "{state_image_name(state)}"' in text
    assert "init python" not in text
    assert "else:" not in text
    assert 'key "game_menu" action ShowMenu("preferences")' in text


def test_screen_wrapper_rejects_default_fallbacks_and_leftover_adds() -> None:
    with pytest.raises(ValueError, match="catch-all default is forbidden"):
        emit_screen_wrapper(
            "screen dynamic:",
            "    pass",
            (
                DispatchState("s0", "out/a.webp"),
                DispatchState("s1", "out/b.webp"),
            ),
        )
    with pytest.raises(ValueError, match="contains a baked add"):
        emit_screen_wrapper(
            "screen unsafe:",
            '    fixed:\n        add "old.png"\n        text "keep"',
            _states(),
        )


def test_interaction_extraction_preserves_conditional_flow_and_controls() -> None:
    original = """
        add "xxx/bg.jpg"
        if head == 1:
            add "xxx/head1.png"
        elif head == 2:
            add "xxx/head2.png"
            text "Head 2"
        else:
            add "xxx/default.png"
        if photoUIActive:
            hbox:
                imagebutton:
                    idle "gui/button.png"
                    action SetVariable("head", 1)
    """
    extracted = extract_interaction_body(original)
    assert extracted.removed_adds == 4
    assert 'add "xxx/' not in extracted.source
    assert extracted.source.count("pass") == 2
    assert 'text "Head 2"' in extracted.source
    assert 'action SetVariable("head", 1)' in extracted.source

    states = (
        DispatchState("h1", "out/head1.webp", {"head": "1"}),
        DispatchState("h2", "out/head2.webp", {"head": "2"}),
    )
    wrapped = emit_screen_wrapper_from_body("screen ghXS1:", original, states)
    assert "xxx/bg.jpg" not in wrapped
    assert "xxx/head1.png" not in wrapped
    assert 'add "ce_state_' in wrapped
    assert 'action SetVariable("head", 1)' in wrapped


def test_interaction_extraction_rejects_mixed_layout_and_nested_add() -> None:
    with pytest.raises(ValueError, match="inside a layout or interaction"):
        extract_interaction_body(
            'vbox:\n    add "old.png"\n    text "keep"'
        )
    with pytest.raises(ValueError, match="inside a layout or interaction"):
        extract_interaction_body(
            'vbox:\n    if visible:\n        add "old.png"'
        )


def test_interaction_extraction_removes_add_property_blocks() -> None:
    extracted = extract_interaction_body(
        'add "old.png":\n    xalign 0.5\n    yalign 0.5\ntext "retained"'
    )
    assert extracted.removed_adds == 1
    assert "old.png" not in extracted.source
    assert "xalign" not in extracted.source
    assert 'text "retained"' in extracted.source


def test_screen_wrapper_requires_valid_header_and_retained_body() -> None:
    with pytest.raises(ValueError, match="invalid screen header"):
        emit_screen_wrapper("screen bad-name:", "    pass", _states())
    with pytest.raises(ValueError, match="non-empty retained body"):
        emit_screen_wrapper("screen empty:", "  \n", _states())
