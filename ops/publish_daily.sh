#!/bin/bash
# Daily journal publish (one post a day, in the random afternoon slot picked by ops/journal_gate.py):
#   pull -> push leftovers -> build the site "as of today" (the post dated today appears) -> green gate -> commit -> push -> live check -> IndexNow.
# The GitHub Pages deploy of the push is asynchronous: a live check that fails does NOT close the day. The tick that pushes records the real slug
# in a state file (MOSSGARDEN_LIVE_STATE, default <REPO>/.git/mossgarden-publish/live.state — inside the publish clone, so it does not depend on the
# cwd) as "pending-live" right after the push succeeds (before the wait). With no state, the next tick can recover today's publication from the
# journal commit that added its page. The first confirmation checks HTTP only; a still-404 right after the push is expected (the push is the deploy trigger)
# and is NOT dispatched from — the next tick, which sees the pending state, re-checks the live site and starts a FRESH deploy run
# (`gh workflow run deploy.yml --ref main` — a plain `gh run rerun` reuses the failed run's artifacts, e.g. "Multiple artifacts named
# github-pages", and keeps failing), up to MOSSGARDEN_LIVE_MAX_DISPATCH (default 2) per slot; past the cap it logs FAILED and leaves the slot open
# for a human. A pending tick runs right after the lock/clean checks (before any fetch/rebase/push/kit sync), skips the build and only re-checks live.
# Posts are written ahead as content/journal/<YYYY-MM-DD>-<slug>{,.en}.md; a post dated in the future is simply not built yet (scripts/build_site.py).
# The build publishes every post dated up to today, so every such post (KO and EN) must carry `copy_review: iris YYYY-MM-DD` (otherwise NO_COPY_REVIEW + nothing to publish).
# Needs: python3, git (non-interactive push access to origin), network for the live check / IndexNow.
#
# Safety rules (same as the sibling inkisle-rest ops)
#   - Runs only in a dedicated publish clone (MOSSGARDEN_PUBLISH_DIR, default ~/ipe-publish/mossgarden-rest; origin = the real origin) that is marked
#     `git config ipe.publishClone true` (ops/install_launchd.sh sets it), checked out on `main` with a clean tree; otherwise it does nothing and
#     exits 0 (see the log). The rollback uses reset --hard / clean, so never point it at a clone where feature branches / work in progress live.
#   - Local commits not yet on origin/main (a previous push failed) are pushed first.
#   - Publishing is all-or-nothing: if anything before the commit fails, the tree is reset to the commit it started from.
#   - One run at a time: .git/publish.lock (stale after its process is gone or 3 h).
#   - Only the paths a build creates are staged (never `git add -A` on the whole tree); no deletions are allowed.
#   - The private ipe_web_kit in vendor/ (gitignored) must match vendor/ipe_web_kit.lock; the run re-syncs from MOSSGARDEN_KIT_DIR
#     (default ~/Developer/ipe_web_kit) and fails loudly (KIT_MISMATCH) if it still does not match.
# journal_gate.py closes a slot only on "publish_daily: pushed <slug>" or "publish_daily: nothing to publish". A run whose Pages deploy is still
# down ends with "publish_daily: pending-live <slug>" (NOT a close — the next tick re-checks), with "publish_daily: deployed <slug>" once the 200
# arrives (close), or with a "publish_daily: FAILED — ..." line once the cap is hit (still open, for a human).
# Test hooks: MOSSGARDEN_CHECK_CMD (default "bash scripts/check.sh"), MOSSGARDEN_SKIP_NET=1 (no sleep / live check / IndexNow / notification),
#             MOSSGARDEN_KIT_CHECK_CMD, MOSSGARDEN_KIT_SYNC_CMD, MOSSGARDEN_TODAY (YYYY-MM-DD, default today in KST),
#             MOSSGARDEN_LIVE_CHECK_CMD (default "python3 scripts/check_sitemap.py --live"), MOSSGARDEN_LIVE_WAIT (default 120; tests set 0),
#             MOSSGARDEN_LIVE_STATE, MOSSGARDEN_LIVE_DISPATCH_CMD (default "gh workflow run deploy.yml --ref main"; set it empty to dispatch
#             nothing, or to any command to override — the gh-binary check then no longer applies), MOSSGARDEN_LIVE_MAX_DISPATCH, MOSSGARDEN_INDEXNOW_CMD.
set -euo pipefail
export TZ=Asia/Seoul
export GIT_TERMINAL_PROMPT=0     # under launchd nobody can type a password: fail instead of hanging
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S') KST] publish_daily: $*"; }
skip() { log "SKIP — $*"; exit 0; }

REPO="${MOSSGARDEN_PUBLISH_DIR:-$HOME/ipe-publish/mossgarden-rest}"
CHECK_CMD="${MOSSGARDEN_CHECK_CMD:-bash scripts/check.sh}"
KIT_DIR="${MOSSGARDEN_KIT_DIR:-$HOME/Developer/ipe_web_kit}"
KIT_CHECK_CMD="${MOSSGARDEN_KIT_CHECK_CMD:-python3 scripts/kit_lock.py check}"
KIT_SYNC_CMD="${MOSSGARDEN_KIT_SYNC_CMD:-python3 scripts/kit_lock.py sync --kit \"$KIT_DIR\"}"
TODAY="${MOSSGARDEN_TODAY:-$(date '+%Y-%m-%d')}"
# The state lives in the publish clone's .git, so it must not depend on the cwd (launchd runs us from /). <REPO> is computed below.
LIVE_STATE="${MOSSGARDEN_LIVE_STATE:-${REPO:-$HOME/ipe-publish/mossgarden-rest}/.git/mossgarden-publish/live.state}"
LIVE_CHECK_CMD="${MOSSGARDEN_LIVE_CHECK_CMD:-python3 scripts/check_sitemap.py --live}"
LIVE_WAIT="${MOSSGARDEN_LIVE_WAIT:-120}"     # seconds to let GitHub Pages finish the deploy before the first live check (tests set 0)
LIVE_MAX_DISPATCH="${MOSSGARDEN_LIVE_MAX_DISPATCH:-2}"
# gh infers the repo from the publish clone's origin (= the real origin), so no --repo here.
# The default is a FRESH workflow run (a plain `gh run rerun` reuses the failed run's artifacts and keeps failing).
# Classification: unset -> default gh (the `command -v gh` guard applies); empty -> dispatch nothing; anything else -> the injected command.
LIVE_DISPATCH_CMD="${MOSSGARDEN_LIVE_DISPATCH_CMD-gh workflow run deploy.yml --ref main}"
if [ -z "${MOSSGARDEN_LIVE_DISPATCH_CMD+x}" ]; then LIVE_DISPATCH_KIND=default
elif [ -z "$LIVE_DISPATCH_CMD" ]; then LIVE_DISPATCH_KIND=none
else LIVE_DISPATCH_KIND=injected; fi
INDEXNOW_CMD="${MOSSGARDEN_INDEXNOW_CMD:-python3 scripts/indexnow.py}"
# Everything build_site.py may create or change. The language dirs must be exactly the non-English languages of games.json (en lives at the root).
PUBLISH_PATHS="index.html 404.html sitemap.xml llms.txt robots.txt journal contact privacy ko ja zh-Hant es fr de pt-BR id th vi tr"

[ -d "$REPO/.git" ] || skip "$REPO is not a git clone"
cd "$REPO"
[ "$(git config --local --get ipe.publishClone 2>/dev/null || true)" = "true" ] \
  || skip "$REPO is not marked as a publish clone (git config ipe.publishClone true) — refusing to run reset/clean here"

lock="$REPO/.git/publish.lock"
if ! mkdir "$lock" 2>/dev/null; then
  holder="$(cat "$lock/pid" 2>/dev/null || true)"
  if { [ -n "$holder" ] && ! kill -0 "$holder" 2>/dev/null; } || [ -n "$(find "$lock" -maxdepth 0 -mmin +180 2>/dev/null)" ]; then
    log "stale lock (pid ${holder:-?}) — taking over"; rm -rf "$lock"; mkdir "$lock" || skip "could not take the lock"
  else
    skip "another publish run is in progress (pid ${holder:-?})"
  fi
fi
echo $$ > "$lock/pid"
trap 'rm -rf "$lock"' EXIT

branch="$(git symbolic-ref --short -q HEAD || echo '(detached)')"
[ "$branch" = "main" ] || skip "branch is '$branch', not main"
[ -z "$(git status --porcelain)" ] || skip "working tree is not clean"

# --- Pages deploy is asynchronous: a live check that fails does NOT close the day. ---
# The slot is kept in LIVE_STATE and the tick order (per owner) is: check live -> 200 clears the state and closes; else if fewer than
# LIVE_MAX_DISPATCH new runs were started, `gh workflow run deploy.yml --ref main` starts a FRESH run (a plain `gh run rerun` reuses the failed
# run's artifacts — e.g. "Multiple artifacts named github-pages" — and keeps failing); else log FAILED and leave the state alone (exit 0).
# The state file is read line by line (never `.`) so a corrupt file cannot run arbitrary code or wedge every later tick: on a parse failure we
# warn and drop it, and the next tick simply re-checks whether the day's post is already live.
live_state_read() {
  LIVE_DATE= LIVE_SLUG= LIVE_DISPATCHES=
  [ -f "$LIVE_STATE" ] || return 0
  local line key val
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|\#*) continue;; esac
    key="${line%%=*}"; val="${line#*=}"
    case "$key" in
      LIVE_DATE) LIVE_DATE="$val";;
      LIVE_SLUG) LIVE_SLUG="$val";;
      LIVE_DISPATCHES) case "$val" in ''|*[!0-9]*) LIVE_DISPATCHES="";; *) LIVE_DISPATCHES="$val";; esac;;
    esac
  done < "$LIVE_STATE"
  if [ -z "$LIVE_DATE" ] || [ -z "$LIVE_SLUG" ] || [ -z "$LIVE_DISPATCHES" ]; then
    log "live state ($LIVE_STATE) is corrupt or incomplete — dropping it"
    LIVE_DATE= LIVE_SLUG= LIVE_DISPATCHES=
    rm -f "$LIVE_STATE"
  fi
}
live_state_write() {   # atomic: a torn write must never wedge a later tick
  # mv treats an existing directory as a destination directory, not a failed replacement.
  [ ! -d "$LIVE_STATE" ] && mkdir -p "$(dirname "$LIVE_STATE")" &&
    printf 'LIVE_DATE=%s\nLIVE_SLUG=%s\nLIVE_DISPATCHES=%s\n' "$1" "$2" "$3" > "$LIVE_STATE.tmp" &&
    mv -f "$LIVE_STATE.tmp" "$LIVE_STATE"
}
live_state_clear() { rm -f "$LIVE_STATE"; }

submit_indexnow() {
  local s="$1"
  # shellcheck disable=SC2086
  $INDEXNOW_CMD https://mossgarden.ipe.rest/ https://mossgarden.ipe.rest/journal/ "https://mossgarden.ipe.rest/journal/${s}/" \
    "https://mossgarden.ipe.rest/ko/journal/${s}/" || log "IndexNow failed (not critical)"
}

# One tick's live check. The first HTTP confirmation of the day's post is separated from the deploy retry:
#   confirm_publication: persist the state, then check HTTP without dispatching. A 200 closes the slot; a 404 leaves dispatch 0 pending.
#     This is also the first confirmation when recovering a push whose state write did not complete.
#   live_check_slot: the retry path used by a PENDING tick (and only after a post has already been pushed): 200 -> close; otherwise dispatch a fresh
#     run until the per-slot cap (the count only rises when the dispatch actually succeeds); at the cap log FAILED and leave the state to a human.
# Both close the slot on 200 ("deployed"). Pending checks report an explicit end-of-tick status.
live_close_if_up() {   # 200 -> clear + "deployed <slug>" + IndexNow, return 0; else return 1 (no state touched)
  local s="$1"
  if bash -c "$LIVE_CHECK_CMD"; then
    live_state_clear
    log "deployed ${s}"
    submit_indexnow "$s"
    return 0
  fi
  return 1
}

confirm_publication() { # normal push, leftover push, or today's publication recovered from the remote
  local s="$1" wait="$2"
  if [ "${MOSSGARDEN_SKIP_NET:-0}" = "1" ]; then
    log "nothing to publish"
    return 0
  fi
  if ! live_state_write "$TODAY" "$s" 0; then
    log "FAILED — cannot save live state ($LIVE_STATE); retrying today's published commit on the next tick"
    return 1
  fi
  if [ "$wait" -gt 0 ]; then sleep "$wait"; fi
  live_close_if_up "$s" && return 0
  log "pending-live ${s} (dispatch 0/$LIVE_MAX_DISPATCH) — retry on the next tick"
}

live_check_slot() {    # the pending tick's retry: 200 -> close; else dispatch a fresh run up to the cap
  local d="$1" s="$2" dispatches="${3:-0}"
  live_close_if_up "$s" && return 0
  if [ "$dispatches" -ge "$LIVE_MAX_DISPATCH" ]; then
    log "FAILED — live check still failing after $dispatches new deploy run(s); leaving the slot open (state: $LIVE_STATE) — check by hand"
    live_state_write "$d" "$s" "$dispatches"
    return 1
  fi
  if [ "$LIVE_DISPATCH_KIND" = default ] && ! command -v gh >/dev/null 2>&1; then
    log "live not up yet and gh is not installed — cannot start a new deploy run"
    live_state_write "$d" "$s" "$dispatches"
    log "pending-live ${s} (dispatch $dispatches/$LIVE_MAX_DISPATCH) — retry on the next tick"
    return 1
  fi
  if [ "$LIVE_DISPATCH_KIND" = none ]; then
    log "live not up yet and no dispatch command is set (MOSSGARDEN_LIVE_DISPATCH_CMD is empty)"
    live_state_write "$d" "$s" "$dispatches"
    log "pending-live ${s} (dispatch $dispatches/$LIVE_MAX_DISPATCH) — retry on the next tick"
    return 1
  fi
  log "live not up yet — starting a fresh deploy run (dispatch $((dispatches + 1))/$LIVE_MAX_DISPATCH): $LIVE_DISPATCH_CMD"
  if bash -c "$LIVE_DISPATCH_CMD"; then
    dispatches=$((dispatches + 1))
    live_state_write "$d" "$s" "$dispatches"
    log "pending-live ${s} (dispatch $dispatches/$LIVE_MAX_DISPATCH) — retry on the next tick"
  else
    live_state_write "$d" "$s" "$dispatches"
    log "live not up yet — the dispatch command failed"
    log "pending-live ${s} (dispatch $dispatches/$LIVE_MAX_DISPATCH) — retry on the next tick"
  fi
  return 1
}

# A pending-live slot: no new post — only the live check (and, if still down, a fresh dispatch) — before any fetch/rebase/push/kit sync.
live_state_read
if [ -n "${LIVE_DATE:-}" ]; then
  if [ "$LIVE_DATE" = "$TODAY" ] && [ -n "${LIVE_SLUG:-}" ]; then
    if [ "${MOSSGARDEN_SKIP_NET:-0}" = "1" ]; then
      log "pending-live ${LIVE_SLUG} (dispatch ${LIVE_DISPATCHES:-0}/$LIVE_MAX_DISPATCH) — live checks disabled"
      exit 0
    fi
    log "re-checking pending slot for today (${LIVE_SLUG}, dispatch ${LIVE_DISPATCHES:-0})"
    live_check_slot "$LIVE_DATE" "$LIVE_SLUG" "${LIVE_DISPATCHES:-0}" || true   # its "pending-live ..." / "FAILED ..." line ends the tick
    exit 0
  fi
  log "dropping stale live state (${LIVE_DATE:-?} ${LIVE_SLUG:-?}) — a new day"
  live_state_clear
fi

git fetch -q origin main || { log "FAIL — git fetch"; exit 1; }

# Unpushed local commits must only touch the publish set (+ the journal sources) — never let other work ride along to the public main.
if [ "$(git rev-list --count origin/main..HEAD)" -gt 0 ]; then
  stray=""
  while IFS= read -r f; do
    ok=0
    for p in $PUBLISH_PATHS content/journal; do case "$f" in "$p"|"$p"/*) ok=1;; esac; done
    [ "$ok" = 1 ] || stray="$stray $f"
  done < <(git diff --name-only origin/main...HEAD)
  [ -z "$stray" ] || skip "unpushed commits touch paths outside the publish set:${stray:0:200} — not pushing (move them to a feature branch)"
fi

git rebase -q origin/main || {
  conflicts="$(git diff --name-only --diff-filter=U | head -5 | tr '\n' ' ')"
  git rebase --abort 2>/dev/null || true
  log "FAIL — cannot rebase onto origin/main (conflicts: ${conflicts:-?}) — clone left as it was"
  exit 1
}

# Select today's source using the same rule as a fresh publication. A missing live state is recoverable only for the
# journal commit that added this exact page alongside today's tracked source: unrelated leftovers must not open a slot.
ko_posts() {
  local f b
  for f in content/journal/*.md; do
    [ -f "$f" ] || continue
    b="$(basename "$f")"
    [[ "$b" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9]+(-[a-z0-9]+)*\.md$ ]] || continue
    printf '%s\n' "$f"
  done
}
post="$(ko_posts | grep "/$TODAY-" | head -1 || true)"
slug="${post##*/}"; slug="${slug%.md}"; slug="${slug#"$TODAY"-}"
was_published_today() {
  [ -n "$slug" ] && git cat-file -e "HEAD:$post" 2>/dev/null &&
    git cat-file -e "HEAD:journal/$slug/index.html" 2>/dev/null || return 1
  local commit subject
  commit="$(git log -1 --format=%H --no-renames --diff-filter=A HEAD -- "journal/$slug/index.html")"
  [ -n "$commit" ] && git cat-file -e "$commit:$post" 2>/dev/null || return 1
  subject="$(git show -s --format=%s "$commit")"
  case "$subject" in "journal: publish $slug ("*" KST)") return 0;; esac
  return 1
}

wait=0
if [ "$(git rev-list --count origin/main..HEAD)" -gt 0 ]; then
  log "pushing $(git rev-list --count origin/main..HEAD) unpushed commit(s)"
  git push -q origin HEAD:main || { log "FAIL — push of unpushed commits"; exit 1; }
  wait="$LIVE_WAIT"
fi
if [ "${MOSSGARDEN_SKIP_NET:-0}" != "1" ] && was_published_today; then
  # Also covers a previous push that reached the remote before the state could be written.
  confirm_publication "$slug" "$wait"
  exit 0
fi

if ! bash -c "$KIT_CHECK_CMD" >/dev/null 2>&1; then
  log "kit does not match vendor/ipe_web_kit.lock — syncing from $KIT_DIR"
  git -C "$KIT_DIR" fetch -q --tags origin 2>/dev/null || true
  if ! sync_out="$(bash -c "$KIT_SYNC_CMD" 2>&1)" || ! kit_out="$(bash -c "$KIT_CHECK_CMD" 2>&1)"; then
    log "FAIL — KIT_MISMATCH: vendor/ipe_web_kit does not match vendor/ipe_web_kit.lock and the sync from $KIT_DIR failed: ${sync_out:-${kit_out:-?}}"
    if [ "${MOSSGARDEN_SKIP_NET:-0}" != "1" ] && command -v osascript >/dev/null 2>&1; then
      osascript -e 'display notification "ipe_web_kit lock mismatch — journal publish did not run (see mossgarden-publish.log)" with title "mossgarden publish FAILED"' >/dev/null 2>&1 || true
    fi
    exit 1
  fi
  log "kit re-synced: $sync_out"
fi

# --- The live state functions and the pending-live branch live above (right after the lock/clean checks). ---

# Every non-Korean language is <date>-<slug>.<lang>.md next to the Korean source.
JOURNAL_LANGS="$(python3 -c 'import json,sys; print(" ".join(l for l in json.load(open("games.json"))["langs"] if l != "ko"))')"
if [ -z "$post" ]; then
  log "NO_POST — no content/journal/$TODAY-*.md; write more posts ahead or the daily series has a gap"
  log "nothing to publish"; exit 0
fi
ahead="$(ko_posts | awk -F/ '{print substr($3,1,10)}' | awk -v t="$TODAY" '$0>t' | sort -u | wc -l | tr -d ' ')"
[ "$ahead" -gt 2 ] || log "QUEUE_LOW $ahead — only $ahead day(s) of posts written after today; write more soon"

copy_review_ok() {
  [ -f "$1" ] || return 1
  local fm
  fm="$(awk '{ sub(/\r$/, "") } NR==1 && /^---[ \t]*$/ {f=1; next} f && /^---[ \t]*$/ {exit} f { sub(/[ \t]+$/, ""); print }' "$1")"
  grep -Eq '^copy_review: iris [0-9]{4}-[0-9]{2}-[0-9]{2}$' <<< "$fm"
}
pending=0
for f in $(ko_posts); do
  d="$(basename "$f" | cut -c1-10)"
  [[ "$d" > "$TODAY" ]] || continue
  copy_review_ok "$f" || pending=$((pending + 1))
done
log "COPY_REVIEW_PENDING $pending"

# A post dated up to today that is not yet live must have all 12 language files, each with copy_review.
# Already-published posts (journal/<slug>/index.html on main) are never blocked.
blocked=0
for f in $(ko_posts); do
  d="$(basename "$f" | cut -c1-10)"
  [[ "$d" > "$TODAY" ]] && continue
  s="$(basename "$f" .md)"; s="${s#"$d"-}"
  [ -f "journal/$s/index.html" ] && continue
  for l in $JOURNAL_LANGS; do
    lf="content/journal/$d-$s.$l.md"
    if [ ! -f "$lf" ]; then log "LANG_MISSING $lf"; blocked=1; continue; fi
    copy_review_ok "$lf" || { log "NO_COPY_REVIEW $lf"; blocked=1; }
  done
  copy_review_ok "$f" || { log "NO_COPY_REVIEW $f"; blocked=1; }
done
if [ "$blocked" = 1 ]; then log "nothing to publish"; exit 0; fi

base="$(git rev-parse HEAD)"
stage=prepublish
rollback() {
  local ok=1
  git reset -q --hard "$base" || ok=0
  git clean -fdq || ok=0
  stage=rolledback
  if [ "$ok" = 1 ]; then log "ROLLBACK — tree restored to ${base:0:7}"
  else log "ROLLBACK FAILED — the working tree in $REPO is NOT clean; fix by hand (git status; git reset --hard ${base:0:7}; git clean -fd) or every later run SKIPs"; fi
}
on_exit() { local rc=$?; rm -rf "$lock"; if [ "$rc" -ne 0 ] && [ "$stage" = prepublish ]; then rollback; fi; }
trap on_exit EXIT
trap 'log "signal received"; exit 143' INT TERM

# This run's publish time (KST) goes to content/journal/published_at.json: the build puts it in the post's JSON-LD, article meta and feed.
published_at="$(date '+%Y-%m-%dT%H:%M')"
if ! rec="$(python3 scripts/build_site.py --root . --record-published "$slug" "$published_at" 2>&1)"; then
  echo "$rec"; rollback; log "FAIL — record publish time"; exit 1
fi
if ! out="$(python3 scripts/build_site.py --today "$TODAY" 2>&1)"; then
  echo "$out"; rollback; log "FAIL — build_site"; exit 1
fi
echo "$out"
if [ -z "$(git status --porcelain)" ]; then log "nothing to publish"; exit 0; fi

if ! bash -c "$CHECK_CMD"; then rollback; log "FAIL — green gate"; exit 1; fi

add=""
for p in $PUBLISH_PATHS content/journal/published_at.json; do [ -e "$p" ] && add="$add $p"; done
# shellcheck disable=SC2086
git add -A -- $add
if [ -n "$(git status --porcelain | grep -v '^[MADR] ')" ]; then
  git status --short; rollback; log "FAIL — unexpected paths outside the publish set"; exit 1
fi
if [ -n "$(git diff --cached --name-only --diff-filter=D)" ]; then
  rollback; log "FAIL — unexpected deleted files"; exit 1
fi
git diff --cached --stat | tail -1
git commit -q -m "journal: publish ${slug} ($(date '+%Y-%m-%d %H:%M') KST)"
stage=committed
log "committed ${slug}"
git push -q origin HEAD:main || { log "FAIL — push (commit kept locally; the next run pushes it first)"; exit 1; }
log "pushed ${slug} (origin/main updated)"
# The push already triggers Pages. Record this publication before waiting and perform only the first HTTP check.
confirm_publication "$slug" "$LIVE_WAIT"
