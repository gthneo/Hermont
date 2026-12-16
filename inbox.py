#!/usr/bin/env python3
"""Read the approved sales patrol sources and triage in memory."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from functools import partial
import json
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

from awx import EmployeeConnection, ReadError, primary_reader
from magpie import Magpie
from run import emit, load_state, save_state, state_lock
from site_config import SiteError, absolute_path, load_site, patrol_file, site_path
from triage import digest, scan

SHANGHAI = ZoneInfo("Asia/Shanghai")
TARGET = re.compile(r"[A-Za-z0-9_@.-]{1,128}")
SERVER_ID = re.compile(r"-?[1-9][0-9]{0,19}")
MEDIA = {"image": "图片", "voice": "语音", "video": "视频", "file": "文件"}


@dataclass
class Window:
    target: str
    kind: str
    case: str | None
    cursor: dict | None
    skip: str | None = None


def masked(label, *parts):
    return f"{label}-{digest([label, *parts])[:24]}"


def local_time(value):
    return datetime.fromtimestamp(value, SHANGHAI).isoformat(timespec="seconds")


def read_patrol(snapshot_path, mapping_path, selected):
    with snapshot_path.open(encoding="utf-8") as stream:
        snapshot = json.load(stream)
    with mapping_path.open(encoding="utf-8") as stream:
        mapping = json.load(stream)
    accounts = (snapshot["expected_account"], snapshot["expected_employee_account"])
    if any(not isinstance(account, str) or not TARGET.fullmatch(account) for account in accounts) or accounts[0] == accounts[1]:
        raise ValueError("invalid patrol accounts")
    group_cases = {}
    for link in mapping["group_case"]:
        group_cases.setdefault(link["group_id"], set()).add(link["case_id"])
    task_cases = {}
    for link in mapping["case_task"]:
        task_cases.setdefault(link["task_id"], set()).add(link["case_id"])

    primary, employee, found = [], [], set()
    for channel in snapshot["channels"]:
        key = channel["key"]
        if selected and key not in selected:
            continue
        if key in found:
            raise ValueError("duplicate patrol channel")
        found.add(key)
        target, kind = channel["target"], channel["kind"]
        if (not TARGET.fullmatch(target) or target in (".", "..") or kind not in ("group", "person") or
                target.endswith("@chatroom") != (kind == "group")):
            raise ValueError("invalid patrol channel")
        cases = group_cases.get(target, set()) if kind == "group" else set().union(
            *(task_cases.get(task, set()) for task in channel["routes"])
        )
        case = next(iter(cases)) if len(cases) == 1 else None
        primary.append(Window(target, kind, case, channel))

        other = channel.get("employee_cursor")
        if kind == "group" and channel.get("employee_member") is False:
            employee.append(Window(target, kind, case, None, "not_in_group_recorded"))
        elif kind == "person" and not other:
            employee.append(Window(target, kind, case, None, "private_visibility_unrecorded"))
        else:
            # A private account-specific cursor can explicitly name its own target.
            other_target = other.get("target", target) if isinstance(other, dict) else target
            if (not isinstance(other_target, str) or not TARGET.fullmatch(other_target) or
                    other_target in (".", "..") or (kind == "group" and other_target != target) or
                    other_target.endswith("@chatroom") != (kind == "group")):
                raise ValueError("invalid employee patrol channel")
            employee.append(Window(other_target, kind, case, other))
    if not found or (selected and found != selected):
        raise ValueError("select only channel keys listed in the sales patrol snapshot")
    return (accounts[0], primary), (accounts[1], employee)


def numeric_id(value):
    if isinstance(value, str) or type(value) is int:
        value = str(value)
        if SERVER_ID.fullmatch(value):
            return value
    return None


def epoch(value):
    if type(value) is int:
        result = value
    elif isinstance(value, str):
        try:
            result = int(value)
        except ValueError:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            result = int((parsed if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI)).timestamp())
    else:
        raise ValueError("invalid message time")
    if not 0 < result < 4_102_444_800:
        raise ValueError("invalid message time")
    return result


def message_page(payload, target):
    if not isinstance(payload, list):
        raise ReadError("invalid_message_page")
    rows = []
    for message in payload:
        if not isinstance(message, dict) or message.get("chatId") != target:
            raise ReadError("message_scope_unverified")
        canonical = message.get("canonical") or message
        if not isinstance(canonical, dict):
            raise ReadError("invalid_message_page")
        identifier = numeric_id(canonical.get("msg_id")) or numeric_id(message.get("serverId"))
        timestamp = epoch(canonical.get("ts") or message.get("timestamp"))
        if identifier is None:
            raise ReadError("stable_message_id_unavailable")
        body = canonical.get("text") or message.get("content")
        kind = canonical.get("kind")
        if kind in MEDIA and isinstance(body, str) and not body.startswith(f"[{MEDIA[kind]}]"):
            body = f"[{MEDIA[kind]}] {body}"
        if not isinstance(body, str) or not body.strip() or len(body) > 200_000:
            raise ReadError("message_body_unavailable")
        rows.append((identifier, timestamp, body))
    if any(a[1] < b[1] for a, b in zip(rows, rows[1:])):
        raise ReadError("unstable_pagination")
    return rows


def view(lane, window, status):
    return {
        "lane": lane, "chat_ref": masked("chat", window.target), "kind": window.kind,
        "status": status, "visibility": None, "anchor_ref": None, "anchor_found": False,
        "anchor_at": None, "fetched_from": None, "fetched_through": None, "pages": 0,
        "fetched": 0, "overlap_seen": 0, "new": 0,
    }


def fetch_window(reader, lane, account, window, page_size, max_pages):
    result = view(lane, window, window.skip or "cursor_unavailable")
    if window.skip or not isinstance(window.cursor, dict):
        return result, []
    cursor = window.cursor
    anchor = numeric_id(cursor.get("last_id"))
    try:
        anchor_at = epoch(cursor.get("last_ts"))
    except (ValueError, OverflowError, OSError):
        return result, []
    if not anchor:
        return result, []
    overlap = cursor.get("overlap", [])
    if not isinstance(overlap, list):
        return result, []
    known = {anchor} | {numeric_id(value) for value in overlap}
    result.update(anchor_ref=masked("msg", account, window.target, anchor),
                  anchor_at=local_time(anchor_at))
    fetched, offset, boundary = {}, 0, None
    result["status"] = "pagination_incomplete"
    try:
        result["visibility"] = reader.visible(window.target, window.kind, account)
        for _ in range(max_pages):
            raw = reader.messages(window.target, page_size, offset)
            page = message_page(raw, window.target)
            result["pages"] += 1
            if len(page) > page_size or (boundary is not None and (not page or page[0][:2] != boundary)):
                raise ReadError("unstable_pagination")
            for identifier, timestamp, body in page:
                revision = (timestamp, body)
                if identifier in fetched and fetched[identifier] != revision:
                    raise ReadError("unstable_pagination")
                fetched[identifier] = revision
            result["anchor_found"] = anchor in fetched
            if result["anchor_found"] and fetched[anchor][0] != anchor_at:
                raise ReadError("anchor_time_mismatch")
            exhausted = len(page) < page_size
            # Read past the anchor's second so a same-second arrival cannot be lost.
            if result["anchor_found"] and (exhausted or page[-1][1] < anchor_at):
                result["status"] = "covered"
                break
            if exhausted:
                result["status"] = "anchor_not_reached"
                break
            boundary = page[-1][:2]
            offset += len(page) - 1
    except ReadError as error:
        result["status"] = str(error)
    except (ValueError, OverflowError, OSError):
        result["status"] = "invalid_message_page"

    if fetched:
        timestamps = [timestamp for timestamp, _ in fetched.values()]
        result.update(fetched=len(fetched), fetched_from=local_time(min(timestamps)),
                      fetched_through=local_time(max(timestamps)), overlap_seen=len(known.intersection(fetched)))
    rows = []
    for identifier, (timestamp, body) in sorted(fetched.items(), key=lambda item: item[1][0]):
        if identifier in known or timestamp < anchor_at:
            continue
        row = {"source": "wechat", "account": lane, "chat_id": result["chat_ref"],
               "id": masked("msg", account, window.target, identifier),
               "ts": local_time(timestamp), "text": body}
        if window.case:
            row["case_id"] = masked("case", window.case)
        if window.kind == "group":
            # AWX canonical msg_id is the stable server ID. scan also requires equal text and Case.
            row["event_id"] = masked("event", window.target, identifier)
            row["event_evidence"] = masked("awx-server-id", window.target, identifier)
        rows.append(row)
    result["new"] = len(rows)
    return result, rows


def read_lane(lane, account, windows, size, limit, connect):
    active = [window for window in windows if not window.skip and window.cursor]
    if not active:
        return [view(lane, window, window.skip or "cursor_unavailable") for window in windows], []
    try:
        with connect() as reader:
            reader.verify(account)
            results = [fetch_window(reader, lane, account, window, size, limit) for window in windows]
            try:
                reader.verify(account)
            except ReadError as error:
                # An identity change invalidates the entire read. Report no message locators.
                results = [(view(lane, window, window.skip or f"recheck_{error}"), []) for window in windows]
    except ReadError as error:
        return [view(lane, window, window.skip or str(error)) for window in windows], []
    return [coverage for coverage, _ in results], [row for _, rows in results for row in rows]


def report(args, source, coverage, messages):
    gaps = {(source, row["lane"], row["chat_ref"]): row["status"]
            for row in coverage if row["status"] not in ("covered", "covered_scope")}
    model = Magpie()
    review = None if args.no_magpie or source == "email" else model.suggest
    with state_lock(args.dedup_state) if args.commit_dedup else nullcontext():
        state = load_state(args.dedup_state)
        counts, items = scan(messages, state, gaps, review)
        emit({
            "source": source, "coverage": coverage, "counts": counts,
            "items": items, "gaps": [{"lane": lane, "chat_ref": chat, "status": status}
                                     for (_, lane, chat), status in gaps.items()],
            "model": {"calls": model.calls, "attempts": model.attempts},
        })
        if args.commit_dedup and counts["new_versions"]:
            save_state(args.dedup_state, state)
    return 0


def run_wechat(args, site, root):
    patrol = site["patrol"]
    primary, employee = read_patrol(patrol_file(root, patrol["wechat_snapshot"]),
                                    patrol_file(root, patrol["wechat_mapping"]), set(args.channel))
    transports = (
        ("primary", primary, lambda: nullcontext(primary_reader(site.get("awx_primary", {})))),
        ("employee", employee, partial(EmployeeConnection, site.get("awx_employee", {}))),
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        tasks = [executor.submit(read_lane, lane, *bundle, args.page_size, args.max_pages, connect)
                 for lane, bundle, connect in transports]
        completed = [task.result() for task in tasks]
    coverage = [row for covers, _ in completed for row in covers]
    messages = [row for _, batch in completed for row in batch]
    return report(args, "wechat", coverage, messages)


def run_feishu(args, site, root):
    from feishu_inbox import call_lark, fetch_feishu

    source = "feishu_im" if args.source == "im" else "email"
    snapshot = patrol_file(root, site["patrol"][f"{args.source}_snapshot"])
    settings = site.get("feishu", {})
    if not isinstance(settings, dict):
        raise SiteError("site_config_invalid")
    scope, records = fetch_feishu(args.source, snapshot, args.page_size, args.max_pages,
                                  partial(call_lark, settings), settings.get("expected_user_name"))
    scope.update(lane="user", chat_ref="*")
    messages = [
        {**row, "account": "user", "chat_id": masked("chat", row["chat_id"]),
         "id": masked("msg", row["account"], row["chat_id"], row["id"])}
        for row in records
    ]
    return report(args, source, [scope], messages)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="source", required=True)
    wechat = sub.add_parser("wechat", help="read the authorized dual-account WeChat patrol")
    wechat.add_argument("--channel", action="append", default=[], help="repeat an existing patrol channel key")
    wechat.add_argument("--page-size", type=int, choices=range(2, 81), default=20, metavar="2..80")
    im = sub.add_parser("im", help="read the Feishu IM increment and flag unknown sales scope")
    mail = sub.add_parser("mail", help="screen Feishu mailbox summaries for sales")
    for feishu in (im, mail):
        feishu.add_argument("--page-size", type=int, choices=range(1, 51), default=20, metavar="1..50")
    for entry in (wechat, im, mail):
        entry.add_argument("--max-pages", type=int, choices=range(1, 9), default=4, metavar="1..8")
        entry.add_argument("--no-magpie", action="store_true")
        entry.add_argument("--dedup-state", type=Path, help="optional independent local triage dedup state")
        entry.add_argument("--commit-dedup", action="store_true", help="save only local redacted dedup state")
    args = parser.parse_args()
    try:
        if args.commit_dedup and not args.dedup_state:
            parser.error("--commit-dedup requires --dedup-state")
        config = site_path()
        site = load_site(config)
        root = absolute_path(site["patrol"]["directory"])
        if args.dedup_state:
            state_path = args.dedup_state.resolve()
            protected = {config.resolve()}
            credentials = site.get("awx_primary", {})
            if isinstance(credentials, dict) and "credential_file" in credentials:
                protected.add(absolute_path(credentials["credential_file"]))
            if state_path.is_relative_to(root) or state_path in protected:
                parser.error("dedup state must be separate from patrol inputs and site configuration")
        runner = run_wechat if args.source == "wechat" else run_feishu
        return runner(args, site, root)
    except BrokenPipeError:
        return 1
    except SiteError as error:
        print(f"inbox: {error}", file=sys.stderr)
        return 2
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RecursionError):
        print("inbox: invalid input or local state unavailable", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
