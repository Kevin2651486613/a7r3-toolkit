#!/usr/bin/env python3
"""Client for the owner-authorized A7R3 service-terminal server."""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import a7r3_common as common


def resolve(session_arg: str | None) -> Path:
    if session_arg:
        return Path(session_arg).resolve()
    pointer = common.ROOT / "session" / "latest.txt"
    if not pointer.is_file():
        raise SystemExit("no session pointer; start a7r3_terminal_server.py first")
    return Path(pointer.read_text(encoding="utf-8").strip()).resolve()


def read_state(session: Path) -> dict:
    path = session / "state.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load_request(request_json: str | None = None, request_file: Path | None = None) -> dict:
    """Read one JSON object; utf-8-sig also accepts PowerShell UTF-8 BOM files."""
    if (request_json is None) == (request_file is None):
        raise ValueError("Choose exactly one of --request-json or --request-file")
    text = Path(request_file).read_text(encoding="utf-8-sig") if request_file is not None else request_json
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("Request must be a JSON object")
    return payload


def submit(session: Path, payload: dict, timeout: float = 45.0) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Request must be a JSON object")
    name = uuid.uuid4().hex + ".json"
    temp = session / "requests" / ("." + name + ".tmp")
    temp.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    temp.replace(session / "requests" / name)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = session / "responses" / name
        if response.is_file():
            return json.loads(response.read_text(encoding="utf-8"))
        state = read_state(session)
        if state.get("state") in ("closed", "failed"):
            detail = state.get("error") or state.get("close_reason") or ""
            return {"error": f"session ended ({state.get('state')}): {detail}"}
        time.sleep(0.15)
    return {"error": "timed out waiting for the camera"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-dir", help="session directory (default: session/latest.txt)")
    requests = parser.add_mutually_exclusive_group()
    requests.add_argument("--request-json", help="submit one structured action and exit")
    requests.add_argument("--request-file", type=Path, help="read one UTF-8 JSON request file")
    requests.add_argument("--cancel-backup", action="store_true", help="cancel active raw-backup at next chunk")
    parser.add_argument("--timeout", type=float, default=45.0)
    args = parser.parse_args()

    payload = None
    if args.request_json is not None or args.request_file is not None:
        try:
            payload = load_request(args.request_json, args.request_file)
        except (OSError, ValueError) as exc:
            parser.error("Invalid request: " + str(exc))

    session = resolve(args.session_dir)
    if args.cancel_backup:
        state = read_state(session)
        if state.get("action") != "raw-backup" or state.get("state") != "executing":
            raise SystemExit("No executing raw backup in this session")
        marker = session / "cancel-backup"
        with marker.open("x", encoding="utf-8") as stream:
            stream.write("cancel\n")
        print("Cancellation requested; wait for completed chunk boundary and cleanup.")
        return 0

    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        state = read_state(session)
        if state.get("state") == "ready":
            break
        if state.get("state") in ("closed", "failed"):
            raise SystemExit("session unavailable: " + json.dumps(state, ensure_ascii=False))
        time.sleep(0.5)
    else:
        raise SystemExit("session was not ready within 60 seconds")

    if payload is not None:
        result = submit(session, payload, timeout=args.timeout)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if "error" in result or "refused" in result:
            return 1
        return 0

    state = read_state(session)
    print("connected; mode: " + ("read-write" if state.get("write_mode") else "read-only"), flush=True)
    print("commands are single-line ASCII; 'exit' closes the session", flush=True)
    while True:
        try:
            line = input("a7r3:/ # ")
        except EOFError:
            line = "exit"
        except KeyboardInterrupt:
            print()
            submit(session, {"action": "close"})
            break
        line = line.strip()
        if not line:
            continue
        if line in ("exit", "quit"):
            submit(session, {"action": "close"})
            print("session closed")
            break
        response = submit(session, {"action": "shell", "command": line})
        if "refused" in response:
            print("[refused] " + str(response["refused"]))
            continue
        if "error" in response:
            print("[error] " + str(response["error"]))
            continue
        text = response.get("output", "")
        print(text, end="" if text.endswith("\n") else "\n")
        if response.get("exit_code"):
            print("[exit %s]" % response["exit_code"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
