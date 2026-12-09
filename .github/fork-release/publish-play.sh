#!/usr/bin/env bash
# Publish a prikhi/play build as a release on the fork (prikhi/larp): a
# snapshot branch of play on origin, and a normal (Latest) release holding an
# UPDATE zip laid out like upstream's. Built and published either here (from
# the played install) or by the fork's release workflow (from its own build
# of the snapshot), with the same steps.
#
# The snapshot is play plus one commit, "Release inputs for <snapshot>",
# that adds .github/fork-release/: release.env (names, base, mode), facts.json
# (the resolved change list: what the notes say), this script,
# release-notes.py and INSTALL.md; and the release workflow
# (.github/workflows/fork-release.yml, from the prikhi/fork-release-ci branch)
# when play does not hold it. So the workflow needs no local refs, list or
# GitHub lookups. prikhi/play itself never changes.
#
# Steps, in order (each later step reads the state the earlier ones left in
# the out folder):
#   check    here: the played install (LARP_PLAY) has an install-play.sh
#            BUILD.txt, built clean; its larp.exe is the one it recorded; its
#            commit's tree is prikhi/play's tree; the list's base: line is an
#            official Linux release: a release branch (upstream/release/
#            linux-vX.Y.Z[-suffix], release vX.Y.Z-linux[-suffix]) or the
#            release tag itself (vX.Y.Z-linux[-suffix]), whose upstream tag
#            exists and is the base's commit; or a release branch pinned to
#            the released commit, `upstream/release/linux-vX.Y.Z[-suffix]@
#            <commit> release vX.Y.Z[-suffix]` (same X.Y.Z; the commit on
#            the branch; the tag may sit elsewhere, as upstream's v1.3.0 is
#            on the Windows tree). Either way upstream has a GitHub release
#            of that tag with one Linux UPDATE zip (*-linux-UPDATE.zip), and
#            the zip's Larp/BUILD.txt says `Commit: <the base's commit>`
#            (the zip is downloaded into the out folder's base/, where the
#            package step takes it from). The list's other lines are, in
#            order, the refs play merged (its "Merge <ref> Into" commits); the
#            snapshot branch and tag are not on origin yet. Names the
#            snapshot (play-<UTC time>), tag, zip and title. A refused
#            release or zip leaves no publish.env behind.
#            --ci: the checkout's HEAD is the inputs commit of the pushed
#            branch, on top of the played commit, changing only .github/.
#            Prints mode=<mode> to $GITHUB_OUTPUT when that is set.
#            --unplayed (check, inputs, push and ci steps only): skips the
#            played-install checks, so an unplayed play is built (and, without
#            --build-only, released) by the workflow. release.env carries it
#            (UNPLAYED=1): the notes, BUILD.txt and INSTALL-UPDATE.txt then say
#            the build was not tested locally. A release made here (all,
#            package, release) always needs the played install.
#   inputs   (here only) resolve the change list (facts.json: local refs and
#            read-only gh GETs) and make the inputs commit (no branch moves).
#   package  the UPDATE zip: larp.exe and shader-replace/ from the played
#            install (--ci: the checkout's target/); linux/, docs/linux.md,
#            LICENSE and controls.example.ini from the snapshot; upstream's
#            packaging files (README*, *.cmd, bin/*.ps1) from the base
#            release's own UPDATE zip; our BUILD.txt and INSTALL-UPDATE.txt.
#   notes    the release body (bin/release-notes.py), in notes.md. --ci: it
#            links the Actions run (GITHUB_SERVER_URL, GITHUB_REPOSITORY,
#            GITHUB_RUN_ID, set by Actions in every step) and the workflow
#            file at the snapshot commit; here it says the build was local.
#   release  push the snapshot branch (here), create the release, read it
#            back and compare. --ci: an existing release is left as it is.
#   push     (here only) push the snapshot branch: the workflow then builds
#            and releases it (or, --build-only, builds and packages only).
# `all` runs check, inputs, package, notes, release (published from here;
# the workflow skips the snapshot); `ci` runs check, inputs, push.
# Without --publish, release and push print their commands instead.
#
# Usage: publish-play.sh [--out DIR] [--dry-run | --publish] [--build-only] [--unplayed] [--ci] STEP
#        --out: state and outputs (default ../state/publish)
# Env:   LARP_REPO (default ~/Projects/git/larp; --ci: the current folder),
#        LARP_PLAY (the played install; needed by check and package here),
#        PLAY_LIST (default ../play-branches.txt), PLAY_BRANCH (default
#        prikhi/play), CI_BRANCH (default prikhi/fork-release-ci),
#        PUBLISH_TEMPLATE (default ../release/INSTALL.md), PUBLISH_SWITCHES
#        (the help-test switches; default ../release/switches.txt), PUBLISH_BASE_ZIP
#        (the base release's UPDATE zip for the package step; default: the
#        one check downloaded, else downloaded from upstream's release), PUBLISH_GH (a gh command), PUBLISH_TIME and
#        PUBLISH_SNAPSHOT (the snapshot's time and branch name, for tests and
#        trial runs), GITHUB_REF_NAME (--ci: the pushed branch),
#        PUBLISH_TRACE (1: print each command, as `set -x`).
set -euo pipefail
[[ "${PUBLISH_TRACE:-}" != 1 ]] || set -x

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT="$(dirname "$HERE")"
PY=/usr/bin/python3
NOTES_PY="$HERE/release-notes.py"
FORK=prikhi/larp
UPSTREAM=larpcity/larp
INPUTS_DIR=.github/fork-release
WORKFLOW=.github/workflows/fork-release.yml
EXE_PATH=target/x86_64-pc-windows-msvc/release/larp.exe
SHADERS_PATH=target/shader-replace
# In the zip from the base release's own UPDATE zip: not in the source tree.
PACKAGING=(README.txt README-LINUX.txt configure.cmd series-x.cmd series-s.cmd bin/configure.ps1 bin/launch.ps1)
USAGE='publish-play.sh [--out DIR] [--dry-run|--publish] [--build-only] [--unplayed] [--ci] check|inputs|package|notes|release|push|all|ci'

die() { printf 'publish-play: %s\n' "$*" >&2; exit 1; }
# `command`: PUBLISH_GH=gh (as the workflow sets it) must not call this function again.
gh() { if [[ -n "${PUBLISH_GH:-}" ]]; then command "$PUBLISH_GH" "$@"; else nix shell nixpkgs#gh -c gh "$@"; fi; }
g() { git -C "$REPO" "$@"; }
sha_of() { sha256sum "$1" | cut -d ' ' -f 1; }
notes_py() { "$PY" -I "$NOTES_PY" "$@"; }

# q: one argument, quoted for pasting into a shell only when it needs it.
q() {
  if [[ "$1" =~ ^[A-Za-z0-9_./:=+@-]+$ ]]; then printf '%s' "$1"
  else printf "'%s'" "${1//\'/\'\\\'\'}"; fi
}
show() { local out="" a; for a in "$@"; do out+="$(q "$a") "; done; printf '%s\n' "${out% }"; }

OUT="$ROOT/state/publish" PUBLISH=0 STEP="" CI=0 BUILD_ONLY=0 UNPLAYED=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT="${2:?--out needs a folder}"; shift ;;
    --dry-run) PUBLISH=0 ;;
    --publish) PUBLISH=1 ;;
    --build-only) BUILD_ONLY=1 ;;
    --unplayed) UNPLAYED=1 ;;
    --ci) CI=1 ;;
    check|inputs|package|notes|release|push|all|ci) [[ -z "$STEP" ]] || die "one step only"; STEP="$1" ;;
    *) die "unknown argument $1 (usage: $USAGE)" ;;
  esac
  shift
done
[[ -n "$STEP" ]] || die "name a step (usage: $USAGE)"
if [[ "$UNPLAYED" -eq 1 ]]; then
  [[ "$CI" -eq 0 ]] || die "--unplayed is not a --ci flag: the workflow reads it from release.env"
  case "$STEP" in check|inputs|push|ci) ;;
    *) die "--unplayed goes with the ci, check, inputs or push step (a release made here needs the played install)" ;; esac
fi
# Steps run in other folders (zip runs inside the stage): the out folder is absolute.
[[ "$OUT" == /* ]] || OUT="$PWD/$OUT"
if [[ "$CI" -eq 1 ]]; then
  case "$STEP" in check|package|notes|release) ;; *) die "--ci runs check, package, notes or release" ;; esac
  REPO="${LARP_REPO:-$PWD}"
  TEMPLATE="$REPO/$INPUTS_DIR/INSTALL.md"
else
  REPO="${LARP_REPO:-$HOME/Projects/git/larp}"
  TEMPLATE="${PUBLISH_TEMPLATE:-$ROOT/release/INSTALL.md}"
  SWITCHES="${PUBLISH_SWITCHES:-$ROOT/release/switches.txt}"
fi
PLAY_DIR="${LARP_PLAY:-}"
LIST="${PLAY_LIST:-$ROOT/play-branches.txt}"
BRANCH="${PLAY_BRANCH:-prikhi/play}"
CI_REF="${CI_BRANCH:-prikhi/fork-release-ci}"
STATE="$OUT/publish.env"
# Written by the steps into publish.env; load_state reads them back. PLAYED is
# the played commit, COMMIT the snapshot's tip (the inputs commit on top of it).
TIME="" SNAPSHOT="" TAG="" RELEASE="" PLAYED="" COMMIT="" BASE_COMMIT="" EXE_SHA="" ZIP="" TITLE=""
MODE="" OFFICIAL_ZIP=""

load_state() {
  [[ -f "$STATE" ]] || die "no $STATE; run the check step first"
  # shellcheck source=/dev/null
  source "$STATE"
}

# The release.env keys, as `KEY=value` lines (shell-quoted).
release_env() {
  printf '%s=%q\n' TIME "$TIME" SNAPSHOT "$SNAPSHOT" TAG "$TAG" RELEASE "$RELEASE" PLAYED "$PLAYED" \
    BASE_COMMIT "$BASE_COMMIT" ZIP "$ZIP" TITLE "$TITLE" UNPLAYED "$UNPLAYED"
}

# The release-notes.py flag for an unplayed snapshot, if this is one.
unplayed_flag() { [[ "$UNPLAYED" -eq 0 ]] || printf '%s\n' --unplayed; }

# A release made here is of the played install only.
played_only() {
  [[ "$UNPLAYED" -eq 0 ]] || die "the check step ran with --unplayed: an unplayed snapshot is packaged and released by the workflow only"
}

played_dir() { [[ -n "$PLAY_DIR" ]] || die "LARP_PLAY is not set: name the played install"; }

# Refuse when the snapshot branch or the tag is on origin already.
remote_absent() {
  local found
  found="$(g ls-remote origin "refs/heads/$SNAPSHOT" "refs/tags/$TAG")" || die "cannot list origin's refs"
  [[ -z "$found" ]] || die "already on origin: $(printf '%s' "$found" | cut -f 2 | tr '\n' ' ')"
}

clear_out() {
  mkdir -p "$OUT"
  command rm -rf "$STATE" "$OUT/stage" "$OUT/base" "$OUT/inputs" "$OUT/facts.json" "$OUT/notes.md" \
    "$OUT/readback.json" "$OUT"/larp-*-UPDATE.zip
}

step_check() {
  local commit now="" built_sha=unplayed
  commit="$(g rev-parse -q --verify "$BRANCH^{commit}")" || die "no branch $BRANCH in $REPO"
  [[ "$UNPLAYED" -eq 1 ]] || check_played
  check_list
}

# The played install is play: an install-play.sh build of play's tree, clean,
# its larp.exe the one it recorded. Sets built_sha and now (the exe's SHA-256).
check_played() {
  played_dir
  local build="$PLAY_DIR/BUILD.txt" line1 state
  [[ -f "$build" ]] || die "no BUILD.txt in $PLAY_DIR: not an install-play.sh install"
  IFS= read -r line1 < "$build"
  [[ "$line1" =~ ^larp\ [^\ ]+\ ([0-9a-f]{40})\ ([^\ ]+)\ -\ built ]] \
    || die "BUILD.txt's first line is not 'larp <branch> <sha> clean - built ...': $line1"
  built_sha="${BASH_REMATCH[1]}" state="${BASH_REMATCH[2]}"
  [[ "$state" == clean ]] || die "the played build is $state (built with uncommitted changes); refusing"

  local recorded
  recorded="$(sed -n 's/^bin\/larp\.exe SHA-256 \([0-9A-Fa-f]\{64\}\)$/\1/p' "$build")"
  [[ -n "$recorded" ]] || die "BUILD.txt has no 'bin/larp.exe SHA-256' line"
  now="$(sha_of "$PLAY_DIR/bin/larp.exe")"
  [[ "$now" == "${recorded,,}" ]] \
    || die "the installed bin/larp.exe SHA-256 is $now, not the $recorded BUILD.txt recorded"

  local built_tree
  built_tree="$(g rev-parse -q --verify "$built_sha^{tree}")" || die "the played commit $built_sha is not in $REPO"
  [[ "$built_tree" == "$(g rev-parse "$commit^{tree}")" ]] \
    || die "the played build's tree ($built_sha) is not $BRANCH's tree ($commit); play changed since it was installed"
}

# The base is an official Linux release that play contains, the list is what
# play merged; names the snapshot and writes the state. Reads commit,
# built_sha and now.
check_list() {
  # Here only: the --ci copy in the snapshot runs without it (step_check_ci).
  # shellcheck source=play-base.sh
  source "$HERE/play-base.sh"
  read_list
  local release base_ref="$base" tags tag_commit base_commit
  base_release
  if [[ -n "$pin" ]]; then
    g rev-parse -q --verify "$base^{commit}" > /dev/null || die "no ref $base in $REPO"
    base_commit="$(g rev-parse -q --verify "$pin^{commit}")" || die "the base's pinned commit $pin is not in $REPO"
    g merge-base --is-ancestor "$base_commit" "$base" || die "the base's pinned commit $pin is not on $base"
  else
    [[ "$release" != "$base" ]] || base_ref="refs/tags/$base"
    tags="$(g ls-remote --tags upstream "refs/tags/$release" "refs/tags/$release^{}")" || die "cannot list upstream's tags"
    tag_commit="$(awk -v t="refs/tags/$release^{}" '$2 == t { print $1 }' <<< "$tags")"
    [[ -n "$tag_commit" ]] || tag_commit="$(awk -v t="refs/tags/$release" '$2 == t { print $1 }' <<< "$tags")"
    [[ -n "$tag_commit" ]] || die "upstream has no release tag $release for the base $base"
    base_commit="$(g rev-parse -q --verify "$base_ref^{commit}")" || die "no ref $base_ref in $REPO"
    [[ "$base_commit" == "$tag_commit" ]] \
      || die "the base $base ($base_commit) is not the release tag $release ($tag_commit)"
  fi
  g merge-base --is-ancestor "$base_commit" "$commit" || die "$BRANCH does not contain $release ($base_commit)"
  notes_py merges --repo "$REPO" --list "$LIST" --commit "$commit" --base-commit "$base_commit" \
    > /dev/null || die "$LIST does not describe the played build"

  TIME="${PUBLISH_TIME:-$(date -u +%Y%m%dT%H%M%SZ)}"
  [[ "$TIME" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || die "bad time $TIME"
  # Our names say Linux even when the release's tag does not (v1.3.0 is
  # upstream's tag for every platform); links to the release keep its tag.
  local name="$release" title="$release"
  [[ "$release" == *linux* ]] || name="$release-linux" title="$release Linux"
  SNAPSHOT="${PUBLISH_SNAPSHOT:-play-$TIME}" TAG="unofficial-$name.$TIME"
  [[ "$SNAPSHOT" == play-* ]] || die "the snapshot $SNAPSHOT does not start with play- (the workflow runs on play-* only)"
  RELEASE="$release" PLAYED="$commit" BASE_COMMIT="$base_commit" EXE_SHA="$now"
  ZIP="larp-unofficial-$name.$TIME-UPDATE.zip"
  TITLE="Update for $title (unofficial build, ${TIME:0:4}-${TIME:4:2}-${TIME:6:2})"
  remote_absent
  clear_out
  release_zip_check
  { release_env; printf 'EXE_SHA=%q\n' "$EXE_SHA"; } > "$STATE"
  local played="tree of played ${built_sha:0:12}"
  [[ "$UNPLAYED" -eq 0 ]] || played="not played: --unplayed"
  printf 'check: OK: %s (%s) on %s; snapshot %s, tag %s\n' "$commit" "$played" "$release" "$SNAPSHOT" "$TAG"
}

# --ci: the checkout's HEAD must be the inputs commit of the pushed branch.
step_check_ci() {
  local inputs="$REPO/$INPUTS_DIR" head parent subject changed bad
  [[ -f "$inputs/release.env" && -f "$inputs/facts.json" ]] || die "no $INPUTS_DIR/release.env and facts.json in $REPO"
  # shellcheck source=/dev/null
  source "$inputs/release.env"
  head="$(g rev-parse HEAD)"
  parent="$(g rev-parse -q --verify 'HEAD^1')" || die "no parent of HEAD in the checkout (fetch two commits)"
  subject="$(g log -1 --format=%s HEAD)"
  [[ "$subject" == "Release inputs for $SNAPSHOT" ]] || die "HEAD is not the inputs commit for $SNAPSHOT: $subject"
  [[ "$parent" == "$PLAYED" ]] || die "the inputs commit sits on $parent, not on the played commit $PLAYED"
  changed="$(g diff --name-only "$parent" "$head")"
  bad="$(grep -v '^\.github/' <<< "$changed" || true)"
  [[ -z "$bad" ]] || die "the inputs commit changes files outside .github/: $(tr '\n' ' ' <<< "$bad")"
  [[ "${GITHUB_REF_NAME:-}" == "$SNAPSHOT" ]] || die "the pushed branch '${GITHUB_REF_NAME:-}' is not the snapshot $SNAPSHOT"
  COMMIT="$head"
  clear_out
  { release_env; printf '%s=%q\n' MODE "$MODE" COMMIT "$COMMIT"; } > "$STATE"
  notes_py retarget "$inputs/facts.json" --expect "$PLAYED" --commit "$COMMIT" --out "$OUT/facts.json"
  [[ -z "${GITHUB_OUTPUT:-}" ]] || printf 'mode=%s\n' "$MODE" >> "$GITHUB_OUTPUT"
  printf 'check: OK: %s is the inputs commit on played %s; mode %s\n' "$COMMIT" "$PLAYED" "$MODE"
}

# One file into the temporary index at path, from the object database.
index_add() {  # index_add <mode> <blob> <path>
  GIT_INDEX_FILE="$OUT/inputs.index" g update-index --add --cacheinfo "$1,$2,$3"
}

step_inputs() {
  local mode="$MODE" unplayed="$UNPLAYED"
  load_state
  [[ "$UNPLAYED" == "$unplayed" ]] || die "the check step ran with UNPLAYED=$UNPLAYED: run inputs with the same --unplayed"
  MODE="$mode"  # this run's mode, not one an earlier inputs run recorded
  local in="$OUT/inputs" f blob tree epoch
  command rm -rf "$in" "$OUT/inputs.index" && mkdir -p "$in"
  notes_py facts --repo "$REPO" --list "$LIST" --commit "$PLAYED" --snapshot "$SNAPSHOT" \
    --release "$RELEASE" --base-commit "$BASE_COMMIT" --switches "$SWITCHES" --out "$in/facts.json"
  { release_env; printf 'MODE=%q\n' "$MODE"; } > "$in/release.env"
  command cp -f "$HERE/publish-play.sh" "$NOTES_PY" "$in/"
  command cp -f "$TEMPLATE" "$in/INSTALL.md"
  GIT_INDEX_FILE="$OUT/inputs.index" g read-tree "$PLAYED"
  for f in release.env facts.json INSTALL.md release-notes.py publish-play.sh; do
    blob="$(g hash-object -w "$in/$f")"
    index_add "$([[ -x "$in/$f" ]] && echo 100755 || echo 100644)" "$blob" "$INPUTS_DIR/$f"
  done
  if ! g cat-file -e "$PLAYED:$WORKFLOW" 2> /dev/null; then
    blob="$(g rev-parse -q --verify "$CI_REF:$WORKFLOW")" || die "play has no $WORKFLOW and $CI_REF has none either"
    index_add 100644 "$blob" "$WORKFLOW"
  fi
  tree="$(GIT_INDEX_FILE="$OUT/inputs.index" g write-tree)"
  command rm -f "$OUT/inputs.index"
  epoch="$(date -u -d "${TIME:0:8} ${TIME:9:2}:${TIME:11:2}:${TIME:13:2}" +%s)"
  COMMIT="$(GIT_AUTHOR_DATE="@$epoch +0000" GIT_COMMITTER_DATE="@$epoch +0000" \
    g commit-tree -p "$PLAYED" -m "Release inputs for $SNAPSHOT" "$tree")"
  printf '%s=%q\n' MODE "$MODE" COMMIT "$COMMIT" >> "$STATE"
  notes_py retarget "$in/facts.json" --expect "$PLAYED" --commit "$COMMIT" --out "$OUT/facts.json"
  printf 'inputs: %s (on %s; mode %s)\n' "$COMMIT" "$PLAYED" "$MODE"
}

# Upstream has a GitHub release RELEASE holding one Linux UPDATE zip, built
# from BASE_COMMIT (its Larp/BUILD.txt `Commit:` line); the zip is left in
# $OUT/base for the package step.
release_zip_check() {
  local json asset built
  json="$(gh release view "$RELEASE" --repo "$UPSTREAM" --json tagName,assets)" \
    || die "upstream ($UPSTREAM) has no GitHub release $RELEASE"
  asset="$("$PY" -I -c 'import json, sys
names = [a["name"] for a in json.load(sys.stdin)["assets"] if a["name"].endswith("-linux-UPDATE.zip")]
print(names[0] if len(names) == 1 else "")' <<< "$json")" || die "cannot read the assets of upstream's release $RELEASE"
  [[ -n "$asset" ]] || die "upstream's release $RELEASE has no Linux UPDATE zip (one *-linux-UPDATE.zip asset)"
  mkdir -p "$OUT/base"
  gh release download "$RELEASE" --repo "$UPSTREAM" --pattern "$asset" --dir "$OUT/base" --clobber >&2 \
    || die "cannot download $asset from upstream's release $RELEASE"
  [[ -f "$OUT/base/$asset" ]] || die "the download of $asset left no $OUT/base/$asset"
  built="$(unzip -p "$OUT/base/$asset" Larp/BUILD.txt | tr -d '\r' | sed -n 's/^Commit: //p')" \
    || die "cannot read Larp/BUILD.txt in $asset"
  [[ "$built" == "$BASE_COMMIT" ]] \
    || die "$asset of upstream's release $RELEASE is built from ${built:-no commit}, not the base's $BASE_COMMIT"
  printf 'check: upstream release %s, %s built from %s\n' "$RELEASE" "$asset" "$BASE_COMMIT"
}

# The base release's official UPDATE zip: PUBLISH_BASE_ZIP, the one the check
# step downloaded, or downloaded now.
base_zip() {
  if [[ -n "${PUBLISH_BASE_ZIP:-}" ]]; then printf '%s\n' "$PUBLISH_BASE_ZIP"; return; fi
  local have=("$OUT/base"/*-linux-UPDATE.zip)
  if [[ ${#have[@]} -eq 1 && -f "${have[0]}" ]]; then printf '%s\n' "${have[0]}"; return; fi
  mkdir -p "$OUT/base"
  gh release download "$RELEASE" --repo "$UPSTREAM" --pattern '*-linux-UPDATE.zip' --dir "$OUT/base" --clobber >&2 \
    || die "cannot download the $RELEASE UPDATE zip"
  local found=("$OUT/base"/*-linux-UPDATE.zip)
  [[ ${#found[@]} -eq 1 && -f "${found[0]}" ]] || die "expected one *-linux-UPDATE.zip in $RELEASE's release"
  printf '%s\n' "${found[0]}"
}

crlf() { sed 's/\r*$/\r/'; }

step_package() {
  load_state
  [[ -n "$COMMIT" && -f "$OUT/facts.json" ]] || die "no inputs commit in $STATE; run the inputs step first"
  local exe shaders
  if [[ "$CI" -eq 1 ]]; then
    exe="$REPO/$EXE_PATH" shaders="$REPO/$SHADERS_PATH"
    [[ -f "$exe" && -d "$shaders" ]] || die "no build in $REPO/target; run linux/build.sh first"
    EXE_SHA="$(sha_of "$exe")"
    printf 'EXE_SHA=%q\n' "$EXE_SHA" >> "$STATE"
  else
    played_only
    played_dir
    exe="$PLAY_DIR/bin/larp.exe" shaders="$PLAY_DIR/bin/shader-replace"
  fi
  local base stage="$OUT/stage" f
  base="$(base_zip)"
  [[ -f "$base" ]] || die "no base zip $base"
  unzip -p "$base" Larp/BUILD.txt | tr -d '\r' | grep -qxF "Commit: $BASE_COMMIT" \
    || die "$base is not the $RELEASE UPDATE zip (its BUILD.txt names another commit)"
  command rm -rf "$stage" "$OUT/base-x" && mkdir -p "$stage/Larp/bin" "$OUT/base-x"
  unzip -q "$base" -d "$OUT/base-x"
  for f in "${PACKAGING[@]}"; do
    [[ -f "$OUT/base-x/Larp/$f" ]] || die "the base zip has no Larp/$f"
    command cp -f "$OUT/base-x/Larp/$f" "$stage/Larp/$f"
  done
  command rm -rf "$OUT/base-x"
  g archive "$COMMIT" linux docs/linux.md | tar -x -C "$stage/Larp"
  g show "$COMMIT:LICENSE" | crlf > "$stage/Larp/LICENSE.txt"
  g show "$COMMIT:docs/controls.example.ini" | crlf > "$stage/Larp/controls.example.ini"
  command cp -f "$exe" "$stage/Larp/bin/larp.exe"
  [[ "$(sha_of "$stage/Larp/bin/larp.exe")" == "$EXE_SHA" ]] || die "larp.exe changed since the check step"
  command cp -a "$shaders" "$stage/Larp/bin/shader-replace"

  local flag
  flag="$(unplayed_flag)"
  notes_py build-txt "$OUT/facts.json" ${flag:+"$flag"} --exe-sha "$EXE_SHA" --out "$stage/Larp/BUILD.txt"
  notes_py install "$OUT/facts.json" ${flag:+"$flag"} --plain --template "$TEMPLATE" --zip-name "$ZIP" \
    --official-zip "${base##*/}" --exe-sha "$EXE_SHA" --out "$stage/INSTALL-UPDATE.txt"
  printf 'OFFICIAL_ZIP=%q\n' "${base##*/}" >> "$STATE"

  # Every entry dated at the snapshot commit: the same inputs give the same zip.
  find "$stage" -exec touch -h -d "@$(g log -1 --format=%ct "$COMMIT")" {} +
  command rm -f "$OUT/$ZIP"
  (cd "$stage" && zip -X -r -q "$OUT/$ZIP" Larp INSTALL-UPDATE.txt)
  command rm -rf "$stage"

  local list roots bad
  list="$(unzip -Z1 "$OUT/$ZIP")"
  roots="$(cut -d / -f 1 <<< "$list" | sort -u | tr '\n' ' ')"
  [[ "$roots" == "INSTALL-UPDATE.txt Larp " ]] || die "zip top level is '$roots', not Larp/ and INSTALL-UPDATE.txt"
  bad="$(grep -E '\.(dll|pdb)$|^Larp/bin/(dlss|fsr|D3D12)/' <<< "$list" || true)"
  [[ -z "$bad" ]] || die "zip holds files it must not: $bad"
  printf 'package: %s (%s bytes, %s files)\n' "$OUT/$ZIP" "$(stat -c %s "$OUT/$ZIP")" "$(grep -vc '/$' <<< "$list")"
}

step_notes() {
  load_state
  [[ -f "$OUT/$ZIP" && -f "$OUT/facts.json" ]] || die "no zip in $OUT; run the package step first"
  local flag built=()
  flag="$(unplayed_flag)"
  if [[ "$CI" -eq 1 ]]; then
    local v
    for v in GITHUB_SERVER_URL GITHUB_REPOSITORY GITHUB_RUN_ID; do
      [[ -n "${!v:-}" ]] || die "$v is not set: the notes link the Actions run that built this"
    done
    g cat-file -e "$COMMIT:$WORKFLOW" 2> /dev/null || die "the snapshot $COMMIT has no $WORKFLOW"
    local repo_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY"
    built=(--run-url "$repo_url/actions/runs/$GITHUB_RUN_ID" --workflow-url "$repo_url/blob/$COMMIT/$WORKFLOW")
  fi
  notes_py notes "$OUT/facts.json" ${flag:+"$flag"} "${built[@]}" --template "$TEMPLATE" --zip "$OUT/$ZIP" \
    --exe-sha "$EXE_SHA" --official-zip "$OFFICIAL_ZIP" --out "$OUT/notes.md"
  printf 'notes: %s\n' "$OUT/notes.md"
}

step_release() {
  load_state
  [[ -f "$OUT/$ZIP" && -f "$OUT/notes.md" ]] || die "no zip or notes in $OUT; run package and notes first"
  local want=local
  [[ "$CI" -eq 0 ]] || want=release
  [[ "$MODE" == "$want" ]] || die "the inputs say mode $MODE: this release is not made here"
  [[ "$CI" -eq 1 ]] || played_only
  notes_py check-body "$OUT/notes.md"
  local push=(git -C "$REPO" push origin "$COMMIT:refs/heads/$SNAPSHOT")
  local create=(gh release create "$TAG" "$OUT/$ZIP" --repo "$FORK" --target "$COMMIT"
                --title "$TITLE" --notes-file "$OUT/notes.md" --latest)
  local readback=(gh api "repos/$FORK/releases/tags/$TAG")
  if [[ "$CI" -eq 1 ]]; then
    if gh release view "$TAG" --repo "$FORK" > /dev/null 2>&1; then
      printf 'release: %s exists already; left as it is: https://github.com/%s/releases/tag/%s\n' "$TAG" "$FORK" "$TAG"
      return
    fi
  else
    remote_absent
  fi
  if [[ "$PUBLISH" -eq 0 ]]; then
    echo 'release: dry run; with --publish it runs, then compares the read-back with notes.md and the zip:'
    [[ "$CI" -eq 1 ]] || show "${push[@]}"
    show "${create[@]}"
    show "${readback[@]}"
    return
  fi
  [[ "$CI" -eq 1 ]] || "${push[@]}"
  gh "${create[@]:1}"
  gh "${readback[@]:1}" > "$OUT/readback.json"
  notes_py readback "$OUT/readback.json" --notes "$OUT/notes.md" --zip "$OUT/$ZIP"
  printf 'release: published %s: https://github.com/%s/releases/tag/%s\n' "$TAG" "$FORK" "$TAG"
}

step_push() {
  load_state
  [[ -n "$COMMIT" ]] || die "no inputs commit in $STATE; run the inputs step first"
  [[ "$MODE" != local ]] || die "the inputs say mode local (released from here): push with the ci step"
  remote_absent
  local push=(git -C "$REPO" push origin "$COMMIT:refs/heads/$SNAPSHOT")
  local runs="https://github.com/$FORK/actions/workflows/fork-release.yml?query=branch%3A$SNAPSHOT"
  if [[ "$PUBLISH" -eq 0 ]]; then
    echo 'push: dry run; with --publish it pushes the snapshot, and the workflow takes it from there:'
    show "${push[@]}"
    return
  fi
  "${push[@]}"
  printf 'push: %s is on origin (mode %s); the run: %s\n' "$SNAPSHOT" "$MODE" "$runs"
}

if [[ "$CI" -eq 1 ]]; then
  case "$STEP" in
    check) step_check_ci ;;
    package) step_package ;;
    notes) step_notes ;;
    release) step_release ;;
  esac
  exit 0
fi
MODE=local
[[ "$STEP" != ci ]] || MODE=release
[[ "$BUILD_ONLY" -eq 0 ]] || MODE="build-only"
case "$STEP" in
  check) step_check ;;
  inputs) step_inputs ;;
  package) step_package ;;
  notes) step_notes ;;
  release) step_release ;;
  push) step_push ;;
  all) step_check && step_inputs && step_package && step_notes && step_release ;;
  ci) step_check && step_inputs && step_push ;;
esac
