"""Ren'Py attribute and combined-state dispatch with explicit errors."""

from __future__ import annotations

import keyword
from pathlib import Path

from ..storage.db import stable_hash
from ..storage.paths import output_path_identity
from .dispatch import (
    DispatchState,
    _condition,
    state_image_definition,
    state_image_name,
)


def _canonical(state: DispatchState) -> tuple[str, ...]:
    return tuple(sorted(set(state.attributes)))


def _validate(
    image_name: str,
    states: tuple[DispatchState, ...],
    *,
    allow_native_conflicts: bool = False,
) -> frozenset[tuple[str, ...]]:
    if not states:
        raise ValueError(f"no valid rendered states for {image_name}")
    if not image_name.isidentifier() or keyword.iskeyword(image_name):
        raise ValueError("attribute dispatch requires one valid image tag")
    dynamic = any(state.overrides for state in states)
    dimensions: dict[tuple[str, ...], frozenset[str]] = {}
    seen: dict[
        tuple[tuple[str, ...], tuple[tuple[str, str], ...]], tuple[object, ...]
    ] = {}
    conflicts: set[tuple[str, ...]] = set()
    for state in states:
        attributes = _canonical(state)
        if any(
            not attribute.isidentifier() or keyword.iskeyword(attribute)
            for attribute in attributes
        ):
            raise ValueError(f"invalid image attribute in state {state.state_id}")
        keys = frozenset(str(key) for key in state.overrides)
        if attributes in dimensions and keys != dimensions[attributes]:
            raise ValueError("dispatch states use inconsistent symbolic dimensions")
        dimensions[attributes] = keys
        identity = tuple(sorted((str(key), str(value)) for key, value in state.overrides.items()))
        key = (attributes, identity)
        outcome = (
            state.visual_key,
            output_path_identity(state.output_path),
            state.origin_x,
            state.origin_y,
        )
        if key in seen:
            previous = seen[key]
            same_visual = previous[0] is not None and previous[0] == outcome[0]
            same_output = previous[1] is not None and previous[1] == outcome[1]
            same_origin = previous[2:] == outcome[2:]
            if not same_origin or not (same_visual or same_output):
                if allow_native_conflicts:
                    conflicts.add(attributes)
                    continue
                if dynamic:
                    raise ValueError(f"duplicate attribute dispatch state: {attributes or '(base)'}")
                raise ValueError(f"duplicate static attribute state: {attributes or '(base)'}")
            continue
        seen[key] = outcome
    return frozenset(conflicts)


def emit_attribute_dispatch(
    image_name: str,
    states: tuple[DispatchState, ...],
    *,
    game_folder: Path | None = None,
    allow_native_conflicts: bool = False,
) -> str:
    """Replace every original attribute outcome with a composite or an error.

    Ren'Py's original ``_choose_attributes`` function is retained on the base
    image, so cumulative shows and conflict resolution keep their semantics.
    The adjustment wrapper validates the selected final displayable, preventing
    unknown states from falling back to original or base artwork.
    """
    native_groups = _validate(
        image_name,
        states,
        allow_native_conflicts=allow_native_conflicts,
    )
    prefix = stable_hash({"static-attributes": image_name})[:16]
    original_attrs = f"ce_original_attrs_{prefix}"
    original_images = f"ce_original_images_{prefix}"
    original_choose = f"ce_original_choose_{prefix}"
    choose_function = f"ce_choose_attrs_{prefix}"
    previous_tag = f"ce_previous_adjust_tag_{prefix}"
    previous_default = f"ce_previous_adjust_default_{prefix}"
    known = f"ce_known_attrs_{prefix}"
    native = f"ce_native_attrs_{prefix}"
    error_function = f"ce_unmapped_attrs_{prefix}"
    adjust_function = f"ce_adjust_attrs_{prefix}"
    tag = image_name
    unique: dict[tuple[tuple[str, ...], tuple[tuple[str, str], ...]], DispatchState] = {}
    for state in states:
        key = (
            _canonical(state),
            tuple(sorted((str(name), str(value)) for name, value in state.overrides.items())),
        )
        unique.setdefault(key, state)
    states = tuple(unique.values())
    groups: dict[tuple[str, ...], list[DispatchState]] = {}
    for state in states:
        groups.setdefault(_canonical(state), []).append(state)

    callback_names: dict[tuple[str, ...], str] = {}
    callback_lines: list[str] = []
    for attributes, group_states in groups.items():
        if attributes in native_groups or not group_states[0].overrides:
            continue
        callback_name = "ce_attr_state_" + stable_hash(
            {"image": tag, "attributes": attributes}
        )[:16]
        callback_names[attributes] = callback_name
        callback_lines.append(f"    def {callback_name}(st, at):")
        for index, state in enumerate(group_states):
            keyword_ = "if" if index == 0 else "elif"
            callback_lines.append(f"        {keyword_} {_condition(state.overrides)}:")
            callback_lines.append(f'            return "{state_image_name(state)}", None')
        dimensions = sorted(group_states[0].overrides)
        values = ", ".join(
            f"{name!r}: str(getattr(renpy.store, {name!r}))" for name in dimensions
        )
        message = f"Unmapped composite state for {tag} {attributes}: %s"
        callback_lines.append(f"        raise Exception({message!r} % ({{{values}}},))")
        callback_lines.append("")

    lines = [
        state_image_definition(state, game_folder=game_folder)
        for state in states
        if _canonical(state) not in native_groups
    ]
    lines.extend(
        [
            "",
            "init python:",
            f"    def {error_function}(st, at):",
            f'        raise Exception("Unmapped composite attributes for {tag}")',
            "",
            *callback_lines,
            f"    def {choose_function}(tag, required, optional, exception_name):",
            "        max_len = -1",
            "        matches = None",
            "        for attrs, displayable in renpy.display.image.image_attributes[tag].items():",
            "            if not all((attribute in required) or (attribute in optional) for attribute in attrs):",
            "                continue",
            "            choose = getattr(displayable, '_choose_attributes', None)",
            "            if choose:",
            "                choose_required = [attribute for attribute in required if attribute not in attrs]",
            "                choose_optional = [attribute for attribute in optional if attribute not in attrs and attribute not in required]",
            "                new_attrs = choose(tag, choose_required, choose_optional)",
            "                if new_attrs is None:",
            "                    continue",
            "                attrs = attrs + new_attrs",
            "            else:",
            "                required_count = sum(1 for attribute in attrs if attribute in required)",
            "                if required_count != len(required):",
            "                    continue",
            "            length = len(set(attrs))",
            "            if length < max_len:",
            "                continue",
            "            if length > max_len:",
            "                max_len = length",
            "                matches = set()",
            "            matches.add((tag,) + tuple(sorted(set(attrs))))",
            "        if matches is None:",
            "            return None",
            "        if len(matches) == 1:",
            "            return next(iter(matches))",
            '        raise Exception("Showing %s is ambiguous: %s" % (exception_name, sorted(matches)))',
            "",
            "init 900 python:",
            f"    {original_attrs} = tuple(renpy.display.image.image_attributes.get({tag!r}, {{}}))",
            f"    {original_images} = set(renpy.display.image.images)",
            f"    {original_choose} = getattr(renpy.display.image.images.get(({tag!r},)), '_choose_attributes', None)",
            f"    {previous_tag} = renpy.config.adjust_attributes.get({tag!r})",
            f"    {previous_default} = renpy.config.adjust_attributes.get(None)",
            "",
            "init 1000:",
        ]
    )
    converted_groups = tuple(
        attributes for attributes in groups if attributes not in native_groups
    )
    if not converted_groups and native_groups:
        return ""
    for attributes in converted_groups:
        group_states = groups[attributes]
        suffix = " " + " ".join(attributes) if attributes else ""
        callback = callback_names.get(attributes)
        if callback is not None:
            lines.append(f"    image {tag}{suffix} = DynamicDisplayable({callback})")
        else:
            lines.append(f'    image {tag}{suffix} = "{state_image_name(group_states[0])}"')
    if () not in converted_groups and not native_groups:
        lines.append(f"    image {tag} = DynamicDisplayable({error_function})")

    known_items = ", ".join(f"{attributes!r}: {attributes!r}" for attributes in converted_groups)
    native_selection_groups = set(native_groups)
    if native_groups:
        native_selection_groups.add(())
    native_items = ", ".join(
        repr(attributes) for attributes in sorted(native_selection_groups)
    )
    lines.extend(
        [
            "",
            "init 1001 python:",
            f"    {known} = {{{known_items}}}",
            f"    {native} = {{{native_items}}}" if native_groups else f"    {native} = set()",
            f"    for ce_canonical_{prefix}, ce_selected_{prefix} in {known}.items():",
            f"        ce_target_{prefix} = renpy.display.image.images[({tag!r},) + ce_selected_{prefix}]",
            f"        ce_target_{prefix}._ce_composite_attributes = ce_canonical_{prefix}",
            f"    for ce_attrs_{prefix} in {original_attrs}:",
            f"        ce_canonical_{prefix} = tuple(sorted(set(ce_attrs_{prefix})))",
            f"        if ce_canonical_{prefix} in {native}:",
            "            continue",
            f"        ce_selected_{prefix} = {known}.get(ce_canonical_{prefix})",
            f"        if ce_selected_{prefix} is None:",
            f"            ce_target_{prefix} = DynamicDisplayable({error_function})",
            f"            ce_target_{prefix}._ce_unmapped = True",
            "        else:",
            f"            ce_target_{prefix} = renpy.display.image.images[({tag!r},) + ce_selected_{prefix}]",
            f"        renpy.display.image.image_attributes[{tag!r}][ce_attrs_{prefix}] = ce_target_{prefix}",
            f"        if ({tag!r},) + ce_attrs_{prefix} in {original_images}:",
            f"            renpy.image(({tag!r},) + ce_attrs_{prefix}, ce_target_{prefix})",
            f"    renpy.display.image.images[({tag!r},)]._choose_attributes = {original_choose}",
            "",
            "init 1002 python:",
            f"    def {adjust_function}(name):",
            f"        previous = {previous_tag} or {previous_default}",
            "        if previous is not None:",
            "            name = tuple(previous(name))",
            "        layer = renpy.exports.default_layer(None, name[0])",
            "        defaults = renpy.game.context().images.attributes.get((layer, name[0]), None)",
            "        if defaults is None:",
            "            callback = renpy.config.default_attribute_callbacks.get(name[0]) or renpy.config.default_attribute_callbacks.get(None)",
            "            if callback is not None:",
            "                defaults = callback(name)",
            "        optional = list(defaults) if defaults else []",
            "        required = []",
            "        for attribute in name[1:]:",
            "            if attribute[0] == '-':",
            "                attribute = attribute[1:]",
            "                if attribute in optional:",
            "                    optional.remove(attribute)",
            "                if attribute in required:",
            "                    required.remove(attribute)",
            "            else:",
            "                required.append(attribute)",
            "        direct = renpy.display.image.images.get(name)",
            "        if direct is not None and getattr(direct, '_choose_attributes', None) is None:",
            "            selected = name",
            "        else:",
            f"            selected = {choose_function}(name[0], required, optional, name)",
            f"        if selected is not None and tuple(sorted(set(selected[1:]))) in {native}:",
            "            return selected",
            "        target = renpy.display.image.images.get(selected) if selected is not None else None",
            "        if target is None or getattr(target, '_ce_unmapped', False):",
            f'            raise Exception("Unmapped composite attributes for {tag}: %s" % (name,))',
            "        return selected",
            f"    renpy.config.adjust_attributes[{tag!r}] = {adjust_function}",
        ]
    )
    return "\n".join(lines) + "\n"


def emit_static_attribute_dispatch(
    image_name: str,
    states: tuple[DispatchState, ...],
    *,
    game_folder: Path | None = None,
) -> str:
    """Compatibility wrapper for fully static attribute definitions."""
    if any(state.overrides for state in states):
        raise ValueError("combined attributes and symbolic dimensions require a combined adapter")
    return emit_attribute_dispatch(image_name, states, game_folder=game_folder)
