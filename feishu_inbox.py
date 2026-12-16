"""Read scoped Lark IM and mail summaries using the existing Linux user session."""

from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import hashlib
import json
import re
import shlex
import subprocess
from zoneinfo import ZoneInfo

from awx import ReadError
from site_config import remote_path, ssh_command

SHANGHAI = ZoneInfo("Asia/Shanghai")
CHAT_ID = re.compile(r"\boc_[a-zA-Z0-9]{20,64}\b")
BUSINESS_SUBJECT = re.compile(
    r"采购(?:订)?单|询价|报价单|订单确认|验收|样件|供货|对账单|货款|对公回单|"
    r"\bpurchase order\b|\bquotation\b|\bcommercial invoice\b|\bpro forma invoice\b",
    re.IGNORECASE,
)
MEDIA = {"image": "图片", "audio": "语音", "video": "视频", "media": "视频", "file": "文件"}


def call_lark(settings, *args):
    try:
        ssh = ssh_command(settings)
        executable = remote_path(settings["lark_cli"])
    except (KeyError, TypeError, ValueError):
        raise ReadError("feishu_config_unavailable") from None
    command = ("LARKSUITE_CLI_NO_UPDATE_NOTIFIER=1 LARKSUITE_CLI_NO_SKILLS_NOTIFIER=1 "
               f"{executable} {shlex.join(args)}")
    try:
        process = subprocess.run([*ssh, command], capture_output=True,
                                 timeout=18, check=False)
    except subprocess.TimeoutExpired:
        raise ReadError("feishu_request_timeout") from None
    except OSError:
        raise ReadError("feishu_transport_unavailable") from None
    if process.returncode:
        if process.returncode == 255:
            raise ReadError("feishu_ssh_unavailable")
        try:
            error = json.loads(process.stderr).get("error", {})
        except (ValueError, AttributeError, RecursionError):
            error = {}
        if isinstance(error, dict) and error.get("type") == "authorization":
            raise ReadError("feishu_permission_denied")
        if isinstance(error, dict) and error.get("type") == "authentication":
            raise ReadError("feishu_login_unverified")
        raise ReadError("feishu_request_failed")
    try:
        result = json.loads(process.stdout)
    except (ValueError, RecursionError):
        raise ReadError("feishu_invalid_response") from None
    if not isinstance(result, dict) or result.get("ok") is False:
        raise ReadError("feishu_invalid_response")
    return result


def user_id(call, expected_user_name):
    if not isinstance(expected_user_name, str) or not expected_user_name.strip():
        raise ReadError("feishu_config_unavailable")
    status = call("auth", "status", "--json", "--verify")
    identities = status.get("identities")
    user = identities.get("user") if isinstance(identities, dict) else None
    if not isinstance(user, dict):
        raise ReadError("feishu_login_unverified")
    identifier = user.get("openId")
    if (status.get("verified") is not True or user.get("userName") != expected_user_name or
            not isinstance(identifier, str) or not re.fullmatch(r"ou_[a-zA-Z0-9]{20,64}", identifier)):
        raise ReadError("feishu_login_unverified")
    return identifier


def mailbox(call):
    result = call("mail", "user_mailboxes", "profile", "--params",
                  '{"user_mailbox_id":"me"}', "--as", "user", "--format", "json")
    data = result.get("data")
    value = data.get("primary_email_address") if isinstance(data, dict) else None
    if result.get("identity") != "user" or not isinstance(value, str) or not re.fullmatch(r"[^@\s]+@[^@\s]+", value):
        raise ReadError("mailbox_identity_unverified")
    return value.lower()


def iso_time(value):
    return value.astimezone(SHANGHAI).isoformat(timespec="seconds")


def timestamp(value):
    if type(value) is int or (isinstance(value, str) and value.isdecimal()):
        seconds = int(value)
        return datetime.fromtimestamp(seconds / 1000 if seconds >= 100_000_000_000 else seconds,
                                      tz=SHANGHAI)
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        result = parsedate_to_datetime(value)
    if result.tzinfo is None:
        raise ValueError("timezone missing")
    return result.astimezone(SHANGHAI)


def review_scope(snapshot):
    return sorted({chat for item in snapshot.get("case_updates", [])
                   for chat in CHAT_ID.findall(item.get("source_link", ""))})


def signature(values):
    return hashlib.sha256(json.dumps(values).encode("utf-8")).hexdigest()


def digest_id(identifier):
    return hashlib.sha256(identifier.encode("utf-8")).hexdigest()


def feishu_row(mode, message, recent, cutoff, chat_scope, identity):
    identifier = message.get("message_id")
    if not isinstance(identifier, str) or not identifier or len(identifier) > 1024:
        raise ValueError("missing message identifier")
    previous = recent.get(digest_id(identifier))
    if mode == "im":
        chat = message.get("chat_id")
        if not isinstance(chat, str) or not CHAT_ID.fullmatch(chat):
            raise ValueError("missing chat identifier")
        when = timestamp(message.get("create_time"))
        content, kind = message.get("content"), message.get("msg_type")
        deleted, edited = message.get("deleted", False), message.get("updated", False)
        fingerprint = signature([content, kind, deleted, edited])
        if previous == fingerprint:
            return None, when
        if when < cutoff and not deleted and not edited and previous is None:
            return None, when
        if chat not in chat_scope:
            return {"source": "feishu_im", "account": identity, "chat_id": chat, "id": identifier,
                    "ts": iso_time(when), "text": "[销售归属待核]", "scope_unconfirmed": True,
                    "revision_fingerprint": fingerprint}, when
        if deleted:
            body = "[消息已撤回]"
        elif kind in MEDIA:
            body = f"[{MEDIA[kind]}]"
        elif isinstance(content, str) and content.strip():
            body = content
        else:
            body = "[消息正文待核]"
    else:
        when = timestamp(message.get("date"))
        chat = message.get("thread_id") or identifier
        body = message.get("subject") or ""
        if (previous is not None or when < cutoff or not isinstance(body, str) or
                not BUSINESS_SUBJECT.search(body)):
            return None, when
    if len(body) > 200_000:
        raise ValueError("message too large")
    row = {"source": "feishu_im" if mode == "im" else "email",
           "account": identity, "chat_id": chat, "id": identifier, "ts": iso_time(when), "text": body}
    if mode == "mail":
        row["summary_only"] = True
    else:
        row["revision_fingerprint"] = fingerprint
    return row, when


def feishu_page(call, mode, start, end, size, token):
    if mode == "im":
        command = ["im", "+messages-search", "--start", start, "--end", end,
                   "--page-size", str(size), "--no-reactions"]
    else:
        filters = json.dumps({"time_range": {"start_time": start, "end_time": end}}, separators=(",", ":"))
        command = ["mail", "+triage", "--mailbox", "me", "--filter", filters, "--max", str(size)]
    if token:
        command.extend(("--page-token", token))
    response = call(*command, "--as", "user", "--format", "json")
    if response.get("identity", "user" if mode == "mail" else "") != "user":
        raise ReadError("feishu_login_unverified")
    data = response.get("data", response)
    if (not isinstance(data, dict) or not isinstance(data.get("messages"), list) or
            type(data.get("has_more")) is not bool or len(data["messages"]) > size):
        raise ReadError("feishu_invalid_response")
    return data


def fetch_feishu(mode, snapshot_path, size, max_pages, call, expected_user_name, end=None):
    with snapshot_path.open(encoding="utf-8") as stream:
        snapshot = json.load(stream)
    if snapshot.get("version") != 1 or snapshot.get("source") != mode:
        raise ValueError("invalid Feishu snapshot")
    cutoff = timestamp(snapshot["checked_through"])
    end = end or datetime.now(SHANGHAI)
    start = cutoff - timedelta(minutes=10)
    chats = review_scope(snapshot) if mode == "im" else []
    recent = {item["k"]: item["v"] for item in snapshot.get("recent", [])}
    stats = {"status": "pagination_incomplete", "requested_from": iso_time(start),
             "requested_through": iso_time(end), "cursor_at": iso_time(cutoff),
             "fetched_from": None, "fetched_through": None, "pages": 0, "fetched": 0, "new": 0,
             "sales_reference_chats": len(chats) if mode == "im" else None,
             "scope": "cross_chat_increment" if mode == "im" else "primary_mailbox_subjects_only",
             "body_scope": "known_sales_only" if mode == "im" else "not_read",
             "unassigned": 0, "no_output": 0,
             "unmatched_subjects": 0 if mode == "mail" else None}
    if end < cutoff:
        stats["status"] = "feishu_clock_before_cursor"
        return stats, []
    rows, times, tokens = {}, [], set()
    try:
        identity = user_id(call, expected_user_name)
        primary_email = mailbox(call) if mode == "mail" else None
    except ReadError as error:
        stats["status"] = str(error)
        return stats, []
    try:
        token = None
        for _ in range(max_pages):
            page = feishu_page(call, mode, iso_time(start), iso_time(end), size, token)
            stats["pages"] += 1
            for record in page["messages"]:
                row, when = feishu_row(mode, record, recent, cutoff, chats, primary_email or identity)
                if not start <= when <= end:
                    raise ReadError("feishu_message_outside_window")
                times.append(when)
                if row:
                    rows[row["id"]] = row
                else:
                    stats["no_output"] += 1
                    if mode == "mail" and when >= cutoff:
                        subject = record.get("subject")
                        if not isinstance(subject, str) or not BUSINESS_SUBJECT.search(subject):
                            stats["unmatched_subjects"] += 1
            if not page["has_more"]:
                stats["status"] = "covered_scope"
                break
            token = page.get("page_token")
            if not isinstance(token, str) or not token or len(token) > 8192 or token in tokens:
                raise ReadError("feishu_pagination_unverified")
            tokens.add(token)
    except ReadError as error:
        stats["status"] = str(error)
    except (ValueError, OverflowError, OSError, TypeError, AttributeError):
        stats["status"] = "feishu_invalid_message"
    try:
        if user_id(call, expected_user_name) != identity or (mode == "mail" and mailbox(call) != primary_email):
            raise ReadError("feishu_account_changed")
    except ReadError as error:
        stats["status"] = f"recheck_{error}"
        rows.clear()
    if times:
        stats.update(fetched_from=iso_time(min(times)), fetched_through=iso_time(max(times)), fetched=len(times))
    stats["new"] = len(rows)
    stats["unassigned"] = sum(row.get("scope_unconfirmed") is True for row in rows.values())
    return stats, list(rows.values())
