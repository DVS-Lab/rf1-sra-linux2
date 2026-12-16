"""Schedule RF1 MRIQC visits and accept live limits from the same local account."""

from __future__ import annotations

import argparse
from collections import deque
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import select
import socket
import stat
import subprocess
import sys
import tempfile
import time


CODE = Path(__file__).resolve().parent
# Short names fit the Unix socket path limit even for deeply nested checkouts.
PREFIX = f"rf1-mriqc-{os.getuid()}-{sha256(os.fsencode(CODE)).hexdigest()[:12]}-"
LOCAL = Path("/tmp")


def positive(value):
    if not re.fullmatch(r"[1-9][0-9]{0,62}", value):
        raise argparse.ArgumentTypeError("jobs must be a positive integer")
    return int(value)


@contextmanager
def control(dry_run):
    if dry_run:
        yield "preview", None
        return
    # A new 0700 directory for each invocation. No control files in the dataset.
    with tempfile.TemporaryDirectory(dir=LOCAL, prefix=PREFIX) as tmp:
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(Path(tmp) / "control"))
            server.listen()
            yield Path(tmp).name.removeprefix(PREFIX), server


def request(folder, message):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(str(folder / "control"))
        client.sendall(message.encode("ascii") + b"\n")
        with client.makefile("rb") as stream:
            line = stream.readline(1024)
        if not line:
            raise OSError("MRIQC batch closed the connection")
        return line.decode().strip()


def update(batch, limit):
    """Discover live batches. Never guess which of multiple batches to change."""
    live = {}
    for folder in sorted(LOCAL.glob(PREFIX + "*")):
        key = folder.name.removeprefix(PREFIX)
        if batch is not None and key != batch:
            continue
        try:
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                continue
            live[folder] = request(folder, "status")
        except (FileNotFoundError, ConnectionRefusedError):
            continue  # Batch finished or the scheduler was interrupted.
    if not live:
        raise ValueError("No matching live MRIQC batch for this user and checkout.")
    if limit is None:
        print(*live.values(), sep="\n")
    elif len(live) != 1:
        print(*live.values(), sep="\n", file=sys.stderr)
        raise ValueError("Multiple batches. Specify --batch ID. No limits changed.")
    else:
        print(request(next(iter(live)), str(limit)))


def visits(subjects):
    for sub in dict.fromkeys(s.strip() for s in subjects if s.strip()):
        if not re.fullmatch(r"[0-9]{5}", sub):
            raise ValueError("Expected five-digit subject IDs")
        for ses in ("01", "02"):
            if (CODE.parent / "bids" / f"sub-{sub}" / f"ses-{ses}").is_dir():
                yield sub, ses
            else:
                print(f"Skipping absent optional session ses-{ses} of sub-{sub}")


def run(limit, dry_run):
    queue = deque(visits(sys.stdin))
    if not queue:
        print("No eligible visits.")
        return 0
    running = {}
    passed = failed = 0
    start = time.monotonic()
    cmd = ["bash", str(CODE / "mriqc.sh")]
    if dry_run:
        cmd.append("--dry-run")

    with control(dry_run) as (key, server):

        def status():
            return (
                f"MRIQC batch {key} limit={limit} active={len(running)} "
                f"queued={len(queue)} passed={passed} failed={failed} "
                f"elapsed={int(time.monotonic() - start)}s"
            )

        print(status())
        if server:
            print(f"To resize this batch run bash code/run_mriqc.sh --set-jobs N --batch {key}")
        while queue or running:
            for p in list(running):
                if p.poll() is None:
                    continue
                sub, ses = running.pop(p)
                if p.returncode:
                    failed += 1
                    print(
                        f"MRIQC failed for sub-{sub} ses-{ses} (exit {p.returncode})",
                        file=sys.stderr,
                    )
                else:
                    passed += 1
            # This loop alone owns the queue. A smaller limit never signals a worker.
            while queue and len(running) < limit:
                sub, ses = queue.popleft()
                print(f"Launching MRIQC sub-{sub} ses-{ses}")
                try:
                    p = subprocess.Popen([*cmd, sub, ses], stdin=subprocess.DEVNULL)
                except OSError as exc:
                    print(f"Cannot launch MRIQC for sub-{sub} ses-{ses}: {exc}", file=sys.stderr)
                    failed += 1
                    continue
                running[p] = (sub, ses)
            if not running:
                break
            if server is None:
                time.sleep(0.1)
                continue
            if not select.select([server], [], [], 0.5)[0]:
                continue
            conn, _ = server.accept()
            with conn:
                conn.settimeout(1)
                try:
                    with conn.makefile("rb") as stream:
                        message = stream.readline(64)
                    if message != b"status\n":
                        if not re.fullmatch(rb"[1-9][0-9]*\n", message):
                            conn.sendall(b"Invalid limit. No changes.\n")
                            continue
                        previous, limit = limit, int(message)
                        print(f"MRIQC batch {key} limit changed from {previous} to {limit}")
                    conn.sendall((status() + "\n").encode())
                except OSError:
                    continue  # A disconnected control client must not abort the batch.
        print(status())
    return int(bool(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--jobs", type=positive)
    action.add_argument("--status", action="store_true")
    action.add_argument("--set-jobs", type=positive)
    parser.add_argument("--batch")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        if args.jobs is not None:
            if args.batch is not None:
                parser.error("--batch is for --status or --set-jobs only")
            return run(args.jobs, args.dry_run)
        if args.dry_run:
            parser.error("--dry-run is for new batches only")
        update(args.batch, args.set_jobs)
        return 0
    except (OSError, ValueError) as exc:
        print(f"MRIQC batch error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
