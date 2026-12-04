"""Forward BIRD solver requests to WorkBuddy desktop and Codex."""
import argparse
import json
from pathlib import Path, PurePosixPath
import time
from uuid import uuid4

from codex_exp_v2_bridge import complete as complete_codex, run


def complete_desktop(entry, spool):
    if entry["role"] == "solve":
        return complete_codex(entry)
    request = spool / "requests" / f"{entry['id']}.json"
    response = spool / "responses" / request.name
    started = time.monotonic()
    if not request.exists():
        temporary = request.with_suffix(f".{uuid4().hex}.tmp")
        temporary.write_text(json.dumps(entry, ensure_ascii=True), encoding="utf-8")
        temporary.replace(request)
    while not response.exists() and time.monotonic() - started < 1750:
        time.sleep(1)
    receipt = {"role": "hy_solve", "model": "hy4-flash"}
    if not response.exists():
        return {**receipt, "content": "", "seconds": time.monotonic() - started,
                "error": "Desktop trial timed out"}
    reply = json.loads(response.read_text(encoding="utf-8"))
    if reply["id"] != entry["id"] or reply["model"] != "hy4-flash" or reply["credits"] != 0:
        raise ValueError("Desktop receipt model, request or zero-credit check failed")
    return {**receipt, "content": reply["content"], "backend": "workbuddy-desktop",
            "credits": reply["credits"], "session": reply["session"],
            "seconds": time.monotonic() - started, "error": ""}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=PurePosixPath, required=True)
    parser.add_argument("--desktop-spool", type=Path, required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--identity", required=True)
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args()

    for name in ("requests", "responses"):
        (args.desktop_spool / name).mkdir(parents=True, exist_ok=True)
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           "-i", args.identity, "-p", str(args.port), args.host]

    def complete_request(entry):
        return complete_desktop(entry, args.desktop_spool)

    run(args.run_dir, ssh, args.workers, complete_request=complete_request, allowed_roles=("hy_solve", "solve"))


if __name__ == "__main__":
    main()
