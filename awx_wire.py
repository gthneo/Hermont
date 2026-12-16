"""Bounded GET bridge, also sent over SSH without installing files."""

import http.client
import json
import os
import re
import sys

TIMEOUT = 6
MAX_BODY = 12 * 1024 * 1024
TARGET = r"[A-Za-z0-9_.-]{1,128}(?:%40(?:chatroom|openim))?"
PATH = re.compile(
    rf"/api/(?:status|(?:group|chats)/{TARGET}|messages/{TARGET}\?limit=[1-9][0-9]?&offset=[0-9]{{1,4}})"
)


def get_json(host, port, token, path):
    if not PATH.fullmatch(path):
        return 0, {"bridge_error": "route_rejected"}
    connection = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
    try:
        connection.request("GET", path, headers={"Authorization": "Bearer " + token})
        response = connection.getresponse()
        if response.status not in (200, 409):
            return response.status, None
        payload = response.read(MAX_BODY + 1)
        if len(payload) > MAX_BODY:
            return 0, {"bridge_error": "response_too_large"}
        return response.status, json.loads(payload)
    except TimeoutError:
        return 0, {"bridge_error": "request_timeout"}
    except (ValueError, RecursionError):
        return 0, {"bridge_error": "invalid_response"}
    except (OSError, http.client.HTTPException):
        return 0, {"bridge_error": "transport_unavailable"}
    finally:
        connection.close()


def bridge():
    # The bearer comes from a remote pipe, never from argv or SSH data.
    with os.fdopen(3, encoding="utf-8") as auth:
        token = auth.read(4097).strip()
    port = int(sys.argv[1])
    if not token or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):
        return 3
    if not 1 <= port <= 65535:
        return 3
    for line in sys.stdin:
        status, payload = get_json("127.0.0.1", port, token, line.rstrip("\n"))
        print(json.dumps([status, payload], ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(bridge())
