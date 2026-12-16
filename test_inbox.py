from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from awx import Reader, ReadError
from awx_wire import get_json
from inbox import Window, fetch_window, read_lane, read_patrol
from run import empty_state
from triage import scan

CHAT = "test@chatroom"
ACCOUNT = "synthetic_account"
BASE = 1_797_390_000


def message(number, offset, text="已签发正式采购订单。"):
    identifier = str(9_901_234_567_890_000_000 + number)
    return {"chatId": CHAT, "msg_id": identifier, "ts": BASE + offset, "text": text}


def window(anchor, kind="group"):
    return Window(CHAT, kind, "synthetic-case", {
        "last_id": anchor["msg_id"], "last_ts": anchor["ts"], "overlap": [anchor["msg_id"]],
    })


def reader_for(*pages):
    reader = Mock()
    reader.visible.return_value = "roster_verified"
    reader.messages.side_effect = list(pages)
    return reader


class InboxTest(unittest.TestCase):
    def test_reads_past_anchor_second_and_uses_verified_page_overlap(self):
        newest, anchor, same_second, older = message(4, 1), message(3, 0), message(2, 0), message(1, -1)
        reader = reader_for([newest, anchor], [anchor, same_second], [same_second, older])
        coverage, rows = fetch_window(reader, "primary", ACCOUNT, window(anchor), 2, 3)
        self.assertEqual(coverage["status"], "covered")
        self.assertEqual((coverage["pages"], coverage["fetched"], coverage["new"]), (3, 4, 2))
        self.assertEqual([call.args[-1] for call in reader.messages.call_args_list], [0, 1, 2])
        safe_coverage = json.dumps(coverage)
        for identifier in (ACCOUNT, CHAT, anchor["msg_id"]):
            self.assertNotIn(identifier, safe_coverage)
        counts, items = scan(rows, empty_state(), {}, None)
        self.assertEqual(counts["new_versions"], 2)
        result = json.dumps(items, ensure_ascii=False)
        self.assertNotIn("采购订单", result)
        self.assertNotIn(rows[0]["text"], result)
        self.assertNotIn("synthetic-case", result)
        self.assertNotIn(newest["msg_id"], result)

    def test_no_change_never_calls_model(self):
        anchor, older = message(3, 0), message(1, -1)
        reader = reader_for([anchor, older])
        coverage, rows = fetch_window(reader, "primary", ACCOUNT, window(anchor), 4, 2)
        self.assertEqual(coverage["status"], "covered")
        model = Mock()
        self.assertEqual(scan(rows, empty_state(), {}, model)[1], [])
        model.assert_not_called()

    def test_empty_read_absent_anchor_exhausted_page_budget_and_shift_are_distinct(self):
        anchor = message(3, 0)
        tests = [
            (reader_for([]), 4, 2, "anchor_not_reached"),
            (reader_for([message(5, 2), message(4, 1)]), 2, 1, "pagination_incomplete"),
            (reader_for([message(5, 2), message(4, 1)], [anchor, message(1, -1)]), 2, 2,
             "unstable_pagination"),
        ]
        for reader, size, pages, expected in tests:
            with self.subTest(expected=expected):
                coverage, rows = fetch_window(reader, "primary", ACCOUNT, window(anchor), size, pages)
                self.assertEqual(coverage["status"], expected)
                self.assertFalse(coverage["anchor_found"])
                state, model = empty_state(), Mock()
                gaps = {("wechat", "primary", coverage["chat_ref"]): expected}
                _, items = scan(rows, state, gaps, model)
                self.assertTrue(all(item["disposition"] == "hold" for item in items))
                self.assertEqual(state, empty_state())
                model.assert_not_called()

    def test_identity_failure_blocks_reads_and_failed_recheck_discards_rows(self):
        anchor, new = message(3, 0), message(4, 1)
        problem = reader_for([new, anchor])
        problem.verify.side_effect = ReadError("account_mismatch")
        scopes, rows = read_lane("primary", ACCOUNT, [window(anchor)], 4, 1, lambda: nullcontext(problem))
        self.assertEqual(scopes[0]["status"], "account_mismatch")
        self.assertEqual(rows, [])
        problem.messages.assert_not_called()

        changed = reader_for([new, anchor])
        changed.verify.side_effect = [None, ReadError("not_logged_in")]
        scopes, rows = read_lane("primary", ACCOUNT, [window(anchor)], 4, 1, lambda: nullcontext(changed))
        self.assertEqual(scopes[0]["status"], "recheck_not_logged_in")
        self.assertEqual(rows, [])
        self.assertIsNone(scopes[0]["fetched_through"])

    def test_dual_join_requires_shared_server_message_id_same_target_and_matching_text(self):
        anchor, new = message(3, 0), message(4, 1)
        rows = []
        for lane in ("primary", "employee"):
            _, batch = fetch_window(reader_for([new, anchor]), lane, lane, window(anchor), 4, 1)
            rows.extend(batch)
        _, items = scan(rows, empty_state(), {}, None)
        self.assertEqual(len(items), 1)
        self.assertEqual([row["account"] for row in items[0]["evidence"]], ["primary", "employee"])
        state, model = empty_state(), Mock()
        scan(rows, state, {}, None)
        self.assertEqual(scan(rows, state, {}, model)[1], [])
        model.assert_not_called()

    def test_roster_absence_does_not_establish_nonmembership(self):
        request = Mock(side_effect=[
            (200, {"chat_id": CHAT, "members": [], "member_count": 0}),
            (200, {"id": CHAT, "isGroup": True}),
            (200, None),
        ])
        reader = Reader(request)
        self.assertEqual(reader.visible(CHAT, "group", ACCOUNT), "chat_visible_membership_unverified")
        with self.assertRaisesRegex(ReadError, "visibility_unavailable"):
            reader.visible("wxid_private", "person", ACCOUNT)

    def test_group_recorded_not_joined_and_unmapped_employee_private_never_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "wechat.json"
            mapping = root / "mapping.json"
            snapshot.write_text(json.dumps({
                "expected_account": ACCOUNT, "expected_employee_account": "other_account",
                "channels": [
                    {"kind": "group", "key": "approved", "target": CHAT, "employee_member": False},
                    {"kind": "person", "key": "sales-private", "target": "wxid_private", "routes": []},
                ],
            }))
            mapping.write_text(json.dumps({"group_case": [], "case_task": []}))
            _, (account, employee) = read_patrol(snapshot, mapping, set())
            connect = Mock()
            scopes, rows = read_lane("employee", account, employee, 2, 1, connect)
            self.assertEqual([row["status"] for row in scopes],
                             ["not_in_group_recorded", "private_visibility_unrecorded"])
            self.assertEqual(rows, [])
            connect.assert_not_called()
            with self.assertRaisesRegex(ValueError, "sales patrol snapshot"):
                read_patrol(snapshot, mapping, {"arbitrary"})

    def test_wire_rejects_mutation_routes_and_unsafe_encoded_paths(self):
        for path in ("/api/messages/send", "/api/chats/foo/read", "/api/messages/a%2Fb?limit=2&offset=0"):
            self.assertEqual(get_json("127.0.0.1", 1, "synthetic", path),
                             (0, {"bridge_error": "route_rejected"}))


if __name__ == "__main__":
    unittest.main()
