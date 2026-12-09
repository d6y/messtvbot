import copy
import email.message
import io
import sys
import unittest
import urllib.error
from pathlib import Path
import json
import tempfile
import shutil
from datetime import date, datetime, timezone, timedelta
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))
import slack_source as ms


class ClassifyMessageTests(unittest.TestCase):
    def test_message_with_image_file_is_attachment(self):
        msg = {"text": "", "files": [{"filetype": "png", "url_private_download": "https://x/a.png", "name": "a.png"}]}
        self.assertEqual(ms.classify_message(msg), "attachment")

    def test_message_with_pdf_file_is_attachment(self):
        msg = {"text": "flyer", "files": [{"filetype": "pdf", "url_private_download": "https://x/a.pdf", "name": "a.pdf"}]}
        self.assertEqual(ms.classify_message(msg), "attachment")

    def test_message_with_non_image_file_and_text_is_text(self):
        msg = {"text": "see attached", "files": [{"filetype": "zip", "url_private_download": "https://x/a.zip", "name": "a.zip"}]}
        self.assertEqual(ms.classify_message(msg), "text")

    def test_plain_text_message_is_text(self):
        msg = {"text": "Pizza in the kitchen at 1pm!", "files": []}
        self.assertEqual(ms.classify_message(msg), "text")

    def test_empty_message_is_ignored(self):
        msg = {"text": "", "files": []}
        self.assertEqual(ms.classify_message(msg), "ignored")

    def test_whitespace_only_text_is_ignored(self):
        msg = {"text": "   ", "files": []}
        self.assertEqual(ms.classify_message(msg), "ignored")

    def test_channel_join_message_is_ignored_despite_having_text(self):
        msg = {"text": "<@U123> has joined the channel", "subtype": "channel_join", "files": []}
        self.assertEqual(ms.classify_message(msg), "ignored")

    def test_channel_topic_change_message_is_ignored(self):
        msg = {"text": "set the channel topic", "subtype": "channel_topic", "files": []}
        self.assertEqual(ms.classify_message(msg), "ignored")

    def test_message_from_bot_user_id_is_ignored(self):
        msg = {"text": "I've removed: ...", "files": [], "user": "UBOT1"}
        self.assertEqual(ms.classify_message(msg, bot_user_id="UBOT1"), "ignored")

    def test_message_with_bot_id_is_ignored_regardless_of_user(self):
        msg = {"text": "I've removed: ...", "files": [], "bot_id": "B123"}
        self.assertEqual(ms.classify_message(msg), "ignored")


# Trimmed from real conversations.history payloads (2026-11-10): a forward's
# own "text" is whatever the forwarder typed (often ""), and the forwarded
# post -- text and files, in the same shape as a normal message's -- is an
# attachment marked is_share.
FORWARD_TEXT_ONLY = {
    "ts": "200.1", "user": "U_FWD", "text": "",
    "attachments": [{
        "is_share": True, "is_msg_unfurl": True,
        "author_id": "U_ORIG", "channel_id": "C_GENERAL",
        "text": ":christmas_tree: *Lunch - save the date*\nTuesday 8 December 12-2pm.",
    }],
}
FORWARD_WITH_IMAGE_AND_NOTE = {
    "ts": "200.2", "user": "U_FWD",
    "text": "Just checking what happens if I forward this",
    "attachments": [{
        "is_share": True, "is_msg_unfurl": True, "is_thread_root_unfurl": True,
        "author_id": "U_ORIG", "channel_id": "C_GENERAL",
        "text": "Some cake in the kitchen!",
        "files": [{"filetype": "jpg", "name": "cake.jpg", "size": 823467,
                   "url_private_download": "https://x/cake.jpg", "url_private": "https://x/cake-view.jpg"}],
    }],
}


class UnwrapForwardTests(unittest.TestCase):
    def test_ordinary_message_is_unchanged(self):
        msg = {"ts": "100.1", "user": "U1", "text": "Pizza today!", "files": []}
        self.assertEqual(ms.unwrap_forward(msg), msg)

    def test_forward_uses_the_forwarded_text(self):
        result = ms.unwrap_forward(FORWARD_TEXT_ONLY)
        self.assertEqual(result["text"], FORWARD_TEXT_ONLY["attachments"][0]["text"])

    def test_forward_stays_credited_to_the_forwarder_at_its_own_ts(self):
        result = ms.unwrap_forward(FORWARD_TEXT_ONLY)
        self.assertEqual(result["user"], "U_FWD")
        self.assertEqual(result["ts"], "200.1")

    def test_forwarders_own_note_is_dropped(self):
        result = ms.unwrap_forward(FORWARD_WITH_IMAGE_AND_NOTE)
        self.assertEqual(result["text"], "Some cake in the kitchen!")

    def test_forward_uses_the_forwarded_files(self):
        result = ms.unwrap_forward(FORWARD_WITH_IMAGE_AND_NOTE)
        self.assertEqual(result["files"], FORWARD_WITH_IMAGE_AND_NOTE["attachments"][0]["files"])

    def test_forward_without_files_has_no_files(self):
        self.assertEqual(ms.unwrap_forward(FORWARD_TEXT_ONLY)["files"], [])

    def test_pasted_message_link_is_not_a_forward(self):
        # Pasting a Slack message permalink unfurls it with is_msg_unfurl
        # but no is_share -- the poster's own comment is what they meant.
        msg = {"ts": "100.3", "user": "U1", "text": "see <https://x/archives/C1/p1>",
               "attachments": [{"is_msg_unfurl": True, "text": "the linked post"}]}
        self.assertEqual(ms.unwrap_forward(msg), msg)

    def test_does_not_modify_the_original_message(self):
        original = copy.deepcopy(FORWARD_WITH_IMAGE_AND_NOTE)
        ms.unwrap_forward(FORWARD_WITH_IMAGE_AND_NOTE)
        self.assertEqual(FORWARD_WITH_IMAGE_AND_NOTE, original)


class ExtractAttachmentTests(unittest.TestCase):
    def test_returns_none_when_no_files(self):
        self.assertIsNone(ms.extract_attachment({"text": "hi", "files": []}))

    def test_returns_none_when_only_non_image_files(self):
        msg = {"files": [{"filetype": "zip", "url_private_download": "https://x/a.zip", "name": "a.zip"}]}
        self.assertIsNone(ms.extract_attachment(msg))

    def test_returns_first_image_file(self):
        msg = {"files": [{"filetype": "jpg", "url_private_download": "https://x/a.jpg", "name": "a.jpg"}]}
        result = ms.extract_attachment(msg)
        self.assertEqual(result, {"url": "https://x/a.jpg", "filetype": "jpg", "name": "a.jpg", "id": None})

    def test_falls_back_to_url_private_when_no_download_url(self):
        msg = {"files": [{"filetype": "png", "url_private": "https://x/b.png", "name": "b.png"}]}
        result = ms.extract_attachment(msg)
        self.assertEqual(result["url"], "https://x/b.png")


class ExtractAttachmentsTests(unittest.TestCase):
    def test_returns_empty_list_when_no_files(self):
        self.assertEqual(ms.extract_attachments({"files": []}), [])

    def test_returns_empty_list_when_only_non_image_files(self):
        msg = {"files": [{"filetype": "zip", "url_private_download": "https://x/a.zip", "name": "a.zip"}]}
        self.assertEqual(ms.extract_attachments(msg), [])

    def test_returns_all_recognized_files_in_order(self):
        msg = {"files": [
            {"id": "FA", "filetype": "jpg", "url_private_download": "https://x/a.jpg", "name": "a.jpg"},
            {"id": "FB", "filetype": "zip", "url_private_download": "https://x/b.zip", "name": "b.zip"},
            {"filetype": "png", "url_private_download": "https://x/c.png", "name": "c.png"},
        ]}
        result = ms.extract_attachments(msg)
        self.assertEqual(result, [
            {"url": "https://x/a.jpg", "filetype": "jpg", "name": "a.jpg", "id": "FA"},
            {"url": "https://x/c.png", "filetype": "png", "name": "c.png", "id": None},
        ])

    def test_falls_back_to_url_private_when_no_download_url(self):
        msg = {"files": [{"filetype": "png", "url_private": "https://x/b.png", "name": "b.png"}]}
        result = ms.extract_attachments(msg)
        self.assertEqual(result[0]["url"], "https://x/b.png")

    def test_recognizes_heic_and_heif(self):
        msg = {"files": [
            {"filetype": "heic", "url_private_download": "https://x/a.heic", "name": "a.heic"},
            {"filetype": "heif", "url_private_download": "https://x/b.heif", "name": "b.heif"},
        ]}
        result = ms.extract_attachments(msg)
        self.assertEqual([a["filetype"] for a in result], ["heic", "heif"])

    def test_recognizes_video_filetypes(self):
        msg = {"files": [
            {"filetype": "mp4", "url_private_download": "https://x/a.mp4", "name": "a.mp4"},
            {"filetype": "mov", "url_private_download": "https://x/b.mov", "name": "b.mov"},
        ]}
        result = ms.extract_attachments(msg)
        self.assertEqual([a["filetype"] for a in result], ["mp4", "mov"])


class UnsupportedAttachmentReasonTests(unittest.TestCase):
    def test_no_files_is_none(self):
        self.assertIsNone(ms._unsupported_attachment_reason({"files": []}))

    def test_all_displayable_files_is_none(self):
        msg = {"files": [{"filetype": "png"}, {"filetype": "pdf"}]}
        self.assertIsNone(ms._unsupported_attachment_reason(msg))

    def test_single_unknown_filetype(self):
        msg = {"files": [{"filetype": "tiff"}]}
        self.assertEqual(ms._unsupported_attachment_reason(msg), ".tiff isn't supported")

    def test_video_filetype_has_its_own_wording(self):
        msg = {"files": [{"filetype": "mp4"}]}
        self.assertEqual(ms._unsupported_attachment_reason(msg), "video isn't supported yet")

    def test_unknown_filetype_alongside_a_displayable_image_still_flagged(self):
        msg = {"files": [{"filetype": "png"}, {"filetype": "tiff"}]}
        self.assertEqual(ms._unsupported_attachment_reason(msg), ".tiff isn't supported")

    def test_multiple_unknown_filetypes(self):
        msg = {"files": [{"filetype": "tiff"}, {"filetype": "psd"}]}
        self.assertEqual(ms._unsupported_attachment_reason(msg), ".psd/.tiff aren't supported")

    def test_video_and_unknown_filetype_together(self):
        msg = {"files": [{"filetype": "mp4"}, {"filetype": "tiff"}]}
        self.assertEqual(
            ms._unsupported_attachment_reason(msg),
            "video isn't supported yet and .tiff isn't supported",
        )

    def test_missing_filetype_field_is_treated_as_unsupported(self):
        msg = {"files": [{}]}
        self.assertEqual(ms._unsupported_attachment_reason(msg), ".unknown isn't supported")

    def test_oversized_displayable_file_is_rejected(self):
        msg = {"files": [{"filetype": "png", "size": 30 * 1024 * 1024}]}
        reason = ms._unsupported_attachment_reason(msg, max_bytes=25 * 1024 * 1024)
        self.assertIn("too large", reason)
        self.assertIn("25MB", reason)

    def test_file_within_size_limit_is_not_rejected(self):
        msg = {"files": [{"filetype": "png", "size": 10 * 1024 * 1024}]}
        self.assertIsNone(ms._unsupported_attachment_reason(msg, max_bytes=25 * 1024 * 1024))

    def test_missing_size_field_is_not_treated_as_oversized(self):
        # Don't reject on missing/unreliable metadata -- only act when
        # Slack actually told us a size and it's over the limit.
        msg = {"files": [{"filetype": "png"}]}
        self.assertIsNone(ms._unsupported_attachment_reason(msg, max_bytes=25 * 1024 * 1024))

    def test_oversized_unsupported_filetype_only_mentions_the_type_not_size(self):
        # Avoid a redundant/confusing double reason for a file that's
        # already going to be rejected for being the wrong type.
        msg = {"files": [{"filetype": "tiff", "size": 100 * 1024 * 1024}]}
        self.assertEqual(
            ms._unsupported_attachment_reason(msg, max_bytes=25 * 1024 * 1024),
            ".tiff isn't supported",
        )

    def test_oversized_video_only_mentions_video_not_size(self):
        msg = {"files": [{"filetype": "mp4", "size": 100 * 1024 * 1024}]}
        self.assertEqual(
            ms._unsupported_attachment_reason(msg, max_bytes=25 * 1024 * 1024),
            "video isn't supported yet",
        )

    def test_oversized_file_alongside_unsupported_type_combines_reasons(self):
        msg = {"files": [
            {"filetype": "png", "size": 30 * 1024 * 1024},
            {"filetype": "tiff"},
        ]}
        reason = ms._unsupported_attachment_reason(msg, max_bytes=25 * 1024 * 1024)
        self.assertIn(".tiff isn't supported", reason)
        self.assertIn("too large", reason)

    def test_single_pdf_is_not_rejected(self):
        msg = {"files": [{"filetype": "pdf"}]}
        self.assertIsNone(ms._unsupported_attachment_reason(msg))

    def test_multiple_pdfs_is_rejected(self):
        msg = {"files": [{"filetype": "pdf"}, {"filetype": "pdf"}]}
        reason = ms._unsupported_attachment_reason(msg)
        self.assertIn("multiple PDFs", reason)
        self.assertIn("images instead", reason)

    def test_multiple_pdfs_alongside_an_image_still_rejected(self):
        # A PDF+image mix isn't ambiguous by file count alone, but it's
        # still two-or-more PDFs, which is the thing we can't resolve.
        msg = {"files": [
            {"filetype": "pdf"},
            {"filetype": "pdf"},
            {"filetype": "png"},
        ]}
        reason = ms._unsupported_attachment_reason(msg)
        self.assertIn("multiple PDFs", reason)

    def test_multiple_pdfs_combined_with_unsupported_type(self):
        msg = {"files": [{"filetype": "pdf"}, {"filetype": "pdf"}, {"filetype": "tiff"}]}
        reason = ms._unsupported_attachment_reason(msg)
        self.assertIn("multiple PDFs", reason)
        self.assertIn(".tiff isn't supported", reason)


class IsHelpTriggerTests(unittest.TestCase):
    def test_bare_help_is_a_trigger(self):
        self.assertTrue(ms.is_help_trigger("help"))

    def test_bare_remove_is_a_trigger(self):
        self.assertTrue(ms.is_help_trigger("remove"))

    def test_help_is_case_insensitive(self):
        self.assertTrue(ms.is_help_trigger("HELP"))

    def test_help_with_short_trailing_text_is_a_trigger(self):
        self.assertTrue(ms.is_help_trigger("help me please?"))

    def test_help_with_punctuation_immediately_after_is_a_trigger(self):
        self.assertTrue(ms.is_help_trigger("Help!"))

    def test_word_that_merely_starts_with_remove_is_not_a_trigger(self):
        self.assertFalse(ms.is_help_trigger("removing the old poster"))

    def test_long_message_starting_with_remove_is_not_a_trigger(self):
        # A real notice, not an accidental command -- length is the signal.
        text = "Remove your shoes before entering the office please and thank you"
        self.assertFalse(ms.is_help_trigger(text))

    def test_unrelated_text_is_not_a_trigger(self):
        self.assertFalse(ms.is_help_trigger("Pizza in the kitchen at 1pm!"))

    def test_empty_text_is_not_a_trigger(self):
        self.assertFalse(ms.is_help_trigger(""))

    def test_none_text_is_not_a_trigger(self):
        self.assertFalse(ms.is_help_trigger(None))


class IsListTriggerTests(unittest.TestCase):
    def test_bare_list_is_a_trigger(self):
        self.assertTrue(ms.is_list_trigger("list"))

    def test_list_is_case_insensitive_and_ignores_surrounding_space(self):
        self.assertTrue(ms.is_list_trigger("  List \n"))

    def test_list_with_a_question_mark_is_a_trigger(self):
        self.assertTrue(ms.is_list_trigger("list?"))

    def test_whats_on_is_a_trigger(self):
        self.assertTrue(ms.is_list_trigger("what's on"))

    def test_whats_on_with_a_curly_apostrophe_is_a_trigger(self):
        self.assertTrue(ms.is_list_trigger("What\u2019s on?"))

    def test_whats_on_without_an_apostrophe_is_a_trigger(self):
        self.assertTrue(ms.is_list_trigger("whats on"))

    def test_notice_starting_with_whats_on_is_not_a_trigger(self):
        self.assertFalse(ms.is_list_trigger("What's on tonight: quiz at 7"))

    def test_notice_starting_with_list_is_not_a_trigger(self):
        self.assertFalse(ms.is_list_trigger("List of volunteers needed"))

    def test_word_that_merely_starts_with_list_is_not_a_trigger(self):
        self.assertFalse(ms.is_list_trigger("listen"))

    def test_empty_text_is_not_a_trigger(self):
        self.assertFalse(ms.is_list_trigger(""))

    def test_none_text_is_not_a_trigger(self):
        self.assertFalse(ms.is_list_trigger(None))


class IsHelpReplyTests(unittest.TestCase):
    def test_bare_help_is_a_help_reply(self):
        self.assertTrue(ms.is_help_reply("help"))

    def test_help_is_case_insensitive(self):
        self.assertTrue(ms.is_help_reply("HELP"))

    def test_help_with_short_trailing_text_is_a_help_reply(self):
        self.assertTrue(ms.is_help_reply("help please?"))

    def test_bare_remove_is_not_a_help_reply(self):
        # "remove" in a reply is already a real command, handled by
        # parse_command/apply_reply_command -- not this function's job.
        self.assertFalse(ms.is_help_reply("remove"))

    def test_word_that_merely_starts_with_help_is_not_a_help_reply(self):
        self.assertFalse(ms.is_help_reply("helpful, thanks!"))

    def test_long_message_starting_with_help_is_not_a_help_reply(self):
        text = "Help yourself to the leftover cake in the kitchen please"
        self.assertFalse(ms.is_help_reply(text))

    def test_unrelated_text_is_not_a_help_reply(self):
        self.assertFalse(ms.is_help_reply("nice one"))

    def test_empty_text_is_not_a_help_reply(self):
        self.assertFalse(ms.is_help_reply(""))

    def test_none_text_is_not_a_help_reply(self):
        self.assertFalse(ms.is_help_reply(None))


class BuildHelpTextTests(unittest.TestCase):
    def setUp(self):
        self.cfg = ms.SlackConfig(
            token="xoxb-test", channel="C1", ttl_days=30,
            server_url="http://kiosk.local:8420", admin_contact="@richard",
        )
        self.posted_at_dt = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)

    def test_explains_take_over(self):
        text = ms.build_help_text(self.cfg, self.posted_at_dt)
        self.assertIn("`take over`", text)
        self.assertIn("`take over for 2 hours`", text)
        self.assertIn("replaces", text)

    def test_mentions_mess_tv(self):
        text = ms.build_help_text(self.cfg, self.posted_at_dt)
        self.assertIn("Mess TV", text)

    def test_includes_ttl_interval(self):
        text = ms.build_help_text(self.cfg, self.posted_at_dt)
        self.assertIn("30 days", text)

    def test_includes_remove_now_and_example_date(self):
        text = ms.build_help_text(self.cfg, self.posted_at_dt)
        self.assertIn("`remove now`", text)
        example_local = (self.posted_at_dt + timedelta(days=1)).astimezone(ms.LOCAL_TZ)
        self.assertIn(f"`remove {example_local:%-d %b}`", text)

    def test_mentions_the_list_command(self):
        text = ms.build_help_text(self.cfg, self.posted_at_dt)
        self.assertIn("`list`", text)

    def test_includes_admin_url(self):
        text = ms.build_help_text(self.cfg, self.posted_at_dt)
        self.assertIn("http://kiosk.local:8420/admin", text)

    def test_includes_docs_link(self):
        text = ms.build_help_text(self.cfg, self.posted_at_dt)
        self.assertIn(ms.DOCS_URL, text)

    def test_includes_contact(self):
        text = ms.build_help_text(self.cfg, self.posted_at_dt)
        self.assertIn("`@richard`", text)

    def test_singular_day_when_ttl_is_one(self):
        cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=1)
        text = ms.build_help_text(cfg, self.posted_at_dt)
        self.assertIn("1 day.", text)
        self.assertNotIn("1 days", text)

    def test_example_date_does_not_match_the_real_ttl_expiry(self):
        # Regression: the example used to be hardcoded to +7 days, which
        # collided with (and looked redundant next to) a 7-day TTL.
        cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=7)
        text = ms.build_help_text(cfg, self.posted_at_dt)
        real_expiry = (self.posted_at_dt + timedelta(days=7)).astimezone(ms.LOCAL_TZ)
        self.assertNotIn(f"`remove {real_expiry:%-d %b %Y}`", text)


class MisplacedRemoveReplyTests(unittest.TestCase):
    def test_says_not_shown(self):
        self.assertIn("won't be shown on the Mess TV", ms.misplaced_remove_reply("U1"))

    def test_points_at_the_original_posts_thread(self):
        self.assertIn("reply `remove` in its thread", ms.misplaced_remove_reply("U1"))

    def test_starts_with_an_emoji_and_mentions_the_poster_in_bold(self):
        reply = ms.misplaced_remove_reply("U1")
        self.assertTrue(reply.startswith(":no_entry_sign: *<@U1> "), reply)

    def test_only_the_first_sentence_is_bold(self):
        first, rest = ms.misplaced_remove_reply("U1").split("\n\n", 1)
        self.assertTrue(first.rstrip().endswith("command.*"), first)
        self.assertNotIn("*", rest)

    def test_no_mention_when_the_poster_is_unknown(self):
        reply = ms.misplaced_remove_reply(None)
        self.assertNotIn("<@", reply)
        self.assertTrue(reply.startswith(":no_entry_sign: *This message"), reply)


class ForwardNoteTests(unittest.TestCase):
    def test_forward_returns_the_forwarders_note(self):
        self.assertEqual(ms.forward_note(FORWARD_WITH_IMAGE_AND_NOTE),
                         "Just checking what happens if I forward this")

    def test_forward_without_a_note_returns_empty(self):
        self.assertEqual(ms.forward_note(FORWARD_TEXT_ONLY), "")

    def test_ordinary_message_has_no_forward_note(self):
        self.assertIsNone(ms.forward_note({"ts": "100.1", "text": "Pizza", "files": []}))


class ParseUntilTests(unittest.TestCase):
    NOW = datetime(2026, 11, 26, 16, 51, tzinfo=timezone.utc)  # a Thursday, GMT

    def _at(self, *args):
        return datetime(*args, tzinfo=ms.LOCAL_TZ).astimezone(timezone.utc)

    def test_show_now_until_date_means_the_end_of_that_day(self):
        result = ms.parse_until("Show now until 11 Dec 26", self.NOW)
        self.assertEqual(result.remove_at, self._at(2026, 12, 11, 23, 59))

    def test_bare_until(self):
        self.assertEqual(ms.parse_until("until 11 Dec", self.NOW).remove_at,
                         self._at(2026, 12, 11, 23, 59))

    def test_show_until(self):
        self.assertEqual(ms.parse_until("show until 11 Dec", self.NOW).remove_at,
                         self._at(2026, 12, 11, 23, 59))

    def test_any_case_and_a_trailing_full_stop(self):
        self.assertEqual(ms.parse_until("  SHOW UNTIL 11 Dec.  ", self.NOW).remove_at,
                         self._at(2026, 12, 11, 23, 59))

    def test_a_given_time_is_kept(self):
        self.assertEqual(ms.parse_until("show until 11 Dec 5pm", self.NOW).remove_at,
                         self._at(2026, 12, 11, 17, 0))

    def test_numeric_dates_are_day_first(self):
        self.assertEqual(ms.parse_until("until 11/12/26", self.NOW).remove_at,
                         self._at(2026, 12, 11, 23, 59))

    def test_hours_keep_the_exact_time(self):
        self.assertEqual(ms.parse_until("until in 3 hours", self.NOW).remove_at,
                         self.NOW + timedelta(hours=3))

    def test_relative_day_means_the_end_of_that_day(self):
        self.assertEqual(ms.parse_until("until tomorrow", self.NOW).remove_at,
                         self._at(2026, 11, 27, 23, 59))

    def test_weekday_means_the_end_of_that_day(self):
        self.assertEqual(ms.parse_until("until Friday", self.NOW).remove_at,
                         self._at(2026, 11, 27, 23, 59))

    def test_today_means_the_end_of_today(self):
        self.assertEqual(ms.parse_until("until today", self.NOW).remove_at,
                         self._at(2026, 11, 26, 23, 59))

    def test_explicit_midnight_is_kept(self):
        self.assertEqual(ms.parse_until("until 11 Dec midnight", self.NOW).remove_at,
                         self._at(2026, 12, 11, 0, 0))

    def test_end_of_day_is_london_time_in_summer(self):
        self.assertEqual(ms.parse_until("until 1 Jul 2027", self.NOW).remove_at,
                         self._at(2027, 7, 1, 23, 59))

    def test_unparseable_date_is_an_instruction_with_no_date(self):
        result = ms.parse_until("until Chrismas", self.NOW)
        self.assertIsNotNone(result)
        self.assertIsNone(result.remove_at)
        self.assertEqual(result.text, "until Chrismas")

    def test_past_date_is_not_understood(self):
        result = ms.parse_until("until yesterday", self.NOW)
        self.assertIsNotNone(result)
        self.assertIsNone(result.remove_at)

    def test_until_must_be_the_whole_message(self):
        self.assertIsNone(ms.parse_until("Xmas party until 11 Dec", self.NOW))

    def test_until_on_a_later_line_does_not_count(self):
        self.assertIsNone(ms.parse_until("Xmas party\nuntil 11 Dec", self.NOW))

    def test_until_with_nothing_after_it_does_not_count(self):
        self.assertIsNone(ms.parse_until("until", self.NOW))

    def test_empty_and_none_text(self):
        self.assertIsNone(ms.parse_until("", self.NOW))
        self.assertIsNone(ms.parse_until(None, self.NOW))


class TakeoverRepliesTests(unittest.TestCase):
    def test_replaced_reply_links_to_the_new_takeover(self):
        self.assertEqual(ms.takeover_replaced_reply("https://x/p1"),
                         "Taken off the display: replaced by <https://x/p1|a newer takeover>.")

    def test_replaced_reply_without_a_link(self):
        self.assertEqual(ms.takeover_replaced_reply(None),
                         "Taken off the display: replaced by a newer takeover.")


class ParseTakeoverTests(unittest.TestCase):
    NOW = datetime(2026, 11, 26, 16, 51, tzinfo=timezone.utc)  # a Thursday, GMT

    def _at(self, *args):
        return datetime(*args, tzinfo=ms.LOCAL_TZ).astimezone(timezone.utc)

    def test_bare_take_over_is_one_hour(self):
        r = ms.parse_takeover("take over", self.NOW)
        self.assertEqual(r.remove_at, self.NOW + timedelta(hours=1))
        self.assertFalse(r.capped)
        self.assertIsNone(r.phrase)

    def test_spellings_and_case(self):
        for t in ["Take over", "TAKEOVER", "take-over", "takeover!", "Take over.", "  take over  "]:
            self.assertIsNotNone(ms.parse_takeover(t, self.NOW), t)

    def test_for_duration(self):
        r = ms.parse_takeover("take over for 2 hours", self.NOW)
        self.assertEqual(r.remove_at, self.NOW + timedelta(hours=2))
        self.assertEqual(r.phrase, "for 2 hours")

    def test_for_minutes(self):
        self.assertEqual(ms.parse_takeover("takeover for 90 mins", self.NOW).remove_at,
                         self.NOW + timedelta(minutes=90))

    def test_until_time(self):
        r = ms.parse_takeover("take over until 10pm", self.NOW)
        self.assertEqual(r.remove_at, self._at(2026, 11, 26, 22, 0))
        self.assertEqual(r.phrase, "until 10pm")

    def test_until_tonight_means_2359(self):
        self.assertEqual(ms.parse_takeover("take over until tonight", self.NOW).remove_at,
                         self._at(2026, 11, 26, 23, 59))

    def test_beyond_24_hours_is_capped(self):
        r = ms.parse_takeover("take over until Saturday", self.NOW)
        self.assertEqual(r.remove_at, self.NOW + timedelta(hours=24))
        self.assertTrue(r.capped)

    def test_unparseable_phrase_is_not_understood(self):
        # Then it's treated as an ordinary caption ("Takeover for charity!").
        r = ms.parse_takeover("take over for a bit", self.NOW)
        self.assertIsNone(r.remove_at)
        self.assertEqual(r.text, "take over for a bit")

    def test_for_seconds(self):
        # Live bug: "take over for 30 seconds" said "Until 23:59 (in 10 hours)".
        self.assertEqual(ms.parse_takeover("take over for 30 seconds", self.NOW).remove_at,
                         self.NOW + timedelta(seconds=30))

    def test_misspelt_minutes(self):
        # Real post: "take over for 10 mintes".
        r = ms.parse_takeover("take over for 10 mintes", self.NOW)
        self.assertEqual(r.remove_at, self.NOW + timedelta(minutes=10))
        self.assertTrue(r.understood)

    def test_misspelt_hours(self):
        self.assertEqual(ms.parse_takeover("take over for 2 hiurs", self.NOW).remove_at,
                         self.NOW + timedelta(hours=2))

    def test_unparseable_phrase_with_a_number_takes_over_for_the_default(self):
        # A number means they meant a time, so it's a takeover -- just not
        # one we could read.
        r = ms.parse_takeover("take over for 10 blorps", self.NOW)
        self.assertEqual(r.remove_at, self.NOW + timedelta(hours=1))
        self.assertFalse(r.understood)

    def test_past_time_takes_over_for_the_default(self):
        # Has a number, so it was meant as a takeover (dateparser's None
        # doesn't say whether a time was unreadable or in the past).
        r = ms.parse_takeover("take over until 25 Nov 2026 10pm", self.NOW)
        self.assertEqual(r.remove_at, self.NOW + timedelta(hours=1))
        self.assertFalse(r.understood)

    def test_until_an_earlier_time_of_day_means_tomorrow(self):
        # Same "prefer the future" reading as `remove 9am`.
        self.assertEqual(ms.parse_takeover("take over until 9am", self.NOW).remove_at,
                         self._at(2026, 11, 27, 9, 0))

    def test_must_be_the_whole_message(self):
        for t in ["Who'll take over the bar rota?", "take over the world", "please take over",
                  "take over\nfor 2 hours", "", None]:
            self.assertIsNone(ms.parse_takeover(t, self.NOW), t)


class MisplacedUntilReplyTests(unittest.TestCase):
    def test_says_not_shown_and_mentions_the_poster(self):
        reply = ms.misplaced_until_reply("U1", "11 Dec")
        self.assertTrue(reply.startswith(":no_entry_sign: *<@U1> "), reply)
        self.assertIn("won't be shown on the Mess TV", reply)

    def test_suggests_the_remove_reply_with_their_own_date(self):
        self.assertIn("reply `remove 11 Dec` in its thread", ms.misplaced_until_reply("U1", "11 Dec"))

    def test_no_mention_when_the_poster_is_unknown(self):
        self.assertNotIn("<@", ms.misplaced_until_reply(None, "11 Dec"))


class DescribeIntervalTests(unittest.TestCase):
    NOW = datetime(2026, 11, 26, 20, 52, tzinfo=timezone.utc)

    def _in(self, **delta):
        return ms._describe_interval(self.NOW + timedelta(**delta), self.NOW)

    def test_seven_days_less_a_few_seconds_is_seven_days(self):
        # Live: the acceptance reply goes out seconds after the post, so a
        # 7-day expiry is 6 days 23:59:5x away -- it said "in 6 days".
        self.assertEqual(self._in(days=7, seconds=-5), "in 7 days")

    def test_exact_days(self):
        self.assertEqual(self._in(days=3), "in 3 days")

    def test_counts_calendar_days_not_24_hour_periods(self):
        # 20:52 + 3d11h is 07:52 four calendar days on -- "in 4 days".
        self.assertEqual(self._in(days=3, hours=11), "in 4 days")

    def test_end_of_day_a_week_on_is_seven_days(self):
        # "remove in 1 week" said just after midnight is 23:59 seven days
        # on: 7d23h away, which plain rounding called "in 8 days".
        now = datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc)  # 01:00 BST
        target = datetime(2026, 8, 8, 23, 59, tzinfo=ms.LOCAL_TZ)
        self.assertEqual(ms._describe_interval(target, now), "in 7 days")

    def test_nearly_a_day_away_but_still_today_is_in_hours(self):
        now = datetime(2026, 11, 26, 0, 10, tzinfo=timezone.utc)
        target = datetime(2026, 11, 26, 23, 45, tzinfo=timezone.utc)
        self.assertEqual(ms._describe_interval(target, now), "in 24 hours")

    def test_calendar_days_are_london_days(self):
        # 23:30 UTC on 31 Jul is already 1 Aug in London (BST).
        now = datetime(2026, 7, 31, 23, 30, tzinfo=timezone.utc)
        target = datetime(2026, 8, 3, 12, 0, tzinfo=ms.LOCAL_TZ)
        self.assertEqual(ms._describe_interval(target, now), "in 2 days")

    def test_a_day_less_a_few_seconds_is_one_day(self):
        self.assertEqual(self._in(days=1, seconds=-5), "in 1 day")

    def test_under_a_day_is_in_hours_rounded_to_the_nearest(self):
        self.assertEqual(self._in(hours=5, minutes=40), "in 6 hours")
        self.assertEqual(self._in(hours=5, minutes=20), "in 5 hours")

    def test_an_hour_less_a_few_seconds_is_one_hour(self):
        self.assertEqual(self._in(hours=1, seconds=-5), "in 1 hour")

    def test_under_an_hour_is_in_minutes_rounded_to_the_nearest(self):
        self.assertEqual(self._in(minutes=30, seconds=-5), "in 30 minutes")
        self.assertEqual(self._in(minutes=1), "in 1 minute")

    def test_under_half_a_minute(self):
        self.assertEqual(self._in(seconds=20), "in under a minute")

    def test_past_or_now(self):
        self.assertEqual(self._in(seconds=0), "now")
        self.assertEqual(self._in(seconds=-30), "now")


class ParseCommandTests(unittest.TestCase):
    NOW = datetime(2026, 9, 3, 12, 0, tzinfo=timezone.utc)  # a Thursday

    def test_cancel_is_not_a_trigger_word(self):
        # "cancel"/"delete"/"undo" used to also work as removal aliases;
        # "remove" is now the only recognized trigger word.
        self.assertIsNone(ms.parse_command("please cancel this", self.NOW))

    def test_delete_is_not_a_trigger_word(self):
        self.assertIsNone(ms.parse_command("DELETE", self.NOW))

    def test_undo_is_not_a_trigger_word(self):
        self.assertIsNone(ms.parse_command("undo please", self.NOW))

    def test_bare_remove_means_now(self):
        result = ms.parse_command("remove", self.NOW)
        self.assertEqual(result.remove_at, self.NOW)

    def test_numeric_dates_are_day_first(self):
        # Was read month-first: "11/12/26" came out as 12 Nov 2126.
        result = ms.parse_command("remove 11/12/26", self.NOW)
        self.assertEqual(result.remove_at.astimezone(ms.LOCAL_TZ).date(), date(2026, 12, 11))

    def test_remove_now_means_now(self):
        result = ms.parse_command("remove now", self.NOW)
        self.assertEqual(result.remove_at, self.NOW)

    def _local(self, *args):
        return datetime(*args, tzinfo=ms.LOCAL_TZ).astimezone(timezone.utc)

    def test_remove_in_one_week_means_the_end_of_that_day(self):
        result = ms.parse_command("remove in 1 week", self.NOW)
        self.assertEqual(result.remove_at, self._local(2026, 9, 10, 23, 59))

    def test_remove_in_hours_keeps_the_exact_time(self):
        result = ms.parse_command("remove in 2 hours", self.NOW)
        self.assertEqual(result.remove_at, self.NOW + timedelta(hours=2))

    def test_remove_in_seconds_keeps_the_exact_time(self):
        # Seconds used to count as "no time given", so this meant 23:59.
        for phrase in ["remove in 30 seconds", "remove in 30 secs", "remove in 30s"]:
            result = ms.parse_command(phrase, self.NOW)
            self.assertEqual(result.remove_at, self.NOW + timedelta(seconds=30), phrase)

    def test_remove_in_minutes_keeps_the_exact_time(self):
        result = ms.parse_command("remove in 30 minutes", self.NOW)
        self.assertEqual(result.remove_at, self.NOW + timedelta(minutes=30))

    def test_remove_date_without_a_time_means_the_end_of_that_day(self):
        result = ms.parse_command("remove 10 Sept", self.NOW)
        self.assertEqual(result.remove_at, self._local(2026, 9, 10, 23, 59))

    def test_remove_tomorrow_means_the_end_of_tomorrow(self):
        result = ms.parse_command("remove tomorrow", self.NOW)
        self.assertEqual(result.remove_at, self._local(2026, 9, 4, 23, 59))

    def test_remove_past_date_is_not_understood(self):
        result = ms.parse_command("remove yesterday", self.NOW)
        self.assertIsNotNone(result)
        self.assertIsNone(result.remove_at)

    def test_remove_next_thursday_resolves_to_the_future(self):
        result = ms.parse_command("remove thursday", self.NOW)
        self.assertGreater(result.remove_at, self.NOW)
        self.assertEqual(result.remove_at.astimezone(ms.LOCAL_TZ).strftime("%A"), "Thursday")

    def test_remove_with_explicit_date(self):
        # A bare date with no time means midnight at the start of that day
        # in London, which the test checks in local terms (it may be the
        # previous UTC calendar day).
        result = ms.parse_command("remove 10 Sept", self.NOW)
        self.assertEqual(result.remove_at.astimezone(ms.LOCAL_TZ).date().isoformat(), "2026-09-10")

    def test_remove_with_explicit_date_and_time(self):
        # 10 Sept 2026 is British Summer Time (UTC+1) -- "10am" with no
        # explicit zone means 10am in London (09:00 UTC), not 10am UTC.
        result = ms.parse_command("remove 10 Sept 10am", self.NOW)
        self.assertEqual(result.remove_at.isoformat(), "2026-09-10T09:00:00+00:00")

    def test_remove_with_explicit_time_in_winter_is_gmt(self):
        # December is GMT (UTC+0), so no DST offset applies.
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        result = ms.parse_command("remove 10 Dec 10am", now)
        self.assertEqual(result.remove_at.isoformat(), "2026-12-10T10:00:00+00:00")

    def test_remove_with_unparseable_phrase_has_no_remove_at(self):
        # The trigger word was there, but the phrase after it couldn't be
        # understood as a date -- distinct from a *bare* "remove" (which
        # means "now"). poll_slack uses remove_at is None to reply
        # "I didn't understand that" rather than silently removing now.
        result = ms.parse_command("remove pronto pronto pronto", self.NOW)
        self.assertIsNotNone(result)
        self.assertIsNone(result.remove_at)

    def test_remove_with_ambiguous_bare_number_is_still_a_valid_date(self):
        # dateparser treats a bare number as a day-or-month number, not
        # gibberish -- this documents that "remove 10" is NOT the
        # unparseable case above, even though it's surprising (see also
        # the ambiguous-bare-number discussion for this command).
        result = ms.parse_command("remove 10", self.NOW)
        self.assertIsNotNone(result.remove_at)

    # Live bug 2026-11-06: "remove today at 2200" removed the post
    # immediately -- dateparser kept "today", silently dropped "2200", and
    # returned the current moment. 17:48 on a November day is GMT, so
    # London time and UTC coincide in these tests.
    EVENING = datetime(2026, 11, 6, 17, 48, tzinfo=timezone.utc)

    def test_four_digit_24h_time_after_at_is_a_time(self):
        result = ms.parse_command("remove today at 2200", self.EVENING)
        self.assertEqual(result.remove_at.isoformat(), "2026-11-06T22:00:00+00:00")

    def test_four_digit_24h_time_with_tomorrow(self):
        result = ms.parse_command("remove tomorrow at 0900", self.EVENING)
        self.assertEqual(result.remove_at.isoformat(), "2026-11-07T09:00:00+00:00")

    def test_tonight_with_a_time_means_today(self):
        result = ms.parse_command("remove tonight at 11pm", self.EVENING)
        self.assertEqual(result.remove_at.isoformat(), "2026-11-06T23:00:00+00:00")

    def test_year_after_a_date_is_still_a_year(self):
        result = ms.parse_command("remove 13 Nov 2026", self.EVENING)
        self.assertEqual(result.remove_at.date().isoformat(), "2026-11-13")

    def test_today_and_tonight_mean_the_end_of_today(self):
        # These used to be "not understood": dateparser lands them exactly
        # on now, and removing immediately was the wrong reading. With no
        # time given they now mean 23:59, like any other day.
        end_of_today = self.EVENING.astimezone(ms.LOCAL_TZ).replace(
            hour=23, minute=59, second=0, microsecond=0).astimezone(timezone.utc)
        for phrase in ("remove today", "remove tonight"):
            with self.subTest(phrase=phrase):
                self.assertEqual(ms.parse_command(phrase, self.EVENING).remove_at, end_of_today)

    def test_unrelated_reply_does_not_match(self):
        self.assertIsNone(ms.parse_command("nice!", self.NOW))

    def test_empty_reply_does_not_match(self):
        self.assertIsNone(ms.parse_command("", self.NOW))

    def test_none_reply_does_not_match(self):
        self.assertIsNone(ms.parse_command(None, self.NOW))


class RemovalNoticeTests(unittest.TestCase):
    def _entry(self, **overrides):
        entry = {"kind": "text", "text": "Old announcement", "author": "Jane",
                 "author_id": "U1", "local_files": [], "remove_reason": "ttl"}
        return {**entry, **overrides}

    def test_text_entry_quotes_the_text_and_mentions_the_author(self):
        self.assertEqual(
            ms.build_removal_notice(self._entry(), ttl_days=7),
            'I\'ve removed "Old announcement" posted by <@U1> (expired after 7 days)')

    def test_until_entry_says_it_reached_the_requested_date(self):
        notice = ms.build_removal_notice(self._entry(remove_reason="until"), ttl_days=7)
        self.assertTrue(notice.endswith("(reached the date asked for when it was posted)"), notice)

    def test_takeover_entry_says_the_takeover_ended(self):
        # Live bug: a 5-minute takeover's notice said "expired after 7 days".
        notice = ms.build_removal_notice(self._entry(remove_reason="takeover"), ttl_days=7)
        self.assertTrue(notice.endswith("(the takeover ended)"), notice)

    def test_entry_without_author_id_falls_back_to_the_name(self):
        entry = self._entry()
        del entry["author_id"]
        self.assertIn("posted by Jane (", ms.build_removal_notice(entry, ttl_days=7))

    def test_entry_with_null_author_id_falls_back_to_the_name(self):
        notice = ms.build_removal_notice(self._entry(author_id=None), ttl_days=7)
        self.assertIn("posted by Jane (", notice)

    def test_captionless_image_is_described_without_its_filename(self):
        entry = self._entry(kind="attachment", text="", local_files=["/x/slack-1.png"])
        notice = ms.build_removal_notice(entry, ttl_days=7)
        self.assertTrue(notice.startswith("I've removed the image posted by <@U1>"))
        self.assertNotIn("slack-1.png", notice)

    def test_captionless_multi_image_post_states_the_count(self):
        entry = self._entry(kind="attachment", text="",
                            local_files=["/x/slack-1-0.png", "/x/slack-1-1.heic", "/x/slack-1-2.jpg"])
        self.assertTrue(ms.build_removal_notice(entry, ttl_days=7)
                        .startswith("I've removed the 3 images posted by"))

    def test_captionless_pdf_is_described_as_a_pdf(self):
        entry = self._entry(kind="attachment", text="", local_files=["/x/slack-1.PDF"])
        self.assertTrue(ms.build_removal_notice(entry, ttl_days=7)
                        .startswith("I've removed the PDF posted by"))

    def test_captioned_attachment_quotes_the_caption_only(self):
        entry = self._entry(kind="attachment", text="Free pizza today!",
                            local_files=["/x/slack-1.png"])
        notice = ms.build_removal_notice(entry, ttl_days=7)
        self.assertTrue(notice.startswith('I\'ve removed "Free pizza today!" posted by'))
        self.assertNotIn("slack-1.png", notice)

    def test_long_text_is_truncated(self):
        notice = ms.build_removal_notice(self._entry(text="x" * 100), ttl_days=7)
        self.assertIn('"' + "x" * 77 + '..."', notice)

    def test_attachment_without_local_files_falls_back(self):
        entry = self._entry(kind="attachment", text="", local_files=[])
        self.assertTrue(ms.build_removal_notice(entry, ttl_days=7)
                        .startswith("I've removed the attachment posted by"))

    def test_command_removal_names_the_requester_without_mentioning_them(self):
        entry = self._entry(remove_reason="command", remove_requested_by="Richard")
        self.assertTrue(ms.build_removal_notice(entry, ttl_days=7)
                        .endswith("posted by <@U1> (requested by Richard)"))

    def test_command_removal_without_requester_falls_back_to_the_author_name(self):
        entry = self._entry(remove_reason="command")
        self.assertTrue(ms.build_removal_notice(entry, ttl_days=7)
                        .endswith("(requested by Jane)"))


class DescribeEntryTests(unittest.TestCase):
    def test_text_entry_shows_the_text(self):
        entry = {"kind": "text", "text": "Pizza in the kitchen!"}
        self.assertEqual(ms._describe_entry(entry), "Pizza in the kitchen!")

    def test_attachment_without_caption_shows_filename_only(self):
        entry = {"kind": "attachment", "text": "", "local_files": ["/x/slack-1.png"]}
        self.assertEqual(ms._describe_entry(entry), "slack-1.png")

    def test_attachment_with_caption_shows_both(self):
        entry = {"kind": "attachment", "text": "Free pizza today!", "local_files": ["/x/slack-1.png"]}
        self.assertEqual(ms._describe_entry(entry), "Free pizza today! (slack-1.png)")

    def test_attachment_caption_is_truncated_like_text_entries(self):
        long_caption = "x" * 100
        entry = {"kind": "attachment", "text": long_caption, "local_files": ["/x/slack-1.png"]}
        result = ms._describe_entry(entry)
        self.assertTrue(result.startswith("x" * 77 + "..."))
        self.assertTrue(result.endswith("(slack-1.png)"))

    def test_attachment_without_local_files_falls_back(self):
        entry = {"kind": "attachment", "text": "", "local_files": []}
        self.assertEqual(ms._describe_entry(entry), "attachment")


class LocalFilenameTests(unittest.TestCase):
    def test_builds_expected_filename(self):
        self.assertEqual(ms.local_filename("1735300000.000100", "pdf"), "slack-1735300000.000100.pdf")

    def test_builds_expected_filename_with_index(self):
        self.assertEqual(
            ms.local_filename("1735300000.000100", "png", index=2),
            "slack-1735300000.000100-2.png",
        )


class ConvertEmojiShortcodesTests(unittest.TestCase):
    """convert_emoji_shortcodes() is a lookup against bin/emoji_shortcodes.json
    (generated from iamcal/emoji-data, see generate_emoji_shortcodes.py) --
    that dataset's `short_names` match Slack's own shortcode naming
    directly, so these tests check behaviour (unknown codes, skin tones,
    plain text) rather than re-deriving the dataset's own content."""

    def test_plain_shortcode_becomes_unicode(self):
        self.assertEqual(ms.convert_emoji_shortcodes(":bangbang:"), "‼️")

    def test_shortcode_with_skin_tone_modifier_becomes_unicode(self):
        self.assertEqual(
            ms.convert_emoji_shortcodes(":raised_hands::skin-tone-2:"),
            "\U0001f64c\U0001f3fb",
        )

    def test_unknown_shortcode_is_left_as_is(self):
        self.assertEqual(ms.convert_emoji_shortcodes(":not_a_real_emoji:"), ":not_a_real_emoji:")

    def test_unrecognized_shortcode_with_trailing_skin_tone_is_left_as_is(self):
        self.assertEqual(
            ms.convert_emoji_shortcodes(":not_a_real_emoji::skin-tone-2:"),
            ":not_a_real_emoji::skin-tone-2:",
        )

    def test_plain_text_is_unchanged(self):
        self.assertEqual(ms.convert_emoji_shortcodes("Pizza in the kitchen!"), "Pizza in the kitchen!")

    def test_empty_string_is_unchanged(self):
        self.assertEqual(ms.convert_emoji_shortcodes(""), "")

    def test_slack_specific_shortcode_name_divergence_is_handled(self):
        # Regression: a numeral shortcode ("3"), not a spelled-out word --
        # the very first divergence found live, when a message with ~50
        # shortcodes had exactly this one left as literal text.
        self.assertEqual(ms.convert_emoji_shortcodes(":smiling_face_with_3_hearts:"), "\U0001f970")

    def test_hyphenated_shortcode_is_handled(self):
        # Regression: "woman-shrugging" (hyphen) rendered as literal text
        # plus a stray flesh-tone square under the old `emoji`-package
        # approach -- a plain dataset lookup has no hyphen/underscore
        # mismatch to trip over.
        self.assertEqual(ms.convert_emoji_shortcodes(":woman-shrugging:"), "\U0001f937‍♀️")

    def test_skin_tone_on_a_zwj_emoji_is_ordered_correctly(self):
        # Regression: a naive "append the modifier wherever :skin-tone-N:
        # appeared" put it after the *whole* ZWJ sequence (base, ZWJ,
        # female sign, VS16, modifier) -- an invalid order that rendered
        # live on the Pi as the base emoji plus a separate stray flesh-tone
        # square. The dataset's skin-tone variants are pre-composed in the
        # correct order, so no ordering logic is needed here at all.
        self.assertEqual(
            ms.convert_emoji_shortcodes(":woman-shrugging::skin-tone-2:"),
            "\U0001f937\U0001f3fb‍♀️",
        )

    def test_two_letter_country_flag_shortcode_is_handled(self):
        # Regression: under the old `emoji`-package approach, almost no
        # ISO two-letter country flags resolved at all (its aliases are
        # name-based, e.g. "laos" not "la") -- a dataset built on Slack's
        # own shortcode naming has every one of these directly.
        self.assertEqual(ms.convert_emoji_shortcodes(":flag-la:"), "\U0001f1f1\U0001f1e6")
        self.assertEqual(ms.convert_emoji_shortcodes(":flag-ag:"), "\U0001f1e6\U0001f1ec")
        self.assertEqual(ms.convert_emoji_shortcodes(":flag-gb:"), "\U0001f1ec\U0001f1e7")

    def test_uk_nation_flag_shortcodes_are_handled(self):
        # Regression: England/Scotland/Wales aren't ISO country codes --
        # the `emoji` package only had a handful of these aliased at all.
        self.assertEqual(
            ms.convert_emoji_shortcodes(":flag-england:"),
            "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",
        )
        self.assertEqual(
            ms.convert_emoji_shortcodes(":flag-scotland:"),
            "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f",
        )
        self.assertEqual(
            ms.convert_emoji_shortcodes(":flag-wales:"),
            "\U0001f3f4\U000e0067\U000e0062\U000e0077\U000e006c\U000e0073\U000e007f",
        )

    def test_gendered_role_shortcode_is_handled(self):
        # Regression: under the old `emoji`-package approach, gendered role
        # emoji ("mage", "vampire", "cook", ...) needed a fallback chain to
        # cope with the package naming some "<role>_man"/"<role>_woman" and
        # others "man_<role>"/"woman_<role>" -- a dataset lookup by Slack's
        # own naming sidesteps the inconsistency entirely.
        self.assertEqual(ms.convert_emoji_shortcodes(":female_mage:"), "\U0001f9d9‍♀️")
        self.assertEqual(ms.convert_emoji_shortcodes(":male_mage:"), "\U0001f9d9‍♂️")

    def test_gendered_role_shortcode_with_skin_tone_is_ordered_correctly(self):
        self.assertEqual(
            ms.convert_emoji_shortcodes(":female_mage::skin-tone-2:"),
            "\U0001f9d9\U0001f3fb‍♀️",
        )

    def test_hyphenated_gendered_role_shortcode_is_handled(self):
        # Regression: Slack sends "male-cook" (hyphen) for this one, not
        # "male_cook" -- the `emoji` package had no "cook" role emoji in
        # its alias table at all, only its separate CLDR "en" table.
        self.assertEqual(
            ms.convert_emoji_shortcodes(":male-cook::skin-tone-2:"),
            "\U0001f468\U0001f3fb‍\U0001f373",
        )


class ResolveMentionsTests(unittest.TestCase):
    def test_user_mention_without_label_is_resolved_via_api(self):
        api = FakeSlackAPI(user_names={"U0C5206CBK6": "Jane"})
        self.assertEqual(ms.resolve_mentions("<@U0C5206CBK6> nice!", api), "@Jane nice!")

    def test_user_mention_with_embedded_label_skips_api_lookup(self):
        class NoLookupAPI(FakeSlackAPI):
            def user_name(self, user_id):
                raise AssertionError("should not call user_name when a label is embedded")

        api = NoLookupAPI()
        self.assertEqual(ms.resolve_mentions("<@U123|janedoe> hi", api), "@janedoe hi")

    def test_user_mention_lookup_failure_falls_back_to_raw_id(self):
        class FailingAPI(FakeSlackAPI):
            def user_name(self, user_id):
                raise ms.SlackAPIError("users.info boom")

        api = FailingAPI()
        self.assertEqual(ms.resolve_mentions("<@U0C5206CBK6> hi", api), "@U0C5206CBK6 hi")

    def test_channel_mention_uses_embedded_name(self):
        api = FakeSlackAPI()
        self.assertEqual(
            ms.resolve_mentions("see <#C0123456|general> for details", api),
            "see #general for details",
        )

    def test_channel_mention_without_label_is_resolved_via_api(self):
        # Slack doesn't always embed the channel name -- seen live with a
        # plain-text "#channel-name" that Slack still linkifies, but
        # without the label the web UI would fetch client-side.
        api = FakeSlackAPI(channel_names={"C0C508P9FPB": "mess-tv"})
        self.assertEqual(
            ms.resolve_mentions("welcome to <#C0C508P9FPB>", api),
            "welcome to #mess-tv",
        )

    def test_channel_mention_lookup_failure_falls_back_to_raw_id(self):
        class FailingAPI(FakeSlackAPI):
            def channel_name(self, channel_id):
                raise ms.SlackAPIError("conversations.info boom")

        api = FailingAPI()
        self.assertEqual(ms.resolve_mentions("<#C0123456> hi", api), "#C0123456 hi")

    def test_special_mentions_become_at_forms(self):
        api = FakeSlackAPI()
        self.assertEqual(ms.resolve_mentions("<!here> urgent", api), "@here urgent")
        self.assertEqual(ms.resolve_mentions("<!channel> all hands", api), "@channel all hands")
        self.assertEqual(ms.resolve_mentions("<!everyone> hi", api), "@everyone hi")

    def test_subteam_mention_uses_embedded_label(self):
        api = FakeSlackAPI()
        self.assertEqual(
            ms.resolve_mentions("ping <!subteam^S123|@eng-team>", api),
            "ping @eng-team",
        )

    def test_url_link_is_left_untouched(self):
        # <url|label>/<url> are handled client-side (web/app.js); this
        # function only touches @/#/! mention syntax.
        api = FakeSlackAPI()
        text = "<https://example.com|Sign up> here"
        self.assertEqual(ms.resolve_mentions(text, api), text)

    def test_plain_text_is_unchanged(self):
        api = FakeSlackAPI()
        self.assertEqual(ms.resolve_mentions("Pizza in the kitchen!", api), "Pizza in the kitchen!")


class StateLoadSaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_load_state_missing_file_returns_empty_dict(self):
        result = ms.load_state(self.tmp_dir / "data" / "slack-state.json")
        self.assertEqual(result, {})

    def test_save_then_load_round_trips(self):
        state = {"123.456": {"status": "active", "kind": "text", "text": "hi",
                              "author": "Jane", "posted_at": "2026-08-01T00:00:00+00:00",
                              "local_files": [], "remove_at": "2026-08-01T00:00:00+00:00", "remove_reason": "ttl"}}
        path = self.tmp_dir / "data" / "slack-state.json"
        ms.save_state(state, path)
        self.assertEqual(ms.load_state(path), state)

    def test_save_creates_parent_directory(self):
        path = self.tmp_dir / "nested" / "data" / "slack-state.json"
        ms.save_state({}, path)
        self.assertTrue(path.exists())

    def test_save_leaves_no_temp_files_behind(self):
        path = self.tmp_dir / "data" / "slack-state.json"
        ms.save_state({"a": 1}, path)
        leftovers = list(path.parent.glob(".slack-state-*"))
        self.assertEqual(leftovers, [])

    def test_load_state_corrupt_json_returns_empty_dict(self):
        path = self.tmp_dir / "data" / "slack-state.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not valid json")
        result = ms.load_state(path)
        self.assertEqual(result, {})


class SlackWebAPICallTests(unittest.TestCase):
    def test_malformed_json_response_raises_slack_api_error(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        fake_resp = mock.MagicMock()
        fake_resp.read.return_value = b"not json{"
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False
        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            with self.assertRaises(ms.SlackAPIError):
                api._call("conversations.history", {"channel": "C1", "oldest": "0"})

    def test_history_paginates_until_next_cursor_is_empty(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        pages = [
            {"ok": True, "messages": [{"ts": "1"}, {"ts": "2"}],
             "response_metadata": {"next_cursor": "abc"}},
            {"ok": True, "messages": [{"ts": "3"}],
             "response_metadata": {"next_cursor": ""}},
        ]
        calls = []

        def fake_call(method, params):
            calls.append(params)
            return pages[len(calls) - 1]

        with mock.patch.object(api, "_call", side_effect=fake_call):
            messages = api.history("C1", "0")

        self.assertEqual([m["ts"] for m in messages], ["1", "2", "3"])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("cursor", calls[0])
        self.assertEqual(calls[1]["cursor"], "abc")

    def test_auth_test_returns_bot_user_id(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        with mock.patch.object(api, "_call", return_value={"ok": True, "user_id": "UBOT1"}):
            self.assertEqual(api.auth_test(), "UBOT1")


    def test_workspace_url_comes_from_auth_test_and_is_cached(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        with mock.patch.object(api, "_call", return_value={"ok": True, "url": "https://mess.slack.com/"}) as call:
            self.assertEqual(api.workspace_url(), "https://mess.slack.com/")
            self.assertEqual(api.workspace_url(), "https://mess.slack.com/")
        self.assertEqual(call.call_count, 1)

    def test_post_message_sends_blocks_as_json(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "hi"}}]
        with mock.patch.object(api, "_call", return_value={"ok": True}) as call:
            api.post_message("C1", "hi", thread_ts="100.1", blocks=blocks)
        params = call.call_args[0][1]
        self.assertEqual(json.loads(params["blocks"]), blocks)

    def test_post_message_without_blocks_sends_no_blocks_param(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        with mock.patch.object(api, "_call", return_value={"ok": True}) as call:
            api.post_message("C1", "hi")
        self.assertNotIn("blocks", call.call_args[0][1])


class SlackWebAPIRateLimitTests(unittest.TestCase):
    def _http_429(self, retry_after=None):
        headers = email.message.Message()
        if retry_after is not None:
            headers.add_header("Retry-After", str(retry_after))
        return urllib.error.HTTPError(
            url="https://slack.com/api/conversations.history", code=429,
            msg="Too Many Requests", hdrs=headers, fp=io.BytesIO(b""),
        )

    def test_429_raises_rate_limited_error_with_retry_after(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        with mock.patch("urllib.request.urlopen", side_effect=self._http_429(retry_after=30)):
            with self.assertRaises(ms.SlackRateLimitedError) as ctx:
                api._call("conversations.history", {"channel": "C1", "oldest": "0"})
        self.assertEqual(ctx.exception.retry_after, 30)

    def test_429_without_retry_after_header_has_none(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        with mock.patch("urllib.request.urlopen", side_effect=self._http_429()):
            with self.assertRaises(ms.SlackRateLimitedError) as ctx:
                api._call("conversations.history", {"channel": "C1", "oldest": "0"})
        self.assertIsNone(ctx.exception.retry_after)

    def test_ratelimited_error_field_raises_rate_limited_error(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        fake_resp = mock.MagicMock()
        fake_resp.read.return_value = json.dumps({"ok": False, "error": "ratelimited"}).encode()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False
        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            with self.assertRaises(ms.SlackRateLimitedError):
                api._call("conversations.history", {"channel": "C1", "oldest": "0"})

    def test_non_rate_limit_http_error_is_plain_slack_api_error(self):
        api = ms.SlackWebAPI(token="xoxb-test")
        err = urllib.error.HTTPError(
            url="https://slack.com/api/conversations.history", code=500,
            msg="Internal Server Error", hdrs=email.message.Message(), fp=io.BytesIO(b""),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(ms.SlackAPIError) as ctx:
                api._call("conversations.history", {"channel": "C1", "oldest": "0"})
        self.assertNotIsInstance(ctx.exception, ms.SlackRateLimitedError)


def _entry(status, posted_at, kind="text", local_files=None, remove_at=None, remove_reason="ttl"):
    return {"status": status, "kind": kind, "text": "x", "author": "A",
            "posted_at": posted_at, "local_files": local_files or [],
            "remove_at": remove_at or posted_at, "remove_reason": remove_reason}


class SweepExpiredTests(unittest.TestCase):
    def test_active_entry_past_remove_at_is_expired(self):
        state = {"1": _entry("active", "2026-01-01T00:00:00+00:00",
                              remove_at="2026-01-31T00:00:00+00:00")}
        now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        ms.sweep_expired(state, now=now)
        self.assertEqual(state["1"]["status"], "expired")

    def test_active_entry_before_remove_at_stays_active(self):
        state = {"1": _entry("active", "2026-07-30T00:00:00+00:00",
                              remove_at="2026-08-29T00:00:00+00:00")}
        now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        ms.sweep_expired(state, now=now)
        self.assertEqual(state["1"]["status"], "active")

    def test_already_cancelled_entry_is_left_alone(self):
        state = {"1": _entry("cancelled", "2020-01-01T00:00:00+00:00",
                              remove_at="2020-01-31T00:00:00+00:00")}
        now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        ms.sweep_expired(state, now=now)
        self.assertEqual(state["1"]["status"], "cancelled")

    def test_returns_local_files_of_newly_expired_entries(self):
        state = {"1": _entry("active", "2020-01-01T00:00:00+00:00", kind="attachment",
                              local_files=["/tmp/a.png"], remove_at="2020-01-31T00:00:00+00:00")}
        now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        result = ms.sweep_expired(state, now=now)
        self.assertEqual(result, ["/tmp/a.png"])

    def test_does_not_return_files_for_entries_still_active(self):
        state = {"1": _entry("active", "2026-07-30T00:00:00+00:00", kind="attachment",
                              local_files=["/tmp/a.png"], remove_at="2026-08-29T00:00:00+00:00")}
        now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        result = ms.sweep_expired(state, now=now)
        self.assertEqual(result, [])


class SortedActiveEntriesTests(unittest.TestCase):
    def test_filters_out_non_active(self):
        state = {"1": _entry("active", "2026-01-01T00:00:00+00:00"),
                  "2": _entry("expired", "2026-01-02T00:00:00+00:00")}
        result = ms.sorted_active_entries(state)
        self.assertEqual([ts for ts, _ in result], ["1"])

    def test_sorts_by_posted_at_ascending(self):
        state = {"1": _entry("active", "2026-01-03T00:00:00+00:00"),
                  "2": _entry("active", "2026-01-01T00:00:00+00:00"),
                  "3": _entry("active", "2026-01-02T00:00:00+00:00")}
        result = ms.sorted_active_entries(state)
        self.assertEqual([ts for ts, _ in result], ["2", "3", "1"])

    def test_empty_state_returns_empty_list(self):
        self.assertEqual(ms.sorted_active_entries({}), [])


class FakeSlackAPI:
    """Test double for SlackAPI -- no network."""

    def __init__(self, messages=None, replies_by_ts=None, user_names=None, channel_names=None,
                 downloads_fail_for=None, posts_fail=False, blocks_fail=False,
                 workspace_url_fails=False):
        self.blocks_fail = blocks_fail
        self.workspace_url_fails = workspace_url_fails
        self.messages = messages or []
        self.replies_by_ts = replies_by_ts or {}
        self.user_names = user_names or {}
        self.channel_names = channel_names or {}
        self.downloads_fail_for = downloads_fail_for or set()
        self.posts_fail = posts_fail
        self.downloaded = {}
        self.posted_messages = []
        self.history_oldest_calls = []
        self.replies_calls = []

    def history(self, channel, oldest):
        self.history_oldest_calls.append(oldest)
        return self.messages

    def replies(self, channel, thread_ts):
        self.replies_calls.append(thread_ts)
        return self.replies_by_ts.get(thread_ts, [])

    def user_name(self, user_id):
        return self.user_names.get(user_id, user_id)

    def channel_name(self, channel_id):
        return self.channel_names.get(channel_id, channel_id)

    def download(self, url, dest_path):
        if url in self.downloads_fail_for:
            raise ms.SlackAPIError("download failed")
        Path(dest_path).write_bytes(b"fake-bytes")
        self.downloaded[url] = str(dest_path)

    def post_message(self, channel, text, thread_ts=None, reply_broadcast=False, blocks=None):
        if self.posts_fail or (blocks is not None and self.blocks_fail):
            raise ms.SlackAPIError("chat.postMessage failed")
        posted = {"channel": channel, "text": text, "thread_ts": thread_ts,
                  "reply_broadcast": reply_broadcast}
        self.posted_messages.append(posted if blocks is None else {**posted, "blocks": blocks})

    def auth_test(self):
        return ""

    def workspace_url(self):
        if self.workspace_url_fails:
            raise ms.SlackAPIError("auth.test failed")
        return "https://mess.slack.com/"


def _list_entry(**overrides):
    entry = {
        "ts": "100.1", "status": "active", "kind": "text", "text": "Pizza today!",
        "author": "Jane", "author_id": "U1", "local_files": [],
        "posted_at": "2026-08-01T00:00:00+00:00", "remove_at": "2026-08-04T09:00:00+00:00",
    }
    return {**entry, **overrides}


class MessagePermalinkTests(unittest.TestCase):
    def test_builds_slacks_archive_link(self):
        self.assertEqual(
            ms.message_permalink("https://mess.slack.com/", "C1", "1700000000.000200"),
            "https://mess.slack.com/archives/C1/p1700000000000200",
        )


class LiveEntriesTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 8, 1, tzinfo=timezone.utc)

    def test_returns_active_entries_oldest_first(self):
        state = {
            "200.1": _list_entry(ts="200.1", posted_at="2026-07-31T00:00:00+00:00"),
            "100.1": _list_entry(ts="100.1", posted_at="2026-07-30T00:00:00+00:00"),
        }
        self.assertEqual([e["ts"] for e in ms.live_entries(state, self.now)], ["100.1", "200.1"])

    def test_leaves_out_entries_that_are_not_active(self):
        state = {
            "100.1": _list_entry(status="cancelled"),
            "100.2": {"ts": "100.2", "status": "ignored", "posted_at": "2026-07-30T00:00:00+00:00"},
        }
        self.assertEqual(ms.live_entries(state, self.now), [])

    def test_leaves_out_an_active_entry_already_past_its_removal_time(self):
        state = {"100.1": _list_entry(remove_at="2026-07-31T23:59:00+00:00")}
        self.assertEqual(ms.live_entries(state, self.now), [])


class BuildListEntryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 8, 1, 9, 0, tzinfo=timezone.utc)
        self.link = "https://mess.slack.com/archives/C1/p1001"

    def test_takeover_is_labelled(self):
        entry = _list_entry(kind="attachment", text="", local_files=["/x/slack-100.1.png"],
                            file_ids=["F1"], takeover=True)
        line, blocks = ms.build_list_entry(entry, self.now, self.link, 1)
        self.assertIn("Taking over the display", line)
        self.assertEqual(blocks[0]["text"]["text"], "*1.* Taking over the display")

    def test_text_post_shows_the_text(self):
        line, blocks = ms.build_list_entry(_list_entry(), self.now, self.link, 1)
        self.assertEqual(blocks[0]["type"], "section")
        self.assertIn("Pizza today!", blocks[0]["text"]["text"])
        self.assertIn("Pizza today!", line)

    def test_details_give_author_removal_date_interval_and_link(self):
        line, blocks = ms.build_list_entry(_list_entry(), self.now, self.link, 1)
        details = blocks[-1]["elements"][0]["text"]
        self.assertEqual(blocks[-1]["type"], "context")
        for text in (details, line):
            self.assertIn("Jane", text)
            # 09:00 UTC is 10:00 in London during BST.
            self.assertIn("until 4 Aug 2026 10:00 (in 3 days)", text)
            self.assertIn(f"<{self.link}|view post>", text)

    def test_no_link_when_the_permalink_is_unknown(self):
        line, blocks = ms.build_list_entry(_list_entry(), self.now, None, 1)
        self.assertNotIn("view post", line)
        self.assertNotIn("view post", blocks[-1]["elements"][0]["text"])

    def test_image_only_post_shows_the_image_by_its_slack_file_id(self):
        entry = _list_entry(kind="attachment", text="", local_files=["/s/slack-100.1.jpg"],
                            file_ids=["F1"])
        line, blocks = ms.build_list_entry(entry, self.now, self.link, 1)
        self.assertEqual([b["type"] for b in blocks], ["section", "image", "context"])
        self.assertEqual(blocks[1]["slack_file"], {"id": "F1"})
        self.assertTrue(blocks[1]["alt_text"])
        self.assertIn("Image", line)

    def test_image_with_caption_shows_just_the_text(self):
        entry = _list_entry(kind="attachment", text="Bake sale", local_files=["/s/slack-100.1.jpg"],
                            file_ids=["F1"])
        _, blocks = ms.build_list_entry(entry, self.now, self.link, 1)
        self.assertEqual([b["type"] for b in blocks], ["section", "context"])
        self.assertIn("Bake sale", blocks[0]["text"]["text"])

    def test_several_images_show_the_first_and_say_how_many_there_are(self):
        entry = _list_entry(kind="attachment", text="",
                            local_files=["/s/slack-100.1-0.png", "/s/slack-100.1-1.png", "/s/slack-100.1-2.png"],
                            file_ids=["F1", "F2", "F3"])
        line, blocks = ms.build_list_entry(entry, self.now, self.link, 1)
        self.assertEqual(blocks[1]["slack_file"], {"id": "F1"})
        self.assertIn("first of 3 images", blocks[-1]["elements"][0]["text"])
        self.assertIn("3 images", line)

    def test_image_stored_before_file_ids_existed_falls_back_to_a_text_line(self):
        entry = _list_entry(kind="attachment", text="", local_files=["/s/slack-100.1.jpg"])
        _, blocks = ms.build_list_entry(entry, self.now, self.link, 1)
        self.assertEqual([b["type"] for b in blocks], ["section", "context"])
        self.assertIn("Image", blocks[0]["text"]["text"])

    def test_heic_image_falls_back_to_a_text_line(self):
        # Slack's image block only takes png/jpg/gif -- one bad block would
        # get the whole reply rejected.
        entry = _list_entry(kind="attachment", text="", local_files=["/s/slack-100.1.heic"],
                            file_ids=["F1"])
        _, blocks = ms.build_list_entry(entry, self.now, self.link, 1)
        self.assertEqual([b["type"] for b in blocks], ["section", "context"])

    def test_captionless_pdf_is_a_plain_pdf_line(self):
        entry = _list_entry(kind="attachment", text="", local_files=["/s/slack-100.1.pdf"],
                            file_ids=["F1"])
        line, blocks = ms.build_list_entry(entry, self.now, self.link, 1)
        self.assertEqual([b["type"] for b in blocks], ["section", "context"])
        self.assertIn("PDF", blocks[0]["text"]["text"])
        self.assertIn("PDF", line)

    def test_long_text_is_shortened(self):
        _, blocks = ms.build_list_entry(_list_entry(text="word " * 200), self.now, self.link, 1)
        self.assertLess(len(blocks[0]["text"]["text"]), 300)

    def test_text_with_many_lines_keeps_only_the_first_few(self):
        text = "\n".join(f"line {i}" for i in range(10))
        _, blocks = ms.build_list_entry(_list_entry(text=text), self.now, self.link, 1)
        shown = blocks[0]["text"]["text"]
        self.assertIn("line 2", shown)
        self.assertNotIn("line 3", shown)

    def test_slack_control_characters_in_text_are_escaped(self):
        _, blocks = ms.build_list_entry(_list_entry(text="cake < pie & <!channel>"), self.now, self.link, 1)
        shown = blocks[0]["text"]["text"]
        self.assertIn("cake &lt; pie &amp; &lt;!channel&gt;", shown)

    def test_links_in_text_are_shown_by_their_label(self):
        _, blocks = ms.build_list_entry(
            _list_entry(text="Sign up <https://example.com/form|here> or <https://example.com/b>"),
            self.now, self.link, 1)
        shown = blocks[0]["text"]["text"]
        self.assertIn("Sign up here or https://example.com/b", shown)

    def test_text_post_is_numbered(self):
        line, blocks = ms.build_list_entry(_list_entry(), self.now, self.link, 3)
        self.assertTrue(blocks[0]["text"]["text"].startswith("*3.* "))
        self.assertTrue(line.startswith("3. "))

    def test_image_post_has_its_number_in_bold_above_the_image(self):
        # Not the image block's own title: that's plain text only, so it
        # can't be bold like the other entries' numbers.
        entry = _list_entry(kind="attachment", text="", local_files=["/s/slack-100.1.jpg"],
                            file_ids=["F1"])
        line, blocks = ms.build_list_entry(entry, self.now, self.link, 3)
        self.assertEqual(blocks[0]["text"]["text"], "*3.*")
        self.assertNotIn("title", blocks[1])
        self.assertTrue(line.startswith("3. "))

    def test_text_label_fallback_is_numbered(self):
        entry = _list_entry(kind="attachment", text="", local_files=["/s/slack-100.1.pdf"])
        _, blocks = ms.build_list_entry(entry, self.now, self.link, 3)
        self.assertTrue(blocks[0]["text"]["text"].startswith("*3.* "))


class BuildListMessagesTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 8, 1, 9, 0, tzinfo=timezone.utc)

    def _build(self, entries, workspace_url="https://mess.slack.com/"):
        return ms.build_list_messages(entries, self.now, workspace_url, "C1")

    def test_nothing_live_says_so_in_plain_text(self):
        messages = self._build([])
        self.assertEqual(len(messages), 1)
        text, blocks = messages[0]
        self.assertIn("Nothing", text)
        self.assertIsNone(blocks)

    def test_heading_gives_the_number_of_posts(self):
        entries = [_list_entry(ts="100.1"), _list_entry(ts="100.2", text="Quiz night")]
        (text, blocks), = self._build(entries)
        self.assertIn("(2)", blocks[0]["text"]["text"])
        self.assertIn("(2)", text)

    def test_plain_text_fallback_has_a_line_per_post(self):
        entries = [_list_entry(ts="100.1"), _list_entry(ts="100.2", text="Quiz night")]
        (text, _), = self._build(entries)
        self.assertIn("Pizza today!", text)
        self.assertIn("Quiz night", text)

    def test_each_post_links_to_its_own_message(self):
        (text, _), = self._build([_list_entry(ts="100.1")])
        self.assertIn("https://mess.slack.com/archives/C1/p1001", text)

    def test_no_links_when_the_workspace_url_is_unknown(self):
        (text, _), = self._build([_list_entry(ts="100.1")], workspace_url="")
        self.assertNotIn("view post", text)

    def test_a_long_list_is_split_so_no_message_exceeds_slacks_block_limit(self):
        entries = [_list_entry(ts=f"100.{i}", text=f"Notice {i}") for i in range(60)]
        messages = self._build(entries)
        self.assertGreater(len(messages), 1)
        for _, blocks in messages:
            self.assertLessEqual(len(blocks), 50)
        all_text = "\n".join(text for text, _ in messages)
        for i in range(60):
            self.assertIn(f"Notice {i} ", all_text + " ")

    def test_posts_are_numbered_in_order(self):
        entries = [_list_entry(ts="100.1"), _list_entry(ts="100.2", text="Quiz night")]
        (text, _), = self._build(entries)
        self.assertIn("1. Pizza today!", text)
        self.assertIn("2. Quiz night", text)

    def test_numbering_carries_on_across_a_split(self):
        entries = [_list_entry(ts=f"100.{i}", text=f"Notice {i}") for i in range(60)]
        messages = self._build(entries)
        self.assertTrue(messages[1][0].startswith(f"{len(messages[0][1]) // 2 + 1}. "))
        self.assertIn("60. Notice 59", messages[-1][0])

    def test_a_split_never_separates_a_post_from_its_details(self):
        entries = [_list_entry(ts=f"100.{i}", text=f"Notice {i}") for i in range(60)]
        for _, blocks in self._build(entries):
            self.assertEqual(blocks[-1]["type"], "context")


class AppendAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_appends_one_json_line_per_call(self):
        path = self.tmp_dir / "audit.jsonl"
        ms.append_audit(path, {"a": 1})
        ms.append_audit(path, {"a": 2})
        lines = path.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0]), {"a": 1})
        self.assertEqual(json.loads(lines[1]), {"a": 2})

    def test_creates_parent_directory(self):
        path = self.tmp_dir / "nested" / "audit.jsonl"
        ms.append_audit(path, {"a": 1})
        self.assertTrue(path.exists())


class StateLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_lock_is_reentrant_across_sequential_uses(self):
        path = self.tmp_dir / "data" / "slack-state.json"
        with ms.state_lock(path):
            pass
        with ms.state_lock(path):
            pass  # would hang/deadlock if the first lock weren't released

    def test_lock_creates_parent_directory(self):
        path = self.tmp_dir / "nested" / "data" / "slack-state.json"
        with ms.state_lock(path):
            pass
        self.assertTrue(path.parent.exists())


# "remove in 1 week" from PollSlackTests.now (2026-08-01 00:00 UTC): the end
# of 8 Aug, 23:59 BST = 22:59 UTC.
IN_ONE_WEEK_END_OF_DAY = "2026-08-08T22:59:00+00:00"


class PollSlackTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.source_dir = self.tmp_dir / "source"
        self.source_dir.mkdir()
        self.now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        self.cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30)
        self.audit_path = self.tmp_dir / "audit.jsonl"

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_new_text_message_is_added_to_state(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["kind"], "text")
        self.assertEqual(state["100.1"]["text"], "Pizza today!")
        self.assertEqual(state["100.1"]["author"], "Jane")
        self.assertEqual(state["100.1"]["status"], "active")

    def test_forwarded_text_post_is_shown_as_the_forwarders_post(self):
        api = FakeSlackAPI(messages=[FORWARD_TEXT_ONLY], user_names={"U_FWD": "Ben", "U_ORIG": "Orig"})
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        entry = state["200.1"]
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["kind"], "text")
        self.assertIn("Lunch - save the date", entry["text"])
        self.assertIn("\U0001F384", entry["text"])  # :christmas_tree: converted as usual
        self.assertEqual(entry["author"], "Ben")
        self.assertIn("Added to the Mess TV", api.posted_messages[0]["text"])
        self.assertEqual(api.posted_messages[0]["thread_ts"], "200.1")

    def test_forwarded_image_post_downloads_the_forwarded_image_and_drops_the_note(self):
        api = FakeSlackAPI(messages=[FORWARD_WITH_IMAGE_AND_NOTE], user_names={"U_FWD": "Richard"})
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        entry = state["200.2"]
        self.assertEqual(entry["kind"], "attachment")
        self.assertEqual(entry["text"], "Some cake in the kitchen!")
        self.assertEqual(entry["local_files"], [str(self.source_dir / "slack-200.2.jpg")])
        self.assertIn("https://x/cake.jpg", api.downloaded)

    def _ts(self):
        return f"{self.now.timestamp():.6f}"

    def _image_msg(self, text):
        return {"ts": self._ts(), "user": "U1", "text": text, "files": [
            {"id": "F1", "filetype": "png", "name": "x.png", "size": 100,
             "url_private_download": "https://x/x.png", "url_private": "https://x/x-view.png"}]}

    def _forward_with_note(self, note):
        return {**copy.deepcopy(FORWARD_WITH_IMAGE_AND_NOTE), "ts": self._ts(), "text": note}

    def _poll(self, msg):
        api = FakeSlackAPI(messages=[msg], user_names={"U1": "Jane", "U_FWD": "Caroline"})
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        return state[msg["ts"]], api.posted_messages

    UNTIL_11_DEC = "2026-12-11T23:59:00+00:00"  # GMT, so London 23:59 is 23:59 UTC

    def test_image_with_only_show_until_is_shown_captionless_until_that_date(self):
        entry, posted = self._poll(self._image_msg("show until 11 Dec"))
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["text"], "")
        self.assertEqual(entry["remove_at"], self.UNTIL_11_DEC)
        self.assertEqual(entry["remove_reason"], "until")
        self.assertIn("Will be removed 11 Dec 2026 23:59", posted[0]["text"])

    def test_image_with_unparseable_until_keeps_it_as_a_caption_and_says_so(self):
        entry, posted = self._poll(self._image_msg("until we meet again"))
        self.assertEqual(entry["text"], "until we meet again")
        self.assertEqual(entry["remove_reason"], "ttl")
        self.assertIn("Couldn't understand", posted[0]["text"])
        self.assertIn("until we meet again", posted[0]["text"])

    def test_until_inside_a_longer_caption_is_just_caption(self):
        entry, posted = self._poll(self._image_msg("Xmas party until 11 Dec"))
        self.assertEqual(entry["text"], "Xmas party until 11 Dec")
        self.assertEqual(entry["remove_reason"], "ttl")
        self.assertNotIn("Couldn't understand", posted[0]["text"])

    def test_text_only_until_is_not_shown_and_points_at_the_remove_reply(self):
        entry, posted = self._poll({"ts": self._ts(), "user": "U1", "text": "until 11 Dec", "files": []})
        self.assertEqual(entry["status"], "ignored")
        self.assertEqual(posted[0]["text"], ms.misplaced_until_reply("U1", "11 Dec"))

    def test_text_only_unparseable_until_is_shown_as_ordinary_text(self):
        entry, _ = self._poll({"ts": self._ts(), "user": "U1", "text": "until we meet again", "files": []})
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["text"], "until we meet again")

    def test_forward_with_until_note_is_shown_until_that_date(self):
        entry, posted = self._poll(self._forward_with_note("Show now until 11 Dec 26"))
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["text"], "Some cake in the kitchen!")
        self.assertEqual(entry["remove_at"], self.UNTIL_11_DEC)
        self.assertEqual(entry["remove_reason"], "until")
        self.assertIn("Will be removed 11 Dec 2026 23:59", posted[0]["text"])

    def test_forward_with_unparseable_until_note_uses_the_default_and_says_so(self):
        entry, posted = self._poll(self._forward_with_note("until Chrismas"))
        self.assertEqual(entry["remove_reason"], "ttl")
        self.assertEqual(entry["text"], "Some cake in the kitchen!")
        self.assertIn("Couldn't understand", posted[0]["text"])

    def test_forward_with_an_ordinary_note_is_unchanged(self):
        entry, posted = self._poll(self._forward_with_note("Just checking"))
        self.assertEqual(entry["remove_reason"], "ttl")
        self.assertNotIn("Couldn't understand", posted[0]["text"])

    def test_forwarded_text_that_is_only_until_is_still_shown(self):
        # Only the poster's own text is read as an instruction -- forwarded
        # content is always what they meant to show.
        msg = copy.deepcopy(FORWARD_TEXT_ONLY)
        msg["ts"] = self._ts()
        msg["attachments"][0]["text"] = "until 11 Dec"
        entry, _ = self._poll(msg)
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["text"], "until 11 Dec")

    # -- take over ---------------------------------------------------------

    def _files_msg(self, text, filetypes):
        return {"ts": self._ts(), "user": "U1", "text": text, "files": [
            {"id": f"F{i}", "filetype": ft, "name": f"x{i}.{ft}", "size": 100,
             "url_private_download": f"https://x/x{i}.{ft}", "url_private": f"https://x/x{i}-view.{ft}"}
            for i, ft in enumerate(filetypes)]}

    def _audit_actions(self):
        return [json.loads(line)["action"] for line in self.audit_path.read_text().splitlines()]

    def test_take_over_image_is_shown_captionless_for_an_hour(self):
        entry, posted = self._poll(self._image_msg("take over"))
        self.assertEqual(entry["status"], "active")
        self.assertTrue(entry["takeover"])
        self.assertEqual(entry["text"], "")
        self.assertEqual(entry["remove_reason"], "takeover")
        self.assertEqual(entry["remove_at"], "2026-08-01T01:00:00+00:00")
        self.assertIn("Taking over the Mess TV", posted[0]["text"])
        self.assertIn("Until 1 Aug 2026 02:00 (in 1 hour)", posted[0]["text"])
        self.assertIn("See how it looks", posted[0]["text"])
        self.assertNotIn("Couldn't understand", posted[0]["text"])

    def test_take_over_until_time(self):
        entry, _ = self._poll(self._image_msg("take over until 10pm"))
        self.assertEqual(entry["remove_at"], "2026-08-01T21:00:00+00:00")

    def test_takeover_with_unparseable_time_is_an_ordinary_caption(self):
        entry, posted = self._poll(self._image_msg("Takeover for charity!"))
        self.assertNotIn("takeover", entry)
        self.assertEqual(entry["text"], "Takeover for charity!")
        self.assertEqual(entry["remove_reason"], "ttl")
        self.assertIn("Added to the Mess TV", posted[0]["text"])
        self.assertIn("Couldn't understand “Takeover for charity!”", posted[0]["text"])

    def test_misspelt_takeover_time_is_still_a_takeover(self):
        entry, posted = self._poll(self._image_msg("take over for 10 mintes"))
        self.assertTrue(entry["takeover"])
        self.assertEqual(entry["remove_at"], "2026-08-01T00:10:00+00:00")
        self.assertNotIn("Couldn't understand", posted[0]["text"])

    def test_unreadable_takeover_time_with_a_number_takes_over_for_an_hour(self):
        entry, posted = self._poll(self._image_msg("take over for 10 blorps"))
        self.assertTrue(entry["takeover"])
        self.assertEqual(entry["remove_at"], "2026-08-01T01:00:00+00:00")
        self.assertIn("Couldn't understand “take over for 10 blorps” as a time, so taking over for 1 hour",
                      posted[0]["text"])

    def test_text_only_takeover_with_unparseable_time_is_ordinary_text(self):
        entry, _ = self._poll({"ts": self._ts(), "user": "U1", "text": "Takeover for charity!", "files": []})
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["text"], "Takeover for charity!")

    def _image_msg_at(self, text, ts):
        return {**self._image_msg(text), "ts": f"{ts:.6f}"}

    def test_backlogged_takeover_runs_from_when_it_was_posted(self):
        msg = self._image_msg_at("take over", self.now.timestamp() - 30 * 60)
        entry, _ = self._poll(msg)
        self.assertTrue(entry["takeover"])
        self.assertEqual(entry["remove_at"], "2026-08-01T00:30:00+00:00")

    def test_backlogged_takeover_that_already_ended_is_not_shown(self):
        msg = self._image_msg_at("take over", self.now.timestamp() - 2 * 3600)
        entry, posted = self._poll(msg)
        self.assertEqual(entry["status"], "ignored")
        self.assertEqual(posted[0]["text"], ms.TAKEOVER_ALREADY_ENDED_REPLY)

    def test_newer_takeover_wins_when_both_arrive_in_one_poll(self):
        # conversations.history returns newest first, so the older one is
        # ingested second -- it must not replace the newer one.
        older = self._image_msg_at("take over", self.now.timestamp() - 60)
        newer = self._image_msg_at("take over", self.now.timestamp() - 30)
        api = FakeSlackAPI(messages=[newer, older], user_names={"U1": "Jane"})
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state[newer["ts"]]["status"], "active")
        self.assertEqual(state[older["ts"]]["status"], "cancelled")
        self.assertEqual(state[older["ts"]]["remove_reason"], "replaced")
        older_thread = [p["text"] for p in api.posted_messages if p["thread_ts"] == older["ts"]]
        self.assertEqual(older_thread, [ms.takeover_replaced_reply(
            ms.message_permalink("https://mess.slack.com/", "C1", newer["ts"]))])

    def test_capped_takeover_says_so(self):
        entry, posted = self._poll(self._image_msg("take over until 5 Aug"))
        self.assertEqual(entry["remove_at"], "2026-08-02T00:00:00+00:00")
        self.assertIn("at most 24 hours", posted[0]["text"])

    def test_text_only_takeover_is_rejected(self):
        entry, posted = self._poll({"ts": self._ts(), "user": "U1", "text": "take over", "files": []})
        self.assertEqual(entry["status"], "ignored")
        self.assertEqual(posted[0]["text"], ms.TAKEOVER_REJECTED_REPLY)
        self.assertIn("takeover_rejected", self._audit_actions())

    def test_two_image_takeover_is_rejected(self):
        entry, posted = self._poll(self._files_msg("take over", ["png", "jpg"]))
        self.assertEqual(entry["status"], "ignored")
        self.assertEqual(posted[0]["text"], ms.TAKEOVER_REJECTED_REPLY)

    def test_pdf_takeover_is_rejected(self):
        entry, posted = self._poll(self._files_msg("take over", ["pdf"]))
        self.assertEqual(entry["status"], "ignored")
        self.assertEqual(posted[0]["text"], ms.TAKEOVER_REJECTED_REPLY)

    def test_heic_takeover_is_accepted(self):
        entry, _ = self._poll(self._files_msg("takeover", ["heic"]))
        self.assertTrue(entry["takeover"])

    def test_ordinary_caption_mentioning_take_over_is_not_a_takeover(self):
        entry, _ = self._poll(self._image_msg("Who'll take over the bar rota?"))
        self.assertNotIn("takeover", entry)
        self.assertEqual(entry["remove_reason"], "ttl")
        self.assertEqual(entry["text"], "Who'll take over the bar rota?")

    def test_new_takeover_replaces_the_old_one(self):
        old_file = self.source_dir / "slack-100.0.png"
        old_file.write_bytes(b"old")
        state = {"100.0": {
            "ts": "100.0", "posted_at": "2026-07-31T23:30:00+00:00", "status": "active",
            "kind": "attachment", "text": "", "author": "Ben", "author_id": "U2",
            "local_files": [str(old_file)], "file_ids": ["F0"], "takeover": True,
            "remove_at": "2026-08-01T00:30:00+00:00", "remove_reason": "takeover",
        }}
        msg = self._image_msg("take over")
        api = FakeSlackAPI(messages=[msg], user_names={"U1": "Jane"})
        state = ms.poll_slack(self.cfg, state, self.source_dir, self.now, api, audit_path=self.audit_path)
        old = state["100.0"]
        self.assertEqual(old["status"], "cancelled")
        self.assertEqual(old["remove_reason"], "replaced")
        self.assertFalse(old_file.exists())
        self.assertTrue(state[msg["ts"]]["takeover"])
        old_thread = [p for p in api.posted_messages if p["thread_ts"] == "100.0"]
        self.assertEqual(len(old_thread), 1)
        self.assertEqual(old_thread[0]["text"], ms.takeover_replaced_reply(
            ms.message_permalink("https://mess.slack.com/", "C1", msg["ts"])))
        new_thread = [p for p in api.posted_messages if p["thread_ts"] == msg["ts"]]
        self.assertIn("Replaced the previous takeover", new_thread[0]["text"])
        self.assertIn("takeover_replaced", self._audit_actions())

    def test_ordinary_post_does_not_replace_a_takeover(self):
        state = {"100.0": {
            "ts": "100.0", "posted_at": "2026-07-31T23:30:00+00:00", "status": "active",
            "kind": "attachment", "text": "", "author": "Ben", "local_files": [],
            "takeover": True, "remove_at": "2026-08-01T00:30:00+00:00", "remove_reason": "takeover",
        }}
        api = FakeSlackAPI(messages=[self._image_msg("Cake!")], user_names={"U1": "Jane"})
        state = ms.poll_slack(self.cfg, state, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.0"]["status"], "active")

    def test_new_message_stores_poster_user_id(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["author_id"], "U1")

    def test_new_message_stores_poster_user_id_even_when_name_lookup_fails(self):
        class FailingNameAPI(FakeSlackAPI):
            def user_name(self, user_id):
                raise ms.SlackAPIError("users_not_found")
        api = FailingNameAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["author_id"], "U1")

    def test_message_with_no_user_stores_no_author_id(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "files": []}],
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertIsNone(state["100.1"]["author_id"])

    def test_new_attachment_message_downloads_file(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.2", "text": "", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/a.png", "name": "a.png"}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.2"]["kind"], "attachment")
        expected_path = str(self.source_dir / "slack-100.2.png")
        self.assertEqual(state["100.2"]["local_files"], [expected_path])
        self.assertTrue(Path(expected_path).exists())

    def test_multi_image_message_downloads_all_images(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.20", "text": "", "user": "U1", "files": [
                {"filetype": "jpg", "url_private_download": "https://x/a.jpg", "name": "a.jpg"},
                {"filetype": "png", "url_private_download": "https://x/b.png", "name": "b.png"},
                {"filetype": "png", "url_private_download": "https://x/c.png", "name": "c.png"},
            ]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.20"]["kind"], "attachment")
        expected = [
            str(self.source_dir / "slack-100.20-0.jpg"),
            str(self.source_dir / "slack-100.20-1.png"),
            str(self.source_dir / "slack-100.20-2.png"),
        ]
        self.assertEqual(state["100.20"]["local_files"], expected)
        for path in expected:
            self.assertTrue(Path(path).exists())

    def test_images_beyond_max_images_are_ignored(self):
        cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30, max_images=3)
        api = FakeSlackAPI(
            messages=[{"ts": "100.26", "text": "", "user": "U1", "files": [
                {"filetype": "jpg", "url_private_download": f"https://x/{i}.jpg", "name": f"{i}.jpg"}
                for i in range(5)
            ]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(len(state["100.26"]["local_files"]), 3)

    def test_reply_notes_when_images_were_truncated(self):
        cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30, max_images=3)
        api = FakeSlackAPI(
            messages=[{"ts": "100.27", "text": "", "user": "U1", "files": [
                {"filetype": "jpg", "url_private_download": f"https://x/{i}.jpg", "name": f"{i}.jpg"}
                for i in range(5)
            ]}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.27"]
        self.assertIn("Only the first 3 of 5 images were used", replies[0]["text"])

    def test_reply_does_not_mention_truncation_when_within_max_images(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.28", "text": "", "user": "U1", "files": [
                {"filetype": "jpg", "url_private_download": "https://x/a.jpg", "name": "a.jpg"},
                {"filetype": "png", "url_private_download": "https://x/b.png", "name": "b.png"},
            ]}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.28"]
        self.assertNotIn("Only the first", replies[0]["text"])

    def test_multi_image_message_with_one_failed_download_keeps_the_rest(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.21", "text": "", "user": "U1", "files": [
                {"filetype": "jpg", "url_private_download": "https://x/a.jpg", "name": "a.jpg"},
                {"filetype": "png", "url_private_download": "https://x/bad.png", "name": "bad.png"},
            ]}],
            user_names={"U1": "Jane"},
            downloads_fail_for={"https://x/bad.png"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.21"]["status"], "active")
        self.assertEqual(state["100.21"]["local_files"], [str(self.source_dir / "slack-100.21-0.jpg")])

    def test_multi_image_message_with_all_downloads_failed_is_marked_failed(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.22", "text": "", "user": "U1", "files": [
                {"filetype": "jpg", "url_private_download": "https://x/bad1.jpg", "name": "bad1.jpg"},
                {"filetype": "png", "url_private_download": "https://x/bad2.png", "name": "bad2.png"},
            ]}],
            user_names={"U1": "Jane"},
            downloads_fail_for={"https://x/bad1.jpg", "https://x/bad2.png"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.22"]["status"], "failed")
        self.assertEqual(state["100.22"]["local_files"], [])

    def test_pdf_and_image_together_only_downloads_the_pdf(self):
        # PDF + multi-image mixing is out of scope -- fall back to the
        # existing single-attachment behavior (first recognized file).
        api = FakeSlackAPI(
            messages=[{"ts": "100.23", "text": "", "user": "U1", "files": [
                {"filetype": "pdf", "url_private_download": "https://x/a.pdf", "name": "a.pdf"},
                {"filetype": "png", "url_private_download": "https://x/b.png", "name": "b.png"},
            ]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.23"]["local_files"], [str(self.source_dir / "slack-100.23.pdf")])

    # Video attachments are rejected outright now -- see
    # test_video_message_is_rejected_not_shown and
    # test_image_and_video_together_is_still_rejected below (video isn't
    # supported, not just "falls back to single-file" like PDF).

    def test_heic_image_downloads_like_any_other_image(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.25", "text": "", "user": "U1", "files": [
                {"filetype": "heic", "url_private_download": "https://x/a.heic", "name": "a.heic"},
            ]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.25"]["kind"], "attachment")
        self.assertEqual(state["100.25"]["local_files"], [str(self.source_dir / "slack-100.25.heic")])

    def test_new_attachment_message_with_caption_stores_text(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.9", "text": "Free pizza today!", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/a.png", "name": "a.png"}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.9"]["kind"], "attachment")
        self.assertEqual(state["100.9"]["text"], "Free pizza today!")

    def test_new_attachment_message_without_caption_has_empty_text(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.10", "text": "", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/a.png", "name": "a.png"}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.10"]["text"], "")

    def test_ignored_message_is_not_added_as_an_active_entry(self):
        api = FakeSlackAPI(messages=[{"ts": "100.3", "text": "", "user": "U1", "files": []}])
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.3"]["status"], "ignored")
        self.assertEqual(ms.sorted_active_entries(state), [])

    def test_bare_remove_message_is_not_shown_and_gets_a_help_reply(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.30", "text": "remove", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        self.assertEqual(state["100.30"]["status"], "ignored")
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.30"]
        self.assertEqual(len(replies), 1)
        # The preface already says what to do -- no full help text after it.
        self.assertEqual(replies[0]["text"], ms.misplaced_remove_reply("U1"))

    def test_bare_help_message_is_not_shown_and_gets_a_help_reply(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.31", "text": "help?", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.31"]
        self.assertEqual(len(replies), 1)
        # Someone asking for help gets just the help text -- no "won't be
        # shown" warning; they asked for help, not to post something.
        self.assertTrue(replies[0]["text"].startswith("Messages posted here appear on the Mess TV"))
        self.assertNotIn("won't be shown", replies[0]["text"])

    def test_help_trigger_is_not_reprocessed_on_a_later_tick(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.32", "text": "remove", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        api2 = FakeSlackAPI(messages=[{"ts": "100.32", "text": "remove", "user": "U1", "files": []}])
        ms.poll_slack(self.cfg, state, self.source_dir, self.now, api2, audit_path=self.audit_path)
        self.assertEqual(api2.posted_messages, [])

    def _active_text_entry(self, ts, text):
        return {"ts": ts, "status": "active", "kind": "text", "text": text, "author": "Jane",
                "author_id": "U1", "local_files": [],
                "posted_at": "2026-07-31T00:00:00+00:00", "remove_at": "2026-08-30T00:00:00+00:00",
                "remove_reason": "ttl"}

    def test_list_message_is_not_shown_and_gets_the_list_in_its_thread(self):
        api = FakeSlackAPI(messages=[{"ts": "100.50", "text": "list", "user": "U2", "files": []}])
        state = {"100.1": self._active_text_entry("100.1", "Pizza today!")}
        ms.poll_slack(self.cfg, state, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.50"]["status"], "ignored")
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.50"]
        self.assertEqual(len(replies), 1)
        self.assertIn("Pizza today!", replies[0]["text"])
        self.assertIn("blocks", replies[0])

    def test_list_request_is_audited_as_its_own_action(self):
        api = FakeSlackAPI(messages=[{"ts": "100.51", "text": "list", "user": "U2", "files": []}])
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        events = [json.loads(line) for line in self.audit_path.read_text().splitlines()]
        self.assertEqual([e["action"] for e in events], ["list_reply"])

    def test_list_with_nothing_live_gets_a_reply_saying_so(self):
        api = FakeSlackAPI(messages=[{"ts": "100.52", "text": "list", "user": "U2", "files": []}])
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.52"]
        self.assertEqual(len(replies), 1)
        self.assertIn("Nothing", replies[0]["text"])

    def test_list_falls_back_to_plain_text_if_slack_rejects_the_blocks(self):
        api = FakeSlackAPI(messages=[{"ts": "100.53", "text": "list", "user": "U2", "files": []}],
                           blocks_fail=True)
        state = {"100.1": self._active_text_entry("100.1", "Pizza today!")}
        ms.poll_slack(self.cfg, state, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.53"]
        self.assertEqual(len(replies), 1)
        self.assertNotIn("blocks", replies[0])
        self.assertIn("Pizza today!", replies[0]["text"])

    def test_list_still_replies_without_links_if_the_workspace_url_lookup_fails(self):
        api = FakeSlackAPI(messages=[{"ts": "100.54", "text": "list", "user": "U2", "files": []}],
                           workspace_url_fails=True)
        state = {"100.1": self._active_text_entry("100.1", "Pizza today!")}
        ms.poll_slack(self.cfg, state, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.54"]
        self.assertIn("Pizza today!", replies[0]["text"])
        self.assertNotIn("view post", replies[0]["text"])

    def test_list_request_is_not_reprocessed_on_a_later_tick(self):
        messages = [{"ts": "100.55", "text": "list", "user": "U2", "files": []}]
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, FakeSlackAPI(messages=messages),
                              audit_path=self.audit_path)
        api2 = FakeSlackAPI(messages=messages)
        ms.poll_slack(self.cfg, state, self.source_dir, self.now, api2, audit_path=self.audit_path)
        self.assertEqual(api2.posted_messages, [])

    def test_notice_starting_with_whats_on_is_shown_normally(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.56", "text": "What's on tonight: quiz at 7", "user": "U1", "files": []}])
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.56"]["status"], "active")

    def test_ingested_images_record_their_slack_file_ids(self):
        api = FakeSlackAPI(messages=[{"ts": "100.57", "text": "", "user": "U1", "files": [
            {"id": "FA", "filetype": "png", "url_private_download": "https://x/a.png", "name": "a.png"},
            {"id": "FB", "filetype": "png", "url_private_download": "https://x/b.png", "name": "b.png"},
        ]}])
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.57"]["file_ids"], ["FA", "FB"])

    def test_file_ids_stay_in_step_with_local_files_when_a_download_fails(self):
        api = FakeSlackAPI(messages=[{"ts": "100.58", "text": "", "user": "U1", "files": [
            {"id": "FA", "filetype": "png", "url_private_download": "https://x/a.png", "name": "a.png"},
            {"id": "FB", "filetype": "png", "url_private_download": "https://x/b.png", "name": "b.png"},
        ]}], downloads_fail_for={"https://x/a.png"})
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(len(state["100.58"]["local_files"]), 1)
        self.assertEqual(state["100.58"]["file_ids"], ["FB"])

    def test_long_message_starting_with_remove_is_shown_normally(self):
        text = "Remove your shoes before entering the office please and thank you"
        api = FakeSlackAPI(
            messages=[{"ts": "100.33", "text": text, "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.33"]["kind"], "text")
        self.assertEqual(state["100.33"]["status"], "active")

    def test_attachment_with_short_remove_caption_is_shown_normally(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.34", "text": "remove", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/a.png", "name": "a.png"}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.34"]["kind"], "attachment")
        self.assertEqual(state["100.34"]["status"], "active")

    def test_video_message_is_rejected_not_shown(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.35", "text": "", "user": "U1",
                       "files": [{"filetype": "mp4", "url_private_download": "https://x/a.mp4", "name": "a.mp4"}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        self.assertEqual(state["100.35"]["status"], "ignored")
        self.assertEqual(api.downloaded, {})

    def test_video_message_gets_a_rejection_reply(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.36", "text": "check this out", "user": "U1",
                       "files": [{"filetype": "mov", "url_private_download": "https://x/a.mov", "name": "a.mov"}]}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.36"]
        self.assertEqual(len(replies), 1)
        self.assertIn("video", replies[0]["text"].lower())

    def test_video_message_with_text_is_rejected_entirely_not_shown_as_text(self):
        # A video + caption is rejected as a whole -- showing just the
        # caption without the video the poster actually sent would be
        # misleading, not a reasonable fallback.
        api = FakeSlackAPI(
            messages=[{"ts": "100.37", "text": "Team outing highlights!", "user": "U1",
                       "files": [{"filetype": "mp4", "url_private_download": "https://x/a.mp4", "name": "a.mp4"}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])

    def test_image_and_video_together_is_still_rejected(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.38", "text": "", "user": "U1", "files": [
                {"filetype": "png", "url_private_download": "https://x/a.png", "name": "a.png"},
                {"filetype": "mp4", "url_private_download": "https://x/b.mp4", "name": "b.mp4"},
            ]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        self.assertEqual(api.downloaded, {})

    def test_unsupported_filetype_with_no_caption_is_rejected_not_silently_ignored(self):
        # Before this: a TIFF with no caption fell through to the generic
        # "ignored" path -- no reply at all, poster left guessing why.
        api = FakeSlackAPI(
            messages=[{"ts": "100.39", "text": "", "user": "U1",
                       "files": [{"filetype": "tiff", "url_private_download": "https://x/a.tiff", "name": "a.tiff"}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.39"]
        self.assertEqual(len(replies), 1)
        self.assertIn(".tiff isn't supported", replies[0]["text"])

    def test_unsupported_filetype_with_caption_is_rejected_not_shown_as_bare_text(self):
        # Before this: the caption would show as a text-only slide with
        # the TIFF silently dropped -- exactly the misleading partial
        # content problem video rejection was built to avoid.
        api = FakeSlackAPI(
            messages=[{"ts": "100.40", "text": "Check out this scan", "user": "U1",
                       "files": [{"filetype": "tiff", "url_private_download": "https://x/a.tiff", "name": "a.tiff"}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        self.assertEqual(api.downloaded, {})

    def test_oversized_attachment_is_rejected_not_downloaded(self):
        cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30, max_attachment_bytes=1024 * 1024)
        api = FakeSlackAPI(
            messages=[{"ts": "100.41", "text": "", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/a.png",
                                  "name": "a.png", "size": 5 * 1024 * 1024}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        self.assertEqual(api.downloaded, {})
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.41"]
        self.assertEqual(len(replies), 1)
        self.assertIn("too large", replies[0]["text"])

    def test_file_within_size_limit_is_shown_normally(self):
        cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30, max_attachment_bytes=25 * 1024 * 1024)
        api = FakeSlackAPI(
            messages=[{"ts": "100.42", "text": "", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/a.png",
                                  "name": "a.png", "size": 1024 * 1024}]}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.42"]["status"], "active")

    def test_channel_join_message_is_not_added_or_acknowledged(self):
        api = FakeSlackAPI(messages=[{
            "ts": "100.8", "text": "<@U1> has joined the channel",
            "subtype": "channel_join", "user": "U1", "files": [],
        }])
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        self.assertEqual(api.posted_messages, [])

    def test_already_seen_message_is_not_reprocessed(self):
        existing = {"100.1": {"status": "active", "kind": "text", "text": "old",
                               "author": "Jane", "posted_at": "2026-07-01T00:00:00+00:00",
                               "local_files": [], "remove_at": "2026-08-31T00:00:00+00:00", "remove_reason": "ttl"}}
        api = FakeSlackAPI(messages=[{"ts": "100.1", "text": "new text!", "user": "U1", "files": []}])
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["text"], "old")

    def test_history_oldest_is_the_ttl_cutoff_even_with_existing_state(self):
        # Always re-fetches the full TTL window (not just "since the newest
        # ts seen") so reply_count/latest_reply on existing active entries'
        # parent messages stay fresh -- see the reply-skipping tests below.
        existing = {"999999999.000001": {
            "status": "active", "kind": "text", "text": "hi", "author": "Jane",
            "posted_at": "2026-07-15T00:00:00+00:00",
            "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
            "local_files": [],
        }}
        api = FakeSlackAPI(messages=[])
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        expected_oldest = str((self.now - timedelta(days=self.cfg.ttl_days)).timestamp())
        self.assertEqual(api.history_oldest_calls, [expected_oldest])

    def test_active_entry_with_no_replies_is_not_checked_via_replies_api(self):
        existing = {"100.40": {"status": "active", "kind": "text", "text": "hi",
                                "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                                "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                                "local_files": []}}
        api = FakeSlackAPI(messages=[{"ts": "100.40", "reply_count": 0}])
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(api.replies_calls, [])

    def test_active_entry_with_unchanged_latest_reply_is_not_rechecked(self):
        existing = {"100.41": {"status": "active", "kind": "text", "text": "hi",
                                "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                                "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                                "local_files": [], "last_seen_latest_reply": "100.41.9"}}
        api = FakeSlackAPI(messages=[{"ts": "100.41", "reply_count": 1, "latest_reply": "100.41.9"}])
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(api.replies_calls, [])

    def test_active_entry_with_new_latest_reply_is_rechecked_and_applied(self):
        existing = {"100.42": {"status": "active", "kind": "attachment", "text": "",
                                "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                                "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                                "local_files": [], "last_seen_latest_reply": "100.42.1"}}
        api = FakeSlackAPI(
            messages=[{"ts": "100.42", "reply_count": 2, "latest_reply": "100.42.9"}],
            replies_by_ts={"100.42": [{"text": "remove now", "user": "U2"}]},
        )
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(api.replies_calls, ["100.42"])
        self.assertEqual(state["100.42"]["status"], "cancelled")
        self.assertEqual(state["100.42"]["last_seen_latest_reply"], "100.42.9")

    def test_entry_whose_parent_message_is_outside_the_fetched_window_falls_back_to_checking(self):
        # Defensive fallback: if we can't see this tick's reply_count for
        # some reason, check anyway rather than silently missing a removal.
        existing = {"100.43": {"status": "active", "kind": "text", "text": "hi",
                                "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                                "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                                "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.43": [{"text": "remove now", "user": "U2"}]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(api.replies_calls, ["100.43"])
        self.assertEqual(state["100.43"]["status"], "cancelled")

    def test_remove_reply_marks_entry_cancelled_and_deletes_file(self):
        local_file = self.source_dir / "slack-100.2.png"
        local_file.write_bytes(b"x")
        existing = {"100.2": {"status": "active", "kind": "attachment", "text": "",
                               "author": "Jane", "posted_at": "2026-07-01T00:00:00+00:00",
                               "remove_at": "2026-07-31T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": [str(local_file)]}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.2": [{"text": "remove now", "user": "U2"}]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.2"]["status"], "cancelled")
        self.assertFalse(local_file.exists())

    def test_non_remove_reply_leaves_entry_active(self):
        existing = {"100.1": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.1": [{"text": "nice!", "user": "U2"}]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["status"], "active")

    def test_help_reply_gets_a_help_text_reply_and_leaves_entry_active(self):
        existing = {"100.1": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.1": [{"text": "help", "user": "U2"}]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["status"], "active")
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.1"]
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["text"], ms.build_help_text(self.cfg, self.now))

    def test_help_reply_is_not_reanswered_on_a_later_tick(self):
        existing = {"100.1": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(
            messages=[], replies_by_ts={"100.1": [{"ts": "200.1", "text": "help", "user": "U2"}]},
        )
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        state = ms.poll_slack(self.cfg, state, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.1"]
        self.assertEqual(len(replies), 1)

    def test_cancel_reply_no_longer_removes_the_entry(self):
        # "cancel" was dropped as a removal alias -- a reply using it is
        # just an ordinary reply now, not a command.
        existing = {"100.1": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.1": [{"text": "please cancel", "user": "U2"}]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["status"], "active")

    def test_remove_with_future_phrase_schedules_removal_without_cancelling(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [{"text": "remove in 1 week", "user": "U2"}]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.9"]["status"], "active")
        self.assertEqual(state["100.9"]["remove_at"], IN_ONE_WEEK_END_OF_DAY)
        self.assertEqual(state["100.9"]["remove_reason"], "command")

    def test_scheduled_removal_reply_confirms_the_date(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [{"text": "remove in 1 week", "user": "U2"}]})
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.9"]
        self.assertEqual(len(replies), 1)
        self.assertIn("Scheduled for removal", replies[0]["text"])

    def test_scheduled_removal_reply_states_the_interval(self):
        # self.now is 2026-08-01; "remove in 1 week" lands on 2026-08-08.
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [{"text": "remove in 1 week", "user": "U2"}]})
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.9"]
        self.assertIn("(in 7 days)", replies[0]["text"])

    def test_accepted_message_reply_states_the_interval(self):
        # Post ts == self.now, so remove_at (posted_at + ttl_days) is
        # exactly ttl_days (30, from self.cfg) away from self.now.
        ts = str(self.now.timestamp())
        api = FakeSlackAPI(
            messages=[{"ts": ts, "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == ts]
        self.assertIn("(in 30 days)", replies[0]["text"])

    def test_unparseable_removal_phrase_leaves_existing_schedule_untouched(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [{"text": "remove whenever", "user": "U2"}]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.9"]["status"], "active")
        self.assertEqual(state["100.9"]["remove_at"], "2026-08-14T00:00:00+00:00")
        self.assertEqual(state["100.9"]["remove_reason"], "ttl")

    def test_unparseable_removal_phrase_gets_a_not_understood_reply_with_existing_date(self):
        # self.now is 2026-08-01; the existing remove_at is 2026-08-14,
        # 13 days out.
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [{"text": "remove whenever", "user": "U2"}]})
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.9"]
        self.assertEqual(len(replies), 1)
        text = replies[0]["text"]
        self.assertIn("didn't understand", text)
        self.assertIn("14 Aug 2026", text)
        self.assertIn("(in 13 days)", text)

    def test_unparseable_removal_phrase_is_audited_as_not_understood(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [{"text": "remove whenever", "user": "U2"}]})
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        matching = [e for e in self._audit_events() if e["ts"] == "100.9"]
        self.assertEqual(matching[-1]["action"], "not_understood")

    def test_most_recent_reply_wins_over_an_earlier_one(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [
            {"text": "remove in 1 week", "user": "U2"},
            {"text": "remove now", "user": "U3"},
        ]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.9"]["status"], "cancelled")

    def test_bot_own_reply_is_not_treated_as_a_command(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [
            {"text": "Added to the display.", "bot_id": "B1"},
        ]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.9"]["status"], "active")

    def test_bot_own_top_level_message_is_not_ingested(self):
        cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30, bot_user_id="UBOT1")
        api = FakeSlackAPI(messages=[{"ts": "200.1", "text": "I've removed: ... by Jane",
                                       "user": "UBOT1", "files": []}])
        state = ms.poll_slack(cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(ms.sorted_active_entries(state), [])
        self.assertEqual(state["200.1"]["status"], "ignored")

    def test_expired_entry_is_swept_and_file_deleted(self):
        local_file = self.source_dir / "slack-1.png"
        local_file.write_bytes(b"x")
        existing = {"1": {"status": "active", "kind": "attachment", "text": "",
                           "author": "Jane", "posted_at": "2020-01-01T00:00:00+00:00",
                           "local_files": [str(local_file)], "remove_at": "2020-01-31T00:00:00+00:00", "remove_reason": "ttl"}}
        api = FakeSlackAPI(messages=[])
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["1"]["status"], "expired")
        self.assertFalse(local_file.exists())

    def test_history_failure_returns_state_unchanged(self):
        class FailingHistoryAPI(FakeSlackAPI):
            def history(self, channel, oldest):
                raise ms.SlackAPIError("boom")

        existing = {"1": {"status": "active", "kind": "text", "text": "hi",
                           "author": "Jane", "posted_at": "2026-07-01T00:00:00+00:00",
                           "local_files": [], "remove_at": "2026-08-31T00:00:00+00:00", "remove_reason": "ttl"}}
        state = ms.poll_slack(self.cfg, dict(existing), self.source_dir, self.now, FailingHistoryAPI(),
                               audit_path=self.audit_path)
        self.assertEqual(state, existing)

    def test_user_name_failure_falls_back_and_does_not_raise(self):
        class FailingUserNameAPI(FakeSlackAPI):
            def user_name(self, user_id):
                raise ms.SlackAPIError("users.info boom")

        api = FailingUserNameAPI(
            messages=[{"ts": "100.5", "text": "Pizza today!", "user": "U1", "files": []}],
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertIn("100.5", state)
        self.assertEqual(state["100.5"]["author"], "U1")

    def test_download_failure_skips_message_without_raising(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.4", "text": "", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/bad.png", "name": "bad.png"}]}],
            downloads_fail_for={"https://x/bad.png"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertIn("100.4", state)
        self.assertEqual(state["100.4"]["status"], "failed")

    def test_html_entities_in_text_are_unescaped(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.7", "text": "Coffee &amp; cake", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.7"]["text"], "Coffee & cake")

    def test_user_mention_in_text_is_resolved_on_ingestion(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.50", "text": "<@U0C5206CBK6> this is cool", "user": "U1",
                       "files": []}],
            user_names={"U1": "Jane", "U0C5206CBK6": "Bob"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.50"]["text"], "@Bob this is cool")

    def test_emoji_shortcodes_in_text_are_converted_to_unicode(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.11", "text": "Drinks :bangbang: 5pm!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.11"]["text"], "Drinks ‼️ 5pm!")

    def test_emoji_shortcode_with_skin_tone_is_converted_to_unicode(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.12", "text": "See you there :raised_hands::skin-tone-2:",
                       "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.12"]["text"], "See you there \U0001f64c\U0001f3fb")

    def test_unknown_shortcode_is_left_as_is(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.13", "text": "Not an emoji: :this_is_not_real:",
                       "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.13"]["text"], "Not an emoji: :this_is_not_real:")

    def test_download_failure_records_ts_with_failed_status_and_excludes_from_rotation(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.6", "text": "", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/bad2.png", "name": "bad2.png"}]}],
            downloads_fail_for={"https://x/bad2.png"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertIn("100.6", state)
        self.assertEqual(state["100.6"]["status"], "failed")
        self.assertEqual(state["100.6"]["local_files"], [])
        active_ts = [ts for ts, _ in ms.sorted_active_entries(state)]
        self.assertNotIn("100.6", active_ts)

    def test_accepted_text_message_gets_thread_reply(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.1"]
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["channel"], "C1")

    def test_accepted_message_reply_names_display_and_expiry_and_remove_examples(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.1"]
        text = replies[0]["text"]
        self.assertIn("Mess TV", text)
        remove_at_local = datetime.fromisoformat(state["100.1"]["remove_at"]).astimezone(ms.LOCAL_TZ)
        self.assertIn(f"{remove_at_local:%-d %b %Y %H:%M}", text)
        self.assertIn("`remove now`", text)
        posted_at = datetime.fromisoformat(state["100.1"]["posted_at"])
        example_date_local = (posted_at + timedelta(days=1)).astimezone(ms.LOCAL_TZ)
        self.assertIn(f"`remove {example_date_local:%-d %b}`", text)

    def test_accepted_message_reply_includes_a_review_link(self):
        # Lets a poster see how their own post actually renders (useful
        # for a multi-image grid or a PDF) without walking up to the TV --
        # web/index.html?ts=<ts> opens as a review page for just that post.
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.1"]
        self.assertIn(f"<{self.cfg.server_url}/index.html?ts=100.1|See how it looks>", replies[0]["text"])

    def test_accepted_message_reply_does_not_mention_utc(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.1"]
        self.assertNotIn("UTC", replies[0]["text"])

    def test_accepted_message_reply_uses_bst_in_summer(self):
        # 1 Aug is British Summer Time (UTC+1); the reply should show the
        # locally-correct wall-clock time, not the raw UTC one.
        cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30)
        now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        ts = str(datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc).timestamp())
        api = FakeSlackAPI(
            messages=[{"ts": ts, "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(cfg, {}, self.source_dir, now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == ts]
        self.assertIn("13:00", replies[0]["text"])

    def test_ignored_message_gets_no_reply(self):
        api = FakeSlackAPI(messages=[{"ts": "100.3", "text": "", "user": "U1", "files": []}])
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(api.posted_messages, [])

    def test_failed_download_gets_no_accepted_reply(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.4", "text": "", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/bad.png", "name": "bad.png"}]}],
            downloads_fail_for={"https://x/bad.png"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(api.posted_messages, [])

    def test_remove_reply_gets_thread_reply_confirming_removal(self):
        local_file = self.source_dir / "slack-100.2.png"
        local_file.write_bytes(b"x")
        existing = {"100.2": {"status": "active", "kind": "attachment", "text": "",
                               "author": "Jane", "posted_at": "2026-07-01T00:00:00+00:00",
                               "local_files": [str(local_file)], "remove_at": "2026-08-31T00:00:00+00:00", "remove_reason": "ttl"}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.2": [{"text": "remove now"}]})
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.2"]
        self.assertEqual(len(replies), 1)

    def test_expired_entry_gets_broadcast_thread_reply_on_the_original_post(self):
        existing = {"1": {"status": "active", "kind": "text", "text": "Old announcement",
                           "author": "Jane", "author_id": "U1",
                           "posted_at": "2020-01-01T00:00:00+00:00",
                           "local_files": [], "remove_at": "2020-01-31T00:00:00+00:00", "remove_reason": "ttl"}}
        api = FakeSlackAPI(messages=[])
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(api.posted_messages, [{
            "channel": "C1", "thread_ts": "1", "reply_broadcast": True,
            "text": 'I\'ve removed "Old announcement" posted by <@U1> (expired after 30 days)',
        }])

    def test_other_replies_are_not_broadcast_to_the_channel(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual([p["reply_broadcast"] for p in api.posted_messages], [False])

    def test_post_message_failure_does_not_raise(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
            posts_fail=True,
        )
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertIn("100.1", state)

    def _audit_events(self):
        if not self.audit_path.exists():
            return []
        return [json.loads(line) for line in self.audit_path.read_text().splitlines()]

    def test_ingested_text_message_is_audited(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.1", "text": "Pizza today!", "user": "U1", "files": []}],
            user_names={"U1": "Jane"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        events = self._audit_events()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["ts"], "100.1")
        self.assertEqual(event["author"], "Jane")
        self.assertEqual(event["kind"], "text")
        self.assertEqual(event["action"], "ingested")
        self.assertEqual(event["summary"], "Pizza today!")
        self.assertEqual(event["at"], self.now.isoformat(timespec="seconds"))

    def test_ignored_message_is_audited(self):
        api = FakeSlackAPI(messages=[{"ts": "100.3", "text": "", "user": "U1", "files": []}])
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        events = self._audit_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["ts"], "100.3")
        self.assertEqual(events[0]["author"], "U1")
        self.assertEqual(events[0]["kind"], "ignored")
        self.assertEqual(events[0]["action"], "ignored")

    def test_failed_download_is_audited_as_failed(self):
        api = FakeSlackAPI(
            messages=[{"ts": "100.4", "text": "", "user": "U1",
                       "files": [{"filetype": "png", "url_private_download": "https://x/bad.png", "name": "bad.png"}]}],
            downloads_fail_for={"https://x/bad.png"},
        )
        ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        events = self._audit_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["ts"], "100.4")
        self.assertEqual(events[0]["kind"], "attachment")
        self.assertEqual(events[0]["action"], "failed")

    def test_remove_command_is_audited_as_removed(self):
        existing = {"100.2": {"status": "active", "kind": "attachment", "text": "",
                               "author": "Jane", "posted_at": "2026-07-01T00:00:00+00:00",
                               "remove_at": "2026-07-31T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.2": [{"text": "remove now", "user": "U2"}]})
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        events = self._audit_events()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["ts"], "100.2")
        self.assertEqual(event["author"], "U2")
        self.assertEqual(event["kind"], "command")
        self.assertEqual(event["action"], "removed")

    def test_future_removal_command_is_audited_as_scheduled(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [{"text": "remove in 1 week", "user": "U2"}]})
        ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api, audit_path=self.audit_path)
        events = self._audit_events()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["ts"], "100.9")
        self.assertEqual(event["author"], "U2")
        self.assertEqual(event["kind"], "command")
        self.assertEqual(event["action"], "scheduled_removal")
        self.assertIn(IN_ONE_WEEK_END_OF_DAY, event["summary"])

    # -- Finding 1: scheduled removals must be applied exactly once ---------

    def test_scheduled_removal_is_applied_once_across_repeated_ticks(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [
            {"ts": "200.1", "text": "remove in 1 week", "user": "U2"},
        ]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api,
                               audit_path=self.audit_path)
        remove_at_after_first = state["100.9"]["remove_at"]

        later = self.now + timedelta(minutes=2)
        state = ms.poll_slack(self.cfg, state, self.source_dir, later, api,
                               audit_path=self.audit_path)

        # (a) remove_at is not recomputed/pushed forward by the second tick
        self.assertEqual(state["100.9"]["remove_at"], remove_at_after_first)
        self.assertEqual(remove_at_after_first,
                          IN_ONE_WEEK_END_OF_DAY)
        self.assertEqual(state["100.9"]["status"], "active")
        # (b) only one Slack reply posted across both ticks
        replies = [p for p in api.posted_messages if p["thread_ts"] == "100.9"]
        self.assertEqual(len(replies), 1)
        # (c) only one audit line for the command
        command_events = [e for e in self._audit_events() if e["kind"] == "command"]
        self.assertEqual(len(command_events), 1)

    def test_a_newer_reply_supersedes_an_already_applied_command(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [
            {"ts": "200.1", "text": "remove in 1 week", "user": "U2"},
        ]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api,
                               audit_path=self.audit_path)
        self.assertEqual(state["100.9"]["remove_command_ts"], "200.1")

        api.replies_by_ts["100.9"].append({"ts": "200.2", "text": "remove now", "user": "U3"})
        later = self.now + timedelta(minutes=2)
        state = ms.poll_slack(self.cfg, state, self.source_dir, later, api,
                               audit_path=self.audit_path)

        self.assertEqual(state["100.9"]["status"], "cancelled")
        self.assertEqual(state["100.9"]["remove_command_ts"], "200.2")
        self.assertEqual(state["100.9"]["remove_at"], later.isoformat(timespec="seconds"))

    # -- Finding 2: state written before remove_at existed -----------------

    def test_legacy_entry_without_remove_at_is_backfilled_and_does_not_raise(self):
        legacy = {"1": {"status": "active", "kind": "text", "text": "Old announcement",
                         "author": "Jane", "posted_at": "2026-07-25T00:00:00+00:00",
                         "local_files": []}}
        api = FakeSlackAPI(messages=[])
        state = ms.poll_slack(self.cfg, legacy, self.source_dir, self.now, api,
                               audit_path=self.audit_path)
        self.assertEqual(state["1"]["remove_reason"], "ttl")
        self.assertEqual(state["1"]["remove_at"], "2026-08-24T00:00:00+00:00")
        self.assertEqual(state["1"]["status"], "active")

    def test_backfill_leaves_existing_remove_at_untouched(self):
        state = {"1": _entry("active", "2026-07-25T00:00:00+00:00",
                              remove_at="2026-07-26T00:00:00+00:00", remove_reason="command")}
        ms.backfill_entries(state, ttl_days=30)
        self.assertEqual(state["1"]["remove_at"], "2026-07-26T00:00:00+00:00")
        self.assertEqual(state["1"]["remove_reason"], "command")

    # -- Finding 3: ignored messages must not be re-audited every tick ------

    def test_ignored_message_is_audited_only_once_across_ticks(self):
        api = FakeSlackAPI(messages=[{"ts": "100.3", "text": "", "user": "U1", "files": []}])
        state = ms.poll_slack(self.cfg, {}, self.source_dir, self.now, api, audit_path=self.audit_path)
        state = ms.poll_slack(self.cfg, state, self.source_dir, self.now + timedelta(minutes=2), api,
                               audit_path=self.audit_path)
        events = [e for e in self._audit_events() if e["ts"] == "100.3"]
        self.assertEqual(len(events), 1)

    # -- Finding 5: the requester's name is resolved, not a raw user ID -----

    def test_remove_requested_by_is_a_resolved_display_name(self):
        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FakeSlackAPI(messages=[], replies_by_ts={"100.9": [
            {"ts": "200.1", "text": "remove in 1 week", "user": "U2"},
        ]}, user_names={"U2": "Priya"})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api,
                               audit_path=self.audit_path)
        self.assertEqual(state["100.9"]["remove_requested_by"], "Priya")
        command_events = [e for e in self._audit_events() if e["kind"] == "command"]
        self.assertEqual(command_events[0]["author"], "Priya")

    def test_requested_by_falls_back_to_user_id_when_lookup_fails(self):
        class FailingUserNameAPI(FakeSlackAPI):
            def user_name(self, user_id):
                raise ms.SlackAPIError("users.info boom")

        existing = {"100.9": {"status": "active", "kind": "text", "text": "hi",
                               "author": "Jane", "posted_at": "2026-07-15T00:00:00+00:00",
                               "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                               "local_files": []}}
        api = FailingUserNameAPI(messages=[], replies_by_ts={"100.9": [
            {"ts": "200.1", "text": "remove in 1 week", "user": "U2"},
        ]})
        state = ms.poll_slack(self.cfg, existing, self.source_dir, self.now, api,
                               audit_path=self.audit_path)
        self.assertEqual(state["100.9"]["remove_requested_by"], "U2")


class HandleRealtimeEventTests(unittest.TestCase):
    """handle_realtime_event is the Socket Mode counterpart to poll_slack's
    bulk history scan -- it must route through the same ingest_message/
    apply_reply_command helpers, so most of its guarantees mirror
    PollSlackTests above, just applied to one event at a time."""

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.source_dir = self.tmp_dir / "source"
        self.source_dir.mkdir()
        self.now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        self.cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30)
        self.audit_path = self.tmp_dir / "audit.jsonl"

    def test_new_top_level_message_is_ingested(self):
        api = FakeSlackAPI(user_names={"U1": "Jane"})
        event = {"ts": "100.1", "text": "Pizza today!", "user": "U1"}
        changed = ms.handle_realtime_event(self.cfg, {}, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertTrue(changed)

    def test_list_event_gets_the_list_in_its_thread(self):
        api = FakeSlackAPI()
        event = {"ts": "100.60", "text": "list", "user": "U2"}
        ms.handle_realtime_event(self.cfg, {}, self.source_dir, event, self.now, api, self.audit_path)
        self.assertEqual([p["thread_ts"] for p in api.posted_messages], ["100.60"])
        self.assertIn("Nothing", api.posted_messages[0]["text"])

    def test_forwarded_post_is_ingested_with_the_forwarded_content(self):
        api = FakeSlackAPI(user_names={"U_FWD": "Richard"})
        state = {}
        ms.handle_realtime_event(self.cfg, state, self.source_dir, FORWARD_WITH_IMAGE_AND_NOTE,
                                 self.now, api, self.audit_path)
        self.assertEqual(state["200.2"]["text"], "Some cake in the kitchen!")
        self.assertEqual(state["200.2"]["author"], "Richard")
        self.assertIn("https://x/cake.jpg", api.downloaded)

    def test_duplicate_ts_is_not_reingested(self):
        api = FakeSlackAPI()
        event = {"ts": "100.1", "text": "Pizza today!", "user": "U1"}
        state = {"100.1": {"status": "active", "kind": "text", "text": "hi", "author": "Jane",
                            "posted_at": "2026-07-15T00:00:00+00:00",
                            "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                            "local_files": []}}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertFalse(changed)
        self.assertEqual(len(api.posted_messages), 0)

    def test_unsupported_attachment_is_rejected(self):
        api = FakeSlackAPI(user_names={"U1": "Jane"})
        event = {"ts": "100.1", "user": "U1", "files": [{"filetype": "mp4", "url_private": "u", "name": "v.mp4"}]}
        changed = ms.handle_realtime_event(self.cfg, {}, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertTrue(changed)
        self.assertIn("video isn't supported", api.posted_messages[0]["text"])

    def test_edit_subtype_is_ignored(self):
        api = FakeSlackAPI()
        event = {"ts": "100.1", "subtype": "message_changed", "message": {"text": "edited"}}
        changed = ms.handle_realtime_event(self.cfg, {}, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertFalse(changed)
        self.assertEqual(len(api.posted_messages), 0)

    def test_file_share_subtype_is_still_ingested(self):
        # Slack delivers every file upload as subtype "file_share" -- not a
        # SYSTEM_SUBTYPES housekeeping event -- so it must still reach
        # ingest_message, same as poll_slack's bulk path.
        api = FakeSlackAPI(user_names={"U1": "Jane"})
        event = {"ts": "100.1", "subtype": "file_share", "user": "U1",
                  "files": [{"filetype": "png", "url_private": "u", "name": "photo.png"}]}
        changed = ms.handle_realtime_event(self.cfg, {}, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertTrue(changed)
        self.assertEqual(len(api.posted_messages), 1)

    def _active_entry(self):
        return {"status": "active", "kind": "text", "text": "hi", "author": "Jane",
                "posted_at": "2026-07-15T00:00:00+00:00",
                "remove_at": "2026-08-14T00:00:00+00:00", "remove_reason": "ttl",
                "local_files": []}

    def test_reply_with_remove_now_cancels_the_entry(self):
        state = {"100.9": self._active_entry()}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "text": "remove now", "user": "U2"}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertTrue(changed)
        self.assertEqual(state["100.9"]["status"], "cancelled")

    def test_reply_with_help_gets_help_text_and_leaves_entry_active(self):
        state = {"100.9": self._active_entry()}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "text": "help", "user": "U2"}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertTrue(changed)
        self.assertEqual(state["100.9"]["status"], "active")
        self.assertEqual(api.posted_messages[0]["text"], ms.build_help_text(self.cfg, self.now))

    def test_reply_with_scheduled_removal_leaves_entry_active(self):
        state = {"100.9": self._active_entry()}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "text": "remove in 1 week", "user": "U2"}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertTrue(changed)
        self.assertEqual(state["100.9"]["status"], "active")
        self.assertIn("(in 7 days)", api.posted_messages[0]["text"])

    def test_reply_with_unparseable_phrase_leaves_schedule_untouched(self):
        state = {"100.9": self._active_entry()}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "text": "remove whenever", "user": "U2"}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertTrue(changed)
        self.assertEqual(state["100.9"]["remove_at"], "2026-08-14T00:00:00+00:00")
        self.assertIn("didn't understand", api.posted_messages[0]["text"])

    def test_thread_broadcast_remove_reply_still_cancels_the_entry(self):
        # "Also send to channel" tags the reply event with subtype
        # "thread_broadcast" -- poll_slack's own reply loop doesn't filter
        # replies by subtype at all, so this must still be treated as a
        # real removal command here too, not dropped as housekeeping.
        state = {"100.9": self._active_entry()}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "subtype": "thread_broadcast",
                  "text": "remove now", "user": "U2"}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertTrue(changed)
        self.assertEqual(state["100.9"]["status"], "cancelled")

    def test_reply_without_trigger_word_is_a_no_op(self):
        state = {"100.9": self._active_entry()}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "text": "nice one", "user": "U2"}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertFalse(changed)
        self.assertEqual(len(api.posted_messages), 0)

    def test_reply_to_unknown_parent_is_a_no_op(self):
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "999.9", "text": "remove now", "user": "U2"}
        changed = ms.handle_realtime_event(self.cfg, {}, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertFalse(changed)

    def test_reply_to_already_cancelled_parent_is_a_no_op(self):
        entry = self._active_entry()
        entry["status"] = "cancelled"
        state = {"100.9": entry}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "text": "remove now", "user": "U2"}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertFalse(changed)

    def test_bot_reply_is_ignored(self):
        state = {"100.9": self._active_entry()}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "text": "remove now", "bot_id": "B1"}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                            api, self.audit_path)
        self.assertFalse(changed)
        self.assertEqual(state["100.9"]["status"], "active")

    def test_repeated_identical_scheduled_reply_is_not_reapplied(self):
        state = {"100.9": self._active_entry()}
        api = FakeSlackAPI()
        event = {"ts": "200.1", "thread_ts": "100.9", "text": "remove in 1 week", "user": "U2"}
        ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now, api, self.audit_path)
        first_remove_at = state["100.9"]["remove_at"]
        changed_again = ms.handle_realtime_event(self.cfg, state, self.source_dir, event, self.now,
                                                   api, self.audit_path)
        self.assertFalse(changed_again)
        self.assertEqual(state["100.9"]["remove_at"], first_remove_at)
        self.assertEqual(len(api.posted_messages), 1)


class NewSlideTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.source_dir = self.tmp_dir / "source"
        self.source_dir.mkdir()
        self.now = datetime(2026, 8, 1, tzinfo=timezone.utc)
        self.cfg = ms.SlackConfig(token="xoxb-test", channel="C1", ttl_days=30,
                                  server_url="http://kiosk:8420")
        self.audit_path = self.tmp_dir / "audit.jsonl"

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _poll(self, messages, state=None, replies=None, api=None):
        api = api or FakeSlackAPI(messages=messages, replies_by_ts=replies, user_names={"U1": "Jane"})
        state = ms.poll_slack(self.cfg, state if state is not None else {}, self.source_dir,
                              self.now, api, audit_path=self.audit_path)
        return state, api

    def test_new_slide_creates_a_draft_and_replies_with_three_links(self):
        state, api = self._poll([{"ts": "100.1", "text": "new slide", "user": "U1"}])
        entry = state["100.1"]
        self.assertEqual(entry["status"], "draft")
        self.assertEqual(entry["author"], "Jane")
        self.assertEqual(entry["local_files"], [])
        did = entry["design_id"]
        self.assertTrue(ms.designs.design_exists(self.tmp_dir, did))
        self.assertEqual(len(api.posted_messages), 1)
        post = api.posted_messages[0]
        self.assertEqual(post["thread_ts"], "100.1")
        self.assertIn("Here's your slide. Edit it, then make it live when you're happy.", post["text"])
        self.assertIn(f"<http://kiosk:8420/editor/?id={did}|Edit>", post["text"])
        self.assertIn(f"<http://kiosk:8420/editor/live.html?id={did}|Make live>", post["text"])
        self.assertIn(f"<http://kiosk:8420/editor/copy.html?id={did}|Copy to a new slide>", post["text"])

    def test_command_variants(self):
        for text in ("New Slide", "NEW SLIDE.", "  new slide  "):
            self.assertTrue(ms.is_new_slide(text), text)
        for text in ("new slides", "new slide please", "a new slide", "new slide!", ""):
            self.assertFalse(ms.is_new_slide(text), text)

    def test_other_text_is_not_a_draft(self):
        state, _ = self._poll([{"ts": "100.1", "text": "new slide please", "user": "U1"}])
        self.assertEqual(state["100.1"]["status"], "active")

    def test_realtime_new_slide_creates_a_draft(self):
        api = FakeSlackAPI(user_names={"U1": "Jane"})
        state = {}
        changed = ms.handle_realtime_event(self.cfg, state, self.source_dir,
                                           {"ts": "100.1", "text": "new slide.", "user": "U1"},
                                           self.now, api, self.audit_path)
        self.assertTrue(changed)
        self.assertEqual(state["100.1"]["status"], "draft")

    def test_new_slide_reply_on_a_draft_gets_help_in_both_paths(self):
        state, api = self._poll([{"ts": "100.1", "text": "new slide", "user": "U1"}])
        api.posted_messages.clear()
        reply = {"ts": "100.2", "thread_ts": "100.1", "text": "new slide", "user": "U2"}
        ms.handle_realtime_event(self.cfg, state, self.source_dir, reply, self.now, api, self.audit_path)
        self.assertEqual(len(api.posted_messages), 1)
        self.assertIn("admin interface", api.posted_messages[0]["text"])
        # And the poll path, on a cancelled slide with a design.
        state["100.1"]["status"] = "cancelled"
        state["100.1"].pop("help_reply_ts")
        api2 = FakeSlackAPI(messages=[{"ts": "100.1", "reply_count": 1, "latest_reply": "100.2"}],
                            replies_by_ts={"100.1": [reply]})
        ms.poll_slack(self.cfg, state, self.source_dir, self.now, api2, audit_path=self.audit_path)
        self.assertEqual(len(api2.posted_messages), 1)
        self.assertIn("admin interface", api2.posted_messages[0]["text"])

    def test_untouched_draft_expires_and_its_files_go(self):
        state, _ = self._poll([{"ts": "100.1", "text": "new slide", "user": "U1"}])
        did = state["100.1"]["design_id"]
        path = ms.designs.design_path(self.tmp_dir, did) / "design.json"
        data = json.loads(path.read_text())
        data["updated_at"] = self.now.isoformat()
        path.write_text(json.dumps(data))
        later = self.now + timedelta(days=31)
        api = FakeSlackAPI(messages=[{"ts": "100.1"}])
        ms.poll_slack(self.cfg, state, self.source_dir, later, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["status"], "expired")
        self.assertFalse(ms.designs.design_exists(self.tmp_dir, did))

    def test_draft_without_a_design_expires_from_posted_at(self):
        state = {"100.1": ms.build_draft_entry("100.1", "x" * 22, "Jane", "U1",
                                                datetime(2026, 6, 1, tzinfo=timezone.utc))}
        ms.poll_slack(self.cfg, state, self.source_dir, self.now, FakeSlackAPI(), audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["status"], "expired")

    def test_recently_edited_draft_stays(self):
        state, _ = self._poll([{"ts": "100.1", "text": "new slide", "user": "U1"}])
        did = state["100.1"]["design_id"]
        later = self.now + timedelta(days=31)
        stamp = (later - timedelta(days=1)).isoformat()
        path = ms.designs.design_path(self.tmp_dir, did) / "design.json"
        data = json.loads(path.read_text())
        data["updated_at"] = stamp
        path.write_text(json.dumps(data))
        ms.poll_slack(self.cfg, state, self.source_dir, later, FakeSlackAPI(messages=[{"ts": "100.1"}]),
                      audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["status"], "draft")
        self.assertTrue(ms.designs.design_exists(self.tmp_dir, did))

    def test_remove_in_a_live_slides_thread_keeps_the_design(self):
        did = ms.designs.create_design(self.tmp_dir)
        png = self.source_dir / "100.1.png"
        png.write_bytes(b"png")
        state = {"100.1": {"ts": "100.1", "status": "active", "kind": "attachment", "text": "",
                           "author": "Jane", "posted_at": "2026-07-30T00:00:00+00:00",
                           "remove_at": "2026-08-29T00:00:00+00:00", "remove_reason": "ttl",
                           "local_files": [str(png)], "file_ids": [], "design_id": did}}
        api = FakeSlackAPI(messages=[{"ts": "100.1", "reply_count": 1, "latest_reply": "100.2"}],
                           replies_by_ts={"100.1": [{"ts": "100.2", "text": "remove now", "user": "U2"}]})
        ms.poll_slack(self.cfg, state, self.source_dir, self.now, api, audit_path=self.audit_path)
        self.assertEqual(state["100.1"]["status"], "cancelled")
        self.assertFalse(png.exists())
        self.assertTrue(ms.designs.design_exists(self.tmp_dir, did))

    def test_until_text(self):
        at = datetime(2026, 8, 14, 8, 0, tzinfo=timezone.utc)
        self.assertEqual(ms.build_until_text(at, self.now),
                         "On the display until 14 Aug 2026 09:00 (in 13 days)")


if __name__ == "__main__":
    unittest.main()
