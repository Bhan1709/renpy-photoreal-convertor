# Temporary parity probe hook — generated/copied by
# converter.composite.validation at validation time; deleted after the run.
# Renders representative sprites through the ENGINE's own display pipeline
# (renpy.render_to_file with resize=True -> virtual-size output) so the
# pyvips composites can be compared structurally and numerically.
#
# @@OUTDIR@@ is substituted with the output directory before writing.

init 999 python hide:
    import os

    # Game-start store for parity with the introspection worker.
    for _n in renpy.game.script.all_stmts:
        if _n.__class__.__name__ == "Default":
            try:
                _vn = getattr(_n, "varname", None)
                _bc = getattr(getattr(_n, "code", None), "bytecode", None)
                if _vn and _bc:
                    renpy.store.__dict__[_vn] = renpy.python.py_eval_bytecode(_bc)
            except Exception:
                pass
    try:
        renpy.config.performance_test = False
    except Exception:
        pass

    _SAMPLE = ["ha", "em", "sa", "am", "pe", "lo", "kat", "ve", "tes", "pa", "la", "ja", "sc", "you"]
    _OUTDIR = "@@OUTDIR@@"
    _probe = {"n": 0}

    def _ce_parity_cb():
        _probe["n"] += 1
        if _probe["n"] == 1:
            try:
                os.makedirs(_OUTDIR, exist_ok=True)
                results = []
                sc = renpy.game.context().scene_lists
                for tag in _SAMPLE:
                    try:
                        renpy.show(tag)
                        renpy.restart_interaction()
                        d = sc.get_displayable_by_tag("master", tag)
                        if d is None:
                            results.append({"tag": tag, "error": "no displayable"})
                            continue
                        if d.__class__.__name__ == "ImageReference":
                            d.find_target()
                            d = d.target
                        png = os.path.join(_OUTDIR, tag + ".png")
                        renpy.render_to_file(d, png, resize=True)
                        results.append({"tag": tag, "png": png})
                    except Exception:
                        import traceback
                        results.append({"tag": tag, "error": traceback.format_exc()[-300:]})
                with open(os.path.join(_OUTDIR, "results.json"), "w", encoding="utf-8") as f:
                    json.dump(results, f, indent=1)
            except Exception:
                pass
            renpy.quit(0)

    config.interact_callbacks.append(_ce_parity_cb)
