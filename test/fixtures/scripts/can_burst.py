#!/usr/bin/env python3
# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""Send a tight burst of CAN frames through FrameService.

Used by TC_CAN_010_high_rate_burst. The default is the case's 1000 frames,
IDs 0x100..0x10F (``0x100 + i % 16``), 4-byte payload ``AABBCCDD``, sent as
fast as the gRPC round-trip allows.

The script reports what the gateway *accepted*. Counting what actually
reached the wire is the test's job (`candump vcan0 > burst.log`), because a
client cannot observe the driver from inside the send loop.

Usage:
    python3 test/fixtures/scripts/can_burst.py --iface vcan0 --count 1000
    python3 test/fixtures/scripts/can_burst.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO_ROOT / "boat-platform" / "sdk" / "python"))

from boat.frame_node import FrameNode  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", default=None,
                        help="gateway address (default: BOAT_HOST, then localhost:50051)")
    parser.add_argument("--iface", default="vcan0", help="CAN interface (default: vcan0)")
    parser.add_argument("--count", type=int, default=1000, help="number of frames (default: 1000)")
    parser.add_argument("--start-id", default="0x100",
                        help="first CAN ID, hex or decimal (default: 0x100)")
    parser.add_argument("--id-modulo", type=int, default=16,
                        help="ID cycles through start-id..start-id+modulo-1 (default: 16)")
    parser.add_argument("--data", default="AABBCCDD", help="payload hex (default: AABBCCDD)")
    parser.add_argument("--fd", action="store_true", help="send CAN FD frames")
    parser.add_argument("--interval-ms", type=float, default=0.0,
                        help="optional delay between frames (default: 0, tight loop)")
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        start_id = int(args.start_id, 0)
        data = bytes.fromhex(args.data)
    except ValueError as exc:
        sys.stderr.write(f"invalid --start-id/--data: {exc}\n")
        return 2
    if args.count <= 0:
        sys.stderr.write("--count must be positive\n")
        return 2
    if args.id_modulo <= 0:
        sys.stderr.write("--id-modulo must be positive\n")
        return 2
    max_len = 64 if args.fd else 8
    if not data or len(data) > max_len:
        sys.stderr.write(f"payload must be 1..{max_len} bytes for {'CAN FD' if args.fd else 'classic CAN'}\n")
        return 2

    node = FrameNode(args.address)
    accepted = 0
    first_error = None
    started = time.perf_counter()
    try:
        for index in range(args.count):
            can_id = start_id + (index % args.id_modulo)
            try:
                if node.send_can(args.iface, can_id, data, is_fd=args.fd):
                    accepted += 1
            except Exception as exc:  # gRPC failure or reconnect exhaustion
                first_error = f"{type(exc).__name__}: {exc}"
                break
            if args.interval_ms:
                time.sleep(args.interval_ms / 1000.0)
    finally:
        try:
            node.client.close()
        except Exception:
            pass

    elapsed = time.perf_counter() - started
    summary = {
        "iface": args.iface,
        "requested": args.count,
        "accepted": accepted,
        "not_accepted": args.count - accepted,
        "elapsed_s": round(elapsed, 3),
        "frames_per_s": round(accepted / elapsed, 1) if elapsed else None,
        "first_error": first_error,
    }
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"accepted {accepted}/{args.count} frames on {args.iface} in "
            f"{elapsed:.3f}s ({summary['frames_per_s']} frames/s)"
        )
        if first_error:
            print(f"first error: {first_error}", file=sys.stderr)
        print("count the wire with: candump vcan0 > /tmp/can_burst.log", file=sys.stderr)
    return 0 if accepted == args.count and first_error is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
