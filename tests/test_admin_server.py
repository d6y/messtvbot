import base64
import http.client
from datetime import datetime, timezone
import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))
import refresh
import slack_source as ms
import importlib
admin = importlib.import_module("admin_server")
import designs


def _cfg(kiosk_dir, tmp_dir):
    return refresh.Config(
        slack_token="xoxb-test", slack_channel="C1", slack_ttl_days=30,
        kiosk_dir=kiosk_dir, repo_dir=tmp_dir, render_width=1920,
        slide_seconds=8, poll_seconds=30, skip_slack_poll=True,
        server_url="http://localhost:8420", admin_contact="@richard",
        max_images=6, max_pdf_pages=15, max_attachment_mb=25,
    )


def _entry(status="active", remove_at="2026-12-31T00:00:00+00:00"):
    return {"status": status, "kind": "text", "text": "Pizza!", "author": "Jane",
            "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": remove_at,
            "remove_reason": "ttl", "local_files": []}


class AdminServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.kiosk_dir = self.tmp_dir / "kiosk-data"
        (self.kiosk_dir).mkdir()
        self.state_path = self.kiosk_dir / "data" / "slack-state.json"
        self.audit_path = self.kiosk_dir / "data" / "audit.jsonl"
        ms.save_state({"100.1": _entry()}, self.state_path)

        handler_cls = admin.make_handler(
            self.kiosk_dir, self.state_path, self.audit_path, _cfg(self.kiosk_dir, self.tmp_dir),
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as resp:
            return resp.status, json.loads(resp.read())

    def _post(self, path):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST", data=b"")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def test_get_entries_lists_active_entry(self):
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertEqual(len(body), 1)
        self.assertEqual(body[0]["ts"], "100.1")
        self.assertEqual(body[0]["author"], "Jane")
        self.assertEqual(body[0]["remove_at"], "2026-12-31T00:00:00+00:00")

    def test_get_entries_ordinary_entry_is_not_a_takeover(self):
        status, body = self._get("/api/entries")
        self.assertIs(body[0]["takeover"], False)

    def test_get_entries_flags_a_takeover(self):
        entry = {"status": "active", "kind": "attachment", "text": "", "author": "Jane",
                 "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": "2026-12-31T00:00:00+00:00",
                 "remove_reason": "takeover", "local_files": [], "takeover": True}
        ms.save_state({"100.9": entry}, self.state_path)
        status, body = self._get("/api/entries")
        self.assertIs(body[0]["takeover"], True)

    def test_get_entries_text_entry_has_no_thumbnail(self):
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertIsNone(body[0]["thumb"])

    def test_get_entries_image_entry_has_thumbnail_path(self):
        image_path = self.kiosk_dir / "source" / "slack-100.2.png"
        image_path.parent.mkdir(parents=True)
        image_path.write_bytes(b"x")
        entry = {"status": "active", "kind": "attachment", "text": "", "author": "Jane",
                  "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": "2026-12-31T00:00:00+00:00",
                  "remove_reason": "ttl", "local_files": [str(image_path)]}
        ms.save_state({"100.2": entry}, self.state_path)
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertEqual(body[0]["thumb"], "source/slack-100.2.png")

    def test_get_entries_pdf_entry_has_rendered_first_page_as_thumbnail(self):
        pdf_path = self.kiosk_dir / "source" / "slack-100.3.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"x")
        page_path = self.kiosk_dir / "rendered" / "slack-100.3" / "page-1.png"
        page_path.parent.mkdir(parents=True)
        page_path.write_bytes(b"x")
        entry = {"status": "active", "kind": "attachment", "text": "", "author": "Jane",
                  "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": "2026-12-31T00:00:00+00:00",
                  "remove_reason": "ttl", "local_files": [str(pdf_path)]}
        ms.save_state({"100.3": entry}, self.state_path)
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertEqual(body[0]["thumb"], "rendered/slack-100.3/page-1.png")

    def test_get_entries_pdf_with_zero_padded_page_names_has_first_page_as_thumbnail(self):
        # Regression: pdftoppm zero-pads page numbers to the document's
        # total page count once a PDF has 10+ pages (page-01.png, not
        # page-1.png) -- a hardcoded "page-1.png" lookup silently finds
        # nothing and the admin row shows no thumbnail at all.
        pdf_path = self.kiosk_dir / "source" / "slack-100.5.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"x")
        render_dir = self.kiosk_dir / "rendered" / "slack-100.5"
        render_dir.mkdir(parents=True)
        for n in range(1, 13):
            (render_dir / f"page-{n:02d}.png").write_bytes(b"x")
        entry = {"status": "active", "kind": "attachment", "text": "", "author": "Jane",
                  "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": "2026-12-31T00:00:00+00:00",
                  "remove_reason": "ttl", "local_files": [str(pdf_path)]}
        ms.save_state({"100.5": entry}, self.state_path)
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertEqual(body[0]["thumb"], "rendered/slack-100.5/page-01.png")

    def test_get_entries_heic_entry_has_converted_jpg_as_thumbnail(self):
        heic_path = self.kiosk_dir / "source" / "slack-100.4.heic"
        heic_path.parent.mkdir(parents=True)
        heic_path.write_bytes(b"x")
        jpg_path = self.kiosk_dir / "rendered" / "heic" / "slack-100.4.jpg"
        jpg_path.parent.mkdir(parents=True)
        jpg_path.write_bytes(b"x")
        entry = {"status": "active", "kind": "attachment", "text": "", "author": "Jane",
                  "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": "2026-12-31T00:00:00+00:00",
                  "remove_reason": "ttl", "local_files": [str(heic_path)]}
        ms.save_state({"100.4": entry}, self.state_path)
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertEqual(body[0]["thumb"], "rendered/heic/slack-100.4.jpg")

    def test_get_entries_heic_entry_without_conversion_has_no_thumbnail(self):
        heic_path = self.kiosk_dir / "source" / "slack-100.5.heic"
        heic_path.parent.mkdir(parents=True)
        heic_path.write_bytes(b"x")
        entry = {"status": "active", "kind": "attachment", "text": "", "author": "Jane",
                  "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": "2026-12-31T00:00:00+00:00",
                  "remove_reason": "ttl", "local_files": [str(heic_path)]}
        ms.save_state({"100.5": entry}, self.state_path)
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertIsNone(body[0]["thumb"])

    def test_get_entries_pdf_entry_without_rendered_page_has_no_thumbnail(self):
        pdf_path = self.kiosk_dir / "source" / "slack-100.4.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"x")
        entry = {"status": "active", "kind": "attachment", "text": "", "author": "Jane",
                  "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": "2026-12-31T00:00:00+00:00",
                  "remove_reason": "ttl", "local_files": [str(pdf_path)]}
        ms.save_state({"100.4": entry}, self.state_path)
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertIsNone(body[0]["thumb"])

    def test_get_entries_excludes_non_active(self):
        ms.save_state({"100.1": _entry(status="cancelled")}, self.state_path)
        status, body = self._get("/api/entries")
        self.assertEqual(status, 200)
        self.assertEqual(body, [])

    def test_post_remove_cancels_the_entry(self):
        status, body = self._post("/api/entries/100.1/remove")
        self.assertEqual(status, 200)
        state = ms.load_state(self.state_path)
        self.assertEqual(state["100.1"]["status"], "cancelled")

    def test_post_remove_writes_an_audit_line(self):
        self._post("/api/entries/100.1/remove")
        lines = self.audit_path.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual(event["action"], "removed")
        self.assertEqual(event["author"], "admin-ui")

    def test_post_remove_rebuilds_manifest_immediately(self):
        # Nothing else is running a timer anymore (socket_listener.py's
        # reconciliation pass can be minutes away) -- the admin UI must
        # trigger its own manifest rebuild so a removal doesn't sit on
        # screen waiting for that.
        self._post("/api/entries/100.1/remove")
        manifest = json.loads((self.kiosk_dir / "data" / "manifest.json").read_text())
        self.assertEqual(manifest["items"], [])

    def test_post_remove_unknown_ts_returns_404(self):
        status, _ = self._post("/api/entries/no-such-ts/remove")
        self.assertEqual(status, 404)

    def test_post_remove_already_cancelled_entry_returns_404(self):
        ms.save_state({"100.1": _entry(status="cancelled")}, self.state_path)
        status, _ = self._post("/api/entries/100.1/remove")
        self.assertEqual(status, 404)


class AdminServerAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.kiosk_dir = self.tmp_dir / "kiosk-data"
        self.kiosk_dir.mkdir()
        (self.kiosk_dir / "index.html").write_text("<html>slideshow</html>")
        self.state_path = self.kiosk_dir / "data" / "slack-state.json"
        self.audit_path = self.kiosk_dir / "data" / "audit.jsonl"
        ms.save_state({"100.1": _entry()}, self.state_path)

        handler_cls = admin.make_handler(
            self.kiosk_dir, self.state_path, self.audit_path, _cfg(self.kiosk_dir, self.tmp_dir),
            admin_user="alice", admin_pass="secret",
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _auth_header(self, user, password):
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    def _get(self, path, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def test_api_without_credentials_is_rejected(self):
        status, _ = self._get("/api/entries")
        self.assertEqual(status, 401)

    def test_admin_page_without_credentials_is_rejected(self):
        status, _ = self._get("/admin/")
        self.assertEqual(status, 401)

    def test_api_with_wrong_password_is_rejected(self):
        status, _ = self._get("/api/entries", self._auth_header("alice", "wrong"))
        self.assertEqual(status, 401)

    def test_api_with_correct_credentials_is_allowed(self):
        status, body = self._get("/api/entries", self._auth_header("alice", "secret"))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)[0]["ts"], "100.1")

    def test_slideshow_root_never_requires_auth(self):
        status, _ = self._get("/")
        self.assertEqual(status, 200)


PNG = designs.PNG_SIGNATURE + b"rest-of-png"


class FakeEditorSlack:
    """Slack stand-in for the editor routes. post_message returns a ts."""

    def __init__(self, fail=False):
        self.fail = fail
        self.posts = []
        self.next_ts = 5000

    def post_message(self, channel, text, thread_ts=None, reply_broadcast=False, blocks=None):
        if self.fail:
            raise ms.SlackAPIError("chat.postMessage failed")
        self.next_ts += 1
        ts = f"{self.next_ts}.000100"
        self.posts.append({"channel": channel, "text": text, "thread_ts": thread_ts, "ts": ts})
        return ts

    def workspace_url(self):
        return "https://example.slack.com/"

    def user_name(self, user_id):
        return "Jane"


class EditorTests(unittest.TestCase):
    ADMIN = None  # (user, password) to turn Basic Auth on

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.kiosk_dir = self.tmp_dir / "kiosk-data"
        self.kiosk_dir.mkdir()
        self.state_path = self.kiosk_dir / "data" / "slack-state.json"
        self.audit_path = self.kiosk_dir / "data" / "audit.jsonl"
        self.slack = FakeEditorSlack()
        self.design_id = designs.create_design(self.kiosk_dir)
        self.cfg = _cfg(self.kiosk_dir, self.tmp_dir)
        self.entry = ms.build_draft_entry(
            "100.1", self.design_id, "Jane", "U1", datetime(2026, 8, 1, tzinfo=timezone.utc))
        ms.save_state({"100.1": self.entry}, self.state_path)
        user, password = self.ADMIN or (None, None)
        handler_cls = admin.make_handler(
            self.kiosk_dir, self.state_path, self.audit_path, self.cfg, user, password,
            slack_api=self.slack, slack_channel="C1", ttl_days=30,
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _req(self, method, path, body=b"", headers=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", method=method, data=body, headers=headers or {})
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read(), exc.headers

    def _json(self, method, path, body=b""):
        status, data, _ = self._req(method, path, body)
        try:
            return status, json.loads(data)
        except ValueError:
            return status, None

    def _api(self, suffix=""):
        return f"/editor/api/designs/{self.design_id}{suffix}"

    def _state(self):
        return ms.load_state(self.state_path)

    def _make_png(self):
        self.assertEqual(self._req("PUT", self._api("/slide.png"), PNG)[0], 200)

    def test_unknown_id_is_404_on_every_route(self):
        bad = "A" * 22
        routes = [
            ("GET", ""), ("PUT", ""), ("PUT", "/slide.png"), ("POST", "/images"),
            ("GET", "/files/slide.png"), ("POST", "/live"), ("POST", "/copy"),
        ]
        for method, suffix in routes:
            body = b"{}" if method in ("PUT", "POST") else None
            status, _, _ = self._req(method, f"/editor/api/designs/{bad}{suffix}", body)
            self.assertEqual(status, 404, (method, suffix))
        self.assertEqual(self._req("GET", "/editor/api/designs/..%2F..%2Fx")[0], 404)

    def test_save_and_load_round_trip(self):
        design = {"version": 1, "background": {"color": "#fff", "image": None}, "layers": [{"type": "box"}]}
        status, _, _ = self._req("PUT", self._api(), json.dumps(design).encode())
        self.assertEqual(status, 200)
        status, body = self._json("GET", self._api())
        self.assertEqual(status, 200)
        self.assertEqual(body["design"]["layers"], [{"type": "box"}])
        self.assertIn("updated_at", body["design"])
        self.assertEqual(body["status"], "draft")
        self.assertFalse(body["has_png"])
        self.assertEqual(body["ts"], "100.1")

    def test_bad_design_json_is_400(self):
        self.assertEqual(self._req("PUT", self._api(), b"not json")[0], 400)
        self.assertEqual(self._req("PUT", self._api(), b"[1]")[0], 400)

    def test_png_must_be_a_png(self):
        self.assertEqual(self._req("PUT", self._api("/slide.png"), b"GIF89a....")[0], 400)

    def test_non_image_upload_is_400(self):
        self.assertEqual(self._req("POST", self._api("/images"), b"hello world")[0], 400)

    def test_upload_then_fetch_file(self):
        status, body = self._json("POST", self._api("/images"), PNG)
        self.assertEqual(status, 200)
        status, data, headers = self._req("GET", self._api("/files/" + body["name"]))
        self.assertEqual(status, 200)
        self.assertEqual(data, PNG)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertEqual(headers["Cache-Control"], "no-cache")
        self.assertEqual(self._req("GET", self._api("/files/..%2Fdesign.json"))[0], 404)
        self.assertEqual(self._req("GET", self._api("/files/design.json"))[0], 404)

    def _declared_length(self, path, length):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.putrequest("POST", path)
        conn.putheader("Content-Length", str(length))
        conn.endheaders()
        status = conn.getresponse().status
        conn.close()
        return status

    def test_oversized_bodies_are_413_before_reading(self):
        big = 10 * 1024 * 1024 + 1
        self.assertEqual(self._declared_length(self._api("/images"), big), 413)
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.putrequest("PUT", self._api())
        conn.putheader("Content-Length", str(1024 * 1024 + 1))
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.putrequest("PUT", self._api("/slide.png"))
        conn.putheader("Content-Length", str(big))
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)
        conn.close()

    def test_designs_folder_is_not_served(self):
        self.assertEqual(self._req("GET", f"/designs/{self.design_id}/design.json")[0], 404)
        self.assertEqual(self._req("GET", "/designs/")[0], 404)
        self.assertEqual(self._req("GET", f"/x/../designs/{self.design_id}/design.json")[0], 404)

    def test_data_folder_serves_only_the_manifest(self):
        self.assertEqual(self._req("GET", "/data/slack-state.json")[0], 404)
        self.assertEqual(self._req("GET", "/data/audit.jsonl")[0], 404)
        self.assertEqual(self._req("GET", "/data/")[0], 404)
        (self.kiosk_dir / "data").mkdir(parents=True, exist_ok=True)
        (self.kiosk_dir / "data" / "manifest.json").write_text("{}")
        self.assertEqual(self._req("GET", "/data/manifest.json")[0], 200)

    def test_live_without_png_is_409(self):
        self.assertEqual(self._req("POST", self._api("/live"))[0], 409)
        self.assertEqual(self._state()["100.1"]["status"], "draft")

    def test_live_puts_png_in_source_manifest_and_replies(self):
        self._make_png()
        status, body = self._json("POST", self._api("/live"))
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "live")
        entry = self._state()["100.1"]
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["remove_reason"], "ttl")
        self.assertEqual(entry["remove_at"], body["remove_at"])
        remove_at = datetime.fromisoformat(body["remove_at"])
        days = (remove_at - datetime.now(timezone.utc)).total_seconds() / 86400
        self.assertAlmostEqual(days, 30, delta=0.01)
        target = self.kiosk_dir / "source" / ms.local_filename("100.1", "png")
        self.assertEqual(target.read_bytes(), PNG)
        self.assertEqual(entry["local_files"], [str(target)])
        manifest = (self.kiosk_dir / "data" / "manifest.json").read_text()
        self.assertIn(target.name, manifest)
        self.assertEqual(len(self.slack.posts), 1)
        self.assertEqual(self.slack.posts[0]["thread_ts"], "100.1")
        self.assertTrue(self.slack.posts[0]["text"].startswith("On the display until "))
        self.assertIn("live", self.audit_path.read_text())
        status, got = self._json("GET", self._api())
        self.assertEqual(got["status"], "live")
        self.assertEqual(got["remove_at"], body["remove_at"])

    def test_update_keeps_remove_at(self):
        self._make_png()
        _, first = self._json("POST", self._api("/live"))
        new_png = PNG + b"more"
        self._req("PUT", self._api("/slide.png"), new_png)
        status, second = self._json("POST", self._api("/live"))
        self.assertEqual(status, 200)
        self.assertEqual(second["remove_at"], first["remove_at"])
        target = self.kiosk_dir / "source" / ms.local_filename("100.1", "png")
        self.assertEqual(target.read_bytes(), new_png)
        self.assertTrue(self.slack.posts[1]["text"].startswith("Updated on the display. Still until "))

    def test_live_again_after_removal_gets_fresh_date_and_file(self):
        self._make_png()
        self._json("POST", self._api("/live"))
        state = self._state()
        entry = state["100.1"]
        entry["status"] = "cancelled"
        entry["remove_command_ts"] = "100.9"
        entry["remove_at"] = "2020-01-01T00:00:00+00:00"
        Path(entry["local_files"][0]).unlink()
        ms.save_state(state, self.state_path)
        status, body = self._json("GET", self._api())
        self.assertEqual(body["status"], "removed")
        status, body = self._json("POST", self._api("/live"))
        self.assertEqual(status, 200)
        entry = self._state()["100.1"]
        self.assertEqual(entry["status"], "active")
        self.assertGreater(entry["remove_at"], "2026")
        self.assertNotEqual(entry["remove_at"], "2020-01-01T00:00:00+00:00")
        self.assertEqual(entry["remove_command_ts"], "100.9")
        self.assertTrue(Path(entry["local_files"][0]).is_file())
        self.assertTrue(self.slack.posts[-1]["text"].startswith("On the display until "))

    def test_drafts_are_not_in_api_entries(self):
        headers = {}
        if self.ADMIN:
            token = base64.b64encode(b"alice:secret").decode()
            headers["Authorization"] = f"Basic {token}"
        status, data, _ = self._req("GET", "/api/entries", None, headers)
        self.assertEqual(json.loads(data), [])

    def test_copy_makes_a_draft_keyed_by_the_posted_ts(self):
        self._json("PUT", self._api(), json.dumps({"layers": [{"type": "box"}]}).encode())
        status, body = self._json("POST", self._api("/copy"))
        self.assertEqual(status, 200)
        new_id = body["id"]
        self.assertNotEqual(new_id, self.design_id)
        top, reply = self.slack.posts
        self.assertIsNone(top["thread_ts"])
        self.assertEqual(
            top["text"], "New slide copied from <https://example.slack.com/archives/C1/p1001|this slide>")
        entry = self._state()[top["ts"]]
        self.assertEqual(entry["status"], "draft")
        self.assertEqual(entry["design_id"], new_id)
        self.assertEqual((entry["author"], entry["author_id"]), ("Jane", "U1"))
        self.assertEqual(reply["thread_ts"], top["ts"])
        self.assertIn(new_id, reply["text"])
        self.assertEqual(designs.load_design(self.kiosk_dir, new_id)["layers"], [{"type": "box"}])
        # The listener sees the bot's own message and must leave the draft alone.
        state = self._state()
        scfg = ms.SlackConfig(token="t", channel="C1", ttl_days=30)
        event = {"ts": top["ts"], "text": top["text"], "bot_id": "B1", "user": "UBOT"}
        changed = ms.handle_realtime_event(
            scfg, state, self.kiosk_dir / "source", event, datetime.now(timezone.utc),
            self.slack, self.audit_path)
        self.assertFalse(changed)
        self.assertEqual(state[top["ts"]]["status"], "draft")

    def test_copy_failing_post_is_502_and_removes_the_copy(self):
        self.slack.fail = True
        before = set(p.name for p in (self.kiosk_dir / "designs").iterdir())
        status, _ = self._json("POST", self._api("/copy"))
        self.assertEqual(status, 502)
        self.assertEqual(set(p.name for p in (self.kiosk_dir / "designs").iterdir()), before)
        self.assertEqual(list(self._state()), ["100.1"])

    def test_recent_lists_designs_with_pngs(self):
        other = designs.create_design(self.kiosk_dir)
        self.assertEqual(self._json("GET", "/editor/api/recent")[1], [])
        self._make_png()
        status, body = self._json("GET", "/editor/api/recent")
        self.assertEqual(status, 200)
        self.assertEqual(body, [{"id": self.design_id,
                                 "thumb": f"/editor/api/designs/{self.design_id}/files/slide.png"}])
        self.assertNotIn(other, [d["id"] for d in body])

    def test_editor_pages_are_served(self):
        (self.kiosk_dir / "editor").mkdir()
        (self.kiosk_dir / "editor" / "index.html").write_text("editor")
        self.assertEqual(self._req("GET", "/editor/")[1], b"editor")


class EditorAuthTests(EditorTests):
    ADMIN = ("alice", "secret")

    def test_editor_needs_no_auth_but_api_does(self):
        self.assertEqual(self._req("GET", self._api())[0], 200)
        self.assertEqual(self._req("PUT", self._api(), b"{}")[0], 200)
        self.assertEqual(self._req("GET", "/api/entries")[0], 401)


if __name__ == "__main__":
    unittest.main()
