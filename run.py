#!/usr/bin/env python3
"""Local sales message triage CLI. Requires Python 3.11 or later."""

import argparse
import fcntl
import json
import os
from contextlib import contextmanager, nullcontext
from pathlib import Path
import subprocess
import sys
import tempfile

from magpie import DEFAULT_MODEL, MAX_CALLS, MODELS, SCAN_MODELS, Magpie
from patrol import patrol_gaps, read_coverage
from triage import read_messages, scan

HERE = Path(__file__).resolve().parent
STATE_VERSION = 1


def empty_state():
    return {"sales_message_triage_state": STATE_VERSION, "seen": {}, "events": {}}


def load_state(path):
    if path is None:
        return empty_state()
    try:
        with path.open(encoding="utf-8") as stream:
            state = json.load(stream)
    except FileNotFoundError:
        return empty_state()
    if (not isinstance(state, dict) or state.get("sales_message_triage_state") != STATE_VERSION or
            not isinstance(state.get("seen"), dict) or not isinstance(state.get("events"), dict) or
            not all(isinstance(values, list) for values in state["seen"].values()) or
            not all(isinstance(event, dict) and all(isinstance(links, list) for links in event.values())
                    for event in state["events"].values())):
        raise ValueError("invalid or foreign triage state")
    return state


@contextmanager
def state_lock(path):
    if path.is_symlink():
        raise ValueError("state symlinks are not supported for commit")
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save_state(path, state):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".triage-",
                                     encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(state, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def emit(output):
    print(json.dumps(output, ensure_ascii=False, indent=2), flush=True)


def scan_command(args):
    if args.commit_state and not args.state:
        raise ValueError("--commit-state requires --state")
    if bool(args.patrol_dir) != bool(args.patrol_accounts):
        raise ValueError("--patrol-dir and --patrol-accounts must be supplied together")
    if args.state and args.state.resolve() in {
            path.resolve() for path in (args.input, args.coverage) if path}:
        raise ValueError("state must be distinct from input and coverage")
    messages = list(read_messages(args.input))
    gaps = patrol_gaps(args.patrol_dir, args.patrol_accounts) if args.patrol_dir else {}
    if args.coverage:
        gaps.update(read_coverage(args.coverage))

    model = Magpie(args.model, args.max_model_calls)
    with state_lock(args.state) if args.commit_state else nullcontext():
        state = load_state(args.state)
        counts, items = scan(messages, state, gaps, None if args.no_magpie else model.suggest)
        emit({
            "mode": "commit_state" if args.commit_state else "preview",
            "counts": counts,
            "items": items,
            "gaps": [
                {"source": source, "account": account, "chat_id": chat_id, "status": status}
                for (source, account, chat_id), status in sorted(gaps.items())
            ],
            "model": {"calls": model.calls, "attempts": model.attempts},
        })
        if args.commit_state and counts["new_versions"]:
            save_state(args.state, state)
    return 0


def verify_command(_args):
    return subprocess.run([sys.executable, "-m", "unittest", "discover", "-v"], cwd=HERE).returncode


def bench_command(args):
    # Fixtures are built in. This path never accepts caller-provided customer content.
    from bench import benchmark

    result = benchmark(args.model, use_model=not args.no_magpie)
    emit(result)
    return int(not result["passed"])


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    scan_parser = sub.add_parser("scan", help="triage local JSONL, preview by default")
    scan_parser.add_argument("--input", type=Path, required=True, help="normalized JSONL")
    scan_parser.add_argument("--state", type=Path, help="independent triage incremental state")
    scan_parser.add_argument("--commit-state", action="store_true", help="save local dedup state")
    scan_parser.add_argument("--coverage", type=Path, help="JSON array of source gaps for this export")
    scan_parser.add_argument("--patrol-dir", type=Path, help="read existing patrol snapshots below this directory")
    scan_parser.add_argument("--patrol-accounts", nargs=4, metavar=("WECHAT1", "WECHAT2", "IM", "MAIL"))
    scan_parser.add_argument("--max-model-calls", type=int, choices=range(MAX_CALLS + 1), default=MAX_CALLS)
    scan_parser.set_defaults(handler=scan_command)

    verify_parser = sub.add_parser("verify", help="run offline regression tests")
    verify_parser.set_defaults(handler=verify_command)
    bench_parser = sub.add_parser("bench", help="benchmark built-in synthetic samples")
    bench_parser.set_defaults(handler=bench_command)
    for entry, models in ((scan_parser, SCAN_MODELS), (bench_parser, MODELS)):
        entry.add_argument("--model", choices=models, default=DEFAULT_MODEL)
        entry.add_argument("--no-magpie", action="store_true", help="make no model requests")
    return cli


def main():
    args = parser().parse_args()
    try:
        return args.handler(args)
    except BrokenPipeError:
        return 1
    except (ValueError, OSError, RecursionError) as error:
        detail = (str(error) if type(error) is ValueError else
                  type(error).__name__)
        print(f"triage: {detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
