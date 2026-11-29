"""CLI for reviewing runtime-derived compose manifests."""

from __future__ import annotations

import sys

from cli import create_app

from .interactive import app, main, review

review_app = create_app("Review runtime compose manifests.")
review_app.registered_commands.extend(app.registered_commands)
review_app.registered_groups.extend(app.registered_groups)


def run(argv: list[str] | None = None) -> int:
    """Run the standalone review CLI."""
    result = review_app(args=argv, standalone_mode=False)
    return int(result) if isinstance(result, int) else 0


if __name__ == "__main__":
    sys.exit(run())


__all__ = ["main", "review", "review_app", "run"]
