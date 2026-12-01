"""Tests for the registry keys that publish file-path composites."""

from __future__ import annotations

import re

from converter.compose.apply_pass.script_patch import (
    adoption_keys_for_manifest,
    plan_expression_patches,
)
from converter.compose.recipes.adoption import (
    adoption_key_for,
    image_name_tokens,
    registry_key_for,
)
from converter.compose.recipes.proxy import (
    generated_declaration_text,
    registry_key,
)
from converter.compose.runtime_manifest.schema import (
    GameInfo,
    ImageDefinition,
    RecipeLayer,
    RecipeRecord,
    RuntimeInfo,
    RuntimeManifest,
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_PATH = "xxx/alien/alien3Eye.png"
_OTHER_PATH = "xxx/alien/alien3Eye.png"


def _manifest(
    *,
    images: tuple[ImageDefinition, ...] = (),
    recipes: tuple[RecipeRecord, ...] = (),
) -> RuntimeManifest:
    return RuntimeManifest(
        runtime=RuntimeInfo(version="8.3", executable="python"),
        game=GameInfo(root="", game_dir=""),
        probe_inputs={},
        determinism={},
        guards={},
        images=images,
        screens=(),
        characters=(),
        character_aliases=(),
        speaker_observations=(),
        usages=(),
        candidates=(),
        proofs=(),
        recipes=recipes,
        rewrites=(),
        diagnostics=(),
        stats={},
    )


def _file_recipe(path: str = _PATH) -> RecipeRecord:
    return RecipeRecord(
        recipe_id="recipe-file",
        renderer="pillow",
        size=(1920, 1080),
        layers=(RecipeLayer(path=path),),
        compositor="expression",
        image_name=path,
        declaration_name=path.replace("/", " ").rsplit(".", 1)[0] + " png",
        guards={"output_image": "composites/recipes/file.webp"},
    )


def _registered_recipe() -> RecipeRecord:
    return RecipeRecord(
        recipe_id="recipe-registered",
        renderer="pillow",
        size=(2, 2),
        layers=(RecipeLayer(path="chars/base.png"),),
        compositor="layeredimage",
        image_name="hero",
        declaration_name="hero smile",
        guards={"output_image": "composites/recipes/hero.webp"},
    )


def test_adoption_key_is_a_single_identifier() -> None:
    key = adoption_key_for(_PATH)

    assert _IDENTIFIER_RE.fullmatch(key)
    assert " " not in key
    assert "/" not in key


def test_adoption_key_is_stable_and_unique() -> None:
    assert adoption_key_for(_PATH) == adoption_key_for(_PATH)
    assert adoption_key_for(_PATH) != adoption_key_for("xxx/alien/other.png")


def test_adoption_key_distinguishes_paths_that_share_a_stem() -> None:
    assert adoption_key_for("a/b.png") != adoption_key_for("a_b.png")


def test_image_name_tokens_splits_paths_and_spaces() -> None:
    assert image_name_tokens("xxx/alien/alien3Eye.png") == (
        "xxx",
        "alien",
        "alien3Eye.png",
    )
    assert image_name_tokens("hero smile") == ("hero", "smile")


def test_registry_key_for_uses_adoption_key_for_file_paths() -> None:
    key = registry_key_for("xxx alien alien3Eye png", _PATH, frozenset({"hero"}))

    assert key == (adoption_key_for(_PATH),)


def test_registry_key_for_keeps_registered_declaration() -> None:
    key = registry_key_for("hero smile", "hero", frozenset({"hero"}))

    assert key == ("hero", "smile")


def test_registry_key_without_manifest_uses_declaration() -> None:
    recipe = _file_recipe()

    assert registry_key(recipe, None) == ("xxx", "alien", "alien3Eye", "png")


def test_registry_key_with_manifest_uses_adoption_key() -> None:
    recipe = _file_recipe()
    manifest = _manifest(recipes=(recipe,))

    assert registry_key(recipe, manifest) == (adoption_key_for(_PATH),)


def test_declaration_registers_file_path_composite_with_fallback() -> None:
    recipe = _file_recipe()
    manifest = _manifest(recipes=(recipe,))
    key = adoption_key_for(_PATH)

    text = generated_declaration_text(manifest)

    assert f'renpy.image(("{key}",), DynamicDisplayable(' in text
    assert f'_compose_capture_original(("{key}",))' in text
    # The original asset file stays available as the fallback displayable.
    assert f'"{_PATH}"' in text


def test_declaration_registers_registered_composite_unchanged() -> None:
    recipe = _registered_recipe()
    manifest = _manifest(
        images=(ImageDefinition(name="hero", kind="layeredimage"),),
        recipes=(recipe,),
    )

    text = generated_declaration_text(manifest)

    assert 'renpy.image(("hero", "smile"), DynamicDisplayable(' in text
    assert adoption_key_for("hero") not in text


def test_patch_key_matches_the_declared_registry_key(tmp_path) -> None:
    recipe = _file_recipe()
    manifest = _manifest(recipes=(recipe,))
    keys = adoption_keys_for_manifest(manifest)
    text = generated_declaration_text(manifest)
    script = tmp_path / "camp.rpy"
    script.write_bytes(f'    show expression "{_PATH}"\n'.encode())

    targets, _expected, patched = plan_expression_patches(
        ["camp.rpy"], keys, tmp_path
    )

    assert patched == ("camp.rpy:1",)
    written = targets[script].decode("utf-8").strip()
    key = written.removeprefix("show ")
    assert key in keys.values()
    assert f'renpy.image(("{key}",), DynamicDisplayable(' in text


def test_adoption_keys_skip_registered_images() -> None:
    manifest = _manifest(
        images=(ImageDefinition(name="hero", kind="layeredimage"),),
        recipes=(_file_recipe(), _registered_recipe()),
    )

    keys = adoption_keys_for_manifest(manifest)

    assert set(keys) == {_PATH}
