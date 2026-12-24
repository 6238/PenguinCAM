# Machine-Specific Assumptions for PenguinCAM-Generated G-Code

This document describes **implicit machine, controller, and interpreter assumptions** made by PenguinCAM when generating G-code.

These assumptions are **independent of user-configurable inputs** such as material, thickness, tool diameter, feeds/speeds, tab count, retract heights, or cut depth. If any assumption below is false on a target machine, the generated G-code may behave incorrectly or unsafely.

---

## 1. Controller & Motion Stack

By **default** the output is **G54 work-coordinate only** and uses a common, portable
subset of G-code (`G0 G1 G2 G3 G4 G17 G20/G21 G40 G49 G54 G80 G90 G91.1 G94`, `M0 M3 M5
M30`). It is designed to run on **GRBL, WinCNC, Mach3/Mach4, LinuxCNC** and similar
controllers without machine-coordinate moves.

**One G-word per block.** The opening modal state is emitted as six separate lines
(`G17`, `G94`, `G91.1`, `G40`, `G49`, `G90`) rather than the combined
`G90 G94 G91.1 G40 G49 G17` that most posts use. The combined form is legal - six
distinct modal groups - and stock GRBL accepts it, but **Carbide Motion (Shapeoko HDM)
rejects it** with "Value set multiple times". `G90` is emitted last on purpose: a parser
that truncates `G91.1` to `G91` would otherwise leave the machine in incremental distance
mode. See `FRCPostProcessor._modal_setup_gcode`.

The one exception is `G53`, which is non-modal and applies only to the block it appears
in, so `G53 G0 Z...` must stay on one line. That line is only emitted when
`park_position` is configured (see below) - a controller that rejects multi-G-word blocks
would likely reject it too, so leave `park_position` unset on such machines.

Three features are **opt-in via config** and, if enabled, add codes or assumptions that not
every controller supports:

* **`park_position`** (machine-coordinate park) → emits `G53` machine moves. Leave it out
  for controllers that don't support `G53` (e.g. GRBL behaves unexpectedly). This is
  the ONLY thing that puts `G53` in the output.
* **`machine.coolant`** (`Air`/`Mist`/`Flood`) → emits `M7`/`M8`/`M9`. Leave it out (or set
  `None`) on controllers without coolant M-codes (stock GRBL rejects `M7` unless compiled
  with it).
* **`machine.tube_work_coordinate_system`** (`G54`–`G59`) → the WCS **tube** jobs run in.
  Default `G54` (the operator zeros G54 to each tube, like flat work — fully portable). Set
  an alternate fixed WCS (e.g. `G55`) only if you have a permanently-fixtured jig **and**
  have pre-set that WCS in the controller; an unset WCS defaults to machine zero and cuts in
  the wrong place. Flat/2.5D work is always `G54`.

Still assumed regardless: standard modal behavior and state persistence.

Note: **Easel** (Inventables) is **not a supported target** — its importer rejects arcs
(`G2/G3`) and non-`G54` work offsets, which PenguinCAM relies on. Teams on Easel-based
machines should send PenguinCAM output **directly to the underlying GRBL controller** with a
general G-code sender rather than importing it into Easel.

---

## 2. Work vs Machine Coordinates

* **G54** is used for all flat/2.5D programmed motion, including start/end safe-Z retracts
  (in work coordinates, `G0 Z<safe_height>`).
* **Tube** jobs use the WCS from `machine.tube_work_coordinate_system` — default `G54` (same
  zero-per-tube workflow as flat work), or an opt-in fixed WCS (e.g. `G55`) for a permanent
  jig. When an alternate WCS is used the program switches to it after spindle start and
  resets to `G54` before program end.
* **G53** machine-coordinate moves appear **only** when `park_position` is configured
  (the end-of-program / tube-flip gantry park). With no `park_position`, the program is
  entirely work-coordinate and portable.

---

## 3. Machine Z-Axis Orientation

* Machine Z **increases upward** (standard).
* The safe retract height is a **work-coordinate** value above Z=0 (the sacrifice board):
  `z_reference.safe_height` if set, else `material_thickness + clearance`. No assumption is
  made about where machine Z=0 sits — that was the old `G53`-based behavior and is gone by
  default.
* If you enable `park_position`, then (and only then) the program assumes machine Z=0 is a
  safe high position, since the park raises to `G53 Z<park_z>`.

---

## 4. Controller G-code Dialect

The controller-specific words in the output (the opening modal lines, spindle start,
dwells, coolant codes, program pause, program end) come from a **dialect** resolved per
machine in `TeamConfig.gcode_dialect` (`CONTROLLER_PROFILES` in `team_config.py`):

1. start from the `default` profile, which reproduces the historical output exactly
   (modal lines `G17 G94 G91.1 G40 G49 G90`, `S<rpm> M3`, `G4` dwells, `M7`/`M8`/`M9`,
   `M0`, `M30`);
2. if `machine.controller` matches a profile name or alias (case-insensitive), overlay
   that profile — currently `omio epl-4f` (aliases `omio epl4f`, `epl-4f`, `epl4f`);
3. overlay any keys from the optional per-machine `machine.gcode:` YAML block (unknown
   keys ignored; an explicit `null` means "omit that line").

Dialect keys: `modal_setup` (list of lines emitted at program start), `spindle_on`
(template with `{rpm}`; may never be omitted — null/empty keeps the profile value),
`dwell` (false omits every `G4` line), `coolant_mist`, `coolant_flood`, `coolant_off`,
`program_pause`, `program_end`, `canned_drill_cycles` (false expands the G83 peck drill
into a plain `G0`/`G1` loop and emits no `G80`), `g53_park` (false never emits `G53`, even
when `park_position` is configured), `allowed_words` (see below), and `output_units`
(see below). Override values are type-checked: code-string keys accept a string or null,
bool keys accept booleans or `true`/`false`/`yes`/`no` strings, `modal_setup` accepts a
list of strings, a single string, or null, `output_units` accepts `inch`/`mm` (also
`in`/`inches`/`imperial`/`G20` and `millimeters`/`metric`/`G21`); any other type or value
is ignored in favor of the profile value.

**`output_units` — metric programs.** Not tied to any controller: any machine may set
it, and a controller profile may ship `mm` as its default (a machine can still override
it back). A metric-only shop should also write its config in metric: every length and
feed rate accepts a unit (`x_max: "1200mm"`, `feed_rate: "1500mm/min"`), since a bare
number is inches / IPM. `inch` (the default, every built-in profile) emits the
historical `G20` program. `mm` emits the *same* program converted to millimeters as it
leaves `finalize_gcode()` (`gcode_hygiene.convert_program_to_mm`): `G20` becomes `G21`,
every length word (`X Y Z I J K R Q`) and the feed (`F`, in/min to mm/min) is multiplied
by 25.4 and written to 0.001 mm / 0.1 mm/min, and unitless words (`G M S T P N`, including
`P` dwell seconds) are untouched. PenguinCAM's internals stay in inches, so every program
shape (flat, multi-part job, tube, tube facing) converts identically, and the cycle-time
estimate is computed before conversion. Comments are not rewritten: their dimensions stay
in inches, which the program's `(Units: ...)` header states. The converter refuses (HTTP
400, never a guess) a program with no `G20`, one that already contains `G21`, or one that
moves an axis before its `G20`. The 3D preview reads `G21` and draws the program at the
right scale, and the preview says "Metric program (G21, mm)". Tests:
`tests/test_metric_output.py`, which checks inch vs. mm output line for line for every
program shape on the default and EPL-4F dialects.

**`allowed_words` — the safety net.** A per-controller allowlist of G/M/S/T words. The
`default` profile has none (`null` = no check, so existing configs are unaffected); the
`omio epl-4f` profile ships the official Omio list plus `M0` from the FAQ. If a generated
program would contain a word not on the list, generation **fails** with a
`GCodeWordError` naming each offending word and its line — words are NEVER stripped or
rewritten (silently dropping e.g. a `G80` changes machine behavior). To build a list for
a custom controller, paste the manual's G/M codes as a list or one space/comma-separated
string (`allowed_words: "G0 G1 G2 G3 G17 ..."`); entries are uppercased and normalized
numerically (`G00` = `G0`, `M03` = `M3`; decimals kept, so `G91.1` stays distinct from
`G91`), and the bare letters `S`/`T` allow any S/T word. `null` disables the check (also
for a profile that ships a list); a list — even empty or all-invalid — means **enforce**
(fail closed). Only G/M codes (by number) and S/T words are checked, after stripping
comments; other address letters (`X Y Z I J K R F P Q ...`) are out of scope, since a word
allowlist cannot see parameter-level differences (e.g. the EPL-4F `G83` takes `I`, not
`Q`). The check runs in `finalize_gcode()` on the final program and surfaces to the user
as an HTTP 400, like the missing-pause error.

**Omio EPL-4F** (EPL-Offline-4F box, used on several Omio machines — the profile is
controller-specific, not machine-specific; official FAQ and command tables:
https://www.omiocnc.com/tech-epl-offline.html) supports only `G0 G1 G2 G3 G17 G18 G19
G20 G21 G54-G59 G81 G82 G83 G90 G91 G98 G99` and `M0 M3 M5 M8 M9 M10 M11` — no `G94`,
`G91.1`, `G40`, `G49`, `G4`, `G53`, `G80`, `M7`, `M30`, and no `S` word in the official
list. Its profile therefore emits a two-line modal setup (`G17`, `G90`), spindle start
as bare `M3`, no dwells, `M8`/`M9` for flood coolant only, no `M30`, `M0` for pauses
(the FAQ's tool-change answer confirms `M0` pauses and resumes on start), never `G53`
(even if `park_position` is set), and peck drilling expanded into a `G0`/`G1` loop
instead of `G83`/`G80` (the EPL-4F `G83` takes the peck depth in `I`, not `Q`, which is
why the canned cycle is not used at all). Operator consequences:

* **Set the spindle speed at the controller** — the official command list has no `S`
  word. (If a given box does accept `S`, override `spindle_on: "S{rpm} M3"` in
  `machine.gcode`.)
* **Spin-up is gated on START, not on a dwell** — the EPL-4F has no `G4`, so where a
  dwell would be emitted after spindle-on (program header, after each pause restart,
  tube program headers), the profile instead emits
  `M0  ; Wait for spindle to reach speed, then press START`. The operator sets the
  speed at the controller, presses START, and presses START again once the spindle is
  at speed — after an operator pause this means **pressing START twice** (once to
  resume, once for the spin-up gate). If `program_pause` is explicitly set to null, no
  gate is emitted either (and no error is raised for pause-free programs).
* **Units**: PenguinCAM output is inches (`G20`) by default. Set controller parameter
  **#115 to "in"** (per Omio's FAQ). EPL boxes purchased **before March 2021 do not
  support inch**. For those, add `output_units: mm` under the machine's `gcode:` block to
  get metric `G21` programs (see `output_units` above). Leave #115 on mm. The profile
  default stays `inch`, so existing EPL-4F configs are unchanged.

Hardware/workflow notes (official pages: https://www.omiocnc.com/tech-epl-offline.html
and the X8-2200EPL product page): the EPL-4F is a standalone offline controller (ARM9 +
FPGA, 4.3" display, MPG handwheel port, 0-10V analog spindle output, multiple
coordinate systems, FANUC-compatible G-code subset). It does not connect to a PC:
download the `.nc` file from PenguinCAM, copy it to a USB drive, and load it on the
controller (accepted file types include `.nc`, `.ncc`, `.tap`, `.txt`, so the `.nc`
download works as-is). The 0-10V spindle port is why the speed is set at the controller.

**Do not run `PenguinCAM_Mach_LinuxCNC_SelfTest.nc` on an EPL-4F.** It is not a
generic test: it is written for Mach3/Mach4/LinuxCNC routers whose Z homes to the top
(`G91.1`, `(MSG,...)` prompts, a combined modal line, `G53`/`G28` retracts), so it is
also wrong for Fanuc-style, Haas, Carbide Motion and GRBL controllers. It is
hand-written, not generated, so it never passes through the dialect or the allowlist. It
hardcodes inches (`G20`) and uses eight words outside the EPL-4F `allowed_words`: `G94`,
`G91.1`, `G40`, `G49`, `G53`, `G28`, `G4`, `M30`, including machine-coordinate (`G53`)
and reference (`G28`) moves. To check out an EPL-4F, generate a program from a test part
with the EPL-4F profile instead, and dry-run it above the stock first.

A program that *needs* an operator pause (e.g. `pause_before_perimeter`, or the tube-flip
pause in tube operations) cannot be generated for a controller with `program_pause: null`:
generation raises a clear error telling the operator to disable the pause option or
configure a pause code, instead of silently emitting a program that runs unattended.
