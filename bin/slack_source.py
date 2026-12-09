"""
slack_source.py

Slack ingestion for Mess TV Bot: pure message-classification and
state-management helpers, plus a thin urllib-based Slack Web API
client. Imported by refresh.py; also unit-tested directly.
"""
from __future__ import annotations

import dateparser
import designs
import fcntl
import html
import json
import logging
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

log = logging.getLogger("kiosk.slack")

IMAGE_FILETYPES = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif"}
# Images in this set need converting to a browser-displayable format before
# they can go in the manifest -- see render_heic_images() in refresh.py.
IMAGE_FILETYPES_NEEDING_CONVERSION = {"heic", "heif"}
VIDEO_FILETYPES = {"mp4", "mov", "webm", "m4v"}
PDF_FILETYPE = "pdf"
# "remove" is the only removal trigger word -- aliases like "cancel"/
# "delete"/"undo" used to also work but were dropped as unnecessary
# surface area (one word to document and recognize, not four).
COMMAND_WORDS = ("remove",)

# A short new top-level message starting with "help" or "remove" is almost
# certainly someone testing the bot or confused about how to remove a post,
# not content meant for the display -- see is_help_trigger().
HELP_TRIGGER_RE = re.compile(r"^(help|remove)\b", re.IGNORECASE)
HELP_TRIGGER_MAX_LEN = 30

# "list" (or "what's on") as a whole new top-level message asks for a reply
# listing everything currently on the display -- see is_list_trigger().
# Whole-message match only, unlike HELP_TRIGGER_RE's starts-with: "What's on
# tonight: quiz at 7" is exactly how a real notice might begin.
LIST_TRIGGER_RE = re.compile(r"^(list|what['\u2019]?s on)\s*\??$", re.IGNORECASE)

# Dates/times shown to humans (Slack messages) are always in this zone,
# switching between GMT/BST automatically -- everything is still stored
# internally as UTC-aware datetimes/ISO strings.
LOCAL_TZ = ZoneInfo("Europe/London")

# Slack "subtype" values for channel housekeeping events (joins, topic
# changes, pins, edits, ...) rather than actual posted content. These
# carry non-empty "text" but aren't things a person meant to put on the
# display, and Slack won't let a bot thread-reply to most of them anyway.
SYSTEM_SUBTYPES = {
    "channel_join", "channel_leave", "channel_topic", "channel_purpose",
    "channel_name", "channel_archive", "channel_unarchive",
    "group_join", "group_leave", "group_topic", "group_purpose", "group_name",
    "group_archive", "group_unarchive",
    "pinned_item", "unpinned_item", "bot_add", "bot_remove",
    "message_changed", "message_deleted", "message_replied", "thread_broadcast",
    "reminder_add",
}


class SlackAPIError(RuntimeError):
    pass


class SlackRateLimitedError(SlackAPIError):
    """Slack responded 429, or {"ok": false, "error": "ratelimited"}.
    `retry_after` is the seconds Slack asked us to wait (from the
    Retry-After header), or None if that wasn't available."""

    def __init__(self, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after


# --------------------------------------------------------------------------
# Pure helpers (no network) -- unit tested directly.
# --------------------------------------------------------------------------

def classify_message(msg: dict, bot_user_id: str = "") -> str:
    """Return 'attachment', 'text', or 'ignored' for a raw Slack message dict."""
    if msg.get("bot_id"):
        return "ignored"
    if bot_user_id and msg.get("user") == bot_user_id:
        return "ignored"
    if msg.get("subtype") in SYSTEM_SUBTYPES:
        return "ignored"
    if extract_attachment(msg) is not None:
        return "attachment"
    if (msg.get("text") or "").strip():
        return "text"
    return "ignored"


def unwrap_forward(msg: dict) -> dict:
    """If `msg` forwards another Slack post, return it as if the forwarder
    had posted that post's text and files themselves; otherwise return it
    unchanged. A forward's own "text" is only the forwarder's note, which
    is deliberately dropped -- the forwarded post goes in an attachment
    marked is_share, with files in the same shape as a normal message's.
    A pasted message link also unfurls (is_msg_unfurl) but has no
    is_share, and the poster's own comment is what they meant there."""
    share = next((a for a in msg.get("attachments") or [] if a.get("is_share")), None)
    if share is None:
        return msg
    return {**msg, "text": share.get("text") or "", "files": share.get("files") or []}


def forward_note(msg: dict) -> str | None:
    """The forwarder's own note on a forward ("" if they wrote none), or
    None if `msg` isn't a forward. unwrap_forward() drops the note; this is
    read only for an `until <date>` instruction (see parse_until)."""
    if not any(a.get("is_share") for a in msg.get("attachments") or []):
        return None
    return msg.get("text") or ""


def extract_attachment(msg: dict) -> dict | None:
    """Return {'url', 'filetype', 'name'} for the first image/PDF file on
    the message, or None if it has no recognized attachment."""
    attachments = extract_attachments(msg)
    return attachments[0] if attachments else None


def extract_attachments(msg: dict) -> list[dict]:
    """Return {'url', 'filetype', 'name', 'id'} for every image/video/PDF
    file on the message, in Slack's own order. Empty list if it has none."""
    attachments = []
    for f in msg.get("files", []) or []:
        filetype = (f.get("filetype") or "").lower()
        if filetype in IMAGE_FILETYPES or filetype in VIDEO_FILETYPES or filetype == PDF_FILETYPE:
            attachments.append({
                "url": f.get("url_private_download") or f.get("url_private"),
                "filetype": filetype,
                "name": f.get("name", "file"),
                "id": f.get("id"),
            })
    return attachments


# Image/PDF are the only file kinds that can actually be shown on the
# display. Video is "recognized" (extract_attachments includes it) but
# never displayable -- see _unsupported_attachment_reason.
DISPLAYABLE_FILETYPES = IMAGE_FILETYPES | {PDF_FILETYPE}


DEFAULT_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024


def _unsupported_attachment_reason(msg: dict, max_bytes: int = DEFAULT_MAX_ATTACHMENT_BYTES) -> str | None:
    """None if every file attached to msg (if any) can be displayed and is
    within max_bytes. Otherwise a short human-readable reason, for a
    rejection reply -- see the "reject the whole message" handling in
    poll_slack. A file whose type is already unsupported doesn't also get
    flagged for size -- one reason per file is plenty."""
    files = msg.get("files") or []
    bad = sorted({
        (f.get("filetype") or "unknown").lower()
        for f in files
        if (f.get("filetype") or "").lower() not in DISPLAYABLE_FILETYPES
    })
    oversized = any(
        (f.get("filetype") or "").lower() in DISPLAYABLE_FILETYPES
        and isinstance(f.get("size"), (int, float))
        and f["size"] > max_bytes
        for f in files
    )
    # A single PDF (any number of pages) is fine -- single_file_only in
    # poll_slack handles that. Two or more PDFs in one message is rejected
    # outright rather than defining some combined-rendering behaviour for
    # it (e.g. which one's pages come first, do they interleave with other
    # attachments) -- not worth the complexity for a rare case, and the
    # poster has a simple workaround (convert extra PDFs to images and
    # send as a multi-image message instead).
    multiple_pdfs = sum(
        1 for f in files if (f.get("filetype") or "").lower() == PDF_FILETYPE
    ) > 1
    if not bad and not oversized and not multiple_pdfs:
        return None
    video_exts = [ext for ext in bad if ext in VIDEO_FILETYPES]
    other_exts = [ext for ext in bad if ext not in VIDEO_FILETYPES]
    reasons = []
    if video_exts:
        reasons.append("video isn't supported yet")
    if other_exts:
        verb = "isn't" if len(other_exts) == 1 else "aren't"
        reasons.append(f"{'/'.join('.' + e for e in other_exts)} {verb} supported")
    if multiple_pdfs:
        reasons.append("multiple PDFs in one message aren't supported (try converting them to images instead)")
    if oversized:
        max_mb = max_bytes / (1024 * 1024)
        reasons.append(f"the file is too large (max {max_mb:g}MB)")
    return " and ".join(reasons)


@dataclass
class RemovalCommand:
    # None means the trigger word was recognized but the phrase after it
    # couldn't be understood as a date -- distinct from a *bare* trigger
    # word, which means "now" (see parse_command). poll_slack treats
    # remove_at=None as "tell them we didn't understand, leave the
    # existing schedule alone" rather than silently removing immediately.
    remove_at: datetime | None


def _normalize_date_phrase(phrase: str) -> str:
    """Rewrite phrasings dateparser gets wrong into ones it gets right.
    "at 2200" -> "at 22:00": dateparser reads a bare 4-digit number as a
    year (or silently drops it after "today"/"tomorrow"), so only rewrite
    it after "at", where it can't be a year. "tonight" -> "today":
    dateparser doesn't know "tonight" at all."""
    phrase = re.sub(r"\bat\s+([01]\d|2[0-3])([0-5]\d)\b", r"at \1:\2", phrase, flags=re.IGNORECASE)
    return re.sub(r"\btonight\b", "today", phrase, flags=re.IGNORECASE)


def parse_command(text: str, now: datetime) -> RemovalCommand | None:
    """Return a RemovalCommand if `text` contains a removal trigger word,
    else None. A bare trigger word (no phrase after it) means "remove
    now". A trigger word followed by a phrase that can't be parsed as a
    date returns RemovalCommand(remove_at=None) -- see its docstring."""
    if not text:
        return None
    lowered = text.lower()
    match = None
    for word in COMMAND_WORDS:
        m = re.search(rf"\b{word}\b", lowered)
        if m and (match is None or m.start() < match.start()):
            match = m
    if match is None:
        return None

    rest = (text[:match.start()] + text[match.end():]).strip()
    if not rest or rest.lower() == "now":
        return RemovalCommand(remove_at=now)

    return RemovalCommand(remove_at=_parse_date_phrase(rest, now))


def _dateparse_local(phrase: str, naive_local_base: datetime) -> datetime | None:
    # Day-first, as in the UK: without DATE_ORDER, "11/12/26" came out as
    # 12 Nov 2126.
    return dateparser.parse(_normalize_date_phrase(phrase), settings={
        "PREFER_DATES_FROM": "future",
        "RELATIVE_BASE": naive_local_base,
        "DATE_ORDER": "DMY",
    })


def _to_utc(naive_local: datetime) -> datetime:
    if naive_local.tzinfo is None:
        naive_local = naive_local.replace(tzinfo=LOCAL_TZ)
    # Stored/compared as UTC like every other timestamp in this app --
    # LOCAL_TZ only decides how bare text like "10am" is interpreted.
    return naive_local.astimezone(timezone.utc)


_EXPLICIT_MIDNIGHT_RE = re.compile(r"\b(midnight|0?0[:.]00|12\s*am)\b", re.IGNORECASE)
# "in 2 hours", "30 mins", "30 seconds" -- a relative time of day, not just
# a day. (Seconds were missing: "take over for 30 seconds" meant 23:59.)
_HOURS_OR_MINUTES_RE = re.compile(r"\d\s*(h|hrs?|hours?|m|mins?|minutes?|s|secs?|seconds?)\b", re.IGNORECASE)


def _parse_date_phrase(phrase: str, now: datetime) -> datetime | None:
    """A user-typed date/time phrase (`remove <phrase>`, `until <phrase>`)
    as a UTC datetime, or None if it can't be understood or is in the past.
    A phrase with no time of day ("11 Dec", "Friday", "tomorrow", "in 1
    week") means the END of that day, 23:59 London: "until 11 Dec" for a
    party on the 11th must still be up on the 11th, and dateparser alone
    gives 00:00 -- the night before."""
    # Typed dates/times have no timezone, and mean London time when they
    # do -- parse relative to (and localize into) LOCAL_TZ rather than
    # UTC, so "remove 10am" means 10am in London, not 10am UTC.
    naive_local_now = now.astimezone(LOCAL_TZ).replace(tzinfo=None)
    parsed = _dateparse_local(phrase, naive_local_now)
    if parsed is None:
        return None
    # dateparser has no "was a time given?" flag. A relative phrase takes
    # its time of day from the base, so parsing again from a base 12 hours
    # off shows it; an absolute date with no time comes out as 00:00.
    # "in 2 hours" also moves with the base, but names a time, so it's
    # excluded explicitly.
    reparsed = _dateparse_local(phrase, naive_local_now + timedelta(hours=12))
    no_time_given = not _HOURS_OR_MINUTES_RE.search(phrase) and (
        (reparsed is not None and reparsed.time() != parsed.time())
        or (parsed.time() == datetime.min.time() and not _EXPLICIT_MIDNIGHT_RE.search(phrase))
    )
    if no_time_given:
        parsed = parsed.replace(hour=23, minute=59, second=0, microsecond=0)
    elif parsed == naive_local_now:
        # Landing exactly on the current moment with a time "given" means
        # dateparser threw part of the phrase away -- treat it as not
        # understood rather than removing immediately (live bug: "remove
        # today at 2200" took a post down at 17:48).
        return None
    result = _to_utc(parsed)
    return result if result > now else None


# The whole message, any case: "until <date>", "show until <date>" or
# "show now until <date>", optionally ending with a full stop or "!".
UNTIL_RE = re.compile(r"^(?:show\s+(?:now\s+)?)?until\s+(\S.*?)[.!]?$", re.IGNORECASE)


@dataclass
class UntilInstruction:
    text: str  # the whole message, stripped -- quoted back if not understood
    phrase: str  # just the date part, e.g. "11 Dec 26"
    # None: shaped like an instruction, but the date wasn't understood (or
    # is in the past). The caller then treats the text as ordinary content.
    remove_at: datetime | None


def parse_until(text: str | None, now: datetime) -> UntilInstruction | None:
    """An UntilInstruction if `text` is, in its entirety, `until <date>`
    (optionally `show`/`show now` first), else None. Whole-message only,
    like the list trigger, so a real caption that merely mentions "until"
    is never read as an instruction."""
    stripped = (text or "").strip()
    match = UNTIL_RE.match(stripped)
    if match is None:
        return None
    phrase = match.group(1).strip()
    return UntilInstruction(text=stripped, phrase=phrase, remove_at=_parse_date_phrase(phrase, now))


# The whole message, any case, on one line: "take over" / "takeover" /
# "take-over", optionally "for <duration>" or "until <date/time>", and an
# optional trailing full stop or "!". Whole-message for the same reason as
# UNTIL_RE: "Who'll take over the bar rota?" is a real caption.
TAKEOVER_RE = re.compile(r"^take[ \t-]?over(?:[ \t]+(for|until)[ \t]+(\S[^\n]*?))?[.!]?$", re.IGNORECASE)
TAKEOVER_DEFAULT = timedelta(hours=1)
# "<number> <word starting m/h>" -- the whole duration -- read as minutes/hours.
_TAKEOVER_UNIT_RE = re.compile(r"^(\d+)\s*([mh][a-z]*)$", re.IGNORECASE)
_TAKEOVER_UNITS = {"m": "minutes", "h": "hours"}
TAKEOVER_MAX = timedelta(hours=24)


@dataclass
class TakeoverInstruction:
    text: str  # the whole message, stripped -- quoted back if not understood
    phrase: str | None  # "for 2 hours" / "until 10pm" as typed; None for a bare "take over"
    # UTC. None: a phrase was given but not understood (or is in the past) --
    # the caller then treats the text as an ordinary caption, like `until`,
    # so "Takeover for charity!" never hides the rotation.
    remove_at: datetime | None
    capped: bool  # True: the requested end was beyond TAKEOVER_MAX, so clamped
    # False: the time couldn't be read but had a number in it ("for 10
    # blorps"), so it's still a takeover, for TAKEOVER_DEFAULT.
    understood: bool = True


def parse_takeover(text: str | None, now: datetime) -> TakeoverInstruction | None:
    """A TakeoverInstruction if `text` is, in its entirety, a takeover
    request, else None. `now` is the moment durations count from -- the
    caller passes the post's own time, so a takeover only seen later (bot
    down, reconnecting) doesn't run long after the event."""
    stripped = (text or "").strip()
    match = TAKEOVER_RE.match(stripped)
    if match is None:
        return None
    word, rest = match.group(1), match.group(2)
    if word is None:
        return TakeoverInstruction(stripped, None, now + TAKEOVER_DEFAULT, capped=False)
    rest = rest.strip()
    phrase = f"{word.lower()} {rest}"
    if word.lower() == "for":
        # dateparser understands "in 2 hours" but not "for 2 hours" -- nor a
        # misspelt unit (real post: "take over for 10 mintes").
        rest = _TAKEOVER_UNIT_RE.sub(lambda m: f"{m.group(1)} {_TAKEOVER_UNITS[m.group(2)[0].lower()]}", rest)
        parsed = _parse_date_phrase(f"in {rest}", now)
    else:
        parsed = _parse_date_phrase(rest, now)
    if parsed is None:
        # A number means they meant a time, so still take over ("Takeover
        # for charity!" has none, and stays an ordinary caption).
        if re.search(r"\d", rest):
            return TakeoverInstruction(stripped, phrase, now + TAKEOVER_DEFAULT, capped=False, understood=False)
        return TakeoverInstruction(stripped, phrase, None, capped=False)
    if parsed > now + TAKEOVER_MAX:
        return TakeoverInstruction(stripped, phrase, now + TAKEOVER_MAX, capped=True)
    return TakeoverInstruction(stripped, phrase, parsed, capped=False)


def _describe_interval(target: datetime, now: datetime) -> str:
    """Human-friendly relative description of how far target is from now,
    e.g. "in 3 days", "in 1 hour" -- shown alongside an absolute date/time
    in a reply so a poster doesn't have to do the arithmetic themselves.
    A day or more away counts London CALENDAR days, as people do: a reply
    sent seconds after a post with a 7-day expiry is 6 days 23:59:5x
    away, and flooring that said "in 6 days" (live); plain rounding
    instead made an end-of-day "remove in 1 week" (7d23h) "in 8 days".
    Under a day, hours/minutes rounded to the nearest."""
    seconds = (target - now).total_seconds()
    if seconds <= 0:
        return "now"

    def nearest(unit_seconds: int) -> int:
        return int(seconds / unit_seconds + 0.5)  # half up, not banker's

    def plural(n: int, unit: str) -> str:
        return f"in {n} {unit}" + ("" if n == 1 else "s")

    # Choose the unit by the rounded value, so 23h59m is "1 day", not "24 hours".
    days = (target.astimezone(LOCAL_TZ).date() - now.astimezone(LOCAL_TZ).date()).days
    if nearest(3600) >= 24 and days >= 1:  # nearly a day away can still be today
        return plural(days, "day")
    if nearest(60) >= 60:
        return plural(nearest(3600), "hour")
    if nearest(60) >= 1:
        return plural(nearest(60), "minute")
    return "in under a minute"


def is_help_trigger(text: str) -> bool:
    """True for a short new message that starts with 'help' or 'remove' --
    almost certainly someone testing the bot or trying (in the wrong
    place) to remove a post, not real signage content. A longer message
    that happens to start with one of these words is left alone."""
    stripped = (text or "").strip()
    if not stripped or len(stripped) > HELP_TRIGGER_MAX_LEN:
        return False
    return bool(HELP_TRIGGER_RE.match(stripped))


def help_trigger_reply(cfg: SlackConfig, text: str, user_id: str | None,
                       posted_at_dt: datetime) -> str:
    """Reply to a new message caught by is_help_trigger(). Someone who asked
    for `help` gets just the help text -- that's what they expect. A
    misplaced `remove ...` gets misplaced_remove_reply() instead."""
    if (text or "").strip().lower().startswith("remove"):
        return misplaced_remove_reply(user_id)
    return build_help_text(cfg, posted_at_dt)


def misplaced_remove_reply(user_id: str | None) -> str:
    """Reply to `remove ...` posted as a new message instead of in a post's
    thread. Says what the bot did with it: without this, the poster (and
    anyone else in the thread) can't tell whether it went on the display,
    and likely thinks a post is now coming down. Bold, with an emoji and an
    @-mention of the poster, so it isn't missed."""
    subject = f"<@{user_id}> This message" if user_id else "This message"
    return (
        f":no_entry_sign: *{subject} won't be shown on the Mess TV as it looks "
        "like a command.* \n\nTo remove a post, find it "
        "in the channel and reply `remove` in its thread."
    )


def misplaced_until_reply(user_id: str | None, phrase: str) -> str:
    """Reply to a text-only `until <date>` new message: there's nothing to
    show, so it's almost certainly meant for a post that's already up --
    and that's what a `remove <date>` thread reply does."""
    subject = f"<@{user_id}> This message" if user_id else "This message"
    return (
        f":no_entry_sign: *{subject} won't be shown on the Mess TV as it looks "
        "like a command.* \n\nTo change how long a post stays up, find it "
        f"in the channel and reply `remove {phrase}` in its thread."
    )


TAKEOVER_REJECTED_REPLY = (
    "Sorry, this post wasn't added -- a takeover needs exactly one image, "
    "with `take over` (optionally `for 2 hours` or `until 10pm`) as its only text."
)
TAKEOVER_ALREADY_ENDED_REPLY = (
    "Sorry, this takeover wasn't shown -- it had already ended by the time I saw it."
)


def takeover_replaced_reply(new_permalink: str | None) -> str:
    """Reply in an old takeover's thread when a newer one replaces it."""
    newer = f"<{new_permalink}|a newer takeover>" if new_permalink else "a newer takeover"
    return f"Taken off the display: replaced by {newer}."


def _is_single_image(msg: dict) -> bool:
    attachments = extract_attachments(msg)
    return len(attachments) == 1 and attachments[0]["filetype"] in IMAGE_FILETYPES


def is_list_trigger(text: str) -> bool:
    """True for a new message that is nothing but 'list' or "what's on"
    (any case, optional trailing '?') -- a request for the list of what's
    currently on the display, not signage content."""
    return bool(LIST_TRIGGER_RE.match((text or "").strip()))


# Public end-user docs (docs/ in this repo, published via GitHub Pages) --
# a fixed public URL, unrelated to cfg.server_url (that's this deployment's
# own LAN address, e.g. for the admin interface below).
DOCS_URL = "https://d6y.github.io/messtvbot/"


def build_help_text(cfg: SlackConfig, posted_at_dt: datetime) -> str:
    interval = "1 day" if cfg.ttl_days == 1 else f"{cfg.ttl_days} days"
    # Deliberately NOT tied to cfg.ttl_days -- this is just illustrating the
    # accepted date format, and a date that happens to match the real TTL
    # expiry reads as confusing/redundant rather than illustrative.
    example_remove_at = (posted_at_dt + timedelta(days=1)).astimezone(LOCAL_TZ)
    return (
        "Messages posted here appear on the Mess TV. You can send text, "
        f"images or a combination of both. Each message is shown for {interval}.\n\n"
        f"To remove at a different time: reply `remove now` or, for example, "
        f"`remove {example_remove_at:%-d %b}`, `remove tomorrow`, etc.\n\n"
        "To see what's on the display now: send `list` as a new message.\n\n"
        "To design a slide with text, pictures and QR codes: send `new slide` as a new message.\n\n"
        "For a live event: post one image with the text `take over` (or "
        "`take over for 2 hours`, `take over until 10pm`) to show only that image, "
        "for 1 hour by default. A new takeover replaces the current one.\n\n"
        f"More help: <{DOCS_URL}|{DOCS_URL}>.\n\n"
        f"There's also an admin interface at {cfg.server_url}/admin.\n\n"
        f"If I'm broken, please contact `{cfg.admin_contact}`."
    )


def local_filename(ts: str, filetype: str, index: int | None = None) -> str:
    if index is None:
        return f"slack-{ts}.{filetype}"
    return f"slack-{ts}-{index}.{filetype}"


# Shortcode -> codepoints lookup, generated by generate_emoji_shortcodes.py
# from iamcal/emoji-data -- not the `emoji` PyPI package. That package's
# aliases are CLDR-based and diverge from Slack's own shortcode naming in
# several different, inconsistent ways (a spelled-out number where Slack
# uses a numeral; underscores where Slack uses a hyphen; role-then-gender
# naming where Slack is gender-then-role, or vice versa depending which of
# the package's own lookup tables happens to have the entry; almost no
# coverage of two-letter country flags at all). emoji-data's `short_names`
# match Slack's shortcodes directly -- same spelling, same hyphens -- since
# Slack's own emoji picker is historically built on this same dataset, so
# this is a plain lookup rather than a growing pile of special cases.
# Each entry's "tones" (if present) already has skin-tone variants in the
# correct composed order (base codepoint, then modifier, then any
# ZWJ-joined parts) -- no ordering logic needed here either.
_EMOJI_SHORTCODES_PATH = Path(__file__).parent / "emoji_shortcodes.json"
_EMOJI_SHORTCODES: dict = json.loads(_EMOJI_SHORTCODES_PATH.read_text())

_SHORTCODE_WITH_OPTIONAL_SKIN_TONE_RE = re.compile(
    r":([a-zA-Z0-9_+-]+):(?::skin-tone-([2-6]):)?"
)


def _codepoints_to_str(unified: str) -> str:
    return "".join(chr(int(cp, 16)) for cp in unified.split("-"))


def convert_emoji_shortcodes(text: str) -> str:
    """Convert Slack-style `:shortcode:` emoji (including `:skin-tone-N:`
    modifiers) into real unicode emoji. Unrecognized shortcodes are left
    as-is rather than dropped."""
    def replace(m: re.Match) -> str:
        name, tone = m.group(1), m.group(2)
        entry = _EMOJI_SHORTCODES.get(name)
        if entry is None:
            # Unrecognized shortcode -- leave the whole match (including
            # any trailing :skin-tone-N:) untouched rather than silently
            # dropping part of it.
            return m.group(0)
        if tone:
            toned = entry.get("tones", {}).get(tone)
            if toned:
                return _codepoints_to_str(toned)
        return _codepoints_to_str(entry["unified"])
    return _SHORTCODE_WITH_OPTIONAL_SKIN_TONE_RE.sub(replace, text)


# Slack's <@USERID>, <@USERID|label>, <#CHANNELID|name>, <!here>,
# <!subteam^ID|label>, etc -- NOT <url>/<url|label> links, which are
# handled client-side (see slackMrkdwnToHtml in web/app.js).
_MENTION_RE = re.compile(r"<([@#!])([^|>]+)(?:\|([^>]*))?>")


def resolve_mentions(text: str, api: "SlackAPI") -> str:
    """Replace Slack's <@USERID>/<#CHANNELID|name>/<!here>-style mention
    syntax with human-readable text. A user mention with no embedded label
    costs one (cached) users.info lookup, and likewise a channel mention
    with no embedded label costs one (cached) conversations.info lookup --
    everything else is resolved from what Slack already included in the
    text."""
    def replace(m: re.Match) -> str:
        sigil, ident, label = m.group(1), m.group(2), m.group(3)
        if sigil == "@":
            if label:
                return f"@{label}"
            try:
                return f"@{api.user_name(ident)}"
            except SlackAPIError as exc:
                log.error("Failed to resolve mentioned user %s: %s", ident, exc)
                return f"@{ident}"
        if sigil == "#":
            if label:
                return f"#{label}"
            try:
                return f"#{api.channel_name(ident)}"
            except SlackAPIError as exc:
                log.error("Failed to resolve mentioned channel %s: %s", ident, exc)
                return f"#{ident}"
        # "!" covers @here/@channel/@everyone and subteam (user group)
        # mentions -- Slack always embeds a usable label for these except
        # the plain here/channel/everyone trio.
        if ident in ("here", "channel", "everyone"):
            return f"@{ident}"
        return label if label else m.group(0)

    return _MENTION_RE.sub(replace, text)


def load_state(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        log.error("Corrupt Slack state file %s: %s -- starting from empty state", path, exc)
        return {}


def save_state(state: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".slack-state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(state, fh, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)


@contextmanager
def state_lock(path: Path):
    """Exclusive lock guarding read-modify-write access to `path` (e.g.
    slack-state.json) across the refresh tick and the admin server, which
    run as separate processes and can both write it."""
    lock_path = path.parent / (path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def append_audit(path: Path, event: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        fh.write(json.dumps(event) + "\n")


def sweep_expired(state: dict, now: datetime) -> list[str]:
    """Mark active entries whose remove_at has passed as 'expired' in place.
    Returns local_files paths whose entries just expired, for the
    caller to delete from disk."""
    files_to_delete: list[str] = []
    for entry in state.values():
        if entry["status"] != "active":
            continue
        remove_at = datetime.fromisoformat(entry["remove_at"])
        if remove_at <= now:
            entry["status"] = "expired"
            files_to_delete.extend(entry.get("local_files", []))
    return files_to_delete


def sorted_active_entries(state: dict) -> list[tuple[str, dict]]:
    """Active entries as (ts, entry) pairs, oldest posted_at first."""
    active = [(ts, entry) for ts, entry in state.items() if entry["status"] == "active"]
    active.sort(key=lambda pair: pair[1]["posted_at"])
    return active


# --------------------------------------------------------------------------
# Slack Web API client and poll orchestration.
# --------------------------------------------------------------------------

@dataclass
class SlackConfig:
    token: str
    channel: str
    ttl_days: int
    bot_user_id: str = ""
    server_url: str = "http://localhost:8420"
    admin_contact: str = "@richard"
    max_images: int = 6
    max_attachment_bytes: int = DEFAULT_MAX_ATTACHMENT_BYTES


class SlackAPI(Protocol):
    def history(self, channel: str, oldest: str) -> list[dict]: ...
    def replies(self, channel: str, thread_ts: str) -> list[dict]: ...
    def user_name(self, user_id: str) -> str: ...
    def channel_name(self, channel_id: str) -> str: ...
    def download(self, url: str, dest_path: Path) -> None: ...
    def post_message(self, channel: str, text: str, thread_ts: str | None = None,
                     reply_broadcast: bool = False, blocks: list[dict] | None = None) -> str | None: ...
    def auth_test(self) -> str: ...
    def workspace_url(self) -> str: ...


class SlackWebAPI:
    """urllib-based Slack Web API client. No pip dependencies."""

    BASE_URL = "https://slack.com/api/"

    def __init__(self, token: str):
        self.token = token
        self._user_cache: dict[str, str] = {}
        self._channel_cache: dict[str, str] = {}
        self._workspace_url: str | None = None

    def _call(self, method: str, params: dict) -> dict:
        url = self.BASE_URL + method
        data = urllib.parse.urlencode(params).encode()
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry_after = self._parse_retry_after(exc.headers)
                log.warning("Slack rate-limited %s (HTTP 429), retry after %ss", method, retry_after)
                raise SlackRateLimitedError(f"{method} rate-limited (429)", retry_after=retry_after) from exc
            raise SlackAPIError(f"{method} request failed: {exc}") from exc
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise SlackAPIError(f"{method} request failed: {exc}") from exc
        if not payload.get("ok"):
            if payload.get("error") == "ratelimited":
                log.warning("Slack rate-limited %s (ok=false, error=ratelimited)", method)
                raise SlackRateLimitedError(f"{method} rate-limited (ratelimited)")
            raise SlackAPIError(f"{method} failed: {payload.get('error')}")
        return payload

    @staticmethod
    def _parse_retry_after(headers) -> int | None:
        value = headers.get("Retry-After") if headers else None
        if value is None:
            return None
        try:
            return int(value)
        except ValueError:
            return None

    def history(self, channel: str, oldest: str) -> list[dict]:
        messages: list[dict] = []
        cursor = ""
        while True:
            params = {"channel": channel, "oldest": oldest, "limit": "200"}
            if cursor:
                params["cursor"] = cursor
            payload = self._call("conversations.history", params)
            messages.extend(payload.get("messages", []))
            cursor = payload.get("response_metadata", {}).get("next_cursor", "")
            if not cursor:
                break
        return messages

    def replies(self, channel: str, thread_ts: str) -> list[dict]:
        payload = self._call("conversations.replies", {"channel": channel, "ts": thread_ts})
        return payload.get("messages", [])[1:]  # first item is the parent message itself

    def user_name(self, user_id: str) -> str:
        if user_id in self._user_cache:
            return self._user_cache[user_id]
        payload = self._call("users.info", {"user": user_id})
        user = payload.get("user", {})
        name = user.get("real_name") or user.get("name") or user_id
        self._user_cache[user_id] = name
        return name

    def channel_name(self, channel_id: str) -> str:
        if channel_id in self._channel_cache:
            return self._channel_cache[channel_id]
        payload = self._call("conversations.info", {"channel": channel_id})
        name = payload.get("channel", {}).get("name") or channel_id
        self._channel_cache[channel_id] = name
        return name

    def download(self, url: str, dest_path: Path) -> None:
        req = urllib.request.Request(url)
        req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
        except (urllib.error.URLError, OSError) as exc:
            raise SlackAPIError(f"download failed: {exc}") from exc
        Path(dest_path).write_bytes(data)

    def post_message(self, channel: str, text: str, thread_ts: str | None = None,
                     reply_broadcast: bool = False, blocks: list[dict] | None = None) -> str | None:
        """Post a message and return its ts (None if Slack gave none)."""
        params = {"channel": channel, "text": text}
        if thread_ts:
            params["thread_ts"] = thread_ts
            if reply_broadcast:
                params["reply_broadcast"] = "true"
        if blocks is not None:
            params["blocks"] = json.dumps(blocks)
        return self._call("chat.postMessage", params).get("ts")

    def auth_test(self) -> str:
        payload = self._call("auth.test", {})
        return payload.get("user_id", "")

    def workspace_url(self) -> str:
        """This workspace's base URL (e.g. https://example.slack.com/), for
        building message permalinks -- see message_permalink()."""
        if self._workspace_url is None:
            self._workspace_url = self._call("auth.test", {}).get("url", "")
        return self._workspace_url


def _post_safe(api: SlackAPI, channel: str, text: str, thread_ts: str | None = None,
               reply_broadcast: bool = False, blocks: list[dict] | None = None) -> None:
    """post_message wrapper that never raises -- a failed acknowledgement
    shouldn't break the poll tick. If `blocks` are given and Slack rejects
    the post (one invalid block fails the whole message), it's retried as
    plain `text` rather than dropped."""
    if blocks is not None:
        try:
            api.post_message(channel, text, thread_ts=thread_ts, reply_broadcast=reply_broadcast,
                             blocks=blocks)
            return
        except SlackAPIError as exc:
            log.warning("Slack rejected a post with blocks, retrying as plain text: %s", exc)
    try:
        api.post_message(channel, text, thread_ts=thread_ts, reply_broadcast=reply_broadcast)
    except SlackAPIError as exc:
        log.error("Failed to post Slack acknowledgement: %s", exc)


def _truncate(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _describe_entry(entry: dict) -> str:
    if entry["kind"] == "text":
        return _truncate(entry.get("text", ""))
    if entry.get("local_files"):
        filename = Path(entry["local_files"][0]).name
        caption = entry.get("text")
        return f"{_truncate(caption)} ({filename})" if caption else filename
    return "attachment"


def _describe_removed(entry: dict) -> str:
    """What was removed, for the removal notice: the quoted text/caption if
    there is one, else what kind of attachment it was. Never the local
    filename (unlike _describe_entry) -- that's the bot's own download name
    and means nothing to the people reading the channel."""
    text = entry.get("text")
    if text:
        return f'"{_truncate(text)}"'
    files = entry.get("local_files") or []
    if not files:
        return "the attachment"
    if Path(files[0]).suffix.lower() == f".{PDF_FILETYPE}":
        return "the PDF"
    return "the image" if len(files) == 1 else f"the {len(files)} images"


def build_removal_notice(entry: dict, ttl_days: int) -> str:
    """The channel notice for a post that just came off the display. Mentions
    the poster by ID so Slack notifies them; entries from before author_id
    was stored fall back to the plain name."""
    author_id = entry.get("author_id")
    author = f"<@{author_id}>" if author_id else entry["author"]
    if entry.get("remove_reason") == "command":
        reason = f'requested by {entry.get("remove_requested_by", entry["author"])}'
    elif entry.get("remove_reason") == "until":
        reason = "reached the date asked for when it was posted"
    elif entry.get("remove_reason") == "takeover":
        reason = "the takeover ended"
    else:
        reason = f"expired after {ttl_days} days"
    return f"I've removed {_describe_removed(entry)} posted by {author} ({reason})"


def live_entries(state: dict, now: datetime) -> list[dict]:
    """Entries on the display right now, oldest first. An entry already past
    its remove_at is left out even if this tick's sweep hasn't marked it
    expired yet."""
    return [
        entry for _, entry in sorted_active_entries(state)
        if datetime.fromisoformat(entry["remove_at"]) > now
    ]


def message_permalink(workspace_url: str, channel: str, ts: str) -> str:
    """Slack's link to a message, built from its parts rather than one
    chat.getPermalink call per message."""
    return f"{workspace_url.rstrip('/')}/archives/{channel}/p{ts.replace('.', '')}"


# The file types Slack's image block accepts -- anything else (HEIC, WebP,
# BMP) gets a text line instead, since one invalid block makes Slack reject
# the whole message.
SLACK_IMAGE_BLOCK_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif"}
# Slack's cap on blocks in one message.
LIST_MAX_BLOCKS = 50
LIST_EXCERPT_MAX_LINES = 3
LIST_EXCERPT_MAX_CHARS = 200

_SLACK_LINK_RE = re.compile(r"<(https?://[^|>]+)(?:\|([^>]*))?>")


def _slack_escape(text: str) -> str:
    """Escape Slack's three control characters, so stored post text can't be
    read as a link or mention when it's sent back to Slack."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _list_excerpt(text: str) -> str:
    """The first few lines of a post's text, shortened and escaped for a
    Slack reply. Links are reduced to their label (or bare URL) first, so
    shortening can never cut one in half."""
    plain = _SLACK_LINK_RE.sub(lambda m: m.group(2) or m.group(1), text)
    lines = [line.strip() for line in plain.splitlines() if line.strip()]
    kept = "\n".join(lines[:LIST_EXCERPT_MAX_LINES])
    cut = len(lines) > LIST_EXCERPT_MAX_LINES and not kept.endswith("...")
    shortened = _truncate(kept + ("..." if cut else ""), LIST_EXCERPT_MAX_CHARS)
    return _slack_escape(shortened)


def _describe_attachments(entry: dict) -> str:
    files = entry.get("local_files") or []
    if not files:
        return "Attachment"
    if Path(files[0]).suffix.lower() == f".{PDF_FILETYPE}":
        return "PDF"
    return "Image" if len(files) == 1 else f"{len(files)} images"


def _first_image_file_id(entry: dict) -> str | None:
    """Slack file ID of the entry's first image, if Slack can show it in an
    image block. None for entries ingested before file_ids was stored."""
    files = entry.get("local_files") or []
    file_ids = entry.get("file_ids") or []
    if not files or not file_ids or not file_ids[0]:
        return None
    return file_ids[0] if Path(files[0]).suffix.lower() in SLACK_IMAGE_BLOCK_SUFFIXES else None


def build_list_entry(entry: dict, now: datetime, permalink: str | None,
                     number: int) -> tuple[str, list[dict]]:
    """One live post for the `list` reply, as (plain-text line, Block Kit
    blocks), labelled with its `number` in the list. A post with text shows just the text; an image-only post shows
    its first image, straight from Slack by file ID; anything else (a PDF,
    or an image Slack can't show inline) gets a short text label. The last
    block is always the details line: author, removal date and interval,
    and a link to the original post."""
    remove_at_utc = datetime.fromisoformat(entry["remove_at"])
    remove_at_local = remove_at_utc.astimezone(LOCAL_TZ)
    details = (
        f"— {_slack_escape(entry['author'])} · until {remove_at_local:%-d %b %Y %H:%M} "
        f"({_describe_interval(remove_at_utc, now)})"
    )
    if permalink:
        details += f" · <{permalink}|view post>"

    def context(text: str) -> dict:
        return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}

    def section(text: str) -> dict:
        return {"type": "section", "text": {"type": "mrkdwn", "text": text}}

    text = entry.get("text")
    if text:
        excerpt = _list_excerpt(text)
        line = f"{number}. {' / '.join(excerpt.splitlines())} {details}"
        return line, [section(f"*{number}.* {excerpt}"), context(details)]

    label = _describe_attachments(entry)
    line = f"{number}. {label} {details}"
    heading = f"*{number}.*"
    if entry.get("takeover"):
        line = f"{number}. Taking over the display: {label} {details}"
        heading = f"*{number}.* Taking over the display"
    file_id = _first_image_file_id(entry)
    if file_id is None:
        return line, [section(f"*{number}.* _{label}_"), context(details)]
    image_count = len(entry["local_files"])
    extra = f" · first of {image_count} images" if image_count > 1 else ""
    # The number gets its own section rather than being the image block's
    # title: a title is plain text only, so it couldn't be bold like the rest.
    image = {"type": "image", "slack_file": {"id": file_id},
             "alt_text": f"Image posted by {entry['author']}"}
    return line, [section(heading), image, context(details + extra)]


def build_list_messages(entries: list[dict], now: datetime, workspace_url: str,
                        channel: str) -> list[tuple[str, list[dict] | None]]:
    """The `list` reply for these live entries, as (text, blocks) messages
    to post in order. Usually one; a list too long for Slack's block limit
    is split across several, never separating a post from its details line.
    `text` is the complete plain-text version of the same message -- used
    for notifications, and as the fallback if Slack rejects the blocks. An
    empty `workspace_url` just means no "view post" links."""
    if not entries:
        return [("Nothing is on the Mess TV at the moment.", None)]
    heading = f"*On the Mess TV now ({len(entries)}):*"
    chunks: list[tuple[list[str], list[dict]]] = [
        ([heading], [{"type": "section", "text": {"type": "mrkdwn", "text": heading}}])
    ]
    for number, entry in enumerate(entries, start=1):
        permalink = message_permalink(workspace_url, channel, entry["ts"]) if workspace_url else None
        line, blocks = build_list_entry(entry, now, permalink, number)
        lines_so_far, blocks_so_far = chunks[-1]
        if len(blocks_so_far) + len(blocks) > LIST_MAX_BLOCKS:
            chunks.append(([line], blocks))
        else:
            chunks[-1] = (lines_so_far + [line], blocks_so_far + blocks)
    return [("\n".join(lines), blocks) for lines, blocks in chunks]


def reply_with_list(cfg: SlackConfig, state: dict, thread_ts: str, now: datetime,
                    api: SlackAPI) -> None:
    """Post the list of what's currently on the display as a reply in
    `thread_ts`'s thread. Never raises."""
    try:
        workspace_url = api.workspace_url()
    except SlackAPIError as exc:
        log.error("Failed to look up the workspace URL, listing without links: %s", exc)
        workspace_url = ""
    for text, blocks in build_list_messages(live_entries(state, now), now, workspace_url, cfg.channel):
        _post_safe(api, cfg.channel, text, thread_ts=thread_ts, blocks=blocks)


def backfill_entries(state: dict, ttl_days: int) -> dict:
    """Fill in fields added after an entry may have been written, so state
    files from older versions don't crash this tick. Mutates and returns
    `state`. Currently: remove_at/remove_reason (added alongside scheduled
    removal); computed exactly as a freshly-ingested entry gets them."""
    for ts, entry in state.items():
        if "remove_at" in entry:
            continue
        posted_at = entry.get("posted_at")
        if not posted_at:
            continue
        try:
            posted_at_dt = datetime.fromisoformat(posted_at)
        except ValueError:
            log.error("Entry %s has an unparseable posted_at %r -- skipping backfill", ts, posted_at)
            continue
        entry["remove_at"] = (posted_at_dt + timedelta(days=ttl_days)).isoformat(timespec="seconds")
        entry.setdefault("remove_reason", "ttl")
    return state


def ingest_message(cfg: SlackConfig, state: dict, source_dir: Path, msg: dict, now: datetime,
                    api: SlackAPI, audit_path: Path) -> None:
    """Classify and ingest one raw Slack message dict (a new top-level post),
    writing `state[ts]` and posting/auditing the appropriate reply. Shared by
    poll_slack's bulk history scan and handle_realtime_event's one-at-a-time
    Socket Mode path -- do not duplicate this logic at a new call site."""
    note = forward_note(msg)
    msg = unwrap_forward(msg)
    ts = msg["ts"]
    kind = classify_message(msg, bot_user_id=cfg.bot_user_id)
    author_for_audit = msg.get("user", "unknown")
    posted_at_dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    posted_at = posted_at_dt.isoformat(timespec="seconds")
    # `until <date>` as the poster's own whole text: a forward's note, or an
    # ordinary message's text. Only an understood date makes an ordinary
    # message's text an instruction (and so hidden); otherwise it's shown
    # as normal. Forwarded content itself is never read as one.
    until = parse_until(msg.get("text") if note is None else note, now)
    until_date = until.remove_at if until else None
    # `take over ...` likewise only as an ordinary message's own whole text
    # (forwards are out of scope). Never also an `until` -- the two
    # regexes can't both match one message.
    takeover = parse_takeover(msg.get("text"), posted_at_dt) if note is None else None
    # A takeover phrase whose time wasn't understood is an ordinary caption.
    takeover_not_understood = takeover if takeover and takeover.remove_at is None else None
    if takeover_not_understood:
        takeover = None
    hide_text = note is None and (until_date is not None or takeover is not None)

    unsupported_reason = _unsupported_attachment_reason(msg, max_bytes=cfg.max_attachment_bytes)
    if unsupported_reason is not None:
        # Reject the whole message rather than silently dropping the
        # attachment (or, worse, showing just the caption with no
        # attachment at all): someone who specifically attached a file
        # had something in mind that a stray caption alone -- or
        # nothing shown and no explanation -- wouldn't represent.
        log.info("Rejecting Slack message %s: %s", ts, unsupported_reason)
        _post_safe(
            api, cfg.channel,
            f"Sorry, this post wasn't added -- {unsupported_reason}. "
            "Try an image, PDF, or text instead.",
            thread_ts=ts,
        )
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": ts,
            "author": author_for_audit, "kind": "ignored", "action": "attachment_rejected",
            "summary": (msg.get("text") or "")[:80],
        })
        state[ts] = {"ts": ts, "status": "ignored", "posted_at": posted_at}
        return

    if takeover is not None and not _is_single_image(msg):
        # Clearly meant as a takeover, so not shown as an ordinary post.
        log.info("Rejecting Slack message %s: takeover without exactly one image", ts)
        _post_safe(api, cfg.channel, TAKEOVER_REJECTED_REPLY, thread_ts=ts)
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": ts,
            "author": author_for_audit, "kind": "ignored", "action": "takeover_rejected",
            "summary": (msg.get("text") or "")[:80],
        })
        state[ts] = {"ts": ts, "status": "ignored", "posted_at": posted_at}
        return

    if takeover is not None and takeover.remove_at <= now:
        log.info("Not showing Slack message %s: takeover already ended", ts)
        _post_safe(api, cfg.channel, TAKEOVER_ALREADY_ENDED_REPLY, thread_ts=ts)
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": ts,
            "author": author_for_audit, "kind": "ignored", "action": "takeover_ended",
            "summary": (msg.get("text") or "")[:80],
        })
        state[ts] = {"ts": ts, "status": "ignored", "posted_at": posted_at}
        return

    if kind == "ignored":
        log.info("Ignoring Slack message %s: no recognized content", ts)
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": ts,
            "author": author_for_audit, "kind": "ignored", "action": "ignored",
            "summary": (msg.get("text") or "")[:80],
        })
        # Record a marker so this message isn't refetched and re-audited on
        # every future tick. Never active, so it's invisible to the display,
        # the sweep, and the admin UI.
        state[ts] = {"ts": ts, "status": "ignored", "posted_at": posted_at}
        return

    if kind == "text" and is_help_trigger(msg.get("text")):
        log.info("Replying with help text for Slack message %s: looks like a help/remove request", ts)
        reply = help_trigger_reply(cfg, msg.get("text"), msg.get("user"), posted_at_dt)
        _post_safe(api, cfg.channel, reply, thread_ts=ts)
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": ts,
            "author": author_for_audit, "kind": "ignored", "action": "help_reply",
            "summary": (msg.get("text") or "")[:80],
        })
        # Same marker pattern as the "ignored" branch above -- never
        # active, never re-processed, never shown on the display.
        state[ts] = {"ts": ts, "status": "ignored", "posted_at": posted_at}
        return

    if kind == "text" and is_list_trigger(msg.get("text")):
        log.info("Replying with the list of live posts for Slack message %s", ts)
        reply_with_list(cfg, state, ts, now, api)
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": ts,
            "author": author_for_audit, "kind": "ignored", "action": "list_reply",
            "summary": (msg.get("text") or "")[:80],
        })
        # Same marker pattern as the "ignored" branch above.
        state[ts] = {"ts": ts, "status": "ignored", "posted_at": posted_at}
        return

    if kind == "text" and hide_text:
        # Nothing to show but the instruction itself: almost certainly
        # meant for a post that's already up.
        log.info("Replying to Slack message %s: `until` with nothing to show", ts)
        _post_safe(api, cfg.channel, misplaced_until_reply(msg.get("user"), until.phrase), thread_ts=ts)
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": ts,
            "author": author_for_audit, "kind": "ignored", "action": "until_reply",
            "summary": (msg.get("text") or "")[:80],
        })
        # Same marker pattern as the "ignored" branch above.
        state[ts] = {"ts": ts, "status": "ignored", "posted_at": posted_at}
        return

    if msg.get("user"):
        try:
            author = api.user_name(msg["user"])
        except SlackAPIError as exc:
            log.error("Failed to resolve Slack user name for %s: %s", msg["user"], exc)
            author = msg["user"]
    else:
        author = "Unknown"
    entry = {
        "ts": ts, "posted_at": posted_at, "status": "active", "kind": kind,
        "text": "", "author": author, "author_id": msg.get("user"), "local_files": [],
        "file_ids": [],
        "remove_at": (until_date or posted_at_dt + timedelta(days=cfg.ttl_days)).isoformat(timespec="seconds"),
        "remove_reason": "until" if until_date else "ttl",
    }
    if takeover is not None:
        entry["takeover"] = True
        entry["remove_at"] = takeover.remove_at.isoformat(timespec="seconds")
        entry["remove_reason"] = "takeover"

    entry["text"] = "" if hide_text else convert_emoji_shortcodes(
        resolve_mentions(html.unescape(msg.get("text", "")), api)
    )
    images_truncated_from = 0
    if kind == "attachment":
        attachments = extract_attachments(msg)
        # Video is rejected above before reaching here, so this only
        # ever needs to handle PDF -- multi-image mixing is out of
        # scope, fall back to the single-attachment behavior (first
        # recognized file) whenever a PDF is involved.
        single_file_only = any(a["filetype"] == PDF_FILETYPE for a in attachments)
        to_download = attachments[:1] if single_file_only else attachments
        if not single_file_only and len(to_download) > cfg.max_images:
            images_truncated_from = len(to_download)
            to_download = to_download[:cfg.max_images]
        multi = len(to_download) > 1
        downloaded = []
        downloaded_ids = []
        for i, attachment in enumerate(to_download):
            dest = source_dir / local_filename(ts, attachment["filetype"], i if multi else None)
            try:
                api.download(attachment["url"], dest)
            except SlackAPIError as exc:
                log.error("Failed to download Slack attachment for %s (%s): %s",
                          ts, attachment["name"], exc)
            else:
                downloaded.append(str(dest))
                downloaded_ids.append(attachment["id"])
        entry["local_files"] = downloaded
        entry["file_ids"] = downloaded_ids
        if not downloaded:
            entry["status"] = "failed"

    state[ts] = entry
    append_audit(audit_path, {
        "at": now.isoformat(timespec="seconds"), "ts": ts, "author": entry["author"],
        "kind": kind, "action": "ingested" if entry["status"] == "active" else entry["status"],
        "summary": _describe_entry(entry),
    })
    if entry["status"] == "active" and takeover is not None:
        winner, replaced = settle_takeovers(cfg, state, now, api, audit_path)
        # Not the winner: an even newer takeover is already active (seen
        # first because history is newest-first), and settle_takeovers has
        # already told this one's thread it was replaced.
        if winner == ts:
            _post_safe(api, cfg.channel, takeover_accepted_reply(cfg, ts, takeover, now, replaced > 0),
                       thread_ts=ts)
    elif entry["status"] == "active":
        remove_at_utc = datetime.fromisoformat(entry["remove_at"])
        remove_at_local = remove_at_utc.astimezone(LOCAL_TZ)
        interval = _describe_interval(remove_at_utc, now)
        # Deliberately NOT tied to cfg.ttl_days -- see build_help_text.
        example_remove_at_local = (posted_at_dt + timedelta(days=1)).astimezone(LOCAL_TZ)
        review_url = f"{cfg.server_url}/index.html?ts={ts}"
        # Slack's plain chat.postMessage mrkdwn has no native list syntax --
        # each bullet line needs its own leading "• " (and its own
        # newline before it), there's no block-list equivalent available
        # without switching to Block Kit.
        bullets = [
            f"Will be removed {remove_at_local:%-d %b %Y %H:%M} ({interval})",
            f"To remove at a different time: reply `remove now` or, for example, `remove {example_remove_at_local:%-d %b}`, `remove tomorrow`, etc.",
        ]
        if takeover_not_understood:
            bullets.insert(1, f"Couldn't understand \u201c{_slack_escape(takeover_not_understood.text)}\u201d "
                              "as a takeover time, so it's shown as an ordinary post")
        if until and until_date is None:
            usual = "1 day" if cfg.ttl_days == 1 else f"{cfg.ttl_days} days"
            bullets.insert(1, f"Couldn't understand \u201c{_slack_escape(until.text)}\u201d as a date, "
                              f"so using the usual {usual}")
        if images_truncated_from:
            bullets.append(f"Only the first {cfg.max_images} of {images_truncated_from} images were used")
        bullets.append(f"<{review_url}|See how it looks>")
        message = "Added to the Mess TV.\n" + "\n".join(f"• {b}" for b in bullets)
        _post_safe(api, cfg.channel, message, thread_ts=ts)


def settle_takeovers(cfg: SlackConfig, state: dict, now: datetime,
                     api: SlackAPI, audit_path: Path) -> tuple[str | None, int]:
    """Only one takeover at a time: the newest-posted active one wins, and
    every other is taken off the display with a reply in its thread.
    Decided by ts, not by ingestion order -- conversations.history is
    newest-first, so a poll ingests the older of two takeovers last.
    Returns (winning ts or None, number replaced)."""
    active = [(ts, e) for ts, e in state.items() if e.get("status") == "active" and e.get("takeover")]
    if not active:
        return None, 0
    winner = max(active, key=lambda pair: float(pair[0]))[0]
    old = [(ts, e) for ts, e in active if ts != winner]
    if not old:
        return winner, 0
    try:
        permalink = message_permalink(api.workspace_url(), cfg.channel, winner)
    except SlackAPIError as exc:
        log.error("Failed to look up the workspace URL, replying without a link: %s", exc)
        permalink = None
    for ts, entry in old:
        entry["status"] = "cancelled"
        entry["remove_reason"] = "replaced"
        entry["remove_at"] = now.isoformat(timespec="seconds")
        for f in entry.get("local_files", []):
            Path(f).unlink(missing_ok=True)
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": ts, "author": entry.get("author", "unknown"),
            "kind": "command", "action": "takeover_replaced", "summary": f"replaced by {winner}",
        })
        _post_safe(api, cfg.channel, takeover_replaced_reply(permalink), thread_ts=ts)
    return winner, len(old)


def takeover_accepted_reply(cfg: SlackConfig, ts: str, takeover: TakeoverInstruction,
                            now: datetime, replaced: bool) -> str:
    remove_at_local = takeover.remove_at.astimezone(LOCAL_TZ)
    bullets = [f"Until {remove_at_local:%-d %b %Y %H:%M} ({_describe_interval(takeover.remove_at, now)})"]
    if not takeover.understood:
        bullets.append(f"Couldn't understand \u201c{_slack_escape(takeover.text)}\u201d as a time, "
                       "so taking over for 1 hour")
    if takeover.capped:
        bullets.append("Takeovers last at most 24 hours")
    if replaced:
        bullets.append("Replaced the previous takeover")
    bullets.append("To end it at a different time: reply `remove now` or, for example, `remove 11pm`")
    bullets.append(f"<{cfg.server_url}/index.html?ts={ts}|See how it looks>")
    return "Taking over the Mess TV -- only this image will be shown.\n" + "\n".join(f"• {b}" for b in bullets)


def apply_reply_command(cfg: SlackConfig, state: dict, parent_ts: str, reply: dict, now: datetime,
                         api: SlackAPI, audit_path: Path) -> None:
    """Apply one already-parsed-as-a-command reply to the active entry at
    `parent_ts`. Shared by poll_slack's per-thread reply scan and
    handle_realtime_event's one-at-a-time Socket Mode path -- do not
    duplicate this logic at a new call site."""
    entry = state[parent_ts]
    command = parse_command(reply.get("text", ""), now)
    if command is None:
        return
    command_ts = reply.get("ts")
    reply_user = reply.get("user")

    # A scheduled removal deliberately leaves the entry active, so the same
    # reply is still there next tick. Applying it again would recompute a
    # relative remove_at ("in 1 week") forward forever and re-post/re-audit
    # every tick, so skip a reply we've already fully applied.
    if command_ts is not None and entry.get("remove_command_ts") == command_ts:
        return

    if reply_user:
        try:
            requested_by = api.user_name(reply_user)
        except SlackAPIError as exc:
            log.error("Failed to resolve Slack user name for %s: %s", reply_user, exc)
            requested_by = reply_user
    else:
        requested_by = "someone"

    if command.remove_at is None:
        # Trigger word recognized, but the phrase after it wasn't a
        # date we could parse -- say so and repeat the *existing*
        # schedule, rather than silently treating it as "remove now"
        # (which a garbled reply almost certainly didn't mean).
        entry["remove_command_ts"] = command_ts
        current_remove_at_utc = datetime.fromisoformat(entry["remove_at"])
        current_remove_at_local = current_remove_at_utc.astimezone(LOCAL_TZ)
        interval = _describe_interval(current_remove_at_utc, now)
        append_audit(audit_path, {
            "at": now.isoformat(timespec="seconds"), "ts": parent_ts, "author": requested_by,
            "kind": "command", "action": "not_understood",
            "summary": "removal phrase not understood",
        })
        _post_safe(
            api, cfg.channel,
            "Sorry, I didn't understand that date. Still set to be removed on "
            f"{current_remove_at_local:%-d %b %Y %H:%M} ({interval}).",
            thread_ts=parent_ts,
        )
        return

    entry["remove_reason"] = "command"
    entry["remove_requested_by"] = requested_by
    entry["remove_command_ts"] = command_ts
    append_audit(audit_path, {
        "at": now.isoformat(timespec="seconds"), "ts": parent_ts, "author": requested_by,
        "kind": "command", "action": "removed" if command.remove_at <= now else "scheduled_removal",
        "summary": f"remove -> {command.remove_at.isoformat(timespec='seconds')}",
    })
    if command.remove_at <= now:
        entry["status"] = "cancelled"
        entry["remove_at"] = command.remove_at.isoformat(timespec="seconds")
        for f in entry.get("local_files", []):
            Path(f).unlink(missing_ok=True)
        _post_safe(api, cfg.channel, "Removed from the display.", thread_ts=parent_ts)
    else:
        entry["remove_at"] = command.remove_at.isoformat(timespec="seconds")
        remove_at_local = command.remove_at.astimezone(LOCAL_TZ)
        interval = _describe_interval(command.remove_at, now)
        _post_safe(
            api, cfg.channel,
            f"Scheduled for removal on {remove_at_local:%-d %b %Y %H:%M} ({interval}).",
            thread_ts=parent_ts,
        )


HELP_REPLY_RE = re.compile(r"^help\b", re.IGNORECASE)


def is_help_reply(text: str) -> bool:
    """True for a short thread reply that starts with 'help' -- someone
    asking for the usage summary from inside a post's thread rather than
    posting a fresh 'help' message (see build_help_text). Deliberately
    not 'remove' here too -- that's already a real command handled by
    parse_command/apply_reply_command, not something this needs to catch."""
    stripped = (text or "").strip()
    if not stripped or len(stripped) > HELP_TRIGGER_MAX_LEN:
        return False
    return bool(HELP_REPLY_RE.match(stripped))


NEW_SLIDE_RE = re.compile(r"^new slide\.?$", re.IGNORECASE)

DRAFT_REPLY_TEXT = "Here's your slide. Edit it, then make it live when you're happy."


def is_new_slide(text: str | None) -> bool:
    """True for exactly `new slide` (any case, optional full stop)."""
    return bool(NEW_SLIDE_RE.match((text or "").strip()))


def build_draft_reply(cfg: SlackConfig, design_id: str) -> str:
    """The thread reply for a draft slide: a line of text and the Edit,
    Make live and Copy links."""
    base = f"{cfg.server_url}/editor"
    quoted = urllib.parse.quote(design_id, safe="")
    links = [
        f"<{base}/?id={quoted}|Edit>",
        f"<{base}/live.html?id={quoted}|Make live>",
        f"<{base}/copy.html?id={quoted}|Copy to a new slide>",
    ]
    return DRAFT_REPLY_TEXT + "\n" + "\n".join(f"\u2022 {link}" for link in links)


def build_until_text(remove_at: datetime, now: datetime) -> str:
    """For example "On the display until 14 Aug 2026 09:00 (in 30 days)"."""
    local = remove_at.astimezone(LOCAL_TZ)
    return f"On the display until {local:%-d %b %Y %H:%M} ({_describe_interval(remove_at, now)})"


def resolve_author(api: SlackAPI, user_id: str | None) -> str:
    """A poster's display name, as ingest_message shows it."""
    if not user_id:
        return "Unknown"
    try:
        return api.user_name(user_id)
    except SlackAPIError as exc:
        log.error("Failed to resolve Slack user name for %s: %s", user_id, exc)
        return user_id


def build_draft_entry(ts: str, design_id: str, author: str, author_id: str | None,
                      posted_at: datetime) -> dict:
    """A state entry for a slide that is still a draft (not on the display)."""
    return {
        "ts": ts, "posted_at": posted_at.isoformat(timespec="seconds"), "kind": "attachment",
        "status": "draft", "design_id": design_id, "author": author, "author_id": author_id,
        "text": "", "local_files": [], "file_ids": [], "remove_at": None, "remove_reason": None,
    }


def create_draft_slide(cfg: SlackConfig, state: dict, kiosk_dir: Path, msg: dict, now: datetime,
                       api: SlackAPI, audit_path: Path) -> None:
    """Handle a top-level `new slide`: make a design and a draft entry and
    reply in the thread with the links."""
    ts = msg["ts"]
    posted_at = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    design_id = designs.create_design(kiosk_dir)
    author = resolve_author(api, msg.get("user"))
    state[ts] = build_draft_entry(ts, design_id, author, msg.get("user"), posted_at)
    append_audit(audit_path, {
        "at": now.isoformat(timespec="seconds"), "ts": ts, "author": author,
        "kind": "attachment", "action": "draft", "summary": "new slide",
    })
    _post_safe(api, cfg.channel, build_draft_reply(cfg, design_id), thread_ts=ts)


def expire_stale_drafts(cfg: SlackConfig, state: dict, kiosk_dir: Path, now: datetime) -> bool:
    """Delete the design of each draft not edited for ttl_days and mark it
    expired. Returns True if any changed."""
    changed = False
    for entry in state.values():
        if entry.get("status") != "draft":
            continue
        stamp = designs.design_updated_at(kiosk_dir, entry.get("design_id", "")) or entry.get("posted_at")
        try:
            last = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            continue
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last + timedelta(days=cfg.ttl_days) <= now:
            designs.delete_design(kiosk_dir, entry.get("design_id", ""))
            entry["status"] = "expired"
            changed = True
    return changed


def apply_help_reply(cfg: SlackConfig, state: dict, parent_ts: str, reply: dict, now: datetime,
                      api: SlackAPI, audit_path: Path) -> None:
    """Reply in-thread with the same help text a fresh 'help' message gets
    (build_help_text), for someone who replied 'help' instead. Shared by
    poll_slack's per-thread reply scan and handle_realtime_event's
    one-at-a-time Socket Mode path -- do not duplicate this logic at a new
    call site. Leaves the entry's own remove_at/status untouched -- this is
    purely informational, not a command."""
    entry = state[parent_ts]
    reply_ts = reply.get("ts")

    # Same style of dedup as apply_reply_command's remove_command_ts --
    # without it, a reply that's still the latest one next tick would get
    # re-answered (and re-audited) every single poll forever.
    if reply_ts is not None and entry.get("help_reply_ts") == reply_ts:
        return
    entry["help_reply_ts"] = reply_ts

    reply_user = reply.get("user")
    if reply_user:
        try:
            requested_by = api.user_name(reply_user)
        except SlackAPIError as exc:
            log.error("Failed to resolve Slack user name for %s: %s", reply_user, exc)
            requested_by = reply_user
    else:
        requested_by = "someone"

    append_audit(audit_path, {
        "at": now.isoformat(timespec="seconds"), "ts": parent_ts, "author": requested_by,
        "kind": "command", "action": "help_reply", "summary": "help requested via reply",
    })
    _post_safe(api, cfg.channel, build_help_text(cfg, now), thread_ts=parent_ts)


def handle_realtime_event(cfg: SlackConfig, state: dict, source_dir: Path, event: dict, now: datetime,
                           api: SlackAPI, audit_path: Path) -> bool:
    """Apply one Slack Socket Mode `message` event to `state` -- the
    real-time counterpart to poll_slack's bulk history scan. Returns True if
    `state` was mutated (so the caller knows whether to rebuild the
    manifest). Routes into the same ingest_message/apply_reply_command
    helpers poll_slack uses -- any new ingestion entrypoint should call into
    those, not reimplement this logic."""
    ts = event.get("ts")
    if not ts:
        return False

    thread_ts = event.get("thread_ts")
    if not thread_ts or thread_ts == ts:
        # A new top-level message. Subtype filtering matches
        # classify_message's SYSTEM_SUBTYPES check -- edits, deletes, joins,
        # etc. aren't content at all (edits specifically are a documented
        # non-feature, see README). File uploads arrive as subtype
        # "file_share", which is NOT in SYSTEM_SUBTYPES, so those still
        # reach ingest_message below, same as poll_slack's bulk path.
        if event.get("subtype") in SYSTEM_SUBTYPES:
            return False
        if ts in state:
            return False
        if not event.get("bot_id") and is_new_slide(event.get("text")):
            create_draft_slide(cfg, state, source_dir.parent, event, now, api, audit_path)
            return True
        ingest_message(cfg, state, source_dir, event, now, api, audit_path)
        return True

    # A reply. poll_slack's own reply loop doesn't filter replies by subtype
    # either (only by bot_id, below) -- so a "thread_broadcast" reply (the
    # "also send to channel" option) is still a real removal command and
    # must reach apply_reply_command here, not get dropped.

    # A reply. Only meaningful if it's on a parent we're actively tracking,
    # and not the bot's own thread replies.
    if event.get("bot_id"):
        return False
    entry = state.get(thread_ts)
    if entry is None:
        return False
    before = dict(entry)
    if is_new_slide(event.get("text")) and "design_id" in entry:
        # Asked again inside a slide's thread: point at the help text,
        # whatever state the slide is in.
        apply_help_reply(cfg, state, thread_ts, event, now, api, audit_path)
        return entry != before
    if entry["status"] != "active":
        return False
    if is_help_reply(event.get("text", "")) or is_new_slide(event.get("text")):
        apply_help_reply(cfg, state, thread_ts, event, now, api, audit_path)
    else:
        apply_reply_command(cfg, state, thread_ts, event, now, api, audit_path)
    return entry != before


def poll_slack(cfg: SlackConfig, state: dict, source_dir: Path, now: datetime, api: SlackAPI,
                audit_path: Path) -> dict:
    """One polling tick: fetch new messages, ingest them, check active
    entries for cancel replies, sweep expirations. Mutates and returns
    `state`. Never raises on API failures -- logs and returns state
    unchanged so a bad tick doesn't blank the display."""
    backfill_entries(state, cfg.ttl_days)

    # Always the full TTL window, not just "since the newest ts seen" --
    # this is what lets the reply-check loop below read each active
    # entry's current reply_count/latest_reply from this same response,
    # instead of calling conversations.replies for every active entry
    # every tick (that method is rate-limited independently of how many
    # threads you're checking, so doing it unconditionally doesn't scale
    # past a handful of simultaneously active entries).
    oldest = str((now - timedelta(days=cfg.ttl_days)).timestamp())

    try:
        messages = api.history(cfg.channel, oldest)
    except SlackAPIError as exc:
        log.error("Slack history fetch failed: %s", exc)
        return state

    messages_by_ts = {msg["ts"]: msg for msg in messages if msg.get("ts")}
    pre_existing_ts = set(state)

    for msg in messages:
        ts = msg.get("ts")
        if not ts or ts in state:
            continue
        if not msg.get("bot_id") and is_new_slide(msg.get("text")):
            create_draft_slide(cfg, state, source_dir.parent, msg, now, api, audit_path)
            continue
        ingest_message(cfg, state, source_dir, msg, now, api, audit_path)

    for ts, entry in list(state.items()):
        if entry["status"] != "active" and not (entry["status"] in ("draft", "cancelled", "expired")
                                                 and "design_id" in entry):
            continue
        msg = messages_by_ts.get(ts)
        if msg is None and entry["status"] != "active":
            continue  # only help is read on these, and only while in the window
        if msg is not None:
            latest_reply = msg.get("latest_reply")
            if not msg.get("reply_count"):
                continue  # no replies at all -- nothing to check
            if latest_reply is not None and entry.get("last_seen_latest_reply") == latest_reply:
                continue  # already scanned up to this reply, nothing new
        # msg is None when this entry's parent message wasn't in this
        # tick's fetch (shouldn't normally happen now that `oldest` covers
        # the full TTL window) -- fall back to checking rather than risk
        # silently missing a removal command.
        try:
            replies = api.replies(cfg.channel, ts)
        except SlackAPIError as exc:
            log.error("Failed to fetch replies for %s: %s", ts, exc)
            continue
        if msg is not None:
            entry["last_seen_latest_reply"] = msg.get("latest_reply")
        human_replies = [r for r in replies if not r.get("bot_id")]
        command = None
        winning_reply = None
        help_reply = None
        for reply in human_replies:  # last match wins, independently per kind
            parsed = parse_command(reply.get("text", ""), now)
            if parsed is not None:
                command = parsed
                winning_reply = reply
            if is_help_reply(reply.get("text", "")) or is_new_slide(reply.get("text", "")):
                help_reply = reply
        if entry["status"] != "active":
            command = None  # only help is answered on a slide that is not live
        if command is not None:
            apply_reply_command(cfg, state, ts, winning_reply, now, api, audit_path)
        if help_reply is not None:
            apply_help_reply(cfg, state, ts, help_reply, now, api, audit_path)

    # Only sweep entries that existed before this tick: a message's `ts` is
    # its real Slack post time, but `history()` is queried with `oldest` set
    # to the TTL cutoff, so a message freshly ingested this tick can never
    # actually be older than the TTL in production. Excluding just-added
    # entries here avoids any accidental same-tick expiry from a
    # clock/timestamp mismatch.
    expire_stale_drafts(cfg, state, source_dir.parent, now)
    sweep_target = {ts: entry for ts, entry in state.items() if ts in pre_existing_ts}
    previously_active = {ts for ts, entry in sweep_target.items() if entry["status"] == "active"}
    expired_files = sweep_expired(sweep_target, now)
    for f in expired_files:
        Path(f).unlink(missing_ok=True)
    for ts in previously_active:
        entry = sweep_target[ts]
        if entry["status"] != "expired":
            continue
        # A broadcast reply in the original post's thread, not a bare
        # top-level message: Slack shows it attached to the post it's about.
        _post_safe(api, cfg.channel, build_removal_notice(entry, cfg.ttl_days),
                   thread_ts=ts, reply_broadcast=True)

    return state
