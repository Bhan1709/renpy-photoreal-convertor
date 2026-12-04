"""Ren'Py runtime-backed image introspection.

Runs under the game's bundled Python to extract image definitions and resolved
file paths using Ren'Py APIs. This avoids hardcoded path assumptions.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .config import CompositeConfig

PROBE = r'''
import json, os, sys, traceback

def main():
    base = os.getcwd()
    # Add renpy runtime paths
    if base not in sys.path:
        sys.path.insert(0, base)
    try:
        import renpy
        import renpy.config as config
        import renpy.game as game
        import renpy.script as script
        import renpy.display.image as image_mod
        import renpy.exports as exports
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"import:{e}", "images": []}))
        return

    try:
        config.basedir = base
        config.renpy_base = base
        # Minimal game context
        game.args = type("A", (), {"basedir": base})()
        game.script = script.Script()
        # Load script files if possible
        try:
            game.script.load_script()
        except Exception:
            pass
        # Try init
        try:
            if hasattr(renpy.game, 'context'):
                pass
        except Exception:
            pass
    except Exception as e:
        # continue; image registry may still be partially available
        pass

    images = []
    try:
        registry = getattr(image_mod, 'images', {})
        for name, displayable in registry.items():
            try:
                tag = name[0] if name else ''
                full = ' '.join(name)
                entry = {"name": full, "tag": tag, "attributes": list(name[1:]), "type": type(displayable).__name__}
                # Try to predict files
                files = []
                try:
                    if hasattr(displayable, 'predict_files'):
                        files = list(displayable.predict_files())
                except Exception:
                    pass
                entry["files"] = files
                # LayeredImage attrs
                try:
                    if hasattr(displayable, 'layers'):
                        entry["kind"] = "layeredimage"
                except Exception:
                    pass
                images.append(entry)
            except Exception:
                continue
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"registry:{e}", "images": []}))
        return

    print(json.dumps({"ok": True, "images": images, "count": len(images)}))

if __name__ == '__main__':
    try:
        main()
    except Exception:
        print(json.dumps({"ok": False, "error": traceback.format_exc()[-2000:], "images": []}))
'''


def probe_runtime(config: CompositeConfig, timeout: int = 120) -> dict[str, Any]:
    exe = config.runtime_executable
    if exe is None or not exe.exists():
        return {"ok": False, "error": "runtime executable not found", "images": []}

    with tempfile.TemporaryDirectory() as td:
        script = Path(td) / "probe_images.py"
        script.write_text(PROBE, encoding="utf-8")
        try:
            proc = subprocess.run(
                [str(exe), str(script)],
                cwd=str(config.runtime_base),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "images": []}

    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                payload = json.loads(line)
                if isinstance(payload, dict):
                    payload.setdefault("ok", False)
                    payload.setdefault("images", [])
                    payload["returncode"] = proc.returncode
                    payload["stderr_tail"] = (proc.stderr or "")[-1000:]
                    return payload
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
    return {
        "ok": False,
        "error": (proc.stderr or proc.stdout or "no JSON output").strip()[-2000:],
        "images": [],
        "returncode": proc.returncode,
    }
