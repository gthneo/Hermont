import json
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from awx import ReadError
from feishu_inbox import digest_id, fetch_feishu, feishu_page, feishu_row, signature, timestamp, user_id
from run import empty_state
from triage import scan

KNOWN = "oc_" + "A" * 32
UNKNOWN = "oc_" + "B" * 32
CUTOFF = timestamp("2026-12-16T11:40:00+08:00")
NEW_TIME = "2026-12-16T11:41:00+08:00"


def im_record(chat=UNKNOWN, text="Synthetic confidential body"):
    return {"chat_id": chat, "message_id": "om_example", "create_time": NEW_TIME, "content": text,
            "msg_type": "text", "deleted": False, "updated": False}


class FeishuInboxTest(unittest.TestCase):
    def test_im_query_keeps_original_time_scope_without_contact_filter(self):
        call = Mock(return_value={
            "ok": True, "identity": "user", "data": {"messages": [], "has_more": False},
        })
        feishu_page(call, "im", CUTOFF.isoformat(), NEW_TIME, 3, None)
        args = call.call_args.args
        self.assertIn("--start", args)
        self.assertIn("--end", args)
        self.assertIn("--no-reactions", args)
        self.assertNotIn("--chat-id", args)
        self.assertNotIn("--query", args)
        self.assertEqual(args[args.index("--as") + 1], "user")

    def test_identity_must_match_configured_name_and_have_a_verified_user_id(self):
        identifier = "ou_" + "C" * 32
        call = Mock(return_value={
            "verified": True, "identities": {"user": {"userName": "Example User", "openId": identifier}},
        })
        self.assertEqual(user_id(call, "Example User"), identifier)
        with self.assertRaisesRegex(ReadError, "feishu_login_unverified"):
            user_id(call, "Different User")

    def test_unknown_sales_increment_is_local_review_without_body_or_model(self):
        record = im_record()
        row, _ = feishu_row("im", record, {}, CUTOFF, [KNOWN], "synthetic-user")
        self.assertTrue(row["scope_unconfirmed"])
        self.assertNotEqual(row["text"], record["content"])
        model = Mock()
        _, (item,) = scan([row], empty_state(), {}, model)
        self.assertEqual(item["reasons"], ["sales_scope_unconfirmed"])
        self.assertEqual(item["disposition"], "review")
        self.assertEqual(item["evidence"][0]["id"], record["message_id"])
        model.assert_not_called()

    def test_unassigned_message_edit_remains_visible_without_its_body(self):
        record = im_record()
        original, _ = feishu_row("im", record, {}, CUTOFF, [], "synthetic-user")
        changed, _ = feishu_row("im", {**record, "content": "Synthetic new body", "updated": True},
                                {}, CUTOFF, [], "synthetic-user")
        self.assertEqual(original["text"], changed["text"])
        state, model = empty_state(), Mock()
        scan([original], state, {}, model)
        _, (item,) = scan([changed], state, {}, model)
        self.assertTrue(item["revision"])
        self.assertEqual(scan([changed], state, {}, model)[1], [])
        model.assert_not_called()

    def test_known_im_signature_quiet_and_edited_message_is_retained(self):
        original = im_record(KNOWN, "会议改期。")
        recent = {digest_id(original["message_id"]): signature([
            original["content"], original["msg_type"], False, False
        ])}
        self.assertIsNone(feishu_row("im", original, recent, CUTOFF, [KNOWN], "user")[0])
        revision = {**original, "updated": True, "content": "会议改到周三。"}
        row, _ = feishu_row("im", revision, recent, CUTOFF, [KNOWN], "user")
        self.assertEqual(row["text"], "会议改到周三。")

    def test_mail_subject_is_a_review_lead_and_unrelated_subject_produces_no_item(self):
        message = {"message_id": "synthetic-mail", "date": NEW_TIME, "subject": "货款已到账",
                   "body": "synthetic body must remain unused"}
        row, _ = feishu_row("mail", message, {}, CUTOFF, [], "synthetic-mailbox")
        self.assertEqual(row["text"], message["subject"])
        model = Mock()
        _, (item,) = scan([row], empty_state(), {}, model)
        self.assertIn("mail_summary_to_check", item["reasons"])
        self.assertEqual(item["disposition"], "review")
        self.assertEqual(item["signals"], [])
        model.assert_not_called()
        self.assertIsNone(feishu_row("mail", {**message, "subject": "周末出游"}, {}, CUTOFF, [], "mail")[0])

    @patch("feishu_inbox.user_id", return_value="synthetic-user")
    @patch("feishu_inbox.feishu_page")
    def test_page_budget_and_original_snapshot_remain_visible(self, page, _identity):
        page.return_value = {"messages": [im_record()], "has_more": True, "page_token": "synthetic"}
        with tempfile.TemporaryDirectory() as temp:
            snapshot = Path(temp) / "im.json"
            snapshot.write_text(json.dumps({"source": "im", "version": 1, "checked_through": CUTOFF.isoformat(),
                                            "case_updates": [{"source_link": f"https://example.invalid/?chat={KNOWN}"}]}))
            before = snapshot.read_bytes()
            end = CUTOFF + timedelta(minutes=4)
            call = Mock()
            result, rows = fetch_feishu("im", snapshot, 3, 1, call, "Example User", end)
            self.assertEqual(result["status"], "pagination_incomplete")
            self.assertEqual(result["sales_reference_chats"], 1)
            self.assertEqual(result["unassigned"], 1)
            self.assertEqual(result["fetched"], 1)
            self.assertEqual(len(rows), 1)
            first = page.return_value
            page.side_effect = [first, ReadError("feishu_request_timeout")]
            partial, verified = fetch_feishu("im", snapshot, 3, 2, call, "Example User", end)
            self.assertEqual(partial["status"], "feishu_request_timeout")
            self.assertEqual(verified, rows)
            gaps = {("feishu_im", "synthetic-user", "*"): partial["status"]}
            _, (item,) = scan(verified, empty_state(), gaps, None)
            self.assertEqual(item["disposition"], "hold")
            self.assertEqual(snapshot.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
