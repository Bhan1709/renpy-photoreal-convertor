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
    # Scene composites: layered backgrounds whose layers carry scripted
    # positions/anchors (the placement fidelity cases). The name matches the
    # composite's file name so the checker finds the right output.
    _SCENES = [
        ("bgLake", "bgLake", {}),
        (
            "bgLake__v_bgHotspot1_0_bgHotspot2_0_bgHotspot3_0_defBarrLake_s_Lake_s_futureView_False_t",
            "bgLake",
            {"defBarrLake": "{s}Lake{/s}"},
        ),
        ("bgHome", "bgHome", {}),
        ("bgDesk", "bgDesk", {}),
    ]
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
                        # TWO-PASS render: render_to_file offers the
                        # SCREEN size by default, which CLIPS displayables
                        # larger than the screen (bgLake is a 3840x2160
                        # panorama on a 1920x1080 screen - the old probe
                        # clipped it at x=2731 and the parity gate
                        # reported a phantom silhouette difference). Pass
                        # 1 discovers the displayable's virtual size from
                        # the PNG header; pass 2 offers that full size.
                        _tmp = png + ".probe.png"
                        renpy.render_to_file(d, _tmp, resize=True)
                        with open(_tmp, "rb") as _pf:
                            _hdr = _pf.read(24)
                        _pw = int.from_bytes(_hdr[16:20], "big")
                        _ph = int.from_bytes(_hdr[20:24], "big")
                        os.remove(_tmp)
                        renpy.render_to_file(
                            d, png, width=_pw, height=_ph, resize=True
                        )
                        results.append({"tag": tag, "png": png})
                    except Exception:
                        import traceback
                        results.append({"tag": tag, "error": traceback.format_exc()[-300:]})
                for name, tag, overrides in _SCENES:
                    try:
                        saved = {}
                        for k, v in overrides.items():
                            saved[k] = renpy.store.__dict__.get(k, None)
                            renpy.store.__dict__[k] = v
                        try:
                            renpy.show(tag)
                            renpy.restart_interaction()
                            d = sc.get_displayable_by_tag("master", tag)
                            if d is None:
                                results.append({"tag": name, "error": "no displayable"})
                                continue
                            if d.__class__.__name__ == "ImageReference":
                                d.find_target()
                                d = d.target
                            png = os.path.join(_OUTDIR, name + ".png")
                            renpy.render_to_file(d, png, resize=True)
                            results.append({"tag": name, "png": png})
                        finally:
                            for k, v in saved.items():
                                if v is None:
                                    renpy.store.__dict__.pop(k, None)
                                else:
                                    renpy.store.__dict__[k] = v
                    except Exception:
                        import traceback
                        results.append({"tag": name, "error": traceback.format_exc()[-300:]})
                with open(os.path.join(_OUTDIR, "results.json"), "w", encoding="utf-8") as f:
                    json.dump(results, f, indent=1)
            except Exception:
                pass
            renpy.quit(0)

    config.interact_callbacks.append(_ce_parity_cb)
