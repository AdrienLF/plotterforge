"""The on-disk parsed-paths cache (plotter/cache.py)."""

import pickle
import tempfile
import unittest
from pathlib import Path

from plotter import cache as paths_cache
from plotter.paths import ArcPath


def _circle(cx, cy, r):
    ring = ArcPath([(cx + r, cy), (cx, cy + r), (cx - r, cy), (cx + r, cy)])
    ring.arc = {"cx": cx, "cy": cy, "r": r}
    return ring


class PathsCacheFormatTest(unittest.TestCase):
    def test_round_trip_preserves_points_and_arc_tags(self):
        polylines = [
            [(0.0, 0.0), (10.5, -3.25)],
            _circle(20.0, -5.0, 4.0),
            [],
        ]

        restored = paths_cache.decode(paths_cache.encode("sig", polylines), "sig")

        self.assertEqual([list(p) for p in restored], [list(p) for p in polylines])
        self.assertIsNone(getattr(restored[0], "arc", None))
        self.assertEqual(restored[1].arc, {"cx": 20.0, "cy": -5.0, "r": 4.0})
        self.assertIsInstance(restored[1], ArcPath)

    def test_coordinates_survive_at_full_double_precision(self):
        poly = [(1 / 3, -2 / 7), (1e-9, -12345.678901234)]

        restored = paths_cache.decode(paths_cache.encode("sig", [poly]), "sig")

        self.assertEqual(list(restored[0]), poly)

    def test_decode_rejects_a_different_signature(self):
        blob = paths_cache.encode("sig-a", [[(0.0, 0.0), (1.0, 1.0)]])

        self.assertIsNone(paths_cache.decode(blob, "sig-b"))
        self.assertIsNotNone(paths_cache.decode(blob, "sig-a"))

    def test_decode_rejects_corrupt_truncated_and_foreign_payloads(self):
        blob = paths_cache.encode("sig", [[(0.0, 0.0), (1.0, 1.0)]])
        cases = {
            "empty": b"",
            "not ours": b"not a paths cache at all",
            "truncated header": blob[:12],
            "truncated coordinates": blob[:-9],
            "trailing junk": blob + b"\x00\x00\x00\x00\x00\x00\x00\x00",
            "pickle": pickle.dumps({"sig": "sig", "polylines": [[(0.0, 0.0)]]}),
        }
        for label, payload in cases.items():
            with self.subTest(label):
                self.assertIsNone(paths_cache.decode(payload, "sig"))


class PathsCacheStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "paths-cache.bin"
        self.cache = paths_cache.PathsCache(path=lambda: self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_store_then_load_returns_the_polylines(self):
        self.cache.store("sig", [[(0.0, 0.0), (2.0, -2.0)], _circle(1.0, 1.0, 3.0)])

        loaded = self.cache.load("sig")

        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[1].arc, {"cx": 1.0, "cy": 1.0, "r": 3.0})

    def test_load_misses_when_the_file_is_absent_or_stale(self):
        self.assertIsNone(self.cache.load("sig"))

        self.cache.store("sig", [[(0.0, 0.0), (1.0, 1.0)]])

        self.assertIsNone(self.cache.load("other-sig"))

    def test_load_misses_rather_than_raising_on_a_damaged_file(self):
        self.cache.store("sig", [[(0.0, 0.0), (1.0, 1.0)]])
        self.path.write_bytes(self.path.read_bytes()[:20])

        self.assertIsNone(self.cache.load("sig"))

    def test_store_leaves_no_temp_file_and_replaces_the_previous_entry(self):
        self.cache.store("first", [[(0.0, 0.0), (1.0, 1.0)]])
        self.cache.store("second", [[(0.0, 0.0), (2.0, 2.0)], [(3.0, 3.0), (4.0, 4.0)]])

        self.assertIsNone(self.cache.load("first"))
        self.assertEqual(len(self.cache.load("second")), 2)
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()),
                         ["paths-cache.bin"])

    def test_store_is_best_effort_when_the_directory_is_missing(self):
        cache = paths_cache.PathsCache(
            path=lambda: Path(self.tmp.name) / "gone" / "paths-cache.bin")

        cache.store("sig", [[(0.0, 0.0), (1.0, 1.0)]])  # must not raise

        self.assertIsNone(cache.load("sig"))

    def test_path_is_resolved_per_call(self):
        moved = Path(self.tmp.name) / "elsewhere.bin"
        target = [self.path]
        cache = paths_cache.PathsCache(path=lambda: target[0])
        cache.store("sig", [[(0.0, 0.0), (1.0, 1.0)]])

        target[0] = moved

        self.assertIsNone(cache.load("sig"))
        cache.store("sig", [[(0.0, 0.0), (5.0, 5.0)]])
        self.assertEqual(list(cache.load("sig")[0]), [(0.0, 0.0), (5.0, 5.0)])


class PathsSignatureTest(unittest.TestCase):
    SVG = b"<svg xmlns='http://www.w3.org/2000/svg'><path d='M0 0 L10 0'/></svg>"
    SETTINGS = {"curve_step_mm": 0.5, "reordering": "nearest",
                "merge_tolerance_mm": 0.1}
    PLACEMENT = {"x": 3.0, "y": 4.0}

    def _sig(self, **overrides):
        settings = dict(self.SETTINGS, **overrides.pop("settings", {}))
        placement = dict(self.PLACEMENT, **overrides.pop("placement", {}))
        return paths_cache.signature(overrides.pop("svg", self.SVG),
                                     settings, placement)

    def test_is_stable_for_identical_inputs(self):
        self.assertEqual(self._sig(), self._sig())

    def test_changes_with_every_input_that_changes_the_geometry(self):
        base = self._sig()
        variants = {
            "svg": self._sig(svg=self.SVG + b"<!--x-->"),
            "curve_step": self._sig(settings={"curve_step_mm": 0.25}),
            "reordering": self._sig(settings={"reordering": "two_opt"}),
            "merge": self._sig(settings={"merge_tolerance_mm": 0.2}),
            "x": self._sig(placement={"x": 4.0}),
            "y": self._sig(placement={"y": 5.0}),
        }
        for label, sig in variants.items():
            with self.subTest(label):
                self.assertNotEqual(base, sig)

    def test_ignores_settings_that_do_not_affect_the_paths(self):
        self.assertEqual(self._sig(),
                         self._sig(settings={"speed_pendown": 9999, "copies": 4}))

    def test_normalises_equivalent_reordering_spellings(self):
        self.assertEqual(self._sig(settings={"reordering": "nearest"}),
                         self._sig(settings={"reordering": 1}))


if __name__ == "__main__":
    unittest.main()
