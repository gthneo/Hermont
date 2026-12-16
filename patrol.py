"""Translate read-only patrol coverage into local hold scopes."""

import json

from triage import required_string, source_name


def read_coverage(path):
    with path.open(encoding="utf-8") as stream:
        rows = json.load(stream)
    if not isinstance(rows, list):
        raise ValueError("coverage must be a JSON array")
    gaps = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("coverage entries must be JSON objects")
        source = source_name(required_string(row, "source"))
        account = required_string(row, "account")
        chat_id = required_string(row, "chat_id") if "chat_id" in row else "*"
        if account == "*" and chat_id != "*":
            raise ValueError("source-wide gaps require chat_id=*")
        gaps[(source, account, chat_id)] = "reported_gap"
    return gaps


def load_snapshot(path):
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("invalid patrol snapshot")
    return value


def wechat_gaps(path, primary, secondary):
    gaps = {}
    try:
        channels = load_snapshot(path)["channels"]
        if not isinstance(channels, list) or not channels:
            raise ValueError("missing channels")
        for channel in channels:
            chat = required_string(channel, "target")
            cursor = channel.get("employee_cursor")
            if "gap" not in channel or channel["gap"]:
                gaps[("wechat", primary, chat)] = "patrol_gap"
            if cursor is None:
                gaps[("wechat", secondary, chat)] = "patrol_cursor_unavailable"
            elif not isinstance(cursor, dict) or "gap" not in cursor or cursor["gap"]:
                gaps[("wechat", secondary, chat)] = "patrol_gap"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {("wechat", primary, "*"): "patrol_snapshot_unavailable",
                ("wechat", secondary, "*"): "patrol_snapshot_unavailable"}
    return gaps


def feishu_gap(path, source, account, patrol_source):
    key = (source, account, "*")
    try:
        snapshot = load_snapshot(path)
        if (snapshot["version"] != 1 or snapshot["source"] != patrol_source or
                not isinstance(snapshot["checked_through"], str) or not snapshot["checked_through"] or
                type(snapshot["has_more"]) is not bool):
            raise ValueError("incompatible cursor")
        if snapshot["gap"] or snapshot["has_more"]:
            return {key: "patrol_gap"}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {key: "patrol_snapshot_unavailable"}
    return {}


def patrol_gaps(root, accounts):
    primary, secondary, im, email = accounts
    return {
        **wechat_gaps(root / "微信巡查" / "state.json", primary, secondary),
        **feishu_gap(root / "飞书巡查" / "消息.json", "feishu_im", im, "im"),
        **feishu_gap(root / "飞书巡查" / "邮件.json", "email", email, "mail"),
    }
