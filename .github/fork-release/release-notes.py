#!/usr/bin/python3 -I
"""Texts for a release of a prikhi/play snapshot on prikhi/larp.

Subcommands, each run by bin/publish-play.sh:

- merges: check that the active lines of play-branches.txt are, in order,
  the refs the snapshot merged ("Merge <ref> Into <branch>" commits on its
  first-parent line from the base, as bin/rebuild-play.sh makes them);
  print "<ref> <merged commit>" per line. Exit 1 when they differ.
- cache: the shader cache impact label of base..commit (see facts).
- facts: what the snapshot holds, as JSON (the release tooling's own
  branch, prikhi/fork-release-ci, is not a change and is left out): one item per merge (upstream
  branches at the commit merged, upstream PRs, our branches with the
  upstream PR they belong to, else the upstream PRs they carry and the
  subject of the merged commit), and the
  shader cache impact against the base release's commit. Reads local git and does
  read-only GitHub GETs (`gh api`).
- retarget FACTS: the facts of the played commit, given as the snapshot's
  tip (the commit with the release inputs on top of it).
- build-txt: Larp/BUILD.txt for the zip (CRLF, like upstream's).
- install: release/INSTALL.md filled in, as markdown or (--plain) as the
  plain text of the zip's INSTALL-UPDATE.txt.
- notes: the release body: summary, change list, source, SHA-256 table,
  then the install text.

build-txt, install and notes take --unplayed for a snapshot nobody ran
before its release: each text then says so first (BUILD.txt: after the
unofficial line) and points to the base release as the known-good build.
- check-body FILE: exit 1 if FILE breaks the no-notify rules below.
- readback JSON: exit 1 unless a release as GitHub returns it (the JSON of
  `gh api repos/OWNER/REPO/releases/tags/TAG`) has the notes as its body,
  the zip as its only asset (same name and size), and is neither a draft
  nor a pre-release.

The release body must not notify anyone upstream: no `@`, no bare `#N`
(every `#N` sits in a markdown link label) and no `owner/repo#N`.
Text from GitHub (PR titles, commit subjects) is rewritten to keep it so.

Environment: PUBLISH_GH overrides the gh command (default
`nix shell nixpkgs#gh -c gh`), for tests.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import textwrap
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Final, NoReturn

UPSTREAM: Final = "larpcity/larp"
FORK_OWNER: Final = "prikhi"
FORK: Final = f"{FORK_OWNER}/larp"
GH_URL: Final = "https://github.com"
OFFICIAL_RELEASES: Final = f"{GH_URL}/{UPSTREAM}/releases"
# Upstream's FULL rule (docs/releases.md, pr-guardrails.yml).
SHADER_PATHS: Final = ("crates/larp-shader", "crates/larp-gpu/src/shader_cache.rs", "shaders")
PIPELINE_PATHS: Final = ("crates/larp-gpu/src/pipeline/",)
# Merged into play only to carry the release workflow: not a change.
TOOLING_REFS: Final = ("prikhi/fork-release-ci", "origin/prikhi/fork-release-ci")
CACHE_TEXT: Final = {
    "FULL": (
        "Shader cache: the first start after updating rebuilds the shader cache."
        " It is slow, but only once."
    ),
    "PARTIAL or FULL possible": (
        "Shader cache: the first start after updating may rebuild some or all of"
        " the shader cache. It can be slow, but only once."
    ),
    "probably none": (
        "Shader cache: the shader cache should be reused, so the first start"
        " should take the usual time."
    ),
}

LINK_RE: Final = re.compile(r"\[[^\]]*\]\([^)\s]*\)")
REPO_REF_RE: Final = re.compile(r"\b([\w.-]+/[\w.-]+)#(\d+)\b")
BARE_REF_RE: Final = re.compile(r"(?<![\w/])#(\d+)\b")
PLACEHOLDER_RE: Final = re.compile(r"\{[a-z_]+\}")


@dataclass(frozen=True)
class Item:
    """One line of the change list: markdown for the notes, plain for BUILD.txt."""

    md: str
    plain: str


@dataclass(frozen=True)
class Facts:
    """What a snapshot holds; written by `facts`, read by the other subcommands."""

    release: str
    release_url: str
    base_commit: str
    commit: str
    snapshot: str
    snapshot_url: str
    cache: str
    items: list[Item]


def die(msg: str) -> NoReturn:
    """Print msg as this script's error and exit 1."""
    sys.exit(f"release-notes: {msg}")


def git(repo: Path, *args: str) -> str:
    """Output of `git -C repo args`, stripped; exits on failure."""
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        die(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def gh_api(path: str) -> Any:
    """JSON of a GitHub GET through gh (PUBLISH_GH: a stand-in, for tests)."""
    cmd = shlex.split(os.environ.get("PUBLISH_GH") or "nix shell nixpkgs#gh -c gh")
    r = subprocess.run([*cmd, "api", path], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        die(f"gh api {path} failed: {r.stderr.strip()}")
    return json.loads(r.stdout)


def clean(text: str) -> str:
    """Text from GitHub made safe for the body: no `@`, no autolinked refs."""
    text = text.replace("@", "").replace("[", "(").replace("]", ")")

    def repo_ref(m: re.Match[str]) -> str:
        repo, n = m.group(1), m.group(2)
        if repo == UPSTREAM:
            return f"[#{n}]({GH_URL}/{UPSTREAM}/issues/{n})"
        return f"[{repo} issue {n}]({GH_URL}/{repo}/issues/{n})"

    text = REPO_REF_RE.sub(repo_ref, text)
    issue_link = rf"[#\1]({GH_URL}/{UPSTREAM}/issues/\1)"
    out, pos = [], 0
    for link in LINK_RE.finditer(text):
        out.append(BARE_REF_RE.sub(issue_link, text[pos : link.start()]))
        out.append(link.group(0))
        pos = link.end()
    out.append(BARE_REF_RE.sub(issue_link, text[pos:]))
    return "".join(out)


def plain(md: str) -> str:
    """Markdown as plain text: links written as `label (url)`, no backticks."""
    text = LINK_RE.sub(lambda m: _link_plain(m.group(0)), md)
    return text.replace("`", "")


def _link_plain(link: str) -> str:
    label, url = link[1:-1].split("](", 1)
    return label if label == url else f"{label} ({url})"


def violations(body: str) -> list[str]:
    """Ways body could notify upstream people or PRs; empty when it is clean."""
    found = []
    if "@" in body:
        found.append("contains @")
    if m := REPO_REF_RE.search(body):
        found.append(f"owner/repo#N reference: {m.group(0)}")
    if m := BARE_REF_RE.search(LINK_RE.sub("", body)):
        found.append(f"#N outside a link label: {m.group(0)}")
    return found


def active_lines(listing: Path) -> tuple[str, list[str]]:
    """The base ref and the other refs of play-branches.txt, in order."""
    base, refs = "", []
    for raw in listing.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("base:"):
            if base:
                die(f"more than one base: line in {listing}")
            base = line.removeprefix("base:").strip()
        else:
            refs.append(line)
    if not base:
        die(f"no base: line in {listing}")
    return base, refs


def pr_item(n: int, pr: dict[str, Any]) -> Item:
    """A change-list item for upstream PR n: its link and title, no author."""
    title = clean(pr["title"])
    return Item(md=f"[#{n}]({GH_URL}/{UPSTREAM}/pull/{n}) {title}", plain=f"#{n} {plain(title)}")


MERGE_RE: Final = re.compile(r"^Merge (\S+) Into \S+$")


def merges(repo: Path, listing: Path, base: str, commit: str) -> list[tuple[str, str]]:
    """(ref, merged commit) per merge of base..commit, checked against the list."""
    log = git(repo, "log", "--first-parent", "--reverse", "--format=%P%x09%s", f"{base}..{commit}")
    found = []
    for line in log.splitlines():
        parents, subject = line.split("\t", 1)
        m, ps = MERGE_RE.match(subject), parents.split()
        if m is None or len(ps) != len(("first", "merged")):
            die(f"{commit} has a first-parent commit that is not a play merge: {subject}")
        found.append((m.group(1), ps[1]))
    _, refs = active_lines(listing)
    if [r for r, _ in found] != refs:
        die(
            f"the list ({', '.join(refs) or 'nothing'}) is not what {commit[:12]} merged"
            f" ({', '.join(r for r, _ in found) or 'nothing'})"
        )
    return found


PR_REFS: Final = "refs/remotes/upstream-pr/"


def pr_refs_in(repo: Path, commit: str) -> dict[str, str]:
    """{upstream-pr/N: tip} for every local upstream PR ref whose tip commit contains."""
    fmt = "--format=%(refname) %(objectname)"
    out = git(repo, "for-each-ref", f"--merged={commit}", fmt, PR_REFS)
    return {
        name.removeprefix("refs/remotes/"): sha
        for name, sha in (line.split() for line in out.splitlines())
    }


def ref_items(repo: Path, ref: str, merged: str, known: set[str]) -> list[Item]:
    """The change-list items for one ref the snapshot merged, at the commit merged.

    One of our branches without its own upstream PR is named by the upstream
    PRs it carries (local upstream-pr refs it contains that are not in known:
    the base, the upstream branches and the PRs listed on their own), plus
    the subject of its tip when that is not a PR's head.
    """
    if ref.startswith("upstream-pr/"):
        n = int(ref.removeprefix("upstream-pr/"))
        return [pr_item(n, gh_api(f"repos/{UPSTREAM}/pulls/{n}"))]
    if ref.startswith("upstream/"):
        name = ref.removeprefix("upstream/")
        date = git(repo, "log", "-1", "--format=%cs", merged)
        label = f"LarpCity {name} at {merged[:8]}"
        link = f"[{label}]({GH_URL}/{UPSTREAM}/commit/{merged})"
        return [Item(md=f"{link} ({date})", plain=f"{label} ({date})")]
    branch = ref.removeprefix("origin/")
    if branch.startswith(f"{FORK_OWNER}/"):
        pulls = gh_api(f"repos/{UPSTREAM}/pulls?head={FORK_OWNER}:{branch}&state=all")
        if pulls:
            pr = next((p for p in pulls if p["state"] == "open"), pulls[0])
            return [pr_item(int(pr["number"]), pr)]
    subject = clean(git(repo, "log", "-1", "--format=%s", merged))
    carried = {r: sha for r, sha in pr_refs_in(repo, merged).items() if r not in known}
    if not carried:
        return [Item(md=f"extra change: {subject}", plain=f"extra change: {plain(subject)}")]
    numbers = sorted(int(r.removeprefix("upstream-pr/")) for r in carried)
    items = [pr_item(n, gh_api(f"repos/{UPSTREAM}/pulls/{n}")) for n in numbers]
    if merged not in carried.values():
        last = items[-1]
        tip = f", plus: {subject}"
        items[-1] = Item(md=last.md + tip, plain=last.plain + plain(tip))
    return items


def cache_impact(repo: Path, base: str, commit: str) -> str:
    """Upstream's cache label for base..commit, never claiming NONE."""
    if git(repo, "diff", "--name-only", f"{base}..{commit}", "--", *SHADER_PATHS):
        return "FULL"
    if git(repo, "diff", "--name-only", f"{base}..{commit}", "--", *PIPELINE_PATHS):
        return "PARTIAL or FULL possible"
    return "probably none"


def cmd_cache(a: argparse.Namespace) -> None:
    print(cache_impact(Path(a.repo), a.base_commit, a.commit))


def cmd_merges(a: argparse.Namespace) -> None:
    for ref, sha in merges(Path(a.repo), Path(a.list), a.base_commit, a.commit):
        print(ref, sha)


def cmd_facts(a: argparse.Namespace) -> None:
    repo = Path(a.repo)
    found = merges(repo, Path(a.list), a.base_commit, a.commit)
    known = set(pr_refs_in(repo, a.base_commit)) | {r for r, _ in found}
    for ref, sha in found:
        if ref.startswith("upstream/"):
            known |= set(pr_refs_in(repo, sha))
    facts = Facts(
        release=a.release,
        release_url=f"{OFFICIAL_RELEASES}/tag/{a.release}",
        base_commit=a.base_commit,
        commit=a.commit,
        snapshot=a.snapshot,
        snapshot_url=f"{GH_URL}/{FORK}/tree/{a.snapshot}",
        cache=cache_impact(repo, a.base_commit, a.commit),
        items=[
            i for r, sha in found if r not in TOOLING_REFS for i in ref_items(repo, r, sha, known)
        ],
    )
    Path(a.out).write_text(json.dumps(asdict(facts), indent=2) + "\n")


def cmd_retarget(a: argparse.Namespace) -> None:
    f = load(a.facts)
    if f.commit != a.expect:
        die(f"{a.facts} describes {f.commit}, not the played commit {a.expect}")
    Path(a.out).write_text(json.dumps(asdict(replace(f, commit=a.commit)), indent=2) + "\n")


def load(path: str) -> Facts:
    """Facts from a `facts` JSON file."""
    d = json.loads(Path(path).read_text())
    d["items"] = [Item(**i) for i in d["items"]]
    return Facts(**d)


def untested(f: Facts, link: str) -> str:
    """The warning for an unplayed snapshot; link is the base release as written."""
    return (
        "**Not tested locally yet.** This build passed its automated tests and builds,"
        " but has not been run locally yet. If you want a build known to work, use the"
        f" official {link} instead. If something goes wrong, go back as described under"
        ' "Going back" below.'
    )


def cmd_build_txt(a: argparse.Namespace) -> None:
    f = load(a.facts)
    lines = [
        f"LarpCity {f.release} + extra changes - Linux/Proton (UPDATE, unofficial)",
        "This is an unofficial build. It is not made or supported by the"
        f" LarpCity team. Official LarpCity builds come only from {OFFICIAL_RELEASES}",
        *(["Tested locally before release: no"] if a.unplayed else []),
        f"Branch: {f.snapshot}",
        f"Source: {f.snapshot_url}",
        f"Commit: {f.commit}",
        f"Based on: LarpCity {f.release} ({f.base_commit})",
        "Includes: " + ", ".join(i.plain for i in f.items),
        f"Shader Cache Impact: {f.cache} vs {f.release}",
        f"larp.exe SHA-256: {a.exe_sha.upper()}",
    ]
    Path(a.out).write_bytes(("\r\n".join(lines) + "\r\n").encode())


def install_md(f: Facts, template: Path, zip_name: str, official_zip: str) -> str:
    """The install template with every placeholder filled; exits on a leftover."""
    values = {
        "{release}": f.release,
        "{release_url}": f.release_url,
        "{zip}": zip_name,
        "{official_zip}": official_zip,
        "{cache_impact}": CACHE_TEXT[f.cache],
    }
    text = template.read_text()
    for key, value in values.items():
        text = text.replace(key, value)
    if m := PLACEHOLDER_RE.search(text):
        die(f"unknown placeholder {m.group(0)} in {template}")
    return text


ENTRY_RE: Final = re.compile(r"^(- |\d+\. )")


def plain_text(md: str, width: int = 72) -> str:
    """The install markdown as the zip's plain INSTALL-UPDATE.txt, rewrapped.

    Headings become upper-case titles; each paragraph or list entry is joined
    and wrapped again (filled-in names change line lengths); a line that was
    a code span on its own stays as it is, so a command can be copied.
    """
    out: list[str] = []
    entry: list[str] = []

    def flush() -> None:
        if entry:
            text = " ".join(entry)
            first = ENTRY_RE.match(text)
            hang = " " * len(first.group(0)) if first else ""
            out.extend(textwrap.wrap(text, width, subsequent_indent=hang, break_on_hyphens=False))
            entry.clear()

    for line in md.splitlines():
        stripped = line.strip()
        if line.startswith("#"):
            flush()
            title = line.lstrip("#").strip()
            out += [title.upper(), "=" * len(title)]
        elif not stripped:
            flush()
            out.append("")
        elif stripped.startswith("`") and stripped.endswith("`") and not entry:
            out.append(plain(stripped))
        else:
            if ENTRY_RE.match(stripped):
                flush()
            entry.append(plain(stripped))
    flush()
    return "\n".join(out) + "\n"


def cmd_install(a: argparse.Namespace) -> None:
    f = load(a.facts)
    md = install_md(f, Path(a.template), a.zip_name, a.official_zip)
    if a.unplayed:
        link = f"[LarpCity {f.release}]({f.release_url})"
        md = untested(f, link).replace("**", "") + "\n\n" + md
    Path(a.out).write_text(plain_text(md) if a.plain else md)


def sha256(path: Path) -> str:
    """Upper-case hex SHA-256 of a file, as upstream's notes write it."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def cmd_notes(a: argparse.Namespace) -> None:
    f = load(a.facts)
    zip_path = Path(a.zip)
    base_link = f"[LarpCity {f.release}]({f.release_url})"
    parts = [
        f"## LarpCity `{f.release}` + extra changes: Linux / Proton (unofficial)",
        "",
        *(["> [!WARNING]", f"> {untested(f, base_link)}", ""] if a.unplayed else []),
        "> - **Unofficial build.** It is not made or supported by the LarpCity team, so please"
        " do not report problems with it to them."
        f" Official LarpCity builds come only from {OFFICIAL_RELEASES}.",
        f"> - **Built on {base_link}.** You need that release installed first.",
        "> - **Shader cache:** " + CACHE_TEXT[f.cache].removeprefix("Shader cache: "),
        f"> - **Download:** `{zip_path.name}`, an UPDATE zip: extract it into the folder"
        " that *contains* your `Larp` folder.",
        "",
        "### What's in it",
        "",
        f"- Built on {base_link}",
        *(f"- {i.md}" for i in f.items),
        "",
        "### Source",
        "",
        f"This build is commit `{f.commit}`, the tip of the branch"
        f" [{f.snapshot}]({f.snapshot_url}). larp is GPL-3.0; that branch is its source.",
        "",
        "### SHA-256",
        "",
        "| File | SHA-256 |",
        "|---|---|",
        f"| `{zip_path.name}` | `{sha256(zip_path)}` |",
        f"| `Larp/bin/larp.exe` | `{a.exe_sha.upper()}` |",
        "",
        install_md(f, Path(a.template), zip_path.name, a.official_zip).rstrip("\n"),
    ]
    body = "\n".join(parts) + "\n"
    if bad := violations(body):
        die("the notes would notify upstream: " + "; ".join(bad))
    Path(a.out).write_text(body)


def cmd_check_body(a: argparse.Namespace) -> None:
    if bad := violations(Path(a.file).read_text()):
        die("; ".join(bad))


def cmd_readback(a: argparse.Namespace) -> None:
    got = json.loads(Path(a.json).read_text())
    want_body = Path(a.notes).read_text()
    zip_path = Path(a.zip)
    wrong = []
    # GitHub may hand the body back with CRLF line ends.
    if got.get("body", "").replace("\r\n", "\n").rstrip() != want_body.rstrip():
        wrong.append("body differs from the notes")
    assets = [(x["name"], x["size"]) for x in got.get("assets", [])]
    if assets != [(zip_path.name, zip_path.stat().st_size)]:
        size = zip_path.stat().st_size
        wrong.append(f"assets {assets} are not just {zip_path.name} ({size} bytes)")
    if got.get("draft") or got.get("prerelease"):
        wrong.append("draft or pre-release")
    if wrong:
        die("the published release does not match: " + "; ".join(wrong))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("cache")
    for opt in ("repo", "commit", "base-commit"):
        s.add_argument(f"--{opt}", required=True)
    s.set_defaults(run=cmd_cache)
    s = sub.add_parser("merges")
    for opt in ("repo", "list", "commit", "base-commit"):
        s.add_argument(f"--{opt}", required=True)
    s.set_defaults(run=cmd_merges)
    s = sub.add_parser("facts")
    for opt in ("repo", "list", "commit", "snapshot", "release", "base-commit", "out"):
        s.add_argument(f"--{opt}", required=True)
    s.set_defaults(run=cmd_facts)
    s = sub.add_parser("retarget")
    s.add_argument("facts")
    for opt in ("expect", "commit", "out"):
        s.add_argument(f"--{opt}", required=True)
    s.set_defaults(run=cmd_retarget)
    s = sub.add_parser("build-txt")
    s.add_argument("facts")
    for opt in ("exe-sha", "out"):
        s.add_argument(f"--{opt}", required=True)
    s.add_argument("--unplayed", action="store_true")
    s.set_defaults(run=cmd_build_txt)
    s = sub.add_parser("install")
    s.add_argument("facts")
    for opt in ("template", "zip-name", "official-zip", "out"):
        s.add_argument(f"--{opt}", required=True)
    s.add_argument("--plain", action="store_true")
    s.add_argument("--unplayed", action="store_true")
    s.set_defaults(run=cmd_install)
    s = sub.add_parser("notes")
    s.add_argument("facts")
    for opt in ("template", "zip", "exe-sha", "official-zip", "out"):
        s.add_argument(f"--{opt}", required=True)
    s.add_argument("--unplayed", action="store_true")
    s.set_defaults(run=cmd_notes)
    s = sub.add_parser("check-body")
    s.add_argument("file")
    s.set_defaults(run=cmd_check_body)
    s = sub.add_parser("readback")
    s.add_argument("json")
    for opt in ("notes", "zip"):
        s.add_argument(f"--{opt}", required=True)
    s.set_defaults(run=cmd_readback)
    a = p.parse_args()
    a.run(a)


if __name__ == "__main__":
    main()
