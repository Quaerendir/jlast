#!/bin/sh
# Smoke tests for jlast. Runs against stubbed journalctl/loginctl in tests/bin,
# so no real journal (and no root) is needed.
set -u

# unset CDPATH rather than the "CDPATH= cd" prefix-assignment idiom: same
# effect (cd must not wander off if the caller exports CDPATH), but ShellCheck
# cannot tell that idiom apart from a typo'd assignment and raises SC1007.
here=$(unset CDPATH && cd -- "$(dirname -- "$0")" && pwd)
root=$(dirname "$here")
JLAST="${JLAST:-$root/jlast}"

export JLAST_FIXTURES="$here/fixtures"
export PATH="$here/bin:$PATH"
export TZ=UTC

fail=0
check() {
	name=$1; expected=$2; actual=$3
	if [ "$expected" = "$actual" ]; then
		printf 'ok   - %s\n' "$name"
	else
		printf 'FAIL - %s\n' "$name"
		printf '  expected: %s\n  actual:   %s\n' "$expected" "$actual"
		fail=$((fail + 1))
	fi
}

# 1. sshd correlation: session 42 (boot aaaa) must pick up 10.0.0.5 via LEADER=4711
out=$(sh "$JLAST" -S 2>/dev/null | wc -l | tr -d ' ')
check "rows without ssh correlation" "3" "$out"

out=$(sh "$JLAST" 2>/dev/null | grep -c '10.0.0.5' || true)
check "host recovered from Accepted line" "1" "$out"

# 2. SESSION_ID recycling across boots: id 42 appears in boot aaaa and boot bbbb
#    and must NOT be paired into one session
out=$(sh "$JLAST" 2>/dev/null | grep -c '^marek' || true)
check "recycled SESSION_ID kept separate" "1" "$out"

# 3. live session detection (stub reports 42 as live)
out=$(sh "$JLAST" 2>/dev/null | grep -c 'still logged in' || true)
check "live session marked" "1" "$out"

# 4. -n limit
out=$(sh "$JLAST" -n 2 2>/dev/null | wc -l | tr -d ' ')
check "-n limits rows" "2" "$out"

# 5. user filter
out=$(sh "$JLAST" root 2>/dev/null | awk '{print $1}')
check "positional user filter" "root" "$out"

# 6. -R hides host
out=$(sh "$JLAST" -R 2>/dev/null | grep -c '10.0.0.5' || true)
check "-R hides host column" "0" "$out"

# 7. -B injects startup records
out=$(sh "$JLAST" -B 2>/dev/null | grep -c 'reboot' || true)
check "-B shows startup record" "1" "$out"

# 8. duration maths (session 42: 1754035201 -> 1754042200 = 01:56)
out=$(sh "$JLAST" kos 2>/dev/null | grep -o '(01:56)' || true)
check "duration formatting" "(01:56)" "$out"

# 9. multi-line getline from pipe must not swallow RS (regression: RS="" leaked
#    into loginctl output and produced a two-line row)
out=$(sh "$JLAST" 2>/dev/null | awk 'NF && $1 !~ /^(marek|kos|root|reboot)$/ {n++} END{print n+0}')
check "no malformed continuation rows" "0" "$out"

if [ "$fail" -gt 0 ]; then
	printf '\n%d test(s) failed\n' "$fail"
	exit 1
fi
printf '\nall tests passed\n'
