import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))
import importlib

refresh = importlib.import_module("refresh")


class LoadConfigKioskDirTests(unittest.TestCase):
    def setUp(self):
        self._saved_env = dict(os.environ)
        for key in ("KIOSK_SLACK_TOKEN", "KIOSK_SLACK_CHANNEL", "KIOSK_DIR", "KIOSK_MAX_IMAGES",
                    "KIOSK_MAX_ATTACHMENT_MB", "KIOSK_SHOW_AUTHOR", "KIOSK_AUTHOR_POSITION",
                    "KIOSK_AUTHOR_PREFIX"):
            os.environ.pop(key, None)
        os.environ["KIOSK_SLACK_TOKEN"] = "xoxb-test"
        os.environ["KIOSK_SLACK_CHANNEL"] = "C1"

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved_env)

    def test_dollar_home_in_kiosk_dir_is_expanded(self):
        os.environ["KIOSK_DIR"] = "$HOME/kiosk-data"
        cfg = refresh.load_config(["refresh.py"])
        self.assertEqual(cfg.kiosk_dir, Path.home() / "kiosk-data")

    def test_tilde_in_kiosk_dir_is_still_expanded(self):
        os.environ["KIOSK_DIR"] = "~/kiosk-data"
        cfg = refresh.load_config(["refresh.py"])
        self.assertEqual(cfg.kiosk_dir, Path.home() / "kiosk-data")

    def test_default_kiosk_dir_is_home(self):
        cfg = refresh.load_config(["refresh.py"])
        self.assertEqual(cfg.kiosk_dir, Path.home() / "kiosk-data")

    def test_default_max_images_is_6(self):
        cfg = refresh.load_config(["refresh.py"])
        self.assertEqual(cfg.max_images, 6)

    def test_max_images_is_read_from_env(self):
        os.environ["KIOSK_MAX_IMAGES"] = "3"
        cfg = refresh.load_config(["refresh.py"])
        self.assertEqual(cfg.max_images, 3)

    def test_default_max_attachment_mb_is_25(self):
        cfg = refresh.load_config(["refresh.py"])
        self.assertEqual(cfg.max_attachment_mb, 25)

    def test_max_attachment_mb_is_read_from_env(self):
        os.environ["KIOSK_MAX_ATTACHMENT_MB"] = "10"
        cfg = refresh.load_config(["refresh.py"])
        self.assertEqual(cfg.max_attachment_mb, 10)

    def test_show_author_is_off_by_default(self):
        self.assertFalse(refresh.load_config(["refresh.py"]).show_author)

    def test_show_author_can_be_turned_on(self):
        for value in ("1", "true", "TRUE", "yes", "on", " 1 "):
            with self.subTest(value=value):
                os.environ["KIOSK_SHOW_AUTHOR"] = value
                self.assertTrue(refresh.load_config(["refresh.py"]).show_author)

    def test_show_author_other_values_are_off(self):
        for value in ("0", "false", "no", "off", ""):
            with self.subTest(value=value):
                os.environ["KIOSK_SHOW_AUTHOR"] = value
                self.assertFalse(refresh.load_config(["refresh.py"]).show_author)

    def test_author_position_defaults_to_bottom_left(self):
        self.assertEqual(refresh.load_config(["refresh.py"]).author_position, "bottom-left")

    def test_author_position_accepts_each_value(self):
        for value in ("bottom-left", "bottom-center", "bottom-right", "top-left", "top-center", "top-right"):
            with self.subTest(value=value):
                os.environ["KIOSK_AUTHOR_POSITION"] = value
                self.assertEqual(refresh.load_config(["refresh.py"]).author_position, value)

    def test_author_position_ignores_case_whitespace_and_centre_spelling(self):
        for raw, expected in ((" Top-Right ", "top-right"), ("bottom-centre", "bottom-center"),
                              ("TOP-CENTRE", "top-center")):
            with self.subTest(raw=raw):
                os.environ["KIOSK_AUTHOR_POSITION"] = raw
                self.assertEqual(refresh.load_config(["refresh.py"]).author_position, expected)

    def test_unknown_author_position_falls_back_with_a_warning(self):
        os.environ["KIOSK_AUTHOR_POSITION"] = "middle"
        with self.assertLogs(refresh.log, level="WARNING"):
            self.assertEqual(refresh.load_config(["refresh.py"]).author_position, "bottom-left")

    def test_author_prefix_defaults_to_em_dash(self):
        self.assertEqual(refresh.load_config(["refresh.py"]).author_prefix, "—")

    def test_empty_author_prefix_means_none(self):
        os.environ["KIOSK_AUTHOR_PREFIX"] = ""
        self.assertEqual(refresh.load_config(["refresh.py"]).author_prefix, "")

    def test_author_prefix_is_stripped_and_kept_literally(self):
        os.environ["KIOSK_AUTHOR_PREFIX"] = "  📷 "
        self.assertEqual(refresh.load_config(["refresh.py"]).author_prefix, "📷")

    def test_author_prefix_converts_slack_shortcodes(self):
        os.environ["KIOSK_AUTHOR_PREFIX"] = ":camera:"
        self.assertEqual(refresh.load_config(["refresh.py"]).author_prefix, "📷")

    def test_unknown_shortcode_prefix_stays_literal(self):
        os.environ["KIOSK_AUTHOR_PREFIX"] = ":not_an_emoji:"
        self.assertEqual(refresh.load_config(["refresh.py"]).author_prefix, ":not_an_emoji:")


def _attachment_entry(text="", local_files=None, ts="100.1"):
    return {
        "ts": ts, "kind": "attachment", "text": text, "author": "Jane",
        "posted_at": "2026-08-01T00:00:00+00:00", "local_files": local_files or [],
    }


class BuildManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.kiosk_dir = self.tmp_dir / "kiosk-data"
        self.kiosk_dir.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_manifest_carries_author_settings_with_defaults(self):
        manifest = refresh.build_manifest([], {}, self.kiosk_dir, 8, 30)
        self.assertEqual(manifest["author_position"], "bottom-left")
        self.assertEqual(manifest["author_prefix"], "—")

    def test_manifest_carries_given_author_settings(self):
        manifest = refresh.build_manifest([], {}, self.kiosk_dir, 8, 30,
                                          author_position="top-right", author_prefix="")
        self.assertEqual(manifest["author_position"], "top-right")
        self.assertEqual(manifest["author_prefix"], "")

    def test_image_with_caption_includes_caption_field(self):
        image_path = self.kiosk_dir / "source" / "slack-100.1.png"
        image_path.parent.mkdir(parents=True)
        image_path.write_bytes(b"x")
        entry = _attachment_entry(text="Free pizza today!", local_files=[str(image_path)])
        manifest = refresh.build_manifest([("100.1", entry)], {}, self.kiosk_dir, 8, 30)
        self.assertEqual(manifest["items"][0]["caption"], "Free pizza today!")

    def test_image_item_carries_its_source_post_ts(self):
        # web/index.html?ts=<ts> uses this to find/show just one post's
        # item(s) -- see the review-link acceptance reply in slack_source.py.
        image_path = self.kiosk_dir / "source" / "slack-100.1.png"
        image_path.parent.mkdir(parents=True)
        image_path.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(image_path)], ts="100.1")
        manifest = refresh.build_manifest([("100.1", entry)], {}, self.kiosk_dir, 8, 30)
        self.assertEqual(manifest["items"][0]["ts"], "100.1")

    def test_every_page_of_a_multi_page_pdf_carries_the_same_ts(self):
        pdf_path = self.kiosk_dir / "source" / "slack-100.3.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"x")
        page1 = self.kiosk_dir / "rendered" / "slack-100.3" / "page-1.png"
        page2 = self.kiosk_dir / "rendered" / "slack-100.3" / "page-2.png"
        page1.parent.mkdir(parents=True)
        page1.write_bytes(b"x")
        page2.write_bytes(b"x")
        entry = _attachment_entry(local_files=[str(pdf_path)], ts="100.3")
        manifest = refresh.build_manifest(
            [("100.3", entry)], {"slack-100.3": [page1, page2]}, self.kiosk_dir, 8, 30
        )
        self.assertEqual([item["ts"] for item in manifest["items"]], ["100.3", "100.3"])

    def test_grid_item_carries_its_source_post_ts(self):
        a = self._make_image("slack-100.5-0.jpg")
        b = self._make_image("slack-100.5-1.png")
        entry = _attachment_entry(text="", local_files=[str(a), str(b)], ts="100.5")
        manifest = refresh.build_manifest([("100.5", entry)], {}, self.kiosk_dir, 8, 30)
        self.assertEqual(manifest["items"][0]["ts"], "100.5")

    def test_image_without_caption_has_no_caption_field(self):
        image_path = self.kiosk_dir / "source" / "slack-100.1.png"
        image_path.parent.mkdir(parents=True)
        image_path.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(image_path)])
        manifest = refresh.build_manifest([("100.1", entry)], {}, self.kiosk_dir, 8, 30)
        self.assertNotIn("caption", manifest["items"][0])

    def test_pdf_page_includes_caption_when_present(self):
        pdf_path = self.kiosk_dir / "source" / "slack-100.1.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"x")
        page_path = self.kiosk_dir / "rendered" / "slack-100.1" / "page-1.png"
        page_path.parent.mkdir(parents=True)
        page_path.write_bytes(b"x")
        entry = _attachment_entry(text="a caption on a flyer", local_files=[str(pdf_path)])
        manifest = refresh.build_manifest(
            [("100.1", entry)], {"slack-100.1": [page_path]}, self.kiosk_dir, 8, 30
        )
        self.assertEqual(manifest["items"][0]["caption"], "a caption on a flyer")

    def test_pdf_page_has_no_caption_field_when_none_posted(self):
        pdf_path = self.kiosk_dir / "source" / "slack-100.2.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"x")
        page_path = self.kiosk_dir / "rendered" / "slack-100.2" / "page-1.png"
        page_path.parent.mkdir(parents=True)
        page_path.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(pdf_path)], ts="100.2")
        manifest = refresh.build_manifest(
            [("100.2", entry)], {"slack-100.2": [page_path]}, self.kiosk_dir, 8, 30
        )
        self.assertNotIn("caption", manifest["items"][0])

    def test_pdf_caption_repeats_on_every_page(self):
        pdf_path = self.kiosk_dir / "source" / "slack-100.3.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"x")
        page1 = self.kiosk_dir / "rendered" / "slack-100.3" / "page-1.png"
        page2 = self.kiosk_dir / "rendered" / "slack-100.3" / "page-2.png"
        page1.parent.mkdir(parents=True)
        page1.write_bytes(b"x")
        page2.write_bytes(b"x")
        entry = _attachment_entry(text="Flyer for the summer party", local_files=[str(pdf_path)], ts="100.3")
        manifest = refresh.build_manifest(
            [("100.3", entry)], {"slack-100.3": [page1, page2]}, self.kiosk_dir, 8, 30
        )
        self.assertEqual(len(manifest["items"]), 2)
        self.assertEqual(manifest["items"][0]["caption"], "Flyer for the summer party")
        self.assertEqual(manifest["items"][1]["caption"], "Flyer for the summer party")

    def _make_image(self, name):
        path = self.kiosk_dir / "source" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        return path

    def _takeover_entry(self, ts, remove_at, posted_at="2026-08-01T00:00:00+00:00"):
        img = self._make_image(f"slack-{ts}.png")
        return {**_attachment_entry(local_files=[str(img)], ts=ts), "takeover": True,
                "posted_at": posted_at, "remove_at": remove_at}

    def test_manifest_takeover_is_none_without_one(self):
        entry = _attachment_entry(local_files=[str(self._make_image("slack-100.1.png"))])
        manifest = refresh.build_manifest([("100.1", entry)], {}, self.kiosk_dir, 8, 30)
        self.assertIsNone(manifest["takeover"])

    def test_manifest_takeover_points_at_the_takeover_entry(self):
        normal = _attachment_entry(local_files=[str(self._make_image("slack-100.1.png"))])
        takeover = self._takeover_entry("100.2", "2026-08-01T01:00:00+00:00")
        manifest = refresh.build_manifest([("100.1", normal), ("100.2", takeover)], {},
                                          self.kiosk_dir, 8, 30)
        self.assertEqual(manifest["takeover"], {"ts": "100.2", "until": "2026-08-01T01:00:00+00:00"})
        # The takeover's own item stays in items, so ?ts= review still finds it
        # and the browser can fall back to the full list once it ends.
        self.assertEqual([i["ts"] for i in manifest["items"]], ["100.1", "100.2"])

    def test_manifest_has_no_takeover_once_entry_cancelled(self):
        # A cancelled entry (e.g. after `remove now`) is not in active_entries.
        normal = _attachment_entry(local_files=[str(self._make_image("slack-100.1.png"))])
        manifest = refresh.build_manifest([("100.1", normal)], {}, self.kiosk_dir, 8, 30)
        self.assertIsNone(manifest["takeover"])

    def test_newest_takeover_wins_if_two_are_somehow_active(self):
        older = self._takeover_entry("100.1", "2026-08-01T05:00:00+00:00", "2026-08-01T00:00:00+00:00")
        newer = self._takeover_entry("100.2", "2026-08-01T02:00:00+00:00", "2026-08-01T00:10:00+00:00")
        manifest = refresh.build_manifest([("100.1", older), ("100.2", newer)], {}, self.kiosk_dir, 8, 30)
        self.assertEqual(manifest["takeover"]["ts"], "100.2")

    def test_multiple_images_without_caption_become_a_grid_of_image_regions(self):
        a = self._make_image("slack-100.5-0.jpg")
        b = self._make_image("slack-100.5-1.png")
        entry = _attachment_entry(text="", local_files=[str(a), str(b)], ts="100.5")
        manifest = refresh.build_manifest([("100.5", entry)], {}, self.kiosk_dir, 8, 30)
        self.assertEqual(len(manifest["items"]), 1)
        item = manifest["items"][0]
        self.assertEqual(item["kind"], "grid")
        self.assertEqual(item["regions"], [
            {"kind": "image", "src": "source/slack-100.5-0.jpg", "name": "slack-100.5-0.jpg"},
            {"kind": "image", "src": "source/slack-100.5-1.png", "name": "slack-100.5-1.png"},
        ])

    def test_multiple_images_with_caption_put_text_region_first(self):
        a = self._make_image("slack-100.6-0.jpg")
        b = self._make_image("slack-100.6-1.png")
        entry = _attachment_entry(text="Team photos!", local_files=[str(a), str(b)], ts="100.6")
        manifest = refresh.build_manifest([("100.6", entry)], {}, self.kiosk_dir, 8, 30)
        item = manifest["items"][0]
        self.assertEqual(item["kind"], "grid")
        self.assertEqual(item["regions"][0], {"kind": "text", "text": "Team photos!"})
        self.assertEqual(len(item["regions"]), 3)

    def test_grid_skips_an_image_not_under_kiosk_dir(self):
        a = self._make_image("slack-100.7-0.jpg")
        outside = Path(tempfile.mkdtemp()) / "slack-100.7-1.png"
        outside.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(a), str(outside)], ts="100.7")
        manifest = refresh.build_manifest([("100.7", entry)], {}, self.kiosk_dir, 8, 30)
        item = manifest["items"][0]
        self.assertEqual(len(item["regions"]), 1)
        self.assertEqual(item["regions"][0]["name"], "slack-100.7-0.jpg")

    def test_video_becomes_a_video_manifest_item(self):
        video_path = self.kiosk_dir / "source" / "slack-100.8.mp4"
        video_path.parent.mkdir(parents=True)
        video_path.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(video_path)], ts="100.8")
        manifest = refresh.build_manifest([("100.8", entry)], {}, self.kiosk_dir, 8, 30)
        self.assertEqual(manifest["items"], [
            {"kind": "video", "ts": "100.8", "name": "slack-100.8.mp4", "src": "source/slack-100.8.mp4"},
        ])

    def test_video_with_caption_includes_caption_field(self):
        video_path = self.kiosk_dir / "source" / "slack-100.9.mov"
        video_path.parent.mkdir(parents=True)
        video_path.write_bytes(b"x")
        entry = _attachment_entry(text="Team outing clip!", local_files=[str(video_path)], ts="100.9")
        manifest = refresh.build_manifest([("100.9", entry)], {}, self.kiosk_dir, 8, 30)
        self.assertEqual(manifest["items"][0]["caption"], "Team outing clip!")

    def test_video_item_includes_author(self):
        video_path = self.kiosk_dir / "source" / "slack-100.9.mov"
        video_path.parent.mkdir(parents=True)
        video_path.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(video_path)], ts="100.9")
        manifest = refresh.build_manifest([("100.9", entry)], {}, self.kiosk_dir, 8, 30, show_author=True)
        self.assertEqual(manifest["items"][0]["author"], "Jane")

    def test_image_item_includes_author(self):
        image_path = self.kiosk_dir / "source" / "slack-100.1.png"
        image_path.parent.mkdir(parents=True)
        image_path.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(image_path)])
        manifest = refresh.build_manifest([("100.1", entry)], {}, self.kiosk_dir, 8, 30, show_author=True)
        self.assertEqual(manifest["items"][0]["author"], "Jane")

    def test_grid_item_includes_author(self):
        a = self._make_image("slack-100.5-0.jpg")
        b = self._make_image("slack-100.5-1.png")
        entry = _attachment_entry(text="", local_files=[str(a), str(b)], ts="100.5")
        manifest = refresh.build_manifest([("100.5", entry)], {}, self.kiosk_dir, 8, 30, show_author=True)
        self.assertEqual(manifest["items"][0]["author"], "Jane")

    def test_pdf_page_includes_author(self):
        pdf_path = self.kiosk_dir / "source" / "slack-100.1.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"x")
        page_path = self.kiosk_dir / "rendered" / "slack-100.1" / "page-1.png"
        page_path.parent.mkdir(parents=True)
        page_path.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(pdf_path)])
        manifest = refresh.build_manifest(
            [("100.1", entry)], {"slack-100.1": [page_path]}, self.kiosk_dir, 8, 30, show_author=True
        )
        self.assertEqual(manifest["items"][0]["author"], "Jane")

    def test_text_item_includes_author_when_shown(self):
        entry = {"ts": "100.2", "kind": "text", "text": "Pizza!", "author": "Jane",
                 "posted_at": "2026-08-01T12:00:00+00:00", "local_files": []}
        manifest = refresh.build_manifest([("100.2", entry)], {}, self.kiosk_dir, 8, 30, show_author=True)
        self.assertEqual(manifest["items"][0]["author"], "Jane")

    def test_no_item_has_an_author_by_default(self):
        # Off by default (KIOSK_SHOW_AUTHOR): with no "author" key at all,
        # web/app.js shows neither the "— author" line nor the badge.
        text = {"ts": "100.2", "kind": "text", "text": "Pizza!", "author": "Jane",
                "posted_at": "2026-08-01T12:00:00+00:00", "local_files": []}
        image = self._make_image("slack-100.3.png")
        a = self._make_image("slack-100.4-0.jpg")
        b = self._make_image("slack-100.4-1.png")
        video = self._make_image("slack-100.6.mp4")
        pdf = self._make_image("slack-100.7.pdf")
        page = self.kiosk_dir / "rendered" / "slack-100.7" / "page-1.png"
        page.parent.mkdir(parents=True)
        page.write_bytes(b"x")
        entries = [
            ("100.2", text),
            ("100.3", _attachment_entry(text="cap", local_files=[str(image)], ts="100.3")),
            ("100.4", _attachment_entry(text="", local_files=[str(a), str(b)], ts="100.4")),
            ("100.6", _attachment_entry(text="", local_files=[str(video)], ts="100.6")),
            ("100.7", _attachment_entry(text="", local_files=[str(pdf)], ts="100.7")),
        ]
        manifest = refresh.build_manifest(entries, {"slack-100.7": [page]}, self.kiosk_dir, 8, 30)
        self.assertEqual({i["kind"] for i in manifest["items"]}, {"text", "image", "grid", "video", "pdf-page"})
        for item in manifest["items"]:
            self.assertNotIn("author", item, item["kind"])

    def test_single_heic_image_uses_the_converted_jpg(self):
        heic_path = self._make_image("slack-100.10.heic")
        converted = self.kiosk_dir / "rendered" / "heic" / "slack-100.10.jpg"
        converted.parent.mkdir(parents=True)
        converted.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(heic_path)], ts="100.10")
        manifest = refresh.build_manifest(
            [("100.10", entry)], {}, self.kiosk_dir, 8, 30,
            heic_rendered={str(heic_path): converted},
        )
        item = manifest["items"][0]
        self.assertEqual(item["kind"], "image")
        self.assertEqual(item["src"], "rendered/heic/slack-100.10.jpg")
        self.assertEqual(item["name"], "slack-100.10.heic")

    def test_heic_image_in_a_grid_uses_the_converted_jpg(self):
        heic_path = self._make_image("slack-100.11-0.heic")
        png_path = self._make_image("slack-100.11-1.png")
        converted = self.kiosk_dir / "rendered" / "heic" / "slack-100.11-0.jpg"
        converted.parent.mkdir(parents=True)
        converted.write_bytes(b"x")
        entry = _attachment_entry(text="", local_files=[str(heic_path), str(png_path)], ts="100.11")
        manifest = refresh.build_manifest(
            [("100.11", entry)], {}, self.kiosk_dir, 8, 30,
            heic_rendered={str(heic_path): converted},
        )
        regions = manifest["items"][0]["regions"]
        self.assertEqual(regions[0]["src"], "rendered/heic/slack-100.11-0.jpg")
        self.assertEqual(regions[1]["src"], "source/slack-100.11-1.png")


class BuildAndWriteManifestTests(unittest.TestCase):
    """build_and_write_manifest is the extracted render+manifest pipeline
    shared by refresh.py's manual run and socket_listener.py's real-time/
    reconciliation passes -- this covers it end-to-end (render + manifest
    write), not just build_manifest's pure item-shaping logic above."""

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.kiosk_dir = self.tmp_dir / "kiosk-data"
        self.kiosk_dir.mkdir()
        (self.kiosk_dir / "data").mkdir()
        (self.kiosk_dir / "rendered").mkdir()
        self.cfg = refresh.Config(
            slack_token="xoxb-test", slack_channel="C1", slack_ttl_days=30,
            kiosk_dir=self.kiosk_dir, repo_dir=self.tmp_dir, render_width=1920,
            slide_seconds=8, poll_seconds=30, skip_slack_poll=True,
            server_url="http://localhost:8420", admin_contact="@richard",
            max_images=6, max_pdf_pages=15, max_attachment_mb=25,
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_written_manifest_uses_config_author_settings(self):
        self.cfg.author_position = "top-center"
        self.cfg.author_prefix = "📷"
        manifest = refresh.build_and_write_manifest(self.cfg, {})
        self.assertEqual((manifest["author_position"], manifest["author_prefix"]), ("top-center", "📷"))

    def test_writes_manifest_json_for_a_text_entry(self):
        state = {"100.1": {"ts": "100.1", "kind": "text", "text": "Pizza!", "author": "Jane",
                            "posted_at": "2026-08-01T00:00:00+00:00", "status": "active",
                            "local_files": []}}
        manifest = refresh.build_and_write_manifest(self.cfg, state)
        self.assertEqual(len(manifest["items"]), 1)
        self.assertTrue((self.kiosk_dir / "data" / "manifest.json").exists())

    def test_ignores_non_active_entries(self):
        state = {"100.1": {"ts": "100.1", "kind": "text", "text": "gone", "author": "Jane",
                            "posted_at": "2026-08-01T00:00:00+00:00", "status": "cancelled",
                            "local_files": []}}
        manifest = refresh.build_and_write_manifest(self.cfg, state)
        self.assertEqual(manifest["items"], [])


class RenderPdfsMaxPagesTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.pdf_path = self.tmp_dir / "slack-1.pdf"
        self.pdf_path.write_bytes(b"x")
        self.rendered_dir = self.tmp_dir / "rendered"

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _fake_subprocess_run(self, pdfinfo_pages, pdftoppm_creates):
        """pdfinfo_pages: int or None (pdfinfo failure). pdftoppm_creates:
        how many page-N.png files the fake pdftoppm call should create."""
        def run(cmd, **kwargs):
            if cmd[0] == "pdfinfo":
                if pdfinfo_pages is None:
                    return mock.Mock(returncode=1, stdout="", stderr="boom")
                return mock.Mock(returncode=0, stdout=f"Pages:          {pdfinfo_pages}\n", stderr="")
            # pdftoppm
            out_prefix = Path(cmd[-1])
            out_prefix.parent.mkdir(parents=True, exist_ok=True)
            for i in range(1, pdftoppm_creates + 1):
                (out_prefix.parent / f"page-{i}.png").write_bytes(b"x")
            return mock.Mock(returncode=0, stdout="", stderr="")
        return run

    def test_passes_last_page_flag_bounded_by_max_pages(self):
        captured = {}

        def run(cmd, **kwargs):
            if cmd[0] == "pdftoppm":
                captured["cmd"] = cmd
                out_prefix = Path(cmd[-1])
                out_prefix.parent.mkdir(parents=True, exist_ok=True)
                (out_prefix.parent / "page-1.png").write_bytes(b"x")
                return mock.Mock(returncode=0, stdout="", stderr="")
            return mock.Mock(returncode=1, stdout="", stderr="")

        with mock.patch("refresh.shutil.which", return_value="/usr/bin/pdftoppm"), \
             mock.patch("refresh.subprocess.run", side_effect=run):
            refresh.render_pdfs([self.pdf_path], self.rendered_dir, 1920, max_pages=15)

        self.assertIn("-l", captured["cmd"])
        self.assertEqual(captured["cmd"][captured["cmd"].index("-l") + 1], "15")

    def test_only_keeps_pages_up_to_the_cap(self):
        # Simulates a 50-page PDF -- pdftoppm bounded by -l only ever
        # produces (at most) max_pages files in the first place.
        run = self._fake_subprocess_run(pdfinfo_pages=50, pdftoppm_creates=15)
        with mock.patch("refresh.shutil.which", return_value="/usr/bin/pdftoppm"), \
             mock.patch("refresh.subprocess.run", side_effect=run):
            result = refresh.render_pdfs([self.pdf_path], self.rendered_dir, 1920, max_pages=15)
        self.assertEqual(len(result["slack-1"]), 15)

    def test_logs_truncation_when_pdf_exceeds_max_pages(self):
        run = self._fake_subprocess_run(pdfinfo_pages=50, pdftoppm_creates=15)
        with mock.patch("refresh.shutil.which", return_value="/usr/bin/pdftoppm"), \
             mock.patch("refresh.subprocess.run", side_effect=run), \
             self.assertLogs("kiosk", level="INFO") as logs:
            refresh.render_pdfs([self.pdf_path], self.rendered_dir, 1920, max_pages=15)
        self.assertTrue(any("50" in line and "15" in line for line in logs.output))

    def test_no_truncation_log_when_within_max_pages(self):
        run = self._fake_subprocess_run(pdfinfo_pages=5, pdftoppm_creates=5)
        with mock.patch("refresh.shutil.which", return_value="/usr/bin/pdftoppm"), \
             mock.patch("refresh.subprocess.run", side_effect=run), \
             self.assertLogs("kiosk", level="INFO") as logs:
            refresh.render_pdfs([self.pdf_path], self.rendered_dir, 1920, max_pages=15)
        self.assertFalse(any("only keeping" in line for line in logs.output))

    def test_pdfinfo_failure_does_not_block_rendering(self):
        # pdfinfo is only used for the log message -- the -l cap on
        # pdftoppm itself is what actually protects against a huge PDF,
        # so rendering must still succeed (and still be bounded) even if
        # pdfinfo can't be run at all.
        run = self._fake_subprocess_run(pdfinfo_pages=None, pdftoppm_creates=3)
        with mock.patch("refresh.shutil.which", return_value="/usr/bin/pdftoppm"), \
             mock.patch("refresh.subprocess.run", side_effect=run):
            result = refresh.render_pdfs([self.pdf_path], self.rendered_dir, 1920, max_pages=15)
        self.assertEqual(len(result["slack-1"]), 3)


class CleanupStaleRendersTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.rendered_dir = self.tmp_dir / "rendered"
        self.rendered_dir.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_removes_a_pdf_render_dir_no_longer_current(self):
        stale = self.rendered_dir / "slack-old.pdf"
        stale.mkdir()
        (stale / "page-1.png").write_bytes(b"x")
        refresh.cleanup_stale_renders(set(), self.rendered_dir)
        self.assertFalse(stale.exists())

    def test_keeps_a_pdf_render_dir_still_current(self):
        current = self.rendered_dir / "slack-current.pdf"
        current.mkdir()
        refresh.cleanup_stale_renders({"slack-current.pdf"}, self.rendered_dir)
        self.assertTrue(current.exists())

    def test_never_removes_the_reserved_heic_directory(self):
        # Regression: this directory isn't a PDF render -- it's where
        # render_heic_images() caches converted JPEGs. It used to get
        # treated as a stale PDF stem and wiped on every single tick,
        # forcing every HEIC image to be fully reconverted every time.
        heic_dir = self.rendered_dir / "heic"
        heic_dir.mkdir()
        (heic_dir / "slack-1.jpg").write_bytes(b"x")
        refresh.cleanup_stale_renders(set(), self.rendered_dir)
        self.assertTrue(heic_dir.exists())
        self.assertTrue((heic_dir / "slack-1.jpg").exists())


class RenderHeicImagesTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.source_dir = self.tmp_dir / "source"
        self.source_dir.mkdir()
        self.rendered_dir = self.tmp_dir / "rendered"

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _write_heic(self, name):
        import pillow_heif
        from PIL import Image
        path = self.source_dir / name
        img = Image.new("RGB", (40, 30), color=(200, 100, 50))
        heif_file = pillow_heif.from_pillow(img)
        heif_file.save(path, quality=80)
        return path

    def test_converts_heic_to_jpg(self):
        heic_path = self._write_heic("slack-1.heic")
        result = refresh.render_heic_images([heic_path], self.rendered_dir)
        self.assertEqual(set(result.keys()), {str(heic_path)})
        jpg_path = result[str(heic_path)]
        self.assertTrue(jpg_path.exists())
        self.assertEqual(jpg_path.suffix, ".jpg")

    def test_unchanged_heic_is_not_reconverted(self):
        heic_path = self._write_heic("slack-2.heic")
        refresh.render_heic_images([heic_path], self.rendered_dir)
        jpg_path = self.rendered_dir / "heic" / "slack-2.jpg"
        first_mtime = jpg_path.stat().st_mtime_ns

        refresh.render_heic_images([heic_path], self.rendered_dir)
        self.assertEqual(jpg_path.stat().st_mtime_ns, first_mtime)

    def test_corrupt_heic_is_skipped_without_raising(self):
        bad_path = self.source_dir / "bad.heic"
        bad_path.write_bytes(b"not a real heic file")
        result = refresh.render_heic_images([bad_path], self.rendered_dir)
        self.assertEqual(result, {})


class CopySiteAssetsTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_copy_site_assets_copies_admin_page(self):
        repo_dir = Path(__file__).resolve().parent.parent
        kiosk_dir = self.tmp_dir / "kiosk-data"
        kiosk_dir.mkdir()
        refresh.copy_site_assets(repo_dir, kiosk_dir)
        self.assertTrue((kiosk_dir / "admin" / "index.html").exists())
        self.assertTrue((kiosk_dir / "admin" / "admin.js").exists())

    def test_copy_site_assets_copies_editor_and_vendor_but_not_tests(self):
        repo_dir = self.tmp_dir / "repo"
        editor = repo_dir / "web" / "editor"
        (editor / "vendor").mkdir(parents=True)
        (editor / "tests").mkdir()
        (editor / "index.html").write_text("page")
        (editor / "vendor" / "qrcode.js").write_text("qr")
        (editor / "tests" / "design.test.js").write_text("test")
        kiosk_dir = self.tmp_dir / "kiosk-data"
        kiosk_dir.mkdir()
        refresh.copy_site_assets(repo_dir, kiosk_dir)
        self.assertEqual((kiosk_dir / "editor" / "index.html").read_text(), "page")
        self.assertEqual((kiosk_dir / "editor" / "vendor" / "qrcode.js").read_text(), "qr")
        self.assertFalse((kiosk_dir / "editor" / "tests").exists())


if __name__ == "__main__":
    unittest.main()
