import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))
import designs

PNG = designs.PNG_SIGNATURE + b"rest"
JPEG = b"\xff\xd8\xff\xe0data"
GIF = b"GIF89adata"
WEBP = b"RIFF\x00\x00\x00\x00WEBPdata"


class DesignsTests(unittest.TestCase):
    def setUp(self):
        self.kiosk = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.kiosk, ignore_errors=True)

    def test_create_makes_default_design(self):
        did = designs.create_design(self.kiosk)
        design = designs.load_design(self.kiosk, did)
        self.assertEqual(design["version"], 1)
        self.assertEqual(design["layers"], [])
        self.assertEqual(design["background"]["color"], "#ffffff")
        self.assertEqual(designs.load_design(self.kiosk, designs.create_design(self.kiosk, dark=True))
                         ["background"]["color"], "#1a1a1a")
        self.assertNotEqual(did, designs.create_design(self.kiosk))

    def test_validity(self):
        did = designs.create_design(self.kiosk)
        self.assertTrue(designs.design_exists(self.kiosk, did))
        self.assertFalse(designs.design_exists(self.kiosk, "a" * 22))
        for bad in ("..", "../x", "a/b", "", None, "short"):
            self.assertFalse(designs.design_exists(self.kiosk, bad))
        with self.assertRaises(KeyError):
            designs.load_design(self.kiosk, "a" * 22)

    def test_save_sets_updated_at_and_rejects_bad_input(self):
        did = designs.create_design(self.kiosk)
        before = designs.load_design(self.kiosk, did)["updated_at"]
        stored = designs.save_design(self.kiosk, did, {"version": 1, "layers": [{"type": "box"}]})
        self.assertNotEqual(stored["updated_at"], before)
        self.assertEqual(designs.load_design(self.kiosk, did)["layers"], [{"type": "box"}])
        with self.assertRaises(designs.DesignError):
            designs.save_design(self.kiosk, did, [1])
        with self.assertRaises(designs.DesignError):
            designs.save_design(self.kiosk, did, {"x": "a" * designs.MAX_DESIGN_BYTES})
        with self.assertRaises(KeyError):
            designs.save_design(self.kiosk, "a" * 22, {})

    def test_save_png_checks_signature(self):
        did = designs.create_design(self.kiosk)
        designs.save_png(self.kiosk, did, PNG)
        self.assertEqual(designs.design_file(self.kiosk, did, "slide.png").read_bytes(), PNG)
        with self.assertRaises(designs.DesignError):
            designs.save_png(self.kiosk, did, JPEG)

    def test_store_upload_by_magic_bytes(self):
        did = designs.create_design(self.kiosk)
        for data, ext in ((PNG, "png"), (JPEG, "jpg"), (GIF, "gif"), (WEBP, "webp")):
            name = designs.store_upload(self.kiosk, did, data)
            self.assertRegex(name, r"^img-[A-Za-z0-9_-]+\." + ext + "$")
            self.assertEqual(designs.design_file(self.kiosk, did, name).read_bytes(), data)
        with self.assertRaises(designs.DesignError):
            designs.store_upload(self.kiosk, did, b"<svg></svg>")
        with self.assertRaises(designs.DesignError):
            designs.store_upload(self.kiosk, did, PNG + b"x" * designs.MAX_UPLOAD_BYTES)

    def test_file_lookup_rejects_unsafe_names(self):
        did = designs.create_design(self.kiosk)
        for name in ("../design.json", "design.json", "a/slide.png", "..", "img-x.png", "", "slide.png"):
            self.assertIsNone(designs.design_file(self.kiosk, did, name), name)

    def test_copy_keeps_layers_and_images_but_not_png(self):
        did = designs.create_design(self.kiosk)
        name = designs.store_upload(self.kiosk, did, PNG)
        designs.save_design(self.kiosk, did, {"version": 1, "layers": [{"image": name}],
                                              "background": {"color": "#fff", "image": name}})
        designs.save_png(self.kiosk, did, PNG)
        new = designs.copy_design(self.kiosk, did)
        self.assertNotEqual(new, did)
        copy = designs.load_design(self.kiosk, new)
        self.assertEqual(copy["layers"], [{"image": name}])
        self.assertIsNotNone(designs.design_file(self.kiosk, new, name))
        self.assertIsNone(designs.design_file(self.kiosk, new, "slide.png"))
        self.assertTrue(designs.design_exists(self.kiosk, did))

    def test_list_recent_needs_png_newest_first_and_caps_at_20(self):
        self.assertEqual(designs.list_recent(self.kiosk), [])
        ids = []
        for i in range(22):
            did = designs.create_design(self.kiosk)
            path = designs.design_path(self.kiosk, did)
            (path / "design.json").write_text(json.dumps({"updated_at": f"2026-08-01T00:00:{i:02d}+00:00"}))
            if i != 5:
                designs.save_png(self.kiosk, did, PNG)
            ids.append(did)
        listed = [d["id"] for d in designs.list_recent(self.kiosk)]
        self.assertEqual(len(listed), 20)
        self.assertEqual(listed[0], ids[21])
        self.assertNotIn(ids[5], listed)
        self.assertNotIn(ids[0], listed)

    def test_delete(self):
        did = designs.create_design(self.kiosk)
        self.assertTrue(designs.delete_design(self.kiosk, did))
        self.assertFalse(designs.design_exists(self.kiosk, did))
        self.assertFalse(designs.delete_design(self.kiosk, did))


if __name__ == "__main__":
    unittest.main()
