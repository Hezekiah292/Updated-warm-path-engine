#!/bin/sh
# Starts the wpe3 supervisor in the background, once per --out folder. Nothing installs this
# file: to have the supervisor start again by itself, put it where start-up commands go.
#
# The crontab line (crontab -e), with the same five values the run was started with:
#   @reboot MONID_API_KEY=<key> /home/user/wpe3/start_supervise.sh FILE N ISO DIR DIR
# FILE: the investors file; N: the budget; ISO: the bell with its time zone; DIR DIR: the
# --out folder, then the --calls folder. As a session start command, the same line without
# "@reboot ".
#
# Started this way nobody can answer a question: a run that was signed before carries on up to
# the final gate and stops there with no file; the same run command typed on a terminal then
# asks only the final gate and writes the file.
if [ "$#" -ne 5 ]; then
    echo "usage: MONID_API_KEY=<key> $0 INVESTORS_FILE BUDGET BELL_ISO OUT_DIR CALLS_DIR" >&2
    exit 2
fi
if [ -z "$MONID_API_KEY" ]; then
    echo "MONID_API_KEY is not set." >&2
    exit 2
fi
# every path is made absolute first: the engine starts in this file's folder, not in the caller's
absolute() {
    case "$1" in
        /*) printf '%s\n' "$1" ;;
        *) printf '%s\n' "$PWD/$1" ;;
    esac
}
INVESTORS=$(absolute "$1")
OUT=$(absolute "$4")
CALLS=$(absolute "$5")
mkdir -p "$OUT" || exit 1
cd "$(dirname "$0")" || exit 1
# flock -n: a second start for the same --out folder ends at once while the first one runs
nohup flock -n "$OUT/supervise.lock" python -m wpe3 supervise --investors "$INVESTORS" --budget "$2" \
    --bell "$3" --out "$OUT" --calls "$CALLS" >> "$OUT/supervise.log" 2>&1 < /dev/null &
