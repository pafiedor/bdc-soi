#!/bin/sh
# Checks, before anything is pushed, that what a push would publish holds nothing that should stay private.
#
# It reads the files as committed at HEAD, the message of every commit on the branch, and the author and
# committer addresses. Changes that are not committed yet are checked as well, so that it can be run before a
# commit. It looks for personal addresses, local paths, out-of-scope terms, a browser User-Agent or a default
# for SEC_USER_AGENT, and for files that are not meant to be published: data, binary files, build artefacts,
# links and large files. It does not look for the names of people: no pattern tells a name from other words.
#
# It can be called from any directory of the repository and needs the whole history (in GitHub Actions:
# fetch-depth: 0). It exits non-zero and lists what it found if a check fails. Only this script, which holds
# the patterns, is left out of the searches.
set -u
top=$(git rev-parse --show-toplevel 2>/dev/null) || { echo "AUDIT: not in a git repository"; exit 1; }
cd "$top" || exit 1
git rev-parse -q --verify 'HEAD^{commit}' >/dev/null || { echo "AUDIT: no commit to check; commit first"; exit 1; }

fail=0
SELF=':(exclude)tools/audit_public.sh'
EMPTY_TREE=$(git hash-object -t tree /dev/null)
dirty=0
git diff --quiet HEAD -- || dirty=1          # tracked files that differ from HEAD, staged or not

report() {
    echo "AUDIT: $1"
    [ -n "$2" ] && printf '%s\n' "$2" | head -20
    fail=1
}

# ---- large files, first: they fail the audit by themselves, and their contents are not searched, because a
# regex library can need time that grows with the square of the length of a line (glibc on a line of 1 MB)

large=$( { git -c core.quotePath=false ls-tree -r -l HEAD \
              | awk -F'\t' '{ n = split($1, a, " "); if (a[n] + 0 > 1048576) print $2 }'
          [ "$dirty" -eq 1 ] && git -c core.quotePath=false ls-files | while IFS= read -r f; do
              [ -f "$f" ] && [ "$(wc -c < "$f")" -gt 1048576 ] && echo "$f"
          done; } | sort -u)
[ -n "$large" ] && report "file over 1 MB, contents not searched" "$large"
NOT_LARGE=$(printf '%s' "$large" | sed 's/^/:(exclude,literal)/')     # one pathspec a line

# ---- the patterns (extended regular expressions)

# Neither address pattern starts with a repeated class: one character before the @ finds the same lines, and
# "[...]+@" would be tried again from every character of a long unbroken run.
# an address; a host without a dot counts, but not the version of a GitHub action (actions/checkout@v4)
EMAIL='[A-Za-z0-9._%+-]@(([A-Za-uw-z0-9]|v[A-Za-z-])[A-Za-z0-9.-]*|[A-Za-z0-9-]+\.[A-Za-z][A-Za-z0-9-]*)'
# an address spelled out: name at host dot org
SPELLED='[A-Za-z0-9._-] *(\(at\)|\[at\]| at ) *[A-Za-z0-9-]+ *(\(dot\)|\[dot\]| dot ) *[A-Za-z]+'
LOCAL_PATH='(^|[^A-Za-z0-9_.])~/|/Users/|/home/|/sessions/|/Volumes/|/private/|/root/|/mnt/|/tmp/|/var/folders/'
LOCAL_PATH="$LOCAL_PATH"'|[A-Za-z]:[\\/]Users|(^|[^A-Za-z0-9])tmv([^A-Za-z0-9]|$)'
TERMS='borrower[-_ ]?(id|match)|facility[-_ ]?id|track[-_ ]?id|dispersion|peer[-_ ]?dev|incremental[-_ ]?test'
TERMS="$TERMS"'|PREREG|lead[-_ ]?lag|non[-_ ]?accrual|html[-_ ]?maturity|same[-_ ]?loan|multidim'
BROWSER='mozilla|applewebkit|chrome/[0-9]|safari/[0-9]'
UA_DEFAULT="(get|getenv|setdefault)\\( *[\"']SEC_USER_AGENT[\"'] *, *[\"'][^\"']"
# the working name of the private scripts
LABEL='(^|[^A-Za-z0-9_])REF([^A-Za-z0-9_]|$)'

# ---- the contents of the files

# search LABEL GIT-GREP-OPTIONS: the files at HEAD and, if they differ, the files as they are now.
# -a: a file that git takes for binary is searched all the same.
# The names of the large files are split at line ends only and are not expanded as patterns.
search() {
    label=$1; shift
    set -f; IFS='
'
    hits=$(git -c core.quotePath=false grep -n -a "$@" HEAD -- . "$SELF" $NOT_LARGE)
    case $? in
        0) report "$label" "$hits" ;;
        1) ;;
        *) report "$label: the search itself failed" "" ;;
    esac
    [ "$dirty" -eq 1 ] || return 0
    hits=$(git -c core.quotePath=false grep -n -a "$@" -- . "$SELF" $NOT_LARGE)
    case $? in
        0) report "$label, not committed" "$hits" ;;
        1) ;;
        *) report "$label, not committed: the search itself failed" "" ;;
    esac
}

search "email address" -E -e "$EMAIL"
search "email address, spelled out" -i -E -e "$SPELLED"
search "local path" -E -e "$LOCAL_PATH"
search "out-of-scope term" -i -E -e "$TERMS"
search "browser User-Agent" -i -E -e "$BROWSER"
search "default for SEC_USER_AGENT" -E -e "$UA_DEFAULT"

# ---- the files themselves: at HEAD, and in the index if it differs

names=$( { git -c core.quotePath=false ls-tree -r --name-only HEAD; git -c core.quotePath=false ls-files; } | sort -u)

# names LABEL GREP-OPTIONS: the tracked paths that match
names() {
    label=$1; shift
    hits=$(printf '%s\n' "$names" | grep "$@")
    [ -n "$hits" ] && report "$label" "$hits"
}

names "out-of-scope term in a file name" -i -E -e "$TERMS"
names "build artefact" -E -e '(^|/)(__pycache__|build|dist|\.pytest_cache|\.ruff_cache|[^/]*\.egg-info)/|\.py[cod]$|(^|/)\.DS_Store$'

# Published: code, text and configuration, and tables in two places only. Anything else has to be added here.
hits=$(printf '%s\n' "$names" \
    | grep -v -E -e '\.(py|md|toml|yml|sh)$' -e '(^|/)LICENSE$' -e '(^|/)\.gitignore$' \
    | grep -v -E -e '^(manifest|src/bdc_soi/data)/[^/]*\.csv$')
[ -n "$hits" ] && report "file of a kind that is not published" "$hits"

hits=$( { git -c core.quotePath=false ls-tree -r HEAD; git -c core.quotePath=false ls-files -s; } \
    | grep '^120000' | cut -f2 | sort -u)
[ -n "$hits" ] && report "symbolic link" "$hits"

# --numstat shows "-" for the line counts of a file that git takes for binary
hits=$( { git -c core.quotePath=false diff --numstat "$EMPTY_TREE" HEAD
          [ "$dirty" -eq 1 ] && git -c core.quotePath=false diff --numstat "$EMPTY_TREE"; } \
    | grep '^-' | cut -f3 | sort -u)
[ -n "$hits" ] && report "binary file" "$hits"

# ---- the history: every commit message, and who wrote and committed

if [ "$(git rev-parse --is-shallow-repository 2>/dev/null)" = true ]; then
    report "shallow clone: the history is not all here (in GitHub Actions, check out with fetch-depth: 0)" ""
fi

# messages LABEL GIT-LOG-OPTIONS: the commits whose message matches
messages() {
    label=$1; shift
    hits=$(git log HEAD --format='%h %s' "$@")
    [ -n "$hits" ] && report "$label in a commit message" "$hits"
}

messages "email address" -E --grep="$EMAIL"
messages "email address, spelled out" -i -E --grep="$SPELLED"
messages "local path" -E --grep="$LOCAL_PATH"
messages "out-of-scope term" -i -E --grep="$TERMS"
messages "label of the private scripts" -E --grep="$LABEL"

# the addresses are not printed: the output of this script is read by others too
hits=$(git log HEAD --format='%h author %ae%n%h committer %ce' \
    | grep -v -E ' ([^ @]+@users\.noreply\.github\.com|noreply@github\.com)$' | cut -d' ' -f1,2 | sort -u)
[ -n "$hits" ] && report "author or committer address that is not a GitHub noreply address" "$hits"

if [ "$fail" -eq 0 ]; then
    also=""
    [ "$dirty" -eq 1 ] && also=", and the changes not committed"
    echo "audit: clean ($(printf '%s\n' "$names" | wc -l | tr -d ' ') tracked files, $(git rev-list --count HEAD) commits$also)"
fi
exit "$fail"
