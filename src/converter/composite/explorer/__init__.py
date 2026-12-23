"""Engine-exploration package.

Phase 1 held disposable checkpoint-feasibility probes (:mod:`spike_runner`,
:mod:`spike_hook`). Phase 2 adds the real-game vertical slice
(:mod:`models`, :mod:`protocol`, :mod:`route_hook`, :mod:`route_runner`):
one route from natural ``start`` to the first ``interactUI`` decision plus one
verified screen action, with witness replay. Still not a production
exploration provider — full-corpus exploration remains gated (plan §7).
"""
