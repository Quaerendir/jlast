#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# jlast.py - Python variant of jlast, for hosts where Python is already present.
# Author: Quaerendir
#
# The POSIX sh version in the repo root is the reference implementation; this
# one exists because JSON parsing and start/stop pairing are simply nicer here.
# Selection is by MESSAGE_ID (sd-messages.h), a stable ABI, never by message text.
#
#   SD_MESSAGE_SESSION_START = 8d45620c1a4348dbb17410da57c60c66
#   SD_MESSAGE_SESSION_STOP  = 3354939424b4456d9802ca8333ed424a
#
# Structured fields on the START record: SESSION_ID, USER_ID, LEADER (pid).
# TTY/RemoteHost are NOT in the journal record, so the host is recovered by
# correlating "Accepted ... from <ip> port <n>" on _PID == LEADER.

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta

if sys.version_info < (3, 6):
    sys.exit("jlast: Python >= 3.6 required (got %s)" % sys.version.split()[0])


def _capture(cmd, check=True):
    """subprocess.run(capture_output=, text=) is 3.7+; spelled out by hand so
    this still runs on platform-python 3.6 (RHEL/CentOS 8)."""
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        check=check,
    )

SESSION_START = "8d45620c1a4348dbb17410da57c60c66"
SESSION_STOP = "3354939424b4456d9802ca8333ed424a"

ACCEPTED_RE = re.compile(
    r"Accepted (?P<method>\S+) for (?P<user>\S+) from (?P<host>\S+) port (?P<port>\d+)"
)

FIELDS = "MESSAGE_ID,SESSION_ID,USER_ID,LEADER,MESSAGE,_PID,_COMM,_BOOT_ID"


def one(v):
    """journalctl -o json may return a list (repeated field) or a list of ints
    (non-UTF8 payload). Take the first value."""
    if isinstance(v, list):
        if not v:
            return None
        v = v[0]
    if isinstance(v, int):
        return str(v)
    return v


def ts(entry):
    return datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1_000_000)


def journal(args, extra_matches, grep=None):
    cmd = ["journalctl", "-o", "json", "--no-pager", f"--output-fields={FIELDS}"]
    if args.directory:
        cmd += ["-D", args.directory]
    for f in args.file or []:
        cmd += ["--file", f]
    if args.since:
        cmd += ["--since", args.since]
    if args.until:
        cmd += ["--until", args.until]
    if args.boot is not None:
        cmd += ["-b", args.boot]
    if grep:
        cmd += ["-g", grep, "--case-sensitive=true"]
    cmd += extra_matches
    try:
        p = _capture(cmd)
    except FileNotFoundError:
        sys.exit("jlast: journalctl not found in PATH")
    except subprocess.CalledProcessError as e:
        sys.exit(f"jlast: journalctl failed: {e.stderr.strip()}")
    for line in p.stdout.splitlines():
        if line.strip():
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def active_sessions():
    """Sessions that are actually live right now, so 'still logged in' can be
    told apart from 'no logout' (crash, or a truncated journal)."""
    try:
        p = _capture(["loginctl", "list-sessions", "--no-legend"])
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None
    return {ln.split()[0] for ln in p.stdout.splitlines() if ln.strip()}


def session_props(sid):
    """For live sessions, fill in TTY/RemoteHost/Type/Class from logind."""
    try:
        p = _capture(
            ["loginctl", "show-session", sid,
             "-p", "TTY", "-p", "RemoteHost", "-p", "Type", "-p", "Class"]
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return {}
    out = {}
    for ln in p.stdout.splitlines():
        if "=" in ln:
            k, _, v = ln.partition("=")
            out[k] = v
    return out


def collect(args):
    sessions = {}
    order = []
    for e in journal(args, [f"MESSAGE_ID={SESSION_START}", f"MESSAGE_ID={SESSION_STOP}"]):
        mid = one(e.get("MESSAGE_ID"))
        sid = one(e.get("SESSION_ID"))
        if not sid:
            continue
        if mid == SESSION_START:
            # the same SESSION_ID comes back after a reboot (logind recycles
            # 'c1' and the numeric counter) -> key on (sid, boot, start)
            key = (sid, one(e.get("_BOOT_ID")), int(e["__REALTIME_TIMESTAMP"]))
            sessions[key] = {
                "sid": sid,
                "user": one(e.get("USER_ID")) or "?",
                "leader": one(e.get("LEADER")),
                "start": ts(e),
                "end": None,
                "boot": one(e.get("_BOOT_ID")),
                "host": "",
                "tty": "",
            }
            order.append(key)
        elif mid == SESSION_STOP:
            stop = ts(e)
            boot = one(e.get("_BOOT_ID"))
            for key in reversed(order):
                s = sessions[key]
                if s["sid"] == sid and s["boot"] == boot and s["end"] is None:
                    s["end"] = stop
                    break

    if not args.no_ssh:
        accepts = {}
        for e in journal(args, ["_COMM=sshd", "_COMM=sshd-session"], grep="^Accepted "):
            m = ACCEPTED_RE.search(one(e.get("MESSAGE")) or "")
            if not m:
                continue
            pid = one(e.get("_PID"))
            if pid:
                accepts.setdefault(pid, []).append((ts(e), m.groupdict()))
        for key in order:
            s = sessions[key]
            cands = accepts.get(s["leader"] or "", [])
            # closest Accepted <= session start; pam_systemd runs right after
            # auth in that same sshd/sshd-session process
            best = None
            for when, g in cands:
                if when <= s["start"] + timedelta(seconds=5):
                    if best is None or when > best[0]:
                        best = (when, g)
            if best:
                s["host"] = best[1]["host"]
                s["tty"] = "ssh"

    live = active_sessions()
    for key in order:
        s = sessions[key]
        if s["end"] is None and (live is None or s["sid"] in live):
            props = session_props(s["sid"])
            s["tty"] = props.get("TTY") or s["tty"] or props.get("Type", "")
            s["host"] = props.get("RemoteHost") or s["host"]
            s["live"] = live is not None and s["sid"] in live
        else:
            s["live"] = False

    return [sessions[k] for k in order]


def boots(args):
    try:
        # 'journalctl --list-boots -o json' landed in systemd v250; on older
        # releases (RHEL 8 ships v239) this falls into except and is skipped.
        p = _capture(["journalctl", "--list-boots", "-o", "json", "--no-pager"])
        data = json.loads(p.stdout)
    except Exception:
        print("jlast: --reboots requires systemd >= 250", file=sys.stderr)
        return []
    out = []
    for b in data:
        out.append({
            "sid": "-",
            "user": "reboot",
            "leader": None,
            "start": datetime.fromtimestamp(b["first_entry"] / 1_000_000),
            "end": datetime.fromtimestamp(b["last_entry"] / 1_000_000),
            "boot": b.get("boot_id", "")[:8],
            "host": "",
            "tty": "system",
            "live": False,
        })
    return out


def fmt_dur(td):
    secs = int(td.total_seconds())
    d, r = divmod(secs, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    return f"({d}+{h:02d}:{m:02d})" if d else f"({h:02d}:{m:02d})"


def main():
    ap = argparse.ArgumentParser(
        prog="jlast",
        description="login history from the systemd journal (hosts without wtmp)",
    )
    ap.add_argument("users", nargs="*", help="filter by user name")
    ap.add_argument("-n", "--lines", type=int, default=None,
                    help="show the N most recent entries")
    ap.add_argument("-s", "--since", help="same as journalctl --since")
    ap.add_argument("-u", "--until", help="same as journalctl --until")
    ap.add_argument("-b", "--boot", nargs="?", const="0", default=None,
                    help="limit to a boot (current by default, e.g. -b -1)")
    ap.add_argument("-D", "--directory", help="offline: journal directory")
    ap.add_argument("--file", action="append", help="offline: a single .journal file")
    ap.add_argument("-R", "--no-host", action="store_true", help="hide the host column")
    ap.add_argument("--no-ssh", action="store_true",
                    help="skip sshd log correlation (faster)")
    ap.add_argument("--reboots", action="store_true", help="include boot records")
    ap.add_argument("-F", "--fulltimes", action="store_true", help="full ISO timestamps")
    ap.add_argument("-j", "--json", action="store_true", help="JSON output")
    args = ap.parse_args()

    rows = collect(args)
    if args.reboots:
        rows += boots(args)
    rows.sort(key=lambda r: r["start"])
    if args.users:
        rows = [r for r in rows if r["user"] in args.users]
    rows.reverse()
    if args.lines:
        rows = rows[: args.lines]

    if args.json:
        print(json.dumps(
            [{**r, "start": r["start"].isoformat(),
              "end": r["end"].isoformat() if r["end"] else None} for r in rows],
            indent=2))
        return

    for r in rows:
        start = (r["start"].isoformat(timespec="seconds") if args.fulltimes
                 else r["start"].strftime("%a %b %d %H:%M"))
        if r["end"]:
            end = (r["end"].isoformat(timespec="seconds") if args.fulltimes
                   else r["end"].strftime("%H:%M"))
            tail = f"- {end}  {fmt_dur(r['end'] - r['start'])}"
        elif r["live"]:
            tail = "  still logged in"
        else:
            tail = "  no logout (crash/rotated)"
        host = "" if args.no_host else (r["host"] or "")
        print(f"{r['user']:<12.12} {r['sid']:>5.5} {r['tty']:<10.10} "
              f"{host:<16.16} {start} {tail}")

    if rows:
        print(f"\njournal begins: {rows[-1]['start']:%Y-%m-%d %H:%M:%S}", file=sys.stderr)


if __name__ == "__main__":
    main()
