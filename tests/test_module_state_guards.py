"""Module-level mutable state guards."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

_MUTABLE_FACTORY_NAMES = frozenset(
    {
        "list",
        "dict",
        "set",
        "bytearray",
        "defaultdict",
        "Counter",
        "deque",
        "OrderedDict",
    }
)
_MUTABLE_ATTRIBUTE_FACTORY_NAMES = frozenset(
    {
        "defaultdict",
        "Counter",
        "deque",
        "OrderedDict",
        "UserDict",
        "UserList",
        "ChainMap",
    }
)
# Module-level calls must be explicitly reviewed.  These names either return
# immutable values or are intentional framework singletons whose mutable
# registration/route state is part of the public CLI/proxy object.
_ALLOWED_MODULE_CALL_NAMES = frozenset(
    {
        "ContextVar",
        "Console",
        "FastAPI",
        "MappingProxyType",
        "Path",
        "Style",
        "Theme",
        "Typer",
        "compile",
        "create_app",
        "field",
        "from_dict",
        "frozenset",
        "getLogger",
        "object",
        "rstrip",
        "tuple",
    }
)


@dataclass(frozen=True)
class _MutableBinding:
    """A mutable name bound at module or class scope."""

    owner: str | None
    name: str
    line: int

    @property
    def qualified_name(self) -> str:
        """Return the binding name with its class owner when applicable."""
        if self.owner is None:
            return self.name
        return f"{self.owner}.{self.name}"


def _is_mutable_value(value: ast.expr) -> bool:
    """Return whether an expression is an obvious mutable value factory."""
    if isinstance(
        value,
        (
            ast.List,
            ast.Dict,
            ast.Set,
            ast.ListComp,
            ast.DictComp,
            ast.SetComp,
        ),
    ):
        return True
    if not isinstance(value, ast.Call):
        return False
    if isinstance(value.func, ast.Name):
        factory_name = value.func.id
    elif isinstance(value.func, ast.Attribute):
        factory_name = value.func.attr
    else:
        return True
    if factory_name in _MUTABLE_FACTORY_NAMES:
        return True
    if factory_name in _MUTABLE_ATTRIBUTE_FACTORY_NAMES:
        return True
    # Unknown module-level factories are rejected conservatively until their
    # mutability is reviewed and explicitly allowlisted above.
    return factory_name not in _ALLOWED_MODULE_CALL_NAMES


def _mutable_target_bindings(
    target: ast.expr,
    value: ast.expr,
) -> list[tuple[str, bool]]:
    """Pair assignment targets with whether each receives a mutable value."""
    if isinstance(target, ast.Name):
        return [(target.id, _is_mutable_value(value))]
    if isinstance(target, ast.Starred):
        if isinstance(target.value, ast.Name):
            return [(target.value.id, True)]
        return []
    if not isinstance(target, (ast.Tuple, ast.List)):
        return []

    if isinstance(value, (ast.Tuple, ast.List)):
        bindings: list[tuple[str, bool]] = []
        for index, element_target in enumerate(target.elts):
            if isinstance(element_target, ast.Starred):
                element_value = value.elts[index] if index < len(value.elts) else value
                bindings.extend(
                    _mutable_target_bindings(element_target, element_value)
                )
            elif index < len(value.elts):
                bindings.extend(
                    _mutable_target_bindings(element_target, value.elts[index])
                )
        return bindings

    # Other RHS expressions are unpacked at runtime, so the container itself is
    # not bound to the first target and its element types cannot be inferred.
    return []


def _scan_scope(
    statements: list[ast.stmt],
    owner: str | None,
) -> list[_MutableBinding]:
    """Scan assignments made directly in one module or class scope."""
    violations: list[_MutableBinding] = []

    for statement in statements:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                for name, is_mutable in _mutable_target_bindings(
                    target,
                    statement.value,
                ):
                    if not is_mutable or (owner is None and name == "__all__"):
                        continue
                    violations.append(
                        _MutableBinding(
                            owner=owner,
                            name=name,
                            line=statement.lineno,
                        )
                    )
        elif isinstance(statement, ast.AnnAssign):
            if statement.value is None:
                continue
            for name, is_mutable in _mutable_target_bindings(
                statement.target,
                statement.value,
            ):
                if not is_mutable or (owner is None and name == "__all__"):
                    continue
                violations.append(
                    _MutableBinding(
                        owner=owner,
                        name=name,
                        line=statement.lineno,
                    )
                )
        elif isinstance(statement, ast.AugAssign):
            for name, is_mutable in _mutable_target_bindings(
                statement.target,
                statement.value,
            ):
                if not is_mutable or (owner is None and name == "__all__"):
                    continue
                violations.append(
                    _MutableBinding(
                        owner=owner,
                        name=name,
                        line=statement.lineno,
                    )
                )
        elif isinstance(statement, ast.ClassDef):
            class_owner = (
                statement.name
                if owner is None
                else f"{owner}.{statement.name}"
            )
            violations.extend(_scan_scope(statement.body, class_owner))

    return violations


def _scan_mutable_bindings(tree: ast.Module) -> list[_MutableBinding]:
    """Find obvious mutable module bindings and class attributes."""
    return _scan_scope(tree.body, owner=None)


@pytest.mark.parametrize(
    ("source", "expected_names"),
    [
        pytest.param("items = []", {"items"}, id="simple-list"),
        pytest.param(
            "items: dict[str, int] = {}",
            {"items"},
            id="annotated-dict",
        ),
        pytest.param(
            "left, right = [], {}",
            {"left", "right"},
            id="tuple-unpacked",
        ),
        pytest.param("items += [1]", {"items"}, id="augmented"),
        pytest.param(
            "class Registry:\n"
            "    entries = []\n"
            "    indexed: dict[str, int] = {}\n"
            "    left, right = [], {}",
            {
                "Registry.entries",
                "Registry.indexed",
                "Registry.left",
                "Registry.right",
            },
            id="class-attributes",
        ),
        pytest.param(
            "list_value = list()\n"
            "dict_value = dict()\n"
            "set_value = set()\n"
            "bytearray_value = bytearray()\n"
            "default_value = defaultdict(list)\n"
            "counter_value = Counter()",
            {
                "list_value",
                "dict_value",
                "set_value",
                "bytearray_value",
                "default_value",
                "counter_value",
            },
            id="direct-factories",
        ),
        pytest.param(
            "default_value = collections.defaultdict(list)\n"
            "counter_value = collections.Counter()\n"
            "queue_value = collections.deque()",
            {"default_value", "counter_value", "queue_value"},
            id="attribute-factories",
        ),
        pytest.param(
            "__all__, items = [], []",
            {"items"},
            id="all-does-not-hide-other-bindings",
        ),
        pytest.param(
            "items = UnknownMutableFactory()",
            {"items"},
            id="unknown-factory-is-reviewed-conservatively",
        ),
    ],
)
def test_scanner_detects_mutable_bindings(
    source: str,
    expected_names: set[str],
) -> None:
    violations = _scan_mutable_bindings(ast.parse(source))
    assert {violation.qualified_name for violation in violations} == expected_names


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("items = MappingProxyType({})", id="mapping-proxy"),
        pytest.param("items = types.MappingProxyType({})", id="qualified-proxy"),
        pytest.param("items = frozenset({1, 2})", id="frozenset"),
        pytest.param("items = tuple([1, 2])", id="tuple-factory"),
        pytest.param("items = Typer()", id="intentional-framework-singleton"),
        pytest.param("items = create_app()", id="intentional-app-factory"),
        pytest.param("items = (1, 2)", id="tuple-literal"),
        pytest.param(
            "left, right = list([1, 2])",
            id="unpacked-container-is-not-bound",
        ),
        pytest.param("__all__ = []", id="simple-all"),
        pytest.param("__all__: list[str] = []", id="annotated-all"),
        pytest.param(
            "class Registry:\n"
            "    entries = MappingProxyType({})\n"
            "    frozen = frozenset({1, 2})\n"
            "    ordered = tuple((1, 2))",
            id="immutable-class-attributes",
        ),
        pytest.param(
            "def build_items():\n"
            "    items = []\n"
            "    return items",
            id="function-local",
        ),
    ],
)
def test_scanner_allows_immutable_and_non_state_bindings(source: str) -> None:
    assert _scan_mutable_bindings(ast.parse(source)) == []


def test_scanner_detects_synthetic_ast_fixture() -> None:
    tree = ast.Module(
        body=[
            ast.Assign(
                targets=[ast.Name(id="items", ctx=ast.Store())],
                value=ast.List(elts=[], ctx=ast.Load()),
                lineno=1,
            )
        ],
        type_ignores=[],
    )
    ast.fix_missing_locations(tree)

    violations = _scan_mutable_bindings(tree)

    assert [(violation.name, violation.line) for violation in violations] == [
        ("items", 1)
    ]


def test_owned_modules_do_not_define_mutable_module_state() -> None:
    project_root = Path(__file__).parents[1]
    source_root = project_root / "src"
    module_roots = tuple(source_root / name for name in ("agent", "cli", "converter"))
    violations: list[str] = []

    # injected_probe.py is not a host module: it is source text copied into a
    # disposable Ren'Py runtime, where per-probe globals are the intended state.
    injected_probe = (
        source_root / "converter" / "compose" / "runtime_probe" / "injected_probe.py"
    )
    for module_root in module_roots:
        for path in sorted(module_root.rglob("*.py")):
            if path == injected_probe:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for violation in _scan_mutable_bindings(tree):
                violations.append(
                    f"{path.relative_to(project_root)}:{violation.line}: "
                    f"{violation.qualified_name}"
                )

    assert not violations, "mutable module-level state found:\n" + "\n".join(
        violations
    )
