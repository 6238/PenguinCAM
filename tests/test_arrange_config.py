"""The Layout step's "Arrange automatically" spacing in the team config: a machine's
optional `machining: arrange:` `part_spacing` and `edge_margin` (TeamConfig.arrange_settings,
handed to the page as CFG.machines[id].arrange). Unset means None: the browser then uses
3x the tool diameter."""

import unittest

from config_validation import validate_and_sanitize_config
from team_config import TeamConfig

CONFIG = """
version: 2
team: {number: 1234, name: "Test"}
default_machine: router
machines:
  router:
    name: "Router"
    machining:
      arrange:
        part_spacing: 12mm
        edge_margin: 0.25
  laser:
    name: "Laser"
  odd:
    name: "Odd"
    machining:
      arrange:
        part_spacing: -1
"""


class TestArrangeConfig(unittest.TestCase):

    def setUp(self):
        data, _ = validate_and_sanitize_config(CONFIG)
        self.cfg = TeamConfig(data)

    def test_values_in_inches(self):
        got = self.cfg.arrange_settings('router')
        self.assertAlmostEqual(got['part_spacing'], 12 / 25.4)
        self.assertAlmostEqual(got['edge_margin'], 0.25)

    def test_unset_is_none(self):
        self.assertEqual(self.cfg.arrange_settings('laser'), {'part_spacing': None, 'edge_margin': None})
        self.assertEqual(TeamConfig({}).arrange_settings(), {'part_spacing': None, 'edge_margin': None})

    def test_negative_ignored(self):
        self.assertIsNone(self.cfg.arrange_settings('odd')['part_spacing'])

    def test_on_the_page(self):
        from frc_cam_gui_app import app, _app_template_context
        with app.test_request_context():
            from flask import session
            data, _ = validate_and_sanitize_config(CONFIG)
            session['upload_config_data'] = data
            ctx = _app_template_context(force_defaults=True)
        self.assertAlmostEqual(ctx['machines_info']['router']['arrange']['edge_margin'], 0.25)
        self.assertIsNone(ctx['machines_info']['laser']['arrange']['part_spacing'])


if __name__ == '__main__':
    unittest.main()
