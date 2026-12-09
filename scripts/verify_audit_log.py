#!/usr/bin/env python3
"""Verify audit log integrity by checking cryptographic hash chains.

Usage:
    python verify_audit_log.py ~/.patchpal/repos/<repo-name>/audit.log

This is a command-line wrapper around patchpal.tools.audit.verify_audit_log(),
so it checks logs exactly the way PatchPal does: it reads the rotated backups
(audit.log.3 to audit.log.1) as well as audit.log, verifies each session's
SHA-256 hash chain, and checks that each chain ends with SESSION_END.

Exit codes:
    0  every session is ok
    1  log file not found
    2  at least one session is broken (an entry was edited or removed)
    3  no hash-chained entries found
    4  no broken sessions, but at least one is incomplete (no SESSION_END)
"""

import argparse
import os
import sys
from pathlib import Path

# Importing patchpal.tools sets up the audit log handler for the current
# repository. Turn audit logging off so verifying a log never writes to one.
os.environ["PATCHPAL_AUDIT_LOG"] = "false"

from patchpal.tools.audit import verify_audit_log  # noqa: E402


def main():
    parser = argparse.ArgumentParser(
        description="Verify audit log integrity by checking cryptographic hash chains"
    )
    parser.add_argument(
        "log_file",
        type=Path,
        help="Path to audit.log file (e.g., ~/.patchpal/repos/<repo-name>/audit.log)",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="List every session, not just problems"
    )
    args = parser.parse_args()

    log_file = args.log_file.expanduser()
    if not log_file.exists():
        print(f"Error: Log file not found: {log_file}")
        return 1

    print(f"Verifying audit log: {log_file}")
    print("=" * 70)

    results = verify_audit_log(log_file)
    if not results:
        print("No hash-chained entries found.")
        return 3

    counts = {"ok": 0, "incomplete": 0, "broken": 0}
    for result in results:
        counts[result["status"]] += 1

    print(f"Sessions checked:  {len(results)}")
    print(f"✅ ok:             {counts['ok']}")
    print(f"⚠️  incomplete:     {counts['incomplete']}")
    print(f"❌ broken:         {counts['broken']}")

    labels = {"ok": "✅ OK", "incomplete": "⚠️  INCOMPLETE", "broken": "❌ BROKEN"}
    shown = [r for r in results if args.verbose or r["status"] != "ok"]
    if shown:
        print("\nSessions:")
        for result in shown:
            line = f"  {result['session_id']}: {result['entries']} entries - {labels[result['status']]}"
            if result.get("error"):
                line += f" ({result['error']})"
            print(line)

    print()
    if counts["broken"]:
        print("🚨 WARNING: Log tampering detected! At least one hash chain is broken.")
        print("   An entry was edited or removed, or log rotation deleted the start of a session.")
        return 2
    if counts["incomplete"]:
        print("⚠️  Some sessions don't end with SESSION_END. Entries may have been removed")
        print("   from the end, the process was killed, or the session is still running.")
        return 4
    print("✅ All hash chains are valid - no tampering detected.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
