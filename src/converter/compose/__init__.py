"""Runtime-backed Ren'Py photoreal compose toolkit.

The Ren'Py runtime is the oracle.  Its structures produce one immutable
runtime manifest; the host resolves and renders only proven recipes and leaves
every unsupported state as a reported passthrough.

Public API::

    from converter.compose.config import load_config
    from converter.compose.compose_pass import Composer
    from converter.compose.apply_pass import Applier
"""

from __future__ import annotations

__all__: list[str] = []
