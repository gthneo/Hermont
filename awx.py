"""Authorized AWX transports and interpretation of their read-only responses."""

from ipaddress import IPv4Address
import json
from pathlib import Path
import select
import shlex
import subprocess
from urllib.parse import quote, urlsplit

from awx_wire import MAX_BODY, get_json
from site_config import absolute_path, remote_path, ssh_command

BRIDGE_ERRORS = {"request_timeout", "invalid_response", "response_too_large",
                 "route_rejected", "transport_unavailable"}


class ReadError(Exception):
    """A fixed gap code suitable for a redacted report."""


def primary_reader(settings):
    try:
        if not isinstance(settings["host"], str):
            raise ValueError
        host = str(IPv4Address(settings["host"]))
        port = settings["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError
        credential_file = absolute_path(settings["credential_file"])
        root = json.loads(credential_file.read_text(encoding="utf-8"))
        env = root["mcpServers"][settings["credential_server"]]["env"]
        url = urlsplit(env["AGENT_WECHAT_URL"])
        token = env["AGENT_WECHAT_TOKEN"]
        if (url.scheme != "http" or url.netloc != f"{host}:{port}" or
                url.path not in ("", "/") or url.query or url.fragment or
                not isinstance(token, str) or not 0 < len(token) <= 4096 or
                any(not 33 <= ord(c) <= 126 for c in token)):
            raise ReadError("primary_route_not_allowed")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise ReadError("primary_config_unavailable") from None
    return Reader(lambda path: get_json(host, port, token, path))


class EmployeeConnection:
    def __init__(self, settings):
        self.settings = settings

    def __enter__(self):
        bridge = Path(__file__).with_name("awx_wire.py").read_text(encoding="utf-8")
        try:
            ssh = ssh_command(self.settings, jump=True)
            common = remote_path(self.settings["common_sh"], home=True)
            python = remote_path(self.settings["python"])
            instance = self.settings["instance"]
            port = self.settings["default_port"]
            if (not isinstance(instance, str) or (instance and not instance.isprintable()) or
                    type(port) is not int or not 1 <= port <= 65535):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ReadError("employee_config_unavailable") from None
        # Load the existing instance remotely and pass the bearer on FD 3.
        setup = f"""set +x
source {common} >/dev/null || exit 3
inst="$(resolve_instance {shlex.quote(instance)})" || exit 3
load_env "$(instance_env_file "$inst")" >/dev/null || exit 3
exec 3< <(read_token "$inst" 2>/dev/null)
"""
        command = setup + f'exec {python} -c {shlex.quote(bridge)} "${{AGENT_PORT:-{port}}}"'
        try:
            self.process = subprocess.Popen(
                [*ssh, "bash -c " + shlex.quote(command)], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError:
            raise ReadError("employee_ssh_unavailable") from None
        return Reader(self.request)

    def request(self, path):
        try:
            self.process.stdin.write((path + "\n").encode())
            self.process.stdin.flush()
            ready, _, _ = select.select([self.process.stdout], [], [], 13)
            if not ready:
                self.process.kill()
                raise ReadError("employee_ssh_timeout")
            line = self.process.stdout.readline(MAX_BODY * 2 + 1024)
            if not line:
                raise ReadError("employee_ssh_or_config_unavailable")
            if not line.endswith(b"\n"):
                self.process.kill()
                raise ReadError("response_too_large")
            status, payload = json.loads(line)
        except OSError:
            raise ReadError("employee_ssh_or_config_unavailable") from None
        except (ValueError, TypeError, RecursionError):
            raise ReadError("invalid_response") from None
        if type(status) is not int:
            raise ReadError("invalid_response")
        return status, payload

    def __exit__(self, *_):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        finally:
            self.process.stdout.close()


class Reader:
    def __init__(self, request):
        self.request = request

    def read(self, path):
        status, payload = self.request(path)
        if status == 200:
            return payload
        if status == 409 and isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict) and error.get("code") == "read_unavailable":
                reason = error.get("reason")
                if reason in ("key_unavailable", "table_unavailable"):
                    raise ReadError(reason)
                raise ReadError("read_unavailable")
        if status == 0 and isinstance(payload, dict) and payload.get("bridge_error") in BRIDGE_ERRORS:
            raise ReadError(payload["bridge_error"])
        if status in (401, 403):
            raise ReadError("route_access_denied")
        if status == 404:
            raise ReadError("visibility_unavailable")
        raise ReadError("source_unavailable")

    def verify(self, expected):
        response = self.read("/api/status")
        login = response.get("loginState") if isinstance(response, dict) else None
        if not isinstance(login, dict) or login.get("status") != "logged_in":
            raise ReadError("not_logged_in")
        if login.get("loggedInUser") != expected:
            raise ReadError("account_mismatch")

    def visible(self, target, kind, account):
        path = quote(target, safe="")
        if kind == "group":
            result = self.read(f"/api/group/{path}")
            members = result.get("members") if isinstance(result, dict) else None
            if isinstance(members, list) and result.get("chat_id") == target and any(
                isinstance(member, dict) and member.get("wxid") == account for member in members
            ):
                return "roster_verified"
        result = self.read(f"/api/chats/{path}")
        if not isinstance(result, dict) or result.get("id") != target:
            raise ReadError("visibility_unavailable")
        if kind == "group" and result.get("isGroup") is not True:
            raise ReadError("visibility_unavailable")
        return "chat_visible_membership_unverified" if kind == "group" else "private_chat_visible"

    def messages(self, target, limit, offset):
        return self.read(f"/api/messages/{quote(target, safe='')}?limit={limit}&offset={offset}")
