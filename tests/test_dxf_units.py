"""DXF drawing units ($INSUNITS) are honored on every load path.

Regression: an uploaded mm DXF used to be read as inches, so a 150 mm plate became a
150" plate. That only failed the machine-size check by luck - a mm part under ~24 mm
would have produced G-code 25.4x too large with no error at all. These tests pin the
conversion for every common length unit, not just mm and inch.
"""
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ezdxf

from dxf_geometry import DxfUnitsError, normalize_doc_units, read_dxf
from frc_cam_postprocessor import FRCPostProcessor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# $INSUNITS code -> how many of that unit make one inch.
PER_INCH = {
    1: 1.0,          # in
    2: 1 / 12.0,     # ft
    4: 25.4,         # mm
    5: 2.54,         # cm
    6: 0.0254,       # m
    9: 1000.0,       # mil
    10: 1 / 36.0,    # yd
    14: 0.254,       # dm
    13: 25400.0,     # um
    8: 1e6,          # microinch
}

# The reference part, in inches: a 4" x 2" plate with a 0.5" hole and a rounded-corner
# pocket built from LINE + ARC entities (exercises the stitching path, not just
# polylines and circles).
PLATE_W, PLATE_H, HOLE_D = 4.0, 2.0, 0.5


def _part_doc(code):
    """Build the reference part drawn in the unit with $INSUNITS `code`."""
    k = PER_INCH.get(code, 1.0)   # unitless (0) draws the inch values as-is
    doc = ezdxf.new('R2010', units=code)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (PLATE_W * k, 0), (PLATE_W * k, PLATE_H * k), (0, PLATE_H * k)],
                       close=True)
    msp.add_circle((1.0 * k, 1.0 * k), HOLE_D / 2 * k)
    # Pocket: 1" x 1" square with 0.125" corner radii, at (2.5, 0.5).
    x0, y0, s, r = 2.5 * k, 0.5 * k, 1.0 * k, 0.125 * k
    msp.add_line((x0 + r, y0), (x0 + s - r, y0))
    msp.add_arc((x0 + s - r, y0 + r), r, 270, 360)
    msp.add_line((x0 + s, y0 + r), (x0 + s, y0 + s - r))
    msp.add_arc((x0 + s - r, y0 + s - r), r, 0, 90)
    msp.add_line((x0 + s - r, y0 + s), (x0 + r, y0 + s))
    msp.add_arc((x0 + r, y0 + s - r), r, 90, 180)
    msp.add_line((x0, y0 + s - r), (x0, y0 + r))
    msp.add_arc((x0 + r, y0 + r), r, 180, 270)
    return doc


def _save(doc):
    fd, path = tempfile.mkstemp(suffix='.dxf')
    os.close(fd)
    doc.saveas(path)
    return path


def _load(path, units='inch'):
    pp = FRCPostProcessor(material_thickness=0.25, tool_diameter=0.125, units=units)
    pp.load_dxf(path)
    pp.transform_coordinates('bottom-left', 0, enforce_bounds=False)
    pp.identify_perimeter_and_pockets()
    pp.classify_holes()
    return pp


class TestUnitConversion(unittest.TestCase):

    def _assert_reference_part(self, pp, scale=1.0, places=4):
        minx, miny, maxx, maxy = pp.bounding_box()
        self.assertAlmostEqual(maxx - minx, PLATE_W * scale, places=places)
        self.assertAlmostEqual(maxy - miny, PLATE_H * scale, places=places)
        self.assertEqual(len(pp.holes), 1)
        self.assertAlmostEqual(pp.holes[0]['diameter'], HOLE_D * scale, places=places)
        self.assertEqual(len(pp.pockets), 1)
        pxs = [p[0] for p in pp.pockets[0]]
        self.assertAlmostEqual(max(pxs) - min(pxs), 1.0 * scale, places=2)

    def test_every_length_unit_converts_to_inches(self):
        for code in PER_INCH:
            with self.subTest(insunits=code):
                path = _save(_part_doc(code))
                try:
                    pp = _load(path)
                    self._assert_reference_part(pp)
                    self.assertEqual(pp.source_units.code, code)
                    self.assertEqual(pp.source_units.converted, code != 1)
                    self.assertFalse(pp.source_units.assumed)
                finally:
                    os.remove(path)

    def test_small_mm_part_is_not_silently_oversized(self):
        """The dangerous case: a 20 mm part fits the bed even when misread as 20"."""
        doc = ezdxf.new('R2010', units=4)
        doc.modelspace().add_lwpolyline([(0, 0), (20, 0), (20, 10), (0, 10)], close=True)
        path = _save(doc)
        try:
            minx, _, maxx, _ = _load(path).bounding_box()
            self.assertAlmostEqual(maxx - minx, 20 / 25.4, places=5)
        finally:
            os.remove(path)

    def test_unitless_is_assumed_to_match_postprocessor(self):
        path = _save(_part_doc(0))
        try:
            pp = _load(path)
            self._assert_reference_part(pp)
            self.assertTrue(pp.source_units.assumed)
            self.assertFalse(pp.source_units.converted)
        finally:
            os.remove(path)

    def test_mm_postprocessor_converts_into_mm(self):
        """Target is the post-processor's unit: inch file -> mm pp scales by 25.4, and a
        mm file -> mm pp (the Fusion golden test path) is untouched."""
        for code, scale in ((1, 25.4), (4, 25.4)):
            with self.subTest(insunits=code):
                path = _save(_part_doc(code))
                try:
                    pp = _load(path, units='mm')
                    self._assert_reference_part(pp, scale=scale, places=2)
                    self.assertEqual(pp.source_units.converted, code != 4)
                finally:
                    os.remove(path)

    def test_unsupported_unit_fails_loudly(self):
        doc = _part_doc(1)
        doc.header['$INSUNITS'] = 21   # US survey feet: not convertible here
        path = _save(doc)
        try:
            with self.assertRaises(DxfUnitsError):
                _load(path)
        finally:
            os.remove(path)

    def test_normalize_is_idempotent(self):
        doc = _part_doc(4)
        first = normalize_doc_units(doc, 'inch')
        second = normalize_doc_units(doc, 'inch')
        self.assertTrue(first.converted)
        self.assertFalse(second.converted)   # header now says inches; no double scaling
        circle = next(iter(doc.modelspace().query('CIRCLE')))
        self.assertAlmostEqual(circle.dxf.radius, HOLE_D / 2, places=9)

    def test_real_onshape_mm_export(self):
        """test_part.dxf is a real Onshape export in mm; read in inches it must come out
        exactly 1/25.4 the size of its raw mm extents."""
        path = os.path.join(ROOT, 'test_part.dxf')
        raw = _load(path, units='mm').bounding_box()
        inch = _load(path, units='inch').bounding_box()
        for r, i in zip(raw, inch):
            self.assertAlmostEqual(i, r / 25.4, places=4)

    def test_onshape_inch_export_unchanged(self):
        path = os.path.join(ROOT, 'sample_part.dxf')
        pp = _load(path)
        self.assertEqual(pp.source_units.name, 'in')
        self.assertFalse(pp.source_units.converted)


class TestReadDxfHelper(unittest.TestCase):

    def test_returns_doc_and_info(self):
        path = _save(_part_doc(5))
        try:
            doc, info = read_dxf(path, 'inch')
            self.assertEqual(info.name, 'cm')
            self.assertAlmostEqual(info.factor, 1 / 2.54, places=9)
            self.assertEqual(doc.header['$INSUNITS'], 1)
        finally:
            os.remove(path)


class TestRoutesHonorUnits(unittest.TestCase):

    def setUp(self):
        from frc_cam_gui_app import app
        app.config['TESTING'] = True
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess['app_verified'] = True

    def _bytes(self, code):
        path = _save(_part_doc(code))
        try:
            with open(path, 'rb') as fh:
                return fh.read()
        finally:
            os.remove(path)

    def test_part_outline_reports_inches_and_source_unit(self):
        resp = self.client.post('/part-outline', data={
            'file': (io.BytesIO(self._bytes(4)), 'plate.dxf')},
            content_type='multipart/form-data')
        self.assertEqual(resp.status_code, 200, resp.get_json())
        j = resp.get_json()
        self.assertAlmostEqual(j['width'], PLATE_W, places=3)
        self.assertAlmostEqual(j['height'], PLATE_H, places=3)
        self.assertEqual(j['source_units'], 'mm')
        self.assertTrue(j['units_converted'])
        self.assertFalse(j['units_assumed'])

    def test_part_outline_unsupported_unit_is_400(self):
        doc = _part_doc(1)
        doc.header['$INSUNITS'] = 21
        path = _save(doc)
        try:
            with open(path, 'rb') as fh:
                data = fh.read()
        finally:
            os.remove(path)
        resp = self.client.post('/part-outline', data={
            'file': (io.BytesIO(data), 'plate.dxf')}, content_type='multipart/form-data')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('INSUNITS', resp.get_json()['error'])

    def test_tube_dims_honor_units(self):
        from frc_cam_gui_app import _detect_tube_dims
        path = _save(_part_doc(4))
        try:
            w, l = _detect_tube_dims(path, 0)
            self.assertAlmostEqual(w, PLATE_W, places=3)
            self.assertAlmostEqual(l, PLATE_H, places=3)
        finally:
            os.remove(path)


class TestOnshapeMergeHeader(unittest.TestCase):

    def test_merged_25d_dxf_declares_inches(self):
        """The 2.5D merge builds a fresh doc; ezdxf defaults that to meters, which the
        (now unit-aware) loader would scale 39.37x. It must declare inches."""
        from onshape_integration import OnshapeClient
        client = OnshapeClient.__new__(OnshapeClient)   # merge needs no API state
        path = _save(_part_doc(1))
        try:
            with open(path, 'rb') as fh:
                src = fh.read()
        finally:
            os.remove(path)
        merged = client.merge_dxfs_with_layers({0.0: src})
        out = tempfile.mkstemp(suffix='.dxf')
        os.close(out[0])
        try:
            with open(out[1], 'wb') as fh:
                fh.write(merged)
            doc = ezdxf.readfile(out[1])
            self.assertEqual(doc.header['$INSUNITS'], 1)
        finally:
            os.remove(out[1])


if __name__ == '__main__':
    unittest.main()
