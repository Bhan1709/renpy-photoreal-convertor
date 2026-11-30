"""Shared lossless WebP encoding settings.

The compose contract binds decoded pixels, not encoded bytes.  Method 0 is
Pillow's fastest deterministic lossless WebP setting; it preserves every decoded
RGBA pixel exactly while keeping large cold composes practical.
"""

WEBP_LOSSLESS_METHOD = 0

__all__ = ["WEBP_LOSSLESS_METHOD"]
