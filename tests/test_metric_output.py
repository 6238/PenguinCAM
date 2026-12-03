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
        # Any scaled word before G20 is in undefined units - arc centers and feed too,
        # not just X/Y/Z (found in review).
        for early in ('G2 I1 J0', 'G1 F75', 'G83 R0.1 Q0.05'):
            with self.subTest(early=early), self.assertRaises(GCodeUnitsError):
                convert_program_to_mm([early, 'G20'])
        # Unitless words before G20 are fine (modal setup, spindle).
        self.assertEqual(['G17', 'S18000 M3', 'G21'],
                         convert_program_to_mm(['G17', 'S18000 M3', 'G20']))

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


class TestNamesInComments(unittest.TestCase):
    """User text in comments: parens used to become [brackets], which the G-code rules
    forbid (strict mode rejected the program; production silently stripped them)."""

    def test_comment_safe(self):
        from frc_cam_postprocessor import comment_safe
        self.assertEqual('Omio X8, 2200', comment_safe('Omio X8 (2200)'))
        self.assertEqual('bracket, v2, final', comment_safe('bracket (v2) (final)'))
        self.assertEqual('a b', comment_safe('a [b]'))
        self.assertEqual('Generic CNC Router', comment_safe('Generic CNC Router'))

    def test_parenthesized_names_generate_in_strict_mode(self):
        cfg = TeamConfig({'version': 2, 'default_machine': 'm', 'machines': {'m': {
            'name': 'M', 'machine': {'name': 'Omio X8 (2200)', 'controller': 'Mach4 (Hobby)'}}}})
        g = flat(cfg)   # strict mode (tests/__init__.py) raises on any bad comment
        self.assertIn('(Machine: Omio X8, 2200)', g)
        self.assertIn('(Controller: Mach4, Hobby)', g)
        parts = []
        for name in ('bracket (v2)', 'plate [rev B]'):
            phases = _prepared(cfg).generate_part_phases()
            parts.append({'name': name, 'place_x': 0.0 if not parts else 4.5, 'place_y': 0.0,
                          'rotation': 0, 'interior': phases['interior'],
                          'perimeter': phases['perimeter'], 'tab_removal': phases['tab_removal']})
        job_g = assemble_job_gcode(parts, header_pp=_pp(cfg), timestamp=TS).gcode
        self.assertIn('PART 1: bracket, v2 @', job_g)
        self.assertIn('PART 2: plate rev B @', job_g)


class TestSimulatorOnConvertedPrograms(unittest.TestCase):
    """gcode_sim reads tool/material sizes from comments, which stay in inches in a
    converted program while the coordinates are mm (found in review)."""

    def test_header_sizes_follow_the_coordinates(self):
        inch_meta = parse_header_metadata(flat(_cfg('Omio EPL-4F')))
        mm_meta = parse_header_metadata(flat(_cfg('Omio EPL-4F', 'mm')))
        self.assertEqual('inch', inch_meta['units'])
        self.assertEqual('mm', mm_meta['units'])
        for key in ('tool_diameter', 'material_thickness', 'material_top'):
            self.assertIn(key, inch_meta)
            self.assertAlmostEqual(mm_meta[key], inch_meta[key] * 25.4, places=6, msg=key)

    def test_simulated_removal_matches(self):
        """Same part simulated from the inch and mm programs removes the same material."""
        from gcode_sim import simulate
        hi = simulate(flat(_cfg('Omio EPL-4F')), res=0.02)
        hm = simulate(flat(_cfg('Omio EPL-4F', 'mm')), res=0.02 * 25.4)
        cut_i = (hi.z < hi.material_top - 1e-6).sum()
        cut_m = (hm.z < hm.material_top - 1e-6).sum()
        self.assertGreater(cut_i, 0)
        self.assertAlmostEqual(cut_m / cut_i, 1.0, delta=0.03)


class TestFeedRateUnits(unittest.TestCase):
    """Config feed rates may carry units, so a metric shop can write mm/min. A bare
    number stays IPM (backward compatible)."""

    def test_parse_rate(self):
        from team_config import parse_rate
        cases = {75: 75.0, 75.5: 75.5, '75': 75.0, '75ipm': 75.0, '75 in/min': 75.0,
                 '1500mm/min': 1500 / 25.4, '1500 mm / min': 1500 / 25.4,
                 '25 mm/s': 25 * 60 / 25.4, '2 m/min': 2 / 0.0254, '1 ips': 60.0,
                 '10 ft/min': 120.0}
        for raw, ipm in cases.items():
            self.assertAlmostEqual(parse_rate(raw), ipm, places=9, msg=repr(raw))
        for bad in ('fast', '5 furlongs/min', '-5', 0, '0mm/min', None, True, ''):
            self.assertIsNone(parse_rate(bad), repr(bad))

    def test_teamconfig_normalizes_rate_strings(self):
        cfg = TeamConfig({'version': 2, 'default_machine': 'm', 'machines': {'m': {
            'name': 'M', 'materials': {'plywood': {'feed_rate': '1500mm/min'}}}}})
        self.assertAlmostEqual(cfg.get_material_preset('plywood')['feed_rate'], 1500 / 25.4)

    def test_validation(self):
        from config_validation import ConfigValidationError, validate_and_sanitize_config
        def yml(v):
            return ('version: 2\ndefault_machine: m\nmachines:\n  m:\n    name: M\n'
                    f'    materials:\n      plywood:\n        feed_rate: "{v}"\n')
        data, _ = validate_and_sanitize_config(yml('1500mm/min'))
        self.assertAlmostEqual(TeamConfig(data).get_material_preset('plywood')['feed_rate'],
                               1500 / 25.4)
        for bad in ('fast', '999999mm/min'):   # unparseable / beyond the IPM range check
            with self.subTest(bad=bad), self.assertRaises(ConfigValidationError):
                validate_and_sanitize_config(yml(bad))
        data, warnings = validate_and_sanitize_config(yml('fast'), strict=False)
        self.assertNotIn('feed_rate', data['machines']['m']['materials']['plywood'])
        self.assertTrue(any('feed rate' in w for w in warnings))


class TestGenericMetricMachine(unittest.TestCase):
    """Nothing about metric output is EPL-specific: any controller, any machine."""

    METRIC_SHOP = {'version': 2, 'default_machine': 'cnc', 'machines': {'cnc': {
        'name': 'Metric router',
        'machine': {'controller': 'Generic Metric DSP',          # no matching profile
                    'dimensions': {'x_max': '1200mm', 'y_max': '600mm', 'z_max': '100mm'},
                    'gcode': {'output_units': 'mm'}},
        'materials': {'plywood': {'feed_rate': '1500mm/min', 'ramp_feed_rate': '1000mm/min',
                                  'plunge_rate': '500mm/min', 'traverse_rate': '5000mm/min',
                                  'approach_rate': '1000mm/min'}}}}}

    def test_metric_shop_end_to_end(self):
        """mm DXF + all-metric config -> mm program, at exactly the configured feeds."""
        cfg = TeamConfig(self.METRIC_SHOP)
        self.assertAlmostEqual(cfg.machine_x_max, 1200 / 25.4)
        doc = ezdxf.new('R2010', units=4)                        # part drawn in mm
        doc.modelspace().add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
        fd, path = tempfile.mkstemp(suffix='.dxf'); os.close(fd); doc.saveas(path)
        try:
            pp = FRCPostProcessor(6 / 25.4, 6 / 25.4, config=cfg)   # 6 mm stock, 6 mm tool
            pp.apply_material_preset('plywood')
            pp.load_dxf(path)
            pp.transform_coordinates('bottom-left', 0)
            pp.identify_perimeter_and_pockets()
            pp.classify_holes()
            g = pp.generate_gcode(suggested_filename='p', timestamp=TS).gcode
        finally:
            os.remove(path)
        self.assertIn('G21  ; Millimeters', g)
        words = [w for line in g.splitlines() for w in _words(line)]
        feeds = {v for letter, v in words if letter == 'F'}
        self.assertIn(1500.0, feeds, sorted(feeds))      # cutting feed round-trips exactly
        self.assertIn(1000.0, feeds, sorted(feeds))      # ramp feed (and approach) too
        self.assertIn(5000.0, feeds, sorted(feeds))      # traverse_rate is honored
        self.assertNotIn(5080.0, feeds, sorted(feeds))   # not the old hard-coded 200 IPM
        xs =[v for letter, v in words if letter == 'X']
        # 100 mm part, outside profile with a 6 mm tool: path spans 103 mm in X.
        self.assertAlmostEqual(max(xs) - min(xs), 106.0, delta=0.2)

    def test_profile_can_ship_metric_default(self):
        from team_config import CONTROLLER_PROFILES
        CONTROLLER_PROFILES['test metric controller'] = {'output_units': 'mm'}
        try:
            self.assertEqual('mm', _cfg('Test Metric Controller').gcode_dialect['output_units'])
            self.assertIn('G21  ; Millimeters', flat(_cfg('Test Metric Controller')))
            # A machine can still override the profile back to inch.
            self.assertEqual('inch',
                             _cfg('Test Metric Controller', 'inch').gcode_dialect['output_units'])
        finally:
            del CONTROLLER_PROFILES['test metric controller']

    def test_controller_without_g21_fails_loudly(self):
        from gcode_hygiene import GCodeWordError
        cfg = TeamConfig({'version': 2, 'default_machine': 'm', 'machines': {'m': {
            'name': 'M', 'machine': {'gcode': {
                'output_units': 'mm',
                'allowed_words': 'G0 G1 G2 G3 G4 G17 G20 G40 G49 G54 G90 G91.1 G94 M0 M3 M5 M30 S T'}}}}})
        with self.assertRaises(GCodeWordError) as cm:
            flat(cfg)
        self.assertIn('G21', str(cm.exception))


class TestNonCuttingRatesFromConfig(unittest.TestCase):
    """traverse_rate / approach_rate come from the material preset, not hard-coded."""

    @staticmethod
    def _feeds(cfg, material):
        doc = ezdxf.new('R2010', units=1)
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (6, 0), (6, 4), (0, 4)], close=True)
        msp.add_lwpolyline([(2, 1), (4, 1), (4, 3), (2, 3)], close=True)   # pocket
        fd, path = tempfile.mkstemp(suffix='.dxf'); os.close(fd); doc.saveas(path)
        try:
            pp = FRCPostProcessor(0.25, 0.157, config=cfg)
            pp.apply_material_preset(material)
            pp.load_dxf(path)
            pp.transform_coordinates('bottom-left', 0)
            pp.identify_perimeter_and_pockets()
            pp.classify_holes()
            g = pp.generate_gcode(suggested_filename='p', timestamp=TS).gcode
        finally:
            os.remove(path)
        return pp, {v for line in g.splitlines() for letter, v in _words(line) if letter == 'F'}

    def _cfg(self, materials):
        return TeamConfig({'version': 2, 'default_machine': 'm', 'machines': {'m': {
            'name': 'M', 'materials': materials}}})

    def test_builtin_presets(self):
        cfg = self._cfg({})
        for material, approach in (('plywood', 50.0), ('polycarbonate', 50.0),
                                   ('aluminum', 35.0)):
            with self.subTest(material=material):
                pp, feeds = self._feeds(cfg, material)
                self.assertEqual((pp.traverse_rate, pp.approach_rate), (200.0, approach))
                self.assertIn(approach, feeds, sorted(feeds))
        _, feeds = self._feeds(cfg, 'aluminum')
        self.assertNotIn(50.0, feeds, sorted(feeds))     # old hard-coded approach is gone

    def test_custom_rates_reach_gcode(self):
        cfg = self._cfg({'plywood': {'traverse_rate': 150.0, 'approach_rate': 40.0}})
        pp, feeds = self._feeds(cfg, 'plywood')
        self.assertEqual((pp.traverse_rate, pp.approach_rate), (150.0, 40.0))
        self.assertIn(150.0, feeds, sorted(feeds))
        self.assertIn(40.0, feeds, sorted(feeds))
        self.assertNotIn(200.0, feeds, sorted(feeds))

    def test_mm_internal_units_scale(self):
        cfg = self._cfg({'plywood': {'traverse_rate': 150.0, 'approach_rate': 40.0}})
        pp = FRCPostProcessor(6.35, 4.0, units='mm', config=cfg)
        pp.apply_material_preset('plywood')
        self.assertAlmostEqual(pp.traverse_rate, 150.0 * 25.4)
        self.assertAlmostEqual(pp.approach_rate, 40.0 * 25.4)

    def test_preset_missing_keys_keeps_defaults(self):
        """A preset dict without the keys (older custom material) must not crash."""
        pp = FRCPostProcessor(0.25, 0.157, config=self._cfg({}))
        preset = dict(pp.config.get_material_preset('plywood'))
        preset.pop('traverse_rate'); preset.pop('approach_rate')
        pp.config.get_material_preset = lambda *a, **k: preset
        pp.apply_material_preset('plywood')
        self.assertEqual((pp.traverse_rate, pp.approach_rate), (200.0, 50.0))


class TestUnreadableUnitsHeader(unittest.TestCase):

    def test_unreadable_insunits_is_refused_not_assumed(self):
        from dxf_geometry import DxfUnitsError, normalize_doc_units

        class FakeDoc:   # ezdxf itself won't store a non-integer $INSUNITS
            header = {'$INSUNITS': 'banana'}
            def modelspace(self): return []

        with self.assertRaises(DxfUnitsError):
            normalize_doc_units(FakeDoc(), 'inch')


if __name__ == '__main__':
    unittest.main()
