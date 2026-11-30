"""Deterministic byte and decoded-pixel hashes for render artifacts."""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

_DEFAULT_FILE_HASH_CACHE_MAX_BYTES = 128 * 1024 * 1024
_DEFAULT_FILE_HASH_CACHE_MAX_ENTRIES = 8192
_FILE_HASH_KIND_SHA256 = "sha256"
_DEFAULT_DECODED_IMAGE_CACHE_MAX_BYTES = 256 * 1024 * 1024
_DEFAULT_DECODED_IMAGE_CACHE_MAX_ENTRIES = 4096

_FileSignature = tuple[int, int, int, int, int]


def _file_signature(path: Path) -> _FileSignature | None:
    try:
        stat_result = os.stat(path)
    except OSError:
        return None
    return (
        stat_result.st_dev,
        stat_result.st_ino,
        stat_result.st_size,
        stat_result.st_mtime_ns,
        stat_result.st_ctime_ns,
    )


def _canonical_path(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path.absolute())


@dataclass(frozen=True, slots=True)
class _FileHashKey:
    """One file version and hash algorithm."""

    path: str
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int
    kind: str


@dataclass(frozen=True, slots=True)
class FileHashCacheStats:
    """Counters and current accounting for the in-process file hash cache."""

    entries: int
    bytes: int
    hits: int
    misses: int
    insertions: int
    evictions: int


class _FileHashCache:
    """A byte-bounded LRU for file digests.

    The budget accounts for the size of each hashed file rather than the small
    digest string.  A stat signature is part of every key and is checked again
    after hashing, so an entry is retained only when it describes one stable
    version of one file.
    """

    def __init__(self, *, max_bytes: int, max_entries: int) -> None:
        self._max_bytes = max_bytes
        self._max_entries = max_entries
        self._entries: OrderedDict[_FileHashKey, tuple[str, int]] = OrderedDict()
        self._bytes = 0
        self._hits = 0
        self._misses = 0
        self._insertions = 0
        self._evictions = 0
        self._lock = threading.Lock()

    @staticmethod
    def _signature(path: Path) -> _FileSignature | None:
        return _file_signature(path)

    @staticmethod
    def _canonical_path(path: Path) -> str:
        return _canonical_path(path)

    def configure(self, *, max_bytes: int, max_entries: int) -> None:
        """Replace the limits and discard all entries and counters."""

        if max_bytes < 0 or max_entries < 0:
            raise ValueError("file hash cache limits cannot be negative")
        with self._lock:
            self._max_bytes = max_bytes
            self._max_entries = max_entries
            self._entries.clear()
            self._bytes = 0
            self._hits = 0
            self._misses = 0
            self._insertions = 0
            self._evictions = 0

    def clear(self) -> None:
        """Discard all entries and counters without changing the limits."""

        with self._lock:
            self._entries.clear()
            self._bytes = 0
            self._hits = 0
            self._misses = 0
            self._insertions = 0
            self._evictions = 0

    def stats(self) -> FileHashCacheStats:
        """Return a snapshot of cache accounting."""

        with self._lock:
            return FileHashCacheStats(
                entries=len(self._entries),
                bytes=self._bytes,
                hits=self._hits,
                misses=self._misses,
                insertions=self._insertions,
                evictions=self._evictions,
            )

    def get(
        self,
        path: str | Path,
        kind: str,
        compute: Callable[[Path], str],
    ) -> str:
        """Return one digest, memoized by file version and hash kind."""

        target = Path(path)
        signature = self._signature(target)
        if (
            signature is None
            or self._max_bytes <= 0
            or self._max_entries <= 0
        ):
            with self._lock:
                self._misses += 1
            return compute(target)

        key = _FileHashKey(
            path=self._canonical_path(target),
            device=signature[0],
            inode=signature[1],
            size=signature[2],
            mtime_ns=signature[3],
            ctime_ns=signature[4],
            kind=kind,
        )
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._hits += 1
                self._entries.move_to_end(key)
                return cached[0]
            self._misses += 1

        digest = compute(target)
        if self._signature(target) != signature:
            return digest

        with self._lock:
            current = self._entries.get(key)
            if current is not None:
                self._entries.move_to_end(key)
                return current[0]
            if signature[2] <= self._max_bytes:
                self._entries[key] = (digest, signature[2])
                self._bytes += signature[2]
                self._insertions += 1
                self._trim_locked()
        return digest

    def _trim_locked(self) -> None:
        while (
            self._entries
            and (self._bytes > self._max_bytes or len(self._entries) > self._max_entries)
        ):
            _, (_, size) = self._entries.popitem(last=False)
            self._bytes -= size
            self._evictions += 1


@dataclass(frozen=True, slots=True)
class _DecodedImageKey:
    """One file version, digest, and canonical path."""

    path: str
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int
    digest: str


@dataclass(frozen=True, slots=True)
class DecodedImageCacheStats:
    """Counters and current accounting for the in-process decoded image cache."""

    entries: int
    bytes: int
    hits: int
    misses: int
    insertions: int
    evictions: int


class _DecodedImageCache:
    """A byte-bounded LRU for decoded RGBA sources.

    The budget charges ``width * height * 4`` bytes rather than the compressed
    file size.  Entries are keyed by canonical path, stat signature, and file
    digest, and are retained only when a second stat check confirms the file did
    not change during decode.  Each lookup returns a private copy so callers can
    crop or edit alpha without changing the cached source.
    """

    def __init__(self, *, max_bytes: int, max_entries: int) -> None:
        self._max_bytes = max_bytes
        self._max_entries = max_entries
        self._entries: OrderedDict[_DecodedImageKey, tuple[Image.Image, int]] = (
            OrderedDict()
        )
        self._bytes = 0
        self._hits = 0
        self._misses = 0
        self._insertions = 0
        self._evictions = 0
        self._lock = threading.Lock()

    def configure(self, *, max_bytes: int, max_entries: int) -> None:
        if max_bytes < 0 or max_entries < 0:
            raise ValueError("decoded image cache limits cannot be negative")
        with self._lock:
            self._max_bytes = max_bytes
            self._max_entries = max_entries
            self._entries.clear()
            self._bytes = 0
            self._hits = 0
            self._misses = 0
            self._insertions = 0
            self._evictions = 0

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0
            self._hits = 0
            self._misses = 0
            self._insertions = 0
            self._evictions = 0

    def stats(self) -> DecodedImageCacheStats:
        with self._lock:
            return DecodedImageCacheStats(
                entries=len(self._entries),
                bytes=self._bytes,
                hits=self._hits,
                misses=self._misses,
                insertions=self._insertions,
                evictions=self._evictions,
            )

    def get(
        self,
        path: str | Path,
        digest: str,
        compute: Callable[[Path], Image.Image],
    ) -> Image.Image:
        target = Path(path)
        signature = _file_signature(target)
        if (
            signature is None
            or self._max_bytes <= 0
            or self._max_entries <= 0
        ):
            with self._lock:
                self._misses += 1
            return compute(target)

        key = _DecodedImageKey(
            path=_canonical_path(target),
            device=signature[0],
            inode=signature[1],
            size=signature[2],
            mtime_ns=signature[3],
            ctime_ns=signature[4],
            digest=digest,
        )
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._hits += 1
                self._entries.move_to_end(key)
                return cached[0].copy()
            self._misses += 1

        image = compute(target)
        cost = image.width * image.height * 4
        if _file_signature(target) != signature:
            return image

        with self._lock:
            current = self._entries.get(key)
            if current is not None:
                self._entries.move_to_end(key)
                return current[0].copy()
            if cost <= self._max_bytes:
                cached_image = image.copy()
                cached_image.readonly = 1
                self._entries[key] = (cached_image, cost)
                self._bytes += cost
                self._insertions += 1
                self._trim_locked()
        return image

    def _trim_locked(self) -> None:
        while (
            self._entries
            and (self._bytes > self._max_bytes or len(self._entries) > self._max_entries)
        ):
            _, (_, size) = self._entries.popitem(last=False)
            self._bytes -= size
            self._evictions += 1


_FILE_HASH_CACHE: ContextVar[_FileHashCache | None] = ContextVar(
    "compose_file_hash_cache",
    default=None,
)


def _file_hash_cache() -> _FileHashCache:
    """Return the hash cache for the current execution context."""

    cache = _FILE_HASH_CACHE.get()
    if cache is None:
        cache = _FileHashCache(
            max_bytes=_DEFAULT_FILE_HASH_CACHE_MAX_BYTES,
            max_entries=_DEFAULT_FILE_HASH_CACHE_MAX_ENTRIES,
        )
        _FILE_HASH_CACHE.set(cache)
    return cache


_DECODED_IMAGE_CACHE: ContextVar[_DecodedImageCache | None] = ContextVar(
    "compose_decoded_image_cache",
    default=None,
)


def _decoded_image_cache() -> _DecodedImageCache:
    """Return the decoded image cache for the current execution context."""

    cache = _DECODED_IMAGE_CACHE.get()
    if cache is None:
        cache = _DecodedImageCache(
            max_bytes=_DEFAULT_DECODED_IMAGE_CACHE_MAX_BYTES,
            max_entries=_DEFAULT_DECODED_IMAGE_CACHE_MAX_ENTRIES,
        )
        _DECODED_IMAGE_CACHE.set(cache)
    return cache


def _decode_rgba(path: Path) -> Image.Image:
    with Image.open(path) as opened:
        opened.load()
        return opened.convert("RGBA")


def sha256_bytes(payload: bytes) -> str:
    """Return the lowercase SHA-256 digest of one byte string."""

    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: str | Path) -> str:
    """Stream one file through SHA-256 without loading it entirely into memory."""

    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def configure_file_hash_cache(*, max_bytes: int, max_entries: int) -> None:
    """Set the in-process hash cache limits and clear its contents."""

    _file_hash_cache().configure(max_bytes=max_bytes, max_entries=max_entries)


def clear_file_hash_cache() -> None:
    """Clear the current context's hash cache without changing its limits."""

    _file_hash_cache().clear()


def reset_file_hash_cache() -> None:
    """Restore the default hash cache limits and clear its contents."""

    _file_hash_cache().configure(
        max_bytes=_DEFAULT_FILE_HASH_CACHE_MAX_BYTES,
        max_entries=_DEFAULT_FILE_HASH_CACHE_MAX_ENTRIES,
    )


def file_hash_cache_stats() -> FileHashCacheStats:
    """Return a snapshot of hash cache accounting for this context."""

    return _file_hash_cache().stats()


def memoized_sha256_file(path: str | Path) -> str:
    """Return a file's SHA-256 digest with file-version memoization."""

    return _file_hash_cache().get(path, _FILE_HASH_KIND_SHA256, sha256_file)


def configure_decoded_image_cache(*, max_bytes: int, max_entries: int) -> None:
    """Set the decoded image cache limits and clear its contents."""

    _decoded_image_cache().configure(max_bytes=max_bytes, max_entries=max_entries)


def clear_decoded_image_cache() -> None:
    """Clear the current context's decoded image cache without changing limits."""

    _decoded_image_cache().clear()


def reset_decoded_image_cache() -> None:
    """Restore the default decoded image cache limits and clear its contents."""

    _decoded_image_cache().configure(
        max_bytes=_DEFAULT_DECODED_IMAGE_CACHE_MAX_BYTES,
        max_entries=_DEFAULT_DECODED_IMAGE_CACHE_MAX_ENTRIES,
    )


def decoded_image_cache_stats() -> DecodedImageCacheStats:
    """Return a snapshot of decoded image cache accounting for this context."""

    return _decoded_image_cache().stats()


def memoized_decoded_rgba(
    path: str | Path,
    *,
    digest: str | None = None,
) -> Image.Image:
    """Return a private decoded RGBA image with file-version memoization."""

    actual_digest = memoized_sha256_file(path) if digest is None else digest
    return _decoded_image_cache().get(path, actual_digest, _decode_rgba)


def decoded_pixel_hash(image: Image.Image) -> str:
    """Hash the decoded RGBA bytes and dimensions of one image."""

    rgba = image.convert("RGBA")
    header = f"{rgba.width}x{rgba.height}:".encode("ascii")
    return hashlib.sha256(header + rgba.tobytes()).hexdigest()


def decoded_alpha_canonical_hash(image: Image.Image) -> str:
    """Hash decoded pixels after clearing RGB under fully transparent alpha.

    Lossless WebP preserves visible pixels but may alter the hidden RGB bytes
    of pixels whose alpha is zero.  The runtime PNG proof and its WebP cache
    still depict the same image, so cache verification compares this canonical
    form instead of the raw RGBA bytes.
    """

    rgba = image.convert("RGBA")
    pixels = np.array(rgba, copy=True)
    pixels[pixels[:, :, 3] == 0, :3] = 0
    canonical = Image.fromarray(pixels)
    header = f"{canonical.width}x{canonical.height}:".encode("ascii")
    return hashlib.sha256(header + canonical.tobytes()).hexdigest()


__all__ = [
    "DecodedImageCacheStats",
    "FileHashCacheStats",
    "clear_decoded_image_cache",
    "clear_file_hash_cache",
    "configure_decoded_image_cache",
    "configure_file_hash_cache",
    "decoded_alpha_canonical_hash",
    "decoded_image_cache_stats",
    "decoded_pixel_hash",
    "file_hash_cache_stats",
    "memoized_decoded_rgba",
    "memoized_sha256_file",
    "reset_decoded_image_cache",
    "reset_file_hash_cache",
    "sha256_bytes",
    "sha256_file",
]
