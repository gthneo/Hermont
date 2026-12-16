"""Read local deployment settings and construct pinned SSH destinations."""

import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import tomllib


class SiteError(ValueError):
    """A site setting is missing or unsafe to use."""


SSH = ("ssh", "-F", "/dev/null", "-T", "-o", "StrictHostKeyChecking=yes",
       "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ForwardAgent=no")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
USER = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")


def site_path():
    return Path.home() / ".config" / "sales-message-triage" / "site.toml"


def load_site(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise SiteError("site_config_permissions")
            return tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError, UnicodeError, RecursionError):
        raise SiteError("site_config_unavailable") from None


def absolute_path(value):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise SiteError("site_config_invalid")
    return path.resolve()


def patrol_file(root, value):
    relative = Path(value)
    path = (root / relative).resolve()
    if relative.is_absolute() or ".." in relative.parts or path == root or not path.is_relative_to(root):
        raise SiteError("site_config_invalid")
    return path


def ssh_destination(host, user):
    if not isinstance(host, str) or not HOST.fullmatch(host):
        raise SiteError("site_config_invalid")
    if user is None:
        return host
    if not isinstance(user, str) or not USER.fullmatch(user):
        raise SiteError("site_config_invalid")
    return f"{user}@{host}"


def ssh_command(settings, *, jump=False):
    destination = ssh_destination(settings["host"], settings["user"])
    options = []
    if jump and "jump_host" in settings:
        relay = ssh_destination(settings["jump_host"], settings.get("jump_user"))
        proxy = shlex.join((*SSH, "-W", "%h:%p", "--", relay))
        options.extend(("-o", f"ProxyCommand={proxy}"))
    if jump:
        options.extend(("-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2"))
    return (*SSH, *options, "--", destination)


def remote_path(value, *, home=False):
    if (not isinstance(value, str) or not value.isprintable() or
            ".." in PurePosixPath(value).parts):
        raise SiteError("site_config_invalid")
    if home and value.startswith("~/") and len(value) > 2:
        return '"$HOME"/' + shlex.quote(value[2:])
    if value.startswith("/"):
        return shlex.quote(value)
    raise SiteError("site_config_invalid")
