import json
import tempfile
import unittest
from pathlib import Path

import web.server as server


class PlotterSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_settings_path = server.SETTINGS_PATH
        server.SETTINGS_PATH = Path(self.tmp.name) / "settings.json"
        self.client = server.app.test_client()

    def tearDown(self):
        server.SETTINGS_PATH = self.old_settings_path
        self.tmp.cleanup()

    def test_load_cfg_migrates_legacy_usb_port_to_network_bridge(self):
        server.SETTINGS_PATH.write_text(json.dumps({"port": "/dev/ttyACM0"}))

        cfg = server.load_cfg()

        # Assert the migration, not a specific address: the bridge URL is now
        # configurable via PLOTTER_PORT_URL rather than baked into the source.
        self.assertEqual(cfg["port"], server.PI_BRIDGE_PORT)
        self.assertNotEqual(cfg["port"], server.LEGACY_USB_PORT)

    def test_load_cfg_preserves_custom_port(self):
        server.SETTINGS_PATH.write_text(json.dumps({"port": "/Users/adrien/.idraw-tty"}))

        cfg = server.load_cfg()

        self.assertEqual(cfg["port"], "/Users/adrien/.idraw-tty")

    def test_settings_route_exposes_configured_port_presets(self):
        response = self.client.get("/api/settings")

        self.assertEqual(response.status_code, 200)
        presets = response.get_json()["port_presets"]
        self.assertIn(server.PI_BRIDGE_PORT, {item["port"] for item in presets})

    def test_settings_route_coerces_known_values_and_persists_them(self):
        response = self.client.post(
            "/api/settings",
            json={"speed_pendown": "1234", "unknown_setting": "ignored"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()["cfg"]
        self.assertEqual(payload["speed_pendown"], 1234)
        self.assertNotIn("unknown_setting", payload)
        saved = json.loads(server.SETTINGS_PATH.read_text())
        self.assertEqual(saved["speed_pendown"], 1234)


if __name__ == "__main__":
    unittest.main()
