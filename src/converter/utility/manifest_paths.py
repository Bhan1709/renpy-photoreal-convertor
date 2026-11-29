"""Shared path resolution for split compose-manifest bundles."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, cast

from .immutability import JsonValue, freeze_mapping, thaw_json
from .safe_paths import (
    UnsafePathError,
    portable_path_key,
    safe_relative_path,
    validate_portable_path,
)

MANIFEST_CATEGORIES: tuple[str, ...] = ("bg", "char", "scene", "gui", "other")
MANIFEST_BUNDLE_VERSION = 3
MANIFEST_BUNDLE_JOURNAL_NAME = ".manifest-bundle.journal"
MANIFEST_BUNDLE_OWNER_REGISTRY_NAME = ".manifest-bundle.owners.json"


class ManifestPathError(ValueError):
    """Raised when a manifest index contains an invalid category reference."""


class ManifestIntegrityError(ManifestPathError):
    """Raised when a referenced category file does not match its digest."""


@dataclass(frozen=True)
class VerifiedCategoryManifest:
    """One category manifest parsed from the exact bytes that were verified.

    ``raw_bytes`` is the immutable byte snapshot whose digest was checked and
    whose JSON decoding produced ``payload``.  Callers can therefore use the
    same snapshot as a compare-and-swap expectation without reopening the
    category file.  ``payload`` is recursively immutable, so nested objects
    and arrays cannot be changed after their digest has been checked.  Use
    :meth:`to_dict` only at an explicit mutable working-copy or JSON boundary.
    """

    category: str
    path: Path
    digest: str
    raw_bytes: bytes
    payload: Mapping[str, JsonValue]

    def __post_init__(self) -> None:
        """Copy the decoded payload into a recursively immutable value."""
        object.__setattr__(self, "payload", freeze_mapping(self.payload))

    def to_dict(self) -> dict[str, object]:
        """Return a detached mutable JSON-object representation."""
        return cast(dict[str, object], thaw_json(self.payload))


def require_manifest_bundle_version(
    index_payload: Mapping[str, object],
    *,
    required_version: int = MANIFEST_BUNDLE_VERSION,
) -> None:
    """Require one manifest index to use the expected versioned bundle format."""
    version = index_payload.get("bundle_version")
    if type(version) is not int or version != required_version:
        raise ManifestIntegrityError(
            "Manifest index has an unsupported bundle_version: "
            f"{version!r} (expected {required_version})"
        )


def _reference_path(reference: Any, category: str) -> Path:
    """Return one validated category reference as a path."""
    if isinstance(reference, Mapping):
        reference = reference.get("path")
    try:
        raw_reference = os.fspath(reference)
    except TypeError as exc:
        raise ManifestPathError(
            f"Manifest category reference for {category!r} must be a non-empty path"
        ) from exc
    if not isinstance(raw_reference, str) or not raw_reference.strip():
        raise ManifestPathError(
            f"Manifest category reference for {category!r} must be a non-empty path"
        )

    native = Path(raw_reference)
    windows = PureWindowsPath(raw_reference)
    if not native.is_absolute() and not windows.drive:
        # Relative category references may contain a contained ``..`` segment
        # (the writer uses this when the index lives beside the report
        # directory).  Validate every ordinary component with the same
        # portable filename rules, then enforce report-scope containment in
        # :func:`resolve_category_manifest_paths`.
        normalized = raw_reference.replace("\\", "/")
        if windows.root or windows.anchor:
            raise ManifestPathError(
                f"Manifest category reference for {category!r} must be relative: "
                f"{raw_reference!r}"
            )
        try:
            for component in normalized.split("/"):
                if component in {"", ".", ".."}:
                    continue
                safe_relative_path(
                    component,
                    field_name=f"manifest category {category!r} path",
                )
        except UnsafePathError as exc:
            raise ManifestPathError(str(exc)) from exc
        return Path(normalized)
    if windows.drive and not windows.is_absolute():
        raise ManifestPathError(
            f"Manifest category reference for {category!r} is drive-relative: "
            f"{raw_reference!r}"
        )
    try:
        return validate_portable_path(
            raw_reference,
            field_name=f"manifest category {category!r} path",
        )
    except UnsafePathError as exc:
        raise ManifestPathError(str(exc)) from exc


def resolve_category_reference(
    reference: Any,
    category: str,
    manifest_index_path: str | Path,
    report_dir: str | Path,
) -> Path:
    """Resolve one category reference using the shared bundle rules.

    The reference may be a path string or a mapping containing ``path``.  It
    must resolve inside the report scope and must not alias the manifest index
    or either reserved bundle-support file.  The returned path need not exist;
    recovery uses this form to restore a category file that was removed before
    a crash.
    """
    index_path = Path(manifest_index_path)
    reports_path = Path(report_dir)
    category_path = _reference_path(reference, category)
    if not category_path.is_absolute():
        category_path = index_path.parent / category_path
    try:
        resolved = category_path.resolve()
        scope_root = reports_path.resolve()
    except OSError as exc:
        raise ManifestPathError(
            f"Could not resolve manifest category {category!r}: "
            f"{category_path}: {exc}"
        ) from exc
    if not resolved.is_relative_to(scope_root):
        raise ManifestPathError(
            f"Manifest category {category!r} escapes the report scope "
            f"{scope_root}: {category_path}"
        )

    resolved_key = portable_path_key(resolved)
    if resolved_key == portable_path_key(index_path.resolve()):
        raise ManifestPathError(
            f"Manifest category {category!r} references the manifest index"
        )
    excluded = {
        portable_path_key(scope_root / MANIFEST_BUNDLE_JOURNAL_NAME),
        portable_path_key(scope_root / MANIFEST_BUNDLE_OWNER_REGISTRY_NAME),
    }
    if resolved_key in excluded:
        raise ManifestPathError(
            f"Manifest category {category!r} references a reserved bundle file "
            "and collides with a bundle file"
        )
    return resolved


def _file_bytes(path: Path) -> bytes:
    """Read one manifest category completely into memory."""
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ManifestIntegrityError(
            f"Could not read manifest category file {path}: {exc}"
        ) from exc


def _file_sha256(path: Path) -> str:
    """Return the SHA-256 digest of one file."""
    return hashlib.sha256(_file_bytes(path)).hexdigest()


def verify_category_manifest_digests(
    index_payload: Mapping[str, object],
    category_paths: Mapping[str, Path],
    *,
    report_dir: str | Path | None = None,
    manifest_index_path: str | Path | None = None,
    categories: Sequence[str] = MANIFEST_CATEGORIES,
    require_versioned: bool = False,
) -> None:
    """Verify category files against the digests stored in an index.

    Older unversioned split manifests did not contain digest metadata, so an
    absent ``category_digests`` field is accepted for backwards compatibility.
    Versioned bundles require the digest map.  Once the field is present,
    every known category must have a valid digest and its file must still
    exist.  Checking the complete category set (rather
    than only the files that happen to be present) prevents a deleted
    category from being silently treated as an empty category.
    """
    bundle_version = index_payload.get("bundle_version")
    if require_versioned:
        require_manifest_bundle_version(index_payload)
    if bundle_version is not None and (
        type(bundle_version) is not int
        or bundle_version != MANIFEST_BUNDLE_VERSION
    ):
        raise ManifestIntegrityError(
            "Manifest index has an unsupported bundle_version: "
            f"{bundle_version!r}"
        )
    if "category_digests" not in index_payload:
        if bundle_version == MANIFEST_BUNDLE_VERSION:
            raise ManifestIntegrityError(
                "Manifest index is missing required 'category_digests' metadata"
            )
        # An unversioned index is a legacy bundle.  Digest metadata was not
        # available in that format, so it remains readable for compatibility.
        return
    raw_digests = index_payload["category_digests"]
    if not isinstance(raw_digests, Mapping):
        raise ManifestIntegrityError(
            "Manifest index 'category_digests' must be an object"
        )

    fallback_dir: Path | None = None
    if report_dir is not None:
        fallback_dir = Path(report_dir)
    elif manifest_index_path is not None:
        fallback_dir = Path(manifest_index_path).parent

    for category in categories:
        expected = raw_digests.get(category)
        if expected is None:
            raise ManifestIntegrityError(
                f"Manifest category digest is missing for {category!r}"
            )
        if not isinstance(expected, str) or not expected:
            raise ManifestIntegrityError(
                f"Manifest category digest for {category!r} must be a non-empty string"
            )
        expected = expected.lower().removeprefix("sha256:")
        if len(expected) != 64 or any(char not in "0123456789abcdef" for char in expected):
            raise ManifestIntegrityError(
                f"Manifest category digest for {category!r} must be a SHA-256 digest"
            )

        category_path = category_paths.get(category)
        if category_path is None:
            if fallback_dir is None:
                raise ManifestIntegrityError(
                    f"Manifest category file is missing for {category!r}; "
                    "integrity cannot be verified"
                )
            category_path = fallback_dir / f"manifest_{category}.json"
        if not category_path.is_file():
            raise ManifestIntegrityError(
                f"Manifest category file failed integrity check for {category!r}: "
                f"{category_path} (file is missing)"
            )

        actual = _file_sha256(category_path)
        if actual != expected:
            raise ManifestIntegrityError(
                f"Manifest category file failed integrity check for {category!r}: "
                f"{category_path} (expected {expected}, got {actual})"
            )


def _expected_category_digests(
    index_payload: Mapping[str, object],
    categories: Sequence[str],
) -> dict[str, str] | None:
    """Return validated expected category digests, if the bundle has them."""
    if "category_digests" not in index_payload:
        return None
    raw_digests = index_payload["category_digests"]
    if not isinstance(raw_digests, Mapping):
        raise ManifestIntegrityError(
            "Manifest index 'category_digests' must be an object"
        )
    expected: dict[str, str] = {}
    for category in categories:
        value = raw_digests.get(category)
        if value is None:
            raise ManifestIntegrityError(
                f"Manifest category digest is missing for {category!r}"
            )
        if not isinstance(value, str) or not value:
            raise ManifestIntegrityError(
                f"Manifest category digest for {category!r} must be a non-empty string"
            )
        digest = value.lower().removeprefix("sha256:")
        if len(digest) != 64 or any(
            char not in "0123456789abcdef" for char in digest
        ):
            raise ManifestIntegrityError(
                f"Manifest category digest for {category!r} must be a SHA-256 digest"
            )
        expected[category] = digest
    return expected


def read_verified_category_manifests(
    index_payload: Mapping[str, object],
    category_paths: Mapping[str, Path] | None = None,
    *,
    report_dir: str | Path | None = None,
    manifest_index_path: str | Path | None = None,
    categories: Sequence[str] = MANIFEST_CATEGORIES,
    require_versioned: bool = False,
) -> dict[str, VerifiedCategoryManifest]:
    """Read and parse category manifests from one verified byte snapshot.

    Each category is read once.  The digest is calculated over those exact
    bytes and the JSON payload is decoded from the same buffer.  Consumers
    should use the returned payloads rather than reopening the category path
    after verification.
    """
    bundle_version = index_payload.get("bundle_version")
    if require_versioned:
        require_manifest_bundle_version(index_payload)
    if bundle_version is not None and (
        type(bundle_version) is not int
        or bundle_version != MANIFEST_BUNDLE_VERSION
    ):
        raise ManifestIntegrityError(
            f"Manifest index has an unsupported bundle_version: "
            f"{bundle_version!r}"
        )
    expected_digests = _expected_category_digests(index_payload, categories)
    if expected_digests is None and bundle_version == MANIFEST_BUNDLE_VERSION:
        raise ManifestIntegrityError(
            "Manifest index is missing required 'category_digests' metadata"
        )

    if category_paths is None:
        if manifest_index_path is None:
            raise ManifestPathError(
                "A manifest index path is required to resolve category files"
            )
        category_paths = resolve_category_manifest_paths(
            index_payload,
            Path(manifest_index_path),
            Path(report_dir) if report_dir is not None else None,
            categories=categories,
        )

    fallback_dir: Path | None = None
    if report_dir is not None:
        fallback_dir = Path(report_dir)
    elif manifest_index_path is not None:
        fallback_dir = Path(manifest_index_path).parent

    verified: dict[str, VerifiedCategoryManifest] = {}
    for category in categories:
        category_path = category_paths.get(category)
        if category_path is None:
            if expected_digests is not None:
                if fallback_dir is None:
                    raise ManifestIntegrityError(
                        f"Manifest category file is missing for {category!r}; "
                        "integrity cannot be verified"
                    )
                category_path = fallback_dir / f"manifest_{category}.json"
            else:
                # Legacy bundles may legitimately omit a category file.
                continue
        if not category_path.is_file():
            raise ManifestIntegrityError(
                f"Manifest category file failed integrity check for {category!r}: "
                f"{category_path} (file is missing)"
            )

        raw = _file_bytes(category_path)
        actual_digest = hashlib.sha256(raw).hexdigest()
        expected_digest = (
            expected_digests.get(category) if expected_digests is not None else None
        )
        if expected_digest is not None and actual_digest != expected_digest:
            raise ManifestIntegrityError(
                f"Manifest category file failed integrity check for {category!r}: "
                f"{category_path} (expected {expected_digest}, got {actual_digest})"
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ManifestIntegrityError(
                f"Manifest category file is not valid JSON: {category_path}: {exc}"
            ) from exc
        if not isinstance(payload, dict):
            raise ManifestIntegrityError(
                f"Manifest category file must contain an object: {category_path}"
            )
        verified[category] = VerifiedCategoryManifest(
            category=category,
            path=category_path,
            digest=actual_digest,
            raw_bytes=raw,
            payload=payload,
        )
    return verified


# A descriptive alias for callers that prefer the ``load`` terminology.
load_verified_category_manifests = read_verified_category_manifests


def resolve_category_manifest_paths(
    index_payload: Mapping[str, object],
    manifest_index_path: Path,
    report_dir: Path | None = None,
    *,
    categories: Sequence[str] = MANIFEST_CATEGORIES,
) -> dict[str, Path]:
    """Resolve category manifests referenced by a split-manifest index.

    Relative references are resolved against the manifest index directory.
    Absolute references remain supported for compatibility with older
    manifests only when they resolve inside the configured report scope.
    When a known category has no explicit reference, the
    canonical filename is looked up in *report_dir*; this keeps consumers
    consistent when the index and report directory are configured separately.
    """
    if not isinstance(index_payload, Mapping):
        raise ManifestPathError("Manifest index payload must be an object")

    raw_categories = index_payload.get("categories", {})
    if not isinstance(raw_categories, Mapping):
        raise ManifestPathError("Manifest index 'categories' must be an object")

    index_path = Path(manifest_index_path)
    reference_base = index_path.parent
    fallback_dir = Path(report_dir) if report_dir is not None else reference_base

    resolved: dict[str, Path] = {}
    resolved_targets: dict[tuple[str, ...], str] = {}

    def _contained_category(path: Path, category: str) -> Path:
        return resolve_category_reference(
            path,
            category,
            index_path,
            fallback_dir,
        )

    for category in categories:
        if category in raw_categories:
            category_target = resolve_category_reference(
                raw_categories[category],
                category,
                index_path,
                fallback_dir,
            )
            if not category_target.is_file():
                raise ManifestPathError(
                    f"Manifest category file not found: {category_target}"
                )
        else:
            category_path = fallback_dir / f"manifest_{category}.json"
            category_target = _contained_category(category_path, category)
            if not category_target.is_file():
                continue
        category_key = portable_path_key(category_target)
        previous = resolved_targets.get(category_key)
        if previous is not None:
            raise ManifestPathError(
                f"Manifest categories {previous!r} and {category!r} reference "
                "the same file"
            )
        resolved_targets[category_key] = category
        resolved[category] = category_target

    return resolved


__all__ = [
    "MANIFEST_BUNDLE_JOURNAL_NAME",
    "MANIFEST_BUNDLE_OWNER_REGISTRY_NAME",
    "MANIFEST_BUNDLE_VERSION",
    "MANIFEST_CATEGORIES",
    "ManifestIntegrityError",
    "ManifestPathError",
    "VerifiedCategoryManifest",
    "load_verified_category_manifests",
    "read_verified_category_manifests",
    "require_manifest_bundle_version",
    "resolve_category_manifest_paths",
    "resolve_category_reference",
    "verify_category_manifest_digests",
]
