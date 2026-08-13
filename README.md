# jlast

`last(1)` for hosts that no longer have `wtmp`.

systemd deprecated the utmp/wtmp APIs and later dropped support for them entirely.
Distributions followed: on current Debian, Fedora, Arch and openSUSE, `/var/log/wtmp`
is either absent or no longer written, and `last` prints nothing. The login history
is still there — it just lives in the journal now, as `systemd-logind` session
records. `jlast` reads those records and renders them the way `last` used to.

POSIX `sh` + `awk`. No `jq`, no Python, no packages to install on the host.

```
$ jlast -n 5
marek          321 pts/1      10.10.1.2        Thu Aug 13 08:37   still logged in
marek          320 ssh        10.10.1.2        Thu Aug 13 08:37   still logged in
marek          218                             Sun Aug 09 15:22 - 15:23  (00:00)
marek          195                             Sat Aug 08 23:39 - 01:01  (01:21)
marek          194 ssh        10.10.1.2        Sat Aug 08 23:39 - 01:01  (01:21)
```

## Install

```sh
sudo make install            # /usr/local/bin/jlast
# or just
sudo install -m755 jlast /usr/local/bin/jlast
```

Requirements: `systemd` (for `journalctl`; `loginctl` optional), `awk` (mawk, gawk
or busybox awk), `date` from coreutils or busybox. Reading other users' sessions
requires root or membership in `systemd-journal`.

## Usage

```
  -n N            show the N most recent entries
  -s SPEC         --since (e.g. "-7 days", "2026-08-01")
  -t SPEC         --until
  -b [ID]         limit to a boot (current by default; -b -1 = previous)
  -D DIR          offline: journal directory
  -f FILE         offline: a single .journal file
  -R              do not show the host column
  -S              skip sshd correlation (faster)
  -B              include system startup records
  -F              full timestamps
  -V              print version
  -h              this help
```

Positional arguments filter by user name, like `last(1)`.

```sh
jlast -n 20 root                  # last 20 root sessions
jlast -s "-7 days" -B             # a week back, with system startups
jlast -b -1 -R                    # previous boot, no host column
jlast -D /var/log/journal/$(cat /etc/machine-id) -n 50   # offline / forensics
```

Options are short because POSIX `getopts` does not handle long options and hand
rolling them buys nothing here.

## How it works

Sessions are selected by `MESSAGE_ID`, not by matching message text:

| MESSAGE_ID | constant |
|---|---|
| `8d45620c1a4348dbb17410da57c60c66` | `SD_MESSAGE_SESSION_START` |
| `3354939424b4456d9802ca8333ed424a` | `SD_MESSAGE_SESSION_STOP` |
| `b07a249cd024414a82dd00cd181378ff` | `SD_MESSAGE_STARTUP_FINISHED` (used for `-B`) |

These 128-bit IDs come from `sd-messages.h` and are treated by upstream as a
stable ABI. They are also indexed by journald, so matching on them is cheap.
Message *wording* is not a contract and has changed across releases — grepping
`_COMM=systemd-logind` for "New session" works until it doesn't.

Input is read as `journalctl -o export`, which emits `KEY=value` blocks separated
by a blank line. That maps directly onto awk paragraph mode (`RS=""; FS="\n"`),
so no JSON parsing and no `jq` dependency. The `START` record carries
`SESSION_ID`, `USER_ID` and `LEADER` as structured fields.

Three implementation details worth knowing if you plan to fork this:

- **`SESSION_ID` is recycled.** Both `c1`-style and numeric IDs restart after a
  reboot. Open sessions are keyed on `(_BOOT_ID, SESSION_ID)`; keying on the ID
  alone pairs a start from one boot with a stop from another and yields sessions
  that appear to last for days.
- **`RS=""` also applies to `getline` from a pipe.** Without resetting `RS` before
  reading `loginctl` output, multi-line output arrives as a single record.
- **mawk has no `strftime()`.** Debian's default `awk` is mawk, so dates are
  formatted by `date(1)` — cached, and only for rows that survive the `-n` cut.
  This also gets DST right for historical entries, which a hand-rolled epoch
  conversion with a fixed UTC offset would not.

Two separate `journalctl` invocations are used rather than `+` OR groups, because
`-b` and `--since` only attach to the first group when `+` is present.

## Limitations

**TTY and remote host are not in the journal record.** This is the real gap versus
`last`. The logind record has the session ID, the user and the leader PID —
nothing else. `jlast` recovers the source address by correlating
`Accepted <method> for <user> from <ip> port <n>` on `_PID == LEADER`, which works
because `pam_systemd` runs in the same sshd process that logged the line. It will
come up empty for `UsePAM no`, for sessions inside a PID namespace, and for
anything that is not SSH. For live sessions, `TTY` and `RemoteHost` are filled in
from `loginctl` instead.

Setting `LogLevel VERBOSE` in `sshd_config` closes most of this gap: sshd then
logs `Starting session: shell on pts/1 for user from 10.0.0.5 port 41234 id 3`
per channel, giving pty and host in one line for historical sessions too.

**Sessions often come in pairs.** One connection can produce two logind sessions
with consecutive IDs, only one of which matches an `Accepted` line. This is not a
bug in `jlast` — SSH connection multiplexing (`ControlMaster`, IDE remote
extensions) and sftp/scp subsystems open extra channels, each of which runs
`pam_open_session`, while `Accepted` is logged once per TCP connection. `last`
never showed these because utmp recorded one entry per pty, so channels without a
pty were invisible. The journal shows what actually happened, which is messier.
Use `loginctl show-session <id> -p Service -p Type -p Leader` to tell them apart.

**Journal retention is not wtmp retention.** If `/var/log/journal` does not exist,
storage is volatile and history dies at reboot. Check before relying on this:

```sh
journalctl --header | grep -i storage
journalctl --disk-usage
grep -E '^(Storage|SystemMaxUse|MaxRetentionSec)' /etc/systemd/journald.conf*
```

**Failed logins are out of scope.** There is no `lastb` equivalent here; use
`journalctl -u ssh -g 'Failed|Invalid'` or auditd.

## Alternatives

| | history before install | TTY / host | failed logins | dependencies |
|---|---|---|---|---|
| `jlast` | full journal | partial (correlated) | no | none |
| [`wtmpdb`](https://github.com/thkukuk/wtmpdb) | none | yes | via `lastb` equivalent | package + PAM |
| auditd | none | yes | yes | auditd |
| `last` (wtmp) | if still written | yes | `lastb` | disappearing |

`wtmpdb` is the proper successor to wtmp — SQLite backed, Y2038 clean, and
`wtmpdb last` is a genuine drop-in for the old command. If you can install a
package, install that. `jlast` is for the case where you cannot, or where you need
to reconstruct history that predates the decision — including offline analysis of
someone else's journal via `-D`.

For forensics, the journal has a real advantage: it is append-only and supports
Forward Secure Sealing (`journalctl --setup-keys`), whereas wtmp was routinely
laundered with `utmpdump | sed | utmpdump -r`.

## contrib/jlast.py

A Python variant (3.6+, stdlib only) with the same semantics plus `--json` output.
Useful where Python is already present and you want structured output to pipe
somewhere. The shell version is the reference implementation.

## Working on this from Windows

The repository ships a `.gitattributes` that pins everything to LF. Without it,
`core.autocrlf=true` rewrites the shebang to `#!/bin/sh\r` on checkout and the
script dies with `bad interpreter`. If you cloned before that file existed:

```powershell
git config --local core.autocrlf false
git rm --cached -r . ; git reset --hard
```

Git for Windows also does not track the executable bit. If you add a script from
there, set the mode explicitly so it stays runnable after a clone on Linux:

```powershell
git update-index --chmod=+x tests/bin/newstub
```

The test suite needs a POSIX shell; run it from WSL or Git Bash, not from
PowerShell directly.

## Tests

```sh
make check     # runs against stubbed journalctl/loginctl, no root needed
make lint      # shellcheck + sh -n
```

Tests cover sshd correlation, `SESSION_ID` recycling across boots, live session
detection, duration maths and the `RS`/`getline` regression. CI runs them on both
mawk and gawk, plus `dash -n` for POSIX conformance.

## License

MIT
