# PenguinCAM - Agent Instructions

Instructions for any coding agent (Codex, Mistral Vibe, Claude Code, ...) working in
this repository. Derived from CLAUDE.md; that file remains the full reference.

## Project Overview

PenguinCAM is a web-based CAM post-processor that generates CNC G-code from DXF files
exported from Onshape, built for FRC Team 6238. It automates the CAD-to-CNC workflow
for flat plates without requiring CAM software.

## Commands

All Python runs through `uv` with `requirements.txt`:

```bash
make install                                                    # uv pip install -r requirements.txt
uv run python frc_cam_gui_app.py                                # dev server on :6238
PENGUINCAM_STRICT_GCODE=1 uv run python -m unittest discover -s tests -t . --buffer   # test suite ("make test" also runs gcode_test.py)
PENGUINCAM_STRICT_GCODE=1 uv run python gcode_test.py --quiet   # Fusion-comparison system tests
uv run python frc_cam_postprocessor.py INPUT.dxf OUTPUT.nc --material plywood --thickness 0.25 --tool-diameter 0.157
```

- ALWAYS run the test suite after any code change and fix failures before finishing.
- The `-t .` flag in test discovery must stay: it makes the `tests` package init load
  (strict G-code mode). On Windows, set `PYTHONIOENCODING=utf-8`.
- Dependencies: edit `requirements.txt` only. DO NOT create or use `pyproject.toml`
  (Railway deploys from requirements.txt).
- DO NOT run any git commands (add/commit/push/etc.); the user handles version control.

## G-code Generation Rules (critical)

The target controllers are strict; violating these rules causes machine failures:

- NEVER nested parenthesis comments: `(a (b) c)` is forbidden, use `(a, b, c)`.
- ALL G-code output must be pure ASCII (no unicode quotes/arrows/degrees).
- No `[` or `]` inside parenthesis comments.

Enforcement is three layers (see `gcode_hygiene.py`):

1. Runtime gate: every program must be assembled through `finalize_gcode()`, which
   scrubs/repairs each line. Never `'\n'.join(...)` a program together.
2. Strict mode in tests: `tests/__init__.py` sets `gcode_hygiene.STRICT = True`, so
   `finalize_gcode()` raises instead of repairing during tests.
3. Source lint: `tests/test_gcode_hygiene.py` AST-parses every emitting module listed
   in `GCODE_SOURCES` and checks all G-code comment literals. Add any NEW G-code-emitting
   module to `GCODE_SOURCES`.

## Controller G-code Dialects

Controller-specific words are NOT hard-coded in the post-processor. They resolve per
machine through `CONTROLLER_PROFILES` + `TeamConfig.gcode_dialect` (`team_config.py`):
default -> profile matched by `machine.controller` (e.g. "Omio EPL-4F", with aliases)
-> per-machine `machine.gcode:` YAML overrides (explicit null = omit that line, except
`spindle_on`, which keeps the profile value; values are type-checked). Profiles ship:
`default` and `omio epl-4f`.

Any new controller-specific word must go through the dialect helpers in
`frc_cam_postprocessor.py` rather than being hard-coded:
`_modal_setup_gcode`, `_spindle_on_word`, `_spindle_wait_gcode`, `_dwell_gcode`,
`_program_pause_gcode`, `_program_end_gcode`, `_coolant_on_gcode`/`_coolant_off_gcode`,
`_park_gcode` (`g53_park`), and the `canned_drill_cycles` branch in
`_generate_peck_drill_and_spiral_gcode`.

The `default` profile must keep output BYTE-IDENTICAL to the historical behavior for
existing configs (Mach3/Mach4/Generic, v1 and v2) - verify by diffing generated output
against a pristine checkout. Profiles that ship an `allowed_words` list (e.g. `omio
epl-4f`) must pass their own list for every program shape (flat, job, tube); the check
fails generation loudly and NEVER strips or rewrites words. Metric output
(`output_units: mm`) is converted at the exit inside `finalize_gcode()`, never in the
generators: keep the internals in inches and emit `G20` (see
`tests/test_metric_output.py`). See `docs/ASSUMPTIONS.md`
section 4 ("Controller G-code Dialect") for the key reference, the EPL-4F profile, and
operator caveats.

## DXF Units

Load every DXF through `dxf_geometry.read_dxf(path, target)` - never `ezdxf.readfile()`
directly. It honors the file's `$INSUNITS` header and scales the geometry into the
post-processor's unit (`'inch'` in the app), so a mm/cm/m export isn't read as inches.
Any DXF the app or a test *writes* must declare its unit: `ezdxf.new(..., units=1)` for
inch geometry, because `ezdxf.new()` defaults to meters and would be scaled 39.37x on
reload. Covered by `tests/test_dxf_units.py`.

## Architecture

```
Browser (wizard.html + Three.js)
    -> HTTP POST /process, /process-job
Flask Server (frc_cam_gui_app.py)
    -> G-code Generator (frc_cam_postprocessor.py, FRCPostProcessor)
    -> .nc file -> 3D visualization / download / Drive upload
```

Key files: `frc_cam_gui_app.py` (Flask routes, Onshape OAuth, Drive),
`frc_cam_postprocessor.py` (core G-code generation), `team_config.py` (team/machine
config, controller profiles), `config_validation.py` (untrusted-config validation),
`templates/wizard.html` + `static/wizard.js` + `static/gcode_viewer.js` (UI),
`onshape_integration.py`, `penguincam_auth.py`, `google_drive_integration.py`.

## Documentation

Read the relevant doc in `docs/` before modifying related code:
`Z_COORDINATE_SYSTEM.md` (Z calcs, safe heights, cut depths), `ASSUMPTIONS.md` (G-code
output assumptions, controller compatibility, controller dialects), `MACHINE_CHECKLIST.md`
(header comments/safety checks), `TUBE_FACING_DESIGN.md` (tube operations),
`MULTI_TEAM_ARCHITECTURE.md` (team/machine config), `DEPLOYMENT_GUIDE.md`,
`AUTHENTICATION_GUIDE.md`, `INTEGRATIONS_GUIDE.md`, `ONSHAPE_SETUP.md`, `METRICS.md`,
`quick-reference-card.md` (UI workflows/defaults).
