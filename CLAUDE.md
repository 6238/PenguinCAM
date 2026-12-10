# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

PenguinCAM is a web-based CAM post-processor that generates CNC G-code from DXF files exported from Onshape. Built for FRC Team 6238, it automates the CAD-to-CNC workflow for flat plates without requiring CAM software.

**Live deployment:** https://penguincam.popcornpenguins.com

## Development Commands

**Important**: This project uses `uv` for Python environment management locally. All Python commands should be run with `uv run`:

```bash
# Install dependencies
make install

# Run development server (opens http://localhost:6238)
uv run python frc_cam_gui_app.py

# Run G-code comparison tests
make test

# Run postprocessor directly (CLI)
uv run python frc_cam_postprocessor.py INPUT.dxf OUTPUT.nc \
  --material plywood \
  --thickness 0.25 \
  --tool-diameter 0.157

# Test any Python module import
uv run python -c "from frc_cam_gui_app import app; print('OK')"
```

## Dependency Management

**CRITICAL**: This project uses `requirements.txt` for dependency specification (NOT `pyproject.toml`).

- **Local development**: Uses `uv` with `requirements.txt` (run `make install` or `uv pip install -r requirements.txt`)
- **Deployment**: Railway reads `requirements.txt` to install dependencies
- **Adding dependencies**: Edit `requirements.txt` directly, then run `uv pip install -r requirements.txt`
- **DO NOT** create or use `pyproject.toml` - it will cause confusion with Railway deployment

```bash
# Add a new dependency
echo "new-package>=1.0.0" >> requirements.txt
uv pip install -r requirements.txt
```

## Development Rules

**Always run `make test` after making any code changes.** If tests fail, fix the errors before proceeding with other work. Do not commit or consider a change complete until all tests pass.

## G-code Generation Rules

**CRITICAL**: The CNC machines that run our G-code have strict requirements. Violating these rules will cause machine failures:

### Nested Comments - FORBIDDEN
- **NEVER use nested parenthesis comments** in G-code output
- ❌ Bad: `(Outer comment (nested comment) more text)`
- ✅ Good: `(Outer comment, nested text, more text)`
- A controller ends the comment at the first `)` and tries to execute the rest of the line

### Unicode Characters - FORBIDDEN
- **All G-code must be pure ASCII** - no unicode characters
- ❌ Bad: `(Cut depth: 0.25″)` (curly quotes), `(Feedrate → 75 IPM)` (arrows)
- ✅ Good: `(Cut depth: 0.25")` (straight quotes), `(Feedrate: 75 IPM)` (colon)

### Square Brackets in Comments - FORBIDDEN
- **No `[` or `]` inside a parenthesis comment** - some controllers read them as expressions
- ❌ Bad: `(Z offset: +1.875" [tube_height - wall_thickness])`
- ✅ Good: `(Z offset: +1.875", tube_height - wall_thickness)`

### How these rules are enforced

Three layers, because no single one is sufficient (`gcode_hygiene.py`):

1. **Runtime gate.** Every generated program is assembled by `finalize_gcode()`, which
   scrubs each line: nested parens flatten to commas, unicode transliterates to ASCII
   (`°` → ` deg`, `″` → `"`), brackets are dropped, unclosed comments are closed. A bad
   comment can never reach a machine, whichever branch produced it. **Any new place that
   builds a G-code program must go through `finalize_gcode()`, not `'\n'.join(...)`.**
2. **Strict mode in tests.** `tests/__init__.py` sets `gcode_hygiene.STRICT = True`, so
   during `make test` `finalize_gcode()` *raises* instead of repairing. Any generation
   test that produces a bad line fails, naming the line. (`make test` runs discovery with
   `-t .` so the `tests` package init actually loads - don't drop that flag.)
3. **Source lint.** `tests/test_gcode_hygiene.py` parses the emitting modules with `ast`
   and checks every G-code comment *literal*, including ones inside conditional branches
   that no test executes. This is what layers 1 and 2 cannot see on their own.

Add new G-code-emitting modules to `GCODE_SOURCES` in `tests/test_gcode_hygiene.py`.

### Controller G-code Dialects

Controller-specific words are NOT hard-coded in the post-processor. They resolve per
machine through `CONTROLLER_PROFILES` + `TeamConfig.gcode_dialect` (`team_config.py`):
default profile -> profile matched by `machine.controller` (e.g. "Omio EPL-4F", with
aliases) -> per-machine `machine.gcode:` YAML overrides (explicit null = omit that
line, except `spindle_on`, which keeps the profile value; values are type-checked). Any new controller-specific word must go through the
dialect helpers in `frc_cam_postprocessor.py` (`_modal_setup_gcode`, `_spindle_on_word`,
`_spindle_wait_gcode`, `_dwell_gcode`, `_program_pause_gcode`, `_program_end_gcode`,
the coolant helpers, `_park_gcode`, and the `canned_drill_cycles` branch) rather than
being hard-coded. The `default` profile output must stay byte-identical for existing
configs. Profiles that ship an `allowed_words` list must pass their own list for every
program shape; the check fails generation loudly and never strips or rewrites words.
Metric output (`output_units: mm`) is a conversion at the exit inside `finalize_gcode()`,
never in the generators: keep the internals in inches and emit `G20`, and the converter
handles the rest (see `tests/test_metric_output.py`).
See `docs/ASSUMPTIONS.md` section 4 for the key reference and the EPL-4F
profile. `AGENTS.md` at the repo root carries the same rules for any coding agent.

### DXF Units
Load every DXF through `dxf_geometry.read_dxf(path, target)`, never `ezdxf.readfile()`
directly: it honors `$INSUNITS` so a mm/cm/m export is converted instead of read as
inches. Any DXF the app or a test writes must declare its unit (`ezdxf.new(..., units=1)`
for inch geometry), because `ezdxf.new()` defaults to meters. See `tests/test_dxf_units.py`.

### Best Practices
When generating G-code comments:
1. Use commas or semicolons instead of nested parentheses
2. Use straight ASCII quotes and standard punctuation
3. Be especially careful with f-strings that include measurements or user data - an
   interpolated value or a conditional fragment is the usual way a stray `(` gets in
4. Note that the runtime scrubber *repairs* rather than rejects, so a mistake shows up as
   a mangled comment in production; fix it at the source when strict mode flags it

## Git Operations

**DO NOT run any git commands** (git add, git commit, git push, etc.). The user prefers to handle all git operations themselves. Focus on making code changes and let the user manage version control.

## Architecture

```
Browser (wizard.html + Three.js)
    ↓ HTTP POST /process, /process-job
Flask Server (frc_cam_gui_app.py)
    ↓ subprocess
G-code Generator (frc_cam_postprocessor.py)
    ↓
.nc file → 3D visualization / download / Drive upload
```

**Key files:**
- `frc_cam_gui_app.py` - Flask routes, Onshape OAuth, Drive integration
- `frc_cam_postprocessor.py` - Core G-code generation (`FRCPostProcessor` class)
- `templates/wizard.html` - Multi-part wizard UI (the whole app; served at `/`, `/app`, and the Onshape panel), with `static/wizard.js` + `static/gcode_viewer.js` (Three.js 3D visualization)
- `onshape_integration.py` - Onshape API client for one-click export
- `penguincam_auth.py` - Google Workspace OAuth (optional)
- `google_drive_integration.py` - Drive upload (optional)

## Documentation

Detailed documentation lives in the `docs/` directory. **Read these before modifying related code:**

| File | When to Read |
|------|--------------|
| `Z_COORDINATE_SYSTEM.md` | Modifying Z-axis calculations, safe heights, cut depths, or plunge moves |
| `TOOL_COMPENSATION_GUIDE.md` | Changing offset logic for perimeters, pockets, or holes |
| `ASSUMPTIONS.md` | Adding/changing G-code output; lists controller compatibility requirements |
| `MACHINE_CHECKLIST.md` | Updating G-code header comments or safety checks |
| `DEPLOYMENT_GUIDE.md` | Changing environment variables, Railway config, or OAuth redirect URIs |
| `AUTHENTICATION_GUIDE.md` | Modifying Google OAuth flow, session handling, or domain restrictions |
| `INTEGRATIONS_GUIDE.md` | Changing Onshape API calls or Google Drive upload logic |
| `ONSHAPE_SETUP.md` | Updating the Onshape browser extension or import URL format |
| `quick-reference-card.md` | Changing UI workflows or default settings that affect end users |

## Testing

Tests compare PenguinCAM output against Fusion 360 CAM output using the `pygcode` library. Test fixtures are DXF files with known expected G-code.

```bash
make test  # Runs all comparison tests
```
