#!/bin/sh
# Checks, before anything is published, that the tracked files hold nothing that should stay private:
# no personal addresses, no local paths, no out-of-scope terms, no browser User-Agent, no data files,
# no large files. Run from the repository root. Exits non-zero and lists the offending lines if a check fails.
set -u
fail=0
tracked=$(git -c core.quotePath=false ls-files)
if [ -z "$tracked" ]; then echo "AUDIT: no tracked files (run from the repository root, after git add)"; exit 1; fi

report() { echo "AUDIT: $1"; echo "$2" | head -20; fail=1; }

# search LABEL GIT-GREP-ARGUMENTS: search the tracked text files, except this script and its test,
# which hold the patterns and the planted examples.
search() {
    label=$1; shift
    hits=$(git -c core.quotePath=false grep -nI "$@" ':(exclude)tools/audit_public.sh' ':(exclude)tests/test_audit.py')
    case $? in
        0) report "$label" "$hits" ;;
        1) ;;
        *) report "$label: the search itself failed" "" ;;
    esac
}

search "email address" -E '[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}' -- . \
    ':(exclude)pyproject.toml' ':(exclude)LICENSE' ':(exclude)*/LICENSE'
search "local path" -E '/Users/|/home/|/sessions/' -- .
search "out-of-scope term" -i -E \
    'borrower_id|facility_id|track_id|dispersion|peer_dev|incremental_test|PREREG|lead-lag|nonaccrual|html_maturity|same-loan' -- .
search "browser User-Agent" -F 'Mozilla' -- .

hits=$(echo "$tracked" | grep -iE '\.(parquet|xml|gz|json)$' | grep -v '^tests/')
[ -n "$hits" ] && report "data file tracked outside tests/" "$hits"

hits=$(echo "$tracked" | grep -iE '\.csv$' | grep -v -e '^manifest/' -e '^src/bdc_soi/data/' -e '^tests/')
[ -n "$hits" ] && report "data table tracked outside manifest/, the package data and tests/" "$hits"

hits=$(echo "$tracked" | while IFS= read -r f; do
    [ -f "$f" ] && [ "$(wc -c < "$f")" -gt 1048576 ] && echo "$f"
done)
[ -n "$hits" ] && report "file over 1 MB" "$hits"

[ "$fail" -eq 0 ] && echo "audit: clean ($(echo "$tracked" | wc -l | tr -d ' ') tracked files)"
exit "$fail"
