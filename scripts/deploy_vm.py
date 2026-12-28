#!/usr/bin/env python3
"""
One-command deploy helper for the Zerodha Trading Agent OCI VM over Tailscale SSH.

Runs:
  1. ``sudo -u ubuntu /usr/local/bin/sync-zerodha-repo.sh`` (pulls latest branch & verifies deps)
  2. ``sudo systemctl restart zerodha-agent.service`` (unless ``--no-restart`` is set)
  3. Prints service status, deployed git commit, and recent startup log lines.

Usage:
  python scripts/deploy_vm.py
  python scripts/deploy_vm.py --dry-run
  python scripts/deploy_vm.py --logs 15
  python scripts/deploy_vm.py --host ubuntu@zerodha-agent --no-restart
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

DEFAULT_HOST = "ubuntu@zerodha-agent"
_HOST_RE = re.compile(r"^[A-Za-z0-9._@-]+$")


def build_remote_command(restart: bool = True, log_lines: int = 8) -> str:
    """Build the remote shell command executed on the OCI VM."""
    parts = [
        "sudo -u ubuntu /usr/local/bin/sync-zerodha-repo.sh | tail -n 5",
    ]
    if restart:
        parts.append("sudo systemctl restart zerodha-agent.service && sleep 4")
    parts.append(
        "echo 'STATUS:' && sudo systemctl is-active zerodha-agent.service"
        " && echo 'COMMIT:' && git -C /opt/zerodha-trading-agent log -n 1 --oneline"
    )
    if log_lines > 0:
        n = max(1, min(100, int(log_lines)))
        parts.append(f"echo 'LOGS:' && sudo journalctl -u zerodha-agent.service -n {n} --no-pager")
    return "; ".join(parts)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Pull latest code and restart zerodha-agent.service over Tailscale SSH."
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Tailscale SSH target (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--no-restart",
        action="store_true",
        help="Pull latest code only without restarting zerodha-agent.service.",
    )
    parser.add_argument(
        "--logs",
        type=int,
        default=8,
        help="Number of recent journalctl lines to print after deploy (0 to skip, default: 8).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the Tailscale SSH command without executing it.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not _HOST_RE.fullmatch(args.host):
        print(f"Error: invalid SSH host {args.host!r}", file=sys.stderr)
        return 1

    remote_cmd = build_remote_command(restart=not args.no_restart, log_lines=args.logs)
    cmd = ["tailscale", "ssh", args.host, remote_cmd]

    if args.dry_run:
        print("[dry-run]", " ".join(cmd))
        return 0

    print(f"Deploying to {args.host} ...")
    proc = subprocess.run(cmd, check=False)
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
