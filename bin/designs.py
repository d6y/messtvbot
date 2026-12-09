"""Storage for slide designs made in the web editor.

Each design lives in KIOSK_DIR/designs/<id>/ with design.json, slide.png and
uploaded images named img-<random>.<ext>. Every function takes the kiosk
directory first. Nothing here knows about Slack or HTTP.
"""
from __future__ import annotations

import json
import re
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path

MAX_DESIGN_BYTES = 1024 * 1024
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
RECENT_LIMIT = 20
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

DESIGN_FILE = "design.json"
SLIDE_FILE = "slide.png"

# What a stored upload name looks like: img-<random>.<ext>.
UPLOAD_NAME_RE = re.compile(r"^img-[A-Za-z0-9_-]{8,64}\.(png|jpg|gif|webp)$")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class DesignError(ValueError):
    """The input was refused (wrong type, too big, bad name)."""


def designs_dir(kiosk_dir: Path) -> Path:
    return Path(kiosk_dir) / "designs"


def is_valid_id(design_id: object) -> bool:
    """True if the text has the shape of a design id (no I/O)."""
    return isinstance(design_id, str) and bool(_ID_RE.match(design_id))


def design_path(kiosk_dir: Path, design_id: str) -> Path | None:
    """The folder of a valid, existing design, or None."""
    if not is_valid_id(design_id):
        return None
    path = designs_dir(kiosk_dir) / design_id
    return path if path.is_dir() else None


def design_exists(kiosk_dir: Path, design_id: str) -> bool:
    """True if the id is valid and its design is on disk."""
    return design_path(kiosk_dir, design_id) is not None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def _write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _require(kiosk_dir: Path, design_id: str) -> Path:
    path = design_path(kiosk_dir, design_id)
    if path is None:
        raise KeyError(design_id)
    return path


def new_design_data(dark: bool = False) -> dict:
    return {
        "version": 1,
        "background": {"color": "#1a1a1a" if dark else "#ffffff", "image": None},
        "layers": [],
        "updated_at": _now(),
    }


def create_design(kiosk_dir: Path, dark: bool = False) -> str:
    """Make a new empty design and return its id."""
    design_id = secrets.token_urlsafe(16)
    path = designs_dir(kiosk_dir) / design_id
    path.mkdir(parents=True)
    _write_json(path / DESIGN_FILE, new_design_data(dark))
    return design_id


def load_design(kiosk_dir: Path, design_id: str) -> dict:
    """The design JSON. Raises KeyError for an unknown id."""
    path = _require(kiosk_dir, design_id)
    return json.loads((path / DESIGN_FILE).read_text(encoding="utf-8"))


def save_design(kiosk_dir: Path, design_id: str, design: object) -> dict:
    """Store design JSON, stamping updated_at. Returns what was stored.
    Raises KeyError for an unknown id, DesignError for a non-object or one
    over 1 MB."""
    path = _require(kiosk_dir, design_id)
    if not isinstance(design, dict):
        raise DesignError("design must be a JSON object")
    stored = {**design, "updated_at": _now()}
    text = json.dumps(stored)
    if len(text.encode("utf-8")) > MAX_DESIGN_BYTES:
        raise DesignError("design is too big")
    tmp = path / (DESIGN_FILE + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path / DESIGN_FILE)
    return stored


def design_updated_at(kiosk_dir: Path, design_id: str) -> str | None:
    """The updated_at text of a design, or None if missing or unreadable."""
    try:
        value = load_design(kiosk_dir, design_id).get("updated_at")
    except (KeyError, OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def save_png(kiosk_dir: Path, design_id: str, data: bytes) -> None:
    """Store slide.png. Raises DesignError unless data starts with the PNG
    signature (or is over the upload cap)."""
    path = _require(kiosk_dir, design_id)
    if not data.startswith(PNG_SIGNATURE):
        raise DesignError("not a PNG")
    if len(data) > MAX_UPLOAD_BYTES:
        raise DesignError("image is too big")
    _write_bytes(path / SLIDE_FILE, data)


def image_extension(data: bytes) -> str | None:
    """png, jpg, gif or webp by magic bytes, else None."""
    if data.startswith(PNG_SIGNATURE):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def store_upload(kiosk_dir: Path, design_id: str, data: bytes) -> str:
    """Store an uploaded image and return its name (img-<random>.<ext>).
    Raises DesignError for over 10 MB or a type that is not PNG, JPEG, GIF
    or WebP."""
    path = _require(kiosk_dir, design_id)
    if len(data) > MAX_UPLOAD_BYTES:
        raise DesignError("image is too big")
    ext = image_extension(data)
    if ext is None:
        raise DesignError("not a PNG, JPEG, GIF or WebP image")
    name = f"img-{secrets.token_urlsafe(9)}.{ext}"
    _write_bytes(path / name, data)
    return name


def design_file(kiosk_dir: Path, design_id: str, name: str) -> Path | None:
    """Path of slide.png or a stored upload, or None if the name is not
    safe or the file is missing."""
    path = design_path(kiosk_dir, design_id)
    if path is None or not isinstance(name, str):
        return None
    if name != SLIDE_FILE and not UPLOAD_NAME_RE.match(name):
        return None
    found = path / name
    return found if found.is_file() else None


def copy_design(kiosk_dir: Path, design_id: str) -> str:
    """Copy a design (layers, background and every image, but not slide.png)
    into a new design and return the new id."""
    src = _require(kiosk_dir, design_id)
    new_id = secrets.token_urlsafe(16)
    dest = designs_dir(kiosk_dir) / new_id
    dest.mkdir(parents=True)
    for item in src.iterdir():
        if item.is_file() and UPLOAD_NAME_RE.match(item.name):
            shutil.copyfile(item, dest / item.name)
    design = load_design(kiosk_dir, design_id)
    design["updated_at"] = _now()
    _write_json(dest / DESIGN_FILE, design)
    return new_id


def list_recent(kiosk_dir: Path, limit: int = RECENT_LIMIT) -> list[dict]:
    """The most recently saved designs that have a slide.png, newest first,
    as [{id, updated_at}]."""
    root = designs_dir(kiosk_dir)
    if not root.is_dir():
        return []
    found = []
    for path in root.iterdir():
        if not path.is_dir() or not is_valid_id(path.name) or not (path / SLIDE_FILE).is_file():
            continue
        updated = design_updated_at(kiosk_dir, path.name)
        if updated is None:
            continue
        found.append({"id": path.name, "updated_at": updated})
    found.sort(key=lambda d: d["updated_at"], reverse=True)
    return found[:limit]


def delete_design(kiosk_dir: Path, design_id: str) -> bool:
    """Remove a design folder. True if there was one."""
    path = design_path(kiosk_dir, design_id)
    if path is None:
        return False
    shutil.rmtree(path, ignore_errors=True)
    return True
