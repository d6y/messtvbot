#!/usr/bin/env python3
"""
admin_server.py

Serves the Mess TV Bot site (same static files serve.sh used to
serve via `python -m http.server`) plus two small JSON endpoints backed
directly by slack-state.json, for the no-auth admin page at /admin/:

  GET  /api/entries              -- active entries, oldest first
  POST /api/entries/<ts>/remove  -- immediately remove one entry

Runs as a long-lived process (systemd service / launchd agent). An admin
removal rebuilds manifest.json itself (via refresh.build_and_write_manifest)
rather than waiting for socket_listener.py's next real-time event or
periodic reconciliation pass (up to KIOSK_RECONCILE_SECONDS later) to
notice the state change -- otherwise a removal via the admin UI would sit
on screen for minutes with nothing to trigger a rebuild.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import posixpath
import re
import shutil
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import designs
import refresh
import slack_source as ms


def _requires_auth(path: str) -> bool:
    return path == "/admin" or path.startswith("/admin/") or path.startswith("/api/")


_EDITOR_DESIGN_RE = re.compile(r"^/editor/api/designs/([^/]+)(/.*)?$")
_FILE_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
}
# design status in the editor API, from the state entry's own status
_EDITOR_STATUS = {"draft": "draft", "active": "live", "cancelled": "removed", "expired": "removed"}


def _is_hidden_static(path: str) -> bool:
    """True for /designs and anything under it, and for everything in
    /data except the display's manifest, however the path is spelled.
    Either would give away design ids, which are the editor's only key."""
    clean = posixpath.normpath(urllib.parse.unquote(path.split("?", 1)[0]))
    clean = "/" + clean.lstrip("/")
    if clean in ("/designs", "/data") or clean.startswith("/designs/"):
        return True
    return clean.startswith("/data/") and clean != "/data/manifest.json"


def _find_entry(state: dict, design_id: str) -> tuple[str, dict] | None:
    for ts, entry in state.items():
        if entry.get("design_id") == design_id:
            return ts, entry
    return None


_PDF_PAGE_NUM_RE = re.compile(r"-(\d+)\.png$")


def _first_rendered_pdf_page(pdf_render_dir: Path) -> Path | None:
    """The lowest-numbered rendered page in a PDF's render directory, or
    None if it hasn't been rendered yet. Not just `page-1.png` --
    pdftoppm zero-pads page numbers to the document's total page count
    (page-01.png, page-02.png, ... once a PDF has 10+ pages), so page one
    isn't always named that; see _PAGE_NUM_RE's matching logic in
    refresh.py, which this mirrors."""
    pages = sorted(
        pdf_render_dir.glob("page-*.png"),
        key=lambda p: int(m.group(1)) if (m := _PDF_PAGE_NUM_RE.search(p.name)) else 0,
    )
    return pages[0] if pages else None


def _thumb_path(kiosk_dir: Path, entry: dict) -> str | None:
    """Path (relative to kiosk_dir, servable as-is) to a thumbnail image
    for this entry, or None if there isn't one (text entries, or a PDF
    that hasn't been rendered yet)."""
    if entry.get("kind") != "attachment" or not entry.get("local_files"):
        return None
    file_path = Path(entry["local_files"][0])
    filetype = file_path.suffix.lstrip(".").lower()
    if filetype in ms.IMAGE_FILETYPES_NEEDING_CONVERSION:
        # Chromium can't render these directly -- same converted-JPEG
        # convention as render_heic_images() in refresh.py.
        candidate = kiosk_dir / "rendered" / "heic" / f"{file_path.stem}.jpg"
    elif filetype in ms.IMAGE_FILETYPES:
        candidate = file_path
    elif filetype == ms.PDF_FILETYPE:
        candidate = _first_rendered_pdf_page(kiosk_dir / "rendered" / file_path.stem)
        if candidate is None:
            return None
    else:
        return None
    if not candidate.exists():
        return None
    try:
        return candidate.relative_to(kiosk_dir).as_posix()
    except ValueError:
        return None


def make_handler(kiosk_dir: Path, state_path: Path, audit_path: Path, cfg: refresh.Config,
                  admin_user: str | None = None, admin_pass: str | None = None,
                  slack_api=None, slack_channel: str | None = None, ttl_days: int | None = None):
    channel = slack_channel if slack_channel is not None else cfg.slack_channel
    ttl = ttl_days if ttl_days is not None else cfg.slack_ttl_days
    slack_cfg = ms.SlackConfig(
        token=cfg.slack_token, channel=channel, ttl_days=ttl,
        server_url=cfg.server_url, admin_contact=cfg.admin_contact,
    )

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(kiosk_dir), **kwargs)

        def log_message(self, fmt, *args):
            pass  # quiet; errors still surface via send_error/exceptions

        def _json(self, status: int, payload) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _unauthorized(self) -> None:
            body = b"Authentication required"
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="messtvbot admin"')
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            if not admin_user:
                return True  # no credentials configured -- auth disabled
            header = self.headers.get("Authorization", "")
            if not header.startswith("Basic "):
                return False
            try:
                decoded = base64.b64decode(header[len("Basic "):]).decode()
                user, _, password = decoded.partition(":")
            except (ValueError, UnicodeDecodeError):
                return False
            return hmac.compare_digest(user, admin_user) and hmac.compare_digest(password, admin_pass or "")

        def _read_body(self, cap: int) -> bytes | None:
            """The request body, or None after sending 400 or 413. The
            length is checked against the cap before anything is read."""
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0:
                self.close_connection = True
                self._json(400, {"error": "bad Content-Length"})
                return None
            if length > cap:
                self.close_connection = True
                self._json(413, {"error": "too big"})
                return None
            return self.rfile.read(length)

        def _editor_route(self, method: str) -> bool:
            """Handle /editor/api/... requests. True if the path was one."""
            path = self.path.split("?", 1)[0]
            if path == "/editor/api/recent":
                if method != "GET":
                    self._json(405, {"error": "method not allowed"})
                    return True
                items = [
                    {"id": d["id"], "thumb": f"/editor/api/designs/{d['id']}/files/{designs.SLIDE_FILE}"}
                    for d in designs.list_recent(kiosk_dir)
                ]
                self._json(200, items)
                return True
            m = _EDITOR_DESIGN_RE.match(path)
            if not m:
                return False
            design_id, rest = m.group(1), m.group(2) or ""
            if not designs.design_exists(kiosk_dir, design_id):
                self._json(404, {"error": "not found"})
                return True
            handler = {
                ("GET", ""): self._editor_get,
                ("PUT", ""): self._editor_put_design,
                ("PUT", "/slide.png"): self._editor_put_png,
                ("POST", "/images"): self._editor_upload,
                ("POST", "/live"): self._editor_live,
                ("POST", "/copy"): self._editor_copy,
            }.get((method, rest))
            if handler is not None:
                handler(design_id)
            elif method == "GET" and rest.startswith("/files/"):
                self._editor_file(design_id, rest[len("/files/"):])
            else:
                self._json(404, {"error": "not found"})
            return True

        def _editor_get(self, design_id: str) -> None:
            state = ms.load_state(state_path)
            found = _find_entry(state, design_id)
            entry = found[1] if found else {}
            self._json(200, {
                "design": designs.load_design(kiosk_dir, design_id),
                "status": _EDITOR_STATUS.get(entry.get("status"), "draft"),
                "has_png": designs.design_file(kiosk_dir, design_id, designs.SLIDE_FILE) is not None,
                "remove_at": entry.get("remove_at"),
                "ts": found[0] if found else None,
            })

        def _editor_put_design(self, design_id: str) -> None:
            body = self._read_body(designs.MAX_DESIGN_BYTES)
            if body is None:
                return
            try:
                design = json.loads(body)
                stored = designs.save_design(kiosk_dir, design_id, design)
            except (ValueError, UnicodeDecodeError) as exc:  # DesignError is a ValueError
                self._json(400, {"error": str(exc)})
                return
            self._json(200, {"updated_at": stored["updated_at"]})

        def _editor_put_png(self, design_id: str) -> None:
            body = self._read_body(designs.MAX_UPLOAD_BYTES)
            if body is None:
                return
            try:
                designs.save_png(kiosk_dir, design_id, body)
            except designs.DesignError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, {"ok": True})

        def _editor_upload(self, design_id: str) -> None:
            body = self._read_body(designs.MAX_UPLOAD_BYTES)
            if body is None:
                return
            try:
                name = designs.store_upload(kiosk_dir, design_id, body)
            except designs.DesignError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, {"name": name})

        def _editor_file(self, design_id: str, name: str) -> None:
            found = designs.design_file(kiosk_dir, design_id, name)
            if found is None:
                self._json(404, {"error": "not found"})
                return
            data = found.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", _FILE_TYPES.get(found.suffix.lstrip("."), "application/octet-stream"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _editor_live(self, design_id: str) -> None:
            if self._read_body(0) is None:
                return
            now = datetime.now(timezone.utc)
            png = designs.design_file(kiosk_dir, design_id, designs.SLIDE_FILE)
            with ms.state_lock(state_path):
                state = ms.load_state(state_path)
                found = _find_entry(state, design_id)
                if found is None:
                    self._json(404, {"error": "not found"})
                    return
                if png is None:
                    self._json(409, {"error": "no slide image yet, edit the slide first"})
                    return
                ts, entry = found
                was_live = entry["status"] == "active"
                target = cfg.source_dir / ms.local_filename(ts, "png")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(png, target)
                entry["local_files"] = [str(target)]
                if not was_live:
                    entry["remove_at"] = (now + timedelta(days=ttl)).isoformat(timespec="seconds")
                    entry["remove_reason"] = "ttl"
                entry["status"] = "active"
                ms.save_state(state, state_path)
                remove_at = entry["remove_at"]
            ms.append_audit(audit_path, {
                "at": now.isoformat(timespec="seconds"), "ts": ts, "author": "editor",
                "kind": "attachment", "action": "updated" if was_live else "live",
                "summary": "slide updated via editor" if was_live else "slide made live via editor",
            })
            refresh.build_and_write_manifest(cfg, state)
            if slack_api is not None:
                until = ms.build_until_text(datetime.fromisoformat(remove_at), now)
                if was_live:
                    until = "Updated on the display. Still until " + until.split(" until ", 1)[1]
                ms._post_safe(slack_api, channel, until, thread_ts=ts)
            self._json(200, {"status": "live", "remove_at": remove_at})

        def _editor_copy(self, design_id: str) -> None:
            if self._read_body(0) is None:
                return
            if slack_api is None:
                self._json(502, {"error": "Slack is not configured"})
                return
            new_id = designs.copy_design(kiosk_dir, design_id)
            now = datetime.now(timezone.utc)
            try:
                with ms.state_lock(state_path):
                    state = ms.load_state(state_path)
                    found = _find_entry(state, design_id)
                    original = found[1] if found else {}
                    text = "New slide copied from another slide"
                    if found:
                        try:
                            base = slack_api.workspace_url()
                        except ms.SlackAPIError:
                            base = ""
                        if base:
                            link = ms.message_permalink(base, channel, found[0])
                            text = f"New slide copied from <{link}|this slide>"
                    new_ts = slack_api.post_message(channel, text)
                    if not new_ts:
                        raise ms.SlackAPIError("Slack returned no ts")
                    state[new_ts] = ms.build_draft_entry(
                        new_ts, new_id, original.get("author", "Unknown"),
                        original.get("author_id"), now,
                    )
                    ms.save_state(state, state_path)
            except ms.SlackAPIError:
                designs.delete_design(kiosk_dir, new_id)
                self._json(502, {"error": "could not post to Slack"})
                return
            ms.append_audit(audit_path, {
                "at": now.isoformat(timespec="seconds"), "ts": new_ts,
                "author": original.get("author", "Unknown"), "kind": "attachment",
                "action": "draft", "summary": "slide copied via editor",
            })
            ms._post_safe(slack_api, channel, ms.build_draft_reply(slack_cfg, new_id), thread_ts=new_ts)
            self._json(200, {"id": new_id})

        def do_PUT(self):
            if not self._editor_route("PUT"):
                self.send_error(404)

        def do_GET(self):
            if _is_hidden_static(self.path):
                self.send_error(404)
                return
            if self.path.startswith("/editor/api/") and self._editor_route("GET"):
                return
            if _requires_auth(self.path.split("?", 1)[0]) and not self._authorized():
                self._unauthorized()
                return
            if self.path == "/api/entries":
                # Unlocked read: save_state writes atomically (temp file +
                # os.replace), so a concurrent reader always sees either the
                # whole old file or the whole new one, never a torn write.
                # Taking the lock here would block this read behind the
                # refresh tick's Slack network I/O.
                state = ms.load_state(state_path)
                entries = [
                    {
                        "ts": ts, "kind": entry["kind"], "author": entry["author"],
                        "posted_at": entry["posted_at"], "remove_at": entry.get("remove_at"),
                        "summary": ms._describe_entry(entry),
                        "thumb": _thumb_path(kiosk_dir, entry),
                        "takeover": bool(entry.get("takeover")),
                    }
                    for ts, entry in ms.sorted_active_entries(state)
                ]
                self._json(200, entries)
                return
            super().do_GET()

        def do_POST(self):
            if self.path.startswith("/editor/api/") and self._editor_route("POST"):
                return
            if _requires_auth(self.path.split("?", 1)[0]) and not self._authorized():
                self._unauthorized()
                return
            prefix, suffix = "/api/entries/", "/remove"
            if self.path.startswith(prefix) and self.path.endswith(suffix):
                ts = self.path[len(prefix):-len(suffix)]
                with ms.state_lock(state_path):
                    state = ms.load_state(state_path)
                    entry = state.get(ts)
                    if entry is None or entry["status"] != "active":
                        self._json(404, {"error": "not found"})
                        return
                    entry["status"] = "cancelled"
                    entry["remove_reason"] = "admin"
                    for f in entry.get("local_files", []):
                        Path(f).unlink(missing_ok=True)
                    ms.save_state(state, state_path)
                ms.append_audit(audit_path, {
                    "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "ts": ts, "author": "admin-ui", "kind": "command",
                    "action": "removed", "summary": "removed via admin UI",
                })
                refresh.build_and_write_manifest(cfg, state)
                self._json(200, {"status": "cancelled"})
                return
            self.send_error(404)

    return Handler


def main() -> int:
    # serve.sh sources config/kiosk.env into the environment before exec'ing
    # this script, so load_config(sys.argv) (no file argument here) picks up
    # everything from os.environ already -- same as refresh.py/
    # socket_listener.py when run via systemd's EnvironmentFile.
    cfg = refresh.load_config(sys.argv)
    kiosk_dir = cfg.kiosk_dir
    port = int(os.environ.get("KIOSK_PORT", "8420"))
    bind_host = os.environ.get("KIOSK_BIND_HOST", "127.0.0.1")
    admin_user = os.environ.get("ADMIN_USER", "").strip()
    admin_pass = os.environ.get("ADMIN_PASS", "")
    state_path = cfg.data_dir / "slack-state.json"
    audit_path = cfg.data_dir / "audit.jsonl"

    if bind_host != "127.0.0.1" and not admin_user:
        print(
            "kiosk-admin-server: WARNING -- KIOSK_BIND_HOST is not 127.0.0.1 but "
            "ADMIN_USER/ADMIN_PASS aren't set, so /admin and /api are open to "
            "anyone who can reach this host.",
            file=sys.stderr,
        )

    handler_cls = make_handler(
        kiosk_dir, state_path, audit_path, cfg, admin_user or None, admin_pass,
        slack_api=ms.SlackWebAPI(cfg.slack_token) if cfg.slack_token else None,
        slack_channel=cfg.slack_channel, ttl_days=cfg.slack_ttl_days,
    )
    server = ThreadingHTTPServer((bind_host, port), handler_cls)
    print(f"kiosk-admin-server: serving {kiosk_dir} on http://{bind_host}:{port}/ (admin at /admin/)")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
