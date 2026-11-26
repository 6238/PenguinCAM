"""Metric (G21) program output: machine.gcode.output_units: mm.

Omio EPL-4F boxes bought before March 2021 cannot run inch programs. PenguinCAM keeps
its inch internals and converts the finished program at the exit (finalize_gcode ->
convert_program_to_mm). These tests pin:
  * the converter itself (which words scale, which never do, comments untouched),
  * that it refuses programs it cannot convert safely,
  * the dialect setting (default stays inch; overrides parsed forgivingly),
  * line-for-line equivalence of inch vs. mm output for EVERY program shape (flat,
    multi-part job, tube pattern, tube facing) on both the default and EPL-4F dialects,
  * that inch output is byte-identical to before.
"""
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ezdxf

from frc_cam_postprocessor import FRCPostProcessor, assemble_job_gcode
from gcode_hygiene import (GCodeUnitsError, METRIC_UNITS_HEADER, _split_code_and_comments,
                           convert_program_to_mm, finalize_gcode)
from gcode_sim import parse_header_metadata
from team_config import TeamConfig

LENGTH = set('XYZIJKRQ')
FEED = {'F'}
WORD = re.compile(r'[A-Za-z]\s*[-+]?(?:\d+\.?\d*|\.\d+)')
TS = '2026-11-26 12:00:00'


def _cfg(controller=None, output_units=None, **machine):
    m = dict(machine)
    if controller:
        m['controller'] = controller
    if output_units is not None:
        m['gcode'] = {'output_units': output_units}
    entry = {'name': 'M'}
    if m:
        entry['machine'] = m
    return TeamConfig({'version': 2, 'default_machine': 'm', 'machines': {'m': entry}})


def _part_path():
    """4" x 3" plate, a 0.75" hole (helical/arcs), a 0.25" hole (drill) and a pocket."""
    doc = ezdxf.new('R2010', units=1)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4, 0), (4, 3), (0, 3)], close=True)
    msp.add_circle((1.0, 1.5), 0.375)
    msp.add_circle((3.2, 0.6), 0.125)
    msp.add_lwpolyline([(2.2, 1.2), (3.4, 1.2), (3.4, 2.4), (2.2, 2.4)], close=True)
    fd, path = tempfile.mkstemp(suffix='.dxf')
    os.close(fd)
    doc.saveas(path)
    return path


def _pp(cfg, material='plywood'):
    pp = FRCPostProcessor(0.25, 0.157, config=cfg)
    pp.apply_material_preset(material)
    return pp


def _prepared(cfg, rotation=0):
    path = _part_path()
    try:
        pp = _pp(cfg)
        pp.load_dxf(path)
        pp.transform_coordinates('bottom-left', rotation)
        pp.identify_perimeter_and_pockets()
        pp.classify_holes()
        return pp
    finally:
        os.remove(path)


# ---- program builders: (cfg) -> gcode text, one per program shape ----------------

def flat(cfg):
    r = _prepared(cfg).generate_gcode(suggested_filename='p', timestamp=TS)
    assert r.success, r.errors
    return r.gcode


def job(cfg):
    parts = []
    for name, x in (('A', 0.0), ('B', 4.5)):
        phases = _prepared(cfg).generate_part_phases()
        parts.append({'name': name, 'place_x': x, 'place_y': 0.0, 'rotation': 0,
                      'interior': phases['interior'], 'perimeter': phases['perimeter'],
                      'tab_removal': phases['tab_removal']})
    r = assemble_job_gcode(parts, header_pp=_pp(cfg), timestamp=TS)
    assert r.success, r.errors
    return r.gcode


def tube(cfg):
    pp = _prepared(cfg)
    pp.tube_height = 1.0
    r = pp.generate_tube_pattern_gcode(tube_height=1.0, square_end=True, cut_to_length=True,
                                       tube_width=3.0, tube_length=4.0,
                                       suggested_filename='t', timestamp=TS)
    assert r.success, r.errors
    return r.gcode


def tube_facing(cfg):
    r = _pp(cfg, 'aluminum').generate_tube_facing_gcode(tube_size='1x1', suggested_filename='f',
                                                        timestamp=TS)
    assert r.success, r.errors
    return r.gcode


SHAPES = {'flat': flat, 'job': job, 'tube': tube, 'tube_facing': tube_facing}
CONTROLLERS = {'default': None, 'epl4f': 'Omio EPL-4F'}


def _words(line):
    code = ''.join(t for is_code, t in _split_code_and_comments(line) if is_code)
    out = []
    for m in WORD.finditer(code):
        tok = m.group(0)
        out.append((tok[0].upper(), float(tok[1:].strip())))
    return out


def _comments(line):
    return [t for is_code, t in _split_code_and_comments(line) if not is_code]


class TestConverter(unittest.TestCase):

    def conv(self, *lines):
        return convert_program_to_mm(['G20  ; Inches'] + list(lines))[1:]

    def test_units_line(self):
        self.assertEqual(['G21  ; Millimeters'], convert_program_to_mm(['G20  ; Inches']))

    def test_lengths_and_feed_scale(self):
        self.assertEqual(['G1 X25.400 Y-12.700 Z-6.350 F1905.0'],
                         self.conv('G1 X1.0 Y-0.5 Z-0.25 F75.0'))

    def test_arc_centers_retract_and_peck_scale(self):
        self.assertEqual(['G2 X2.540 Y0.000 I1.270 J-1.270 K0.000'],
                         self.conv('G2 X0.1 Y0 I0.05 J-0.05 K0'))
        self.assertEqual(['G83 X25.400 Y25.400 Z-6.350 R2.540 Q1.270 F508.0'],
                         self.conv('G83 X1 Y1 Z-0.25 R0.1 Q0.05 F20'))

    def test_unitless_words_untouched(self):
        for line in ('G4 P2', 'G82 X1 Y1 Z-0.25 R0.1 P0.5', 'S18000 M3', 'T1 M6',
                     'G91.1  ; Arc centers incremental', 'M0', 'G17', 'G90', 'G54', 'M30'):
            out = self.conv(line)[0]
            for (la, va), (lb, vb) in zip(_words(line), _words(out)):
                self.assertEqual(la, lb, line)
                if la not in LENGTH | FEED:
                    self.assertEqual(va, vb, f'{la} must not scale: {line} -> {out}')

    def test_comments_untouched(self):
        self.assertEqual(['(Tool: 0.157" end mill, X1 Y2 F75)'],
                         self.conv('(Tool: 0.157" end mill, X1 Y2 F75)'))
        self.assertEqual(['G0 X25.400  ; move to X1 at F75'], self.conv('G0 X1  ; move to X1 at F75'))
        self.assertEqual(['G1 Z-6.350 (plunge to Z-0.25) F762.0'],
                         self.conv('G1 Z-0.25 (plunge to Z-0.25) F30'))

    def test_units_header_rewritten(self):
        out = convert_program_to_mm(['(Units: Inches - G20)', 'G20  ; Inches'])
        self.assertEqual(METRIC_UNITS_HEADER, out[0])
        self.assertEqual('mm', parse_header_metadata('\n'.join(out))['units'])

    def test_no_negative_zero(self):
        self.assertEqual(['G1 X0.000'], self.conv('G1 X-0.00001'))

    def test_line_count_preserved(self):
        prog = ['(a)', 'G20', '', 'G0 X1', '; c']
        self.assertEqual(len(prog), len(convert_program_to_mm(prog)))

    def test_refuses_unsafe_programs(self):
        with self.assertRaises(GCodeUnitsError):
            convert_program_to_mm(['G0 X1'])                     # no G20 at all
        with self.assertRaises(GCodeUnitsError):
            convert_program_to_mm(['G21', 'G0 X1'])              # already metric
        with self.assertRaises(GCodeUnitsError):
            convert_program_to_mm(['G0 X1', 'G20'])              # motion before G20
        with self.assertRaises(GCodeUnitsError):
            convert_program_to_mm(['G20', 'G21'])                # mixed

    def test_finalize_default_is_untouched(self):
        prog = ['G20  ; Inches', 'G1 X1 F75']
        self.assertEqual('\n'.join(prog), finalize_gcode(prog))
        self.assertEqual('\n'.join(prog), finalize_gcode(prog, output_units='inch'))
        with self.assertRaises(ValueError):
            finalize_gcode(prog, output_units='cm')


class TestDialectSetting(unittest.TestCase):

    def test_defaults_stay_inch(self):
        self.assertEqual('inch', TeamConfig().gcode_dialect['output_units'])
        self.assertEqual('inch', _cfg('Omio EPL-4F').gcode_dialect['output_units'])

    def test_override_spellings(self):
        for v in ('mm', 'MM', ' metric ', 'millimeters', 'G21'):
            self.assertEqual('mm', _cfg('Omio EPL-4F', v).gcode_dialect['output_units'], v)
        for v in ('inch', 'in', 'imperial', 'G20'):
            self.assertEqual('inch', _cfg('Omio EPL-4F', v).gcode_dialect['output_units'], v)

    def test_bad_values_keep_inch(self):
        for v in ('cm', 'meters', 5, True, None, ''):
            self.assertEqual('inch', _cfg(None, v).gcode_dialect['output_units'], repr(v))

    def test_cli_mm_postprocessor_is_not_double_converted(self):
        pp = FRCPostProcessor(6.35, 4.0, units='mm', config=_cfg(None, 'mm'))
        self.assertIsNone(pp._output_units())


class TestEveryProgramShape(unittest.TestCase):
    """Inch vs. mm output, line for line, for every program shape and dialect."""

    def _assert_equivalent(self, inch, mm, label):
        a, b = inch.splitlines(), mm.splitlines()
        self.assertEqual(len(a), len(b), f'{label}: line count changed')
        saw_g21 = False
        for n, (la, lb) in enumerate(zip(a, b), 1):
            wa, wb = _words(la), _words(lb)
            self.assertEqual([w[0] for w in wa], [w[0] for w in wb], f'{label} line {n}')
            for (letter, va), (_, vb) in zip(wa, wb):
                if letter in LENGTH:
                    self.assertAlmostEqual(vb, va * 25.4, delta=0.0006,
                                           msg=f'{label} line {n}: {la!r} -> {lb!r}')
                elif letter in FEED:
                    self.assertAlmostEqual(vb, va * 25.4, delta=0.06,
                                           msg=f'{label} line {n}: {la!r} -> {lb!r}')
                elif letter == 'G' and va == 20:
                    self.assertEqual(21, vb); saw_g21 = True
                else:
                    self.assertEqual(va, vb, f'{label} line {n}: {letter} changed')
            if la.strip().startswith('(Units:'):
                self.assertEqual(METRIC_UNITS_HEADER, lb.strip(), label)
            elif not any(w == ('G', 20.0) for w in wa):
                self.assertEqual(_comments(la), _comments(lb), f'{label} line {n}: comment changed')
        self.assertTrue(saw_g21, f'{label}: no G21')
        self.assertFalse(any(w == ('G', 20.0) for l in b for w in _words(l)), f'{label}: G20 left')

    def test_all_shapes_all_controllers(self):
        for cname, controller in CONTROLLERS.items():
            for sname, build in SHAPES.items():
                with self.subTest(controller=cname, shape=sname):
                    inch = build(_cfg(controller))
                    mm = build(_cfg(controller, 'mm'))
                    self.assertNotEqual(inch, mm)
                    self._assert_equivalent(inch, mm, f'{cname}/{sname}')

    def test_inch_output_byte_identical(self):
        """Explicit output_units: inch == no setting (the historical output)."""
        for cname, controller in CONTROLLERS.items():
            for sname, build in SHAPES.items():
                with self.subTest(controller=cname, shape=sname):
                    self.assertEqual(build(_cfg(controller)), build(_cfg(controller, 'inch')))

    def test_epl4f_mm_passes_its_allowed_words(self):
        # Generation would raise GCodeWordError otherwise; also check G21 is the unit word.
        g = flat(_cfg('Omio EPL-4F', 'mm'))
        self.assertIn('G21  ; Millimeters', g)
        self.assertNotIn('G20', ''.join(t for l in g.splitlines()
                                        for c, t in _split_code_and_comments(l) if c))


if __name__ == '__main__':
    unittest.main()
