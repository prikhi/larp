#!/usr/bin/python3 -I
"""Texts for a release of a prikhi/play snapshot on prikhi/larp.

Subcommands, each run by bin/publish-play.sh:

- merges: check that the active lines of play-branches.txt are, in order,
  the refs the snapshot merged ("Merge <ref> Into <branch>" commits on its
  first-parent line from the base, as bin/rebuild-play.sh makes them);
  print "<ref> <merged commit>" per line. Exit 1 when they differ.
- cache: the shader cache impact label of base..commit (see facts).
- facts: what the snapshot holds, as JSON (the release tooling's own
  branch, prikhi/fork-release-ci, is not a change and is left out): items
  per merge (upstream branches at the commit merged, upstream PRs, our
  branches with the upstream PR they belong to, a prikhi/harden-<N> branch
  as PR N with the commits it adds to the PR's head, and the upstream PRs
  a branch carries, else the subject of its tip; each PR once, at the line
  about it or else the first line carrying it; an upstream branch, and any
  merge of more than one commit, also says how many commits it adds to
  the base),
  and the shader cache impact against the base release's commit; and,
  from --switches, the help-test lines of the PRs the snapshot carries.
  Reads local git and does read-only GitHub GETs (`gh api`).
- retarget FACTS: the facts of the played commit, given as the snapshot's
  tip (the commit with the release inputs on top of it).
- build-txt: Larp/BUILD.txt for the zip (CRLF, like upstream's).
- install: release/INSTALL.md filled in, as markdown or (--plain) as the
  plain text of the zip's INSTALL-UPDATE.txt.
- notes: the release body: summary, change list, help-test settings (when
  any apply), source and how it was
  built (--run-url and --workflow-url: the Actions run and its workflow
  file; without them, built locally), SHA-256 table, then the install text.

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

The switches file (facts --switches) has one line per setting that helps
test a PR, `#` starting a comment:

    undo <PR> LARP_<NAME>=<value> | <area>
    try <PR> LARP_<NAME>=<value> | <what it does> | <what to watch for>

undo: the value turns the PR's change off; the notes say "If <area> looks
wrong, try it: if that fixes it, the cause is the PR". try: an opt-in
experiment. A line counts only when the snapshot carries the PR; its
variable must then be in the snapshot's tree, or facts stops (the line is
stale).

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
from dataclasses import asdict, dataclass, field, replace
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
# Our branch of upstream PR N with commits on top of the PR's head.
HARDEN_RE: Final = re.compile(rf"^{FORK_OWNER}/harden-(\d+)$")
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
    pr: int = 0  # the upstream PR it names, if it is a PR's item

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
    help: list[Item] = field(default_factory=list)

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
    return Item(
        md=f"[#{n}]({GH_URL}/{UPSTREAM}/pull/{n}) {title}", plain=f"#{n} {plain(title)}", pr=n
    )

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

def commits(n: int) -> str:
    """'n commit' or 'n commits'."""
    return f"{n} commit" if n == 1 else f"{n} commits"

def with_suffix(item: Item, md: str) -> Item:
    """item with md (markdown) appended, and its plain form to the plain text."""
    return replace(item, md=item.md + md, plain=item.plain + plain(md))

def stacked(repo: Path, ref: str, base: str, merged: str, items: list[Item]) -> list[Item]:
    """items with the commits merged adds to base, linked, on the last one.

    Only for an upstream branch (which may add many commits under one name)
    and for any merge of more than one commit.
    """
    n = int(git(repo, "rev-list", "--count", f"{base}..{merged}"))
    if not items or (n <= 1 and not ref.startswith("upstream/")):
        return items
    url = f"{GH_URL}/{UPSTREAM}/compare/{base}...{merged}"
    suffix = f", adding [{commits(n)}]({url}) to the base release"
    return [*items[:-1], with_suffix(items[-1], suffix)]

def pr_refs_in(repo: Path, commit: str) -> dict[str, str]:
    """{upstream-pr/N: tip} for every local upstream PR ref whose tip commit contains."""
    fmt = "--format=%(refname) %(objectname)"
    out = git(repo, "for-each-ref", f"--merged={commit}", fmt, PR_REFS)
    return {
        name.removeprefix("refs/remotes/"): sha
        for name, sha in (line.split() for line in out.splitlines())
    }


def carried_prs(repo: Path, merged: str, base: str) -> dict[int, str]:
    """{N: where merged leaves upstream-pr/N} for the upstream PRs merged carries.

    merged carries PR N when it holds a commit of N's (one neither base nor
    an upstream branch holds) and leaves N's ref at a head the ref had (its
    tip, or one its reflog recorded: the PR moved on since), or at a commit
    that is no other PR's head (the PR took in the branch's commits). A PR
    built on another's commits is not carried by holding only those: the
    branch leaves it at the other PR's head.
    """
    own = git(repo, "rev-list", merged, "--not", base, "--remotes=upstream/*").split()
    if not own:
        return {}
    fmt = "--format=%(refname:lstrip=3) %(objectname)"
    out = git(repo, "for-each-ref", fmt, *(f"--contains={c}" for c in own), PR_REFS)
    leave: dict[int, str] = {}
    heads: dict[int, set[str]] = {}
    for name, tip in (line.split() for line in out.splitlines()):
        if name.isdigit():
            n = int(name)
            leave[n] = git(repo, "merge-base", tip, merged)
            log = git(repo, "reflog", "show", "--format=%H", f"{PR_REFS}{name}")
            heads[n] = {tip, *log.split()}
    return {
        n: at
        for n, at in leave.items()
        if at in heads[n] or not any(at in heads[m] for m in heads if m != n)
    }


@dataclass(frozen=True)
class Line:
    """One ref the snapshot merged, the upstream PR it is about and the others it carries."""

    ref: str
    merged: str
    own: int  # the PR it is about (upstream-pr/N, harden-N, its open PR); 0: none
    pr: dict[str, Any]  # that PR as GitHub returns it
    carried: dict[int, str]  # other PRs it carries: {N: where it leaves N's ref}


_PULLS: dict[int, dict[str, Any]] = {}


def pull(n: int) -> dict[str, Any]:
    """Upstream PR n as GitHub returns it (asked once a run)."""
    if n not in _PULLS:
        _PULLS[n] = gh_api(f"repos/{UPSTREAM}/pulls/{n}")
    return _PULLS[n]


def read_line(repo: Path, ref: str, merged: str, base: str, known: set[int]) -> Line:
    """What one merged ref is about and carries; known PRs are never carried."""
    if ref.startswith("upstream/"):
        return Line(ref, merged, 0, {}, {})
    if ref.startswith("upstream-pr/"):
        n = int(ref.removeprefix("upstream-pr/"))
        return Line(ref, merged, n, pull(n), {})
    branch = ref.removeprefix("origin/")
    own, pr = 0, {}
    if m := HARDEN_RE.match(branch):
        own = int(m.group(1))
        if not git(repo, "for-each-ref", f"{PR_REFS}{own}"):
            die(f"no local upstream-pr/{own} ref for {FORK_OWNER}/harden-{own}: fetch the PR first")
        pr = pull(own)
    elif branch.startswith(f"{FORK_OWNER}/"):
        pulls = gh_api(f"repos/{UPSTREAM}/pulls?head={FORK_OWNER}:{branch}&state=all")
        if pulls:
            pr = next((p for p in pulls if p["state"] == "open"), pulls[0])
            own = int(pr["number"])
    carried = {
        n: at for n, at in carried_prs(repo, merged, base).items() if n != own and n not in known
    }
    return Line(ref, merged, own, pr, carried)


def hardened(repo: Path, n: int, base: str, merged: str) -> Item:
    """The item for our hardening of upstream PR n, merged at merged.

    The branch is the base merged with the PR's head (where merged leaves the
    local upstream-pr/N ref), then our commits: those neither the head nor
    the base hold, merges left out, all after the branch's last merge, which
    the compare link starts from.
    """
    head = git(repo, "merge-base", f"upstream-pr/{n}", merged)
    item = pr_item(n, pull(n))
    k = int(git(repo, "rev-list", "--count", "--no-merges", merged, "--not", head, base))
    if k == 0:
        return item
    last = git(repo, "rev-list", "-1", "--merges", merged, "--not", head, base) or head
    if int(git(repo, "rev-list", "--count", "--no-merges", f"{last}..{merged}")) != k:
        die(
            f"{FORK_OWNER}/harden-{n} has commits of its own before its last merge: rebuild it"
            " as the base merged with the PR's head, then its commits"
        )
    url = f"{GH_URL}/{FORK}/compare/{last}...{merged}"
    return with_suffix(item, f", with hardening from this fork ([{commits(k)}]({url}))")


def line_items(
    repo: Path, line: Line, base: str, listed: set[int], claimed: set[int]
) -> list[Item]:
    """The change-list items for one line, at the commit merged.

    The PRs it carries that no earlier line listed and no line is about come
    first; the PR it is about comes last, with the line's own commits on it:
    "with hardening from this fork" for harden-<N>, else "plus: <tip subject>" when the tip is
    past that PR's head. A line about no PR puts "plus" on the last PR it
    carries, or is "extra change: <tip subject>".
    """
    if line.ref.startswith("upstream/"):
        name = line.ref.removeprefix("upstream/")
        date = git(repo, "log", "-1", "--format=%cs", line.merged)
        label = f"LarpCity {name} at {line.merged[:8]}"
        link = f"[{label}]({GH_URL}/{UPSTREAM}/commit/{line.merged})"
        return [Item(md=f"{link} ({date})", plain=f"{label} ({date})")]
    new = sorted(n for n in line.carried if n not in listed | claimed)
    items = [pr_item(n, pull(n)) for n in new]
    subject = clean(git(repo, "log", "-1", "--format=%s", line.merged))
    plus = f", plus: {subject}"
    if m := HARDEN_RE.match(line.ref.removeprefix("origin/")):
        items.append(hardened(repo, int(m.group(1)), base, line.merged))
    elif line.own:
        own = pr_item(line.own, line.pr)
        head = line.pr.get("head", {}).get("sha", line.merged)
        if not line.ref.startswith("upstream-pr/") and head != line.merged:
            own = with_suffix(own, plus)
        items.append(own)
    elif not items:
        items.append(Item(md=f"extra change: {subject}", plain=f"extra change: {plain(subject)}"))
    elif line.merged not in line.carried.values():
        items[-1] = with_suffix(items[-1], plus)
    return items


LINUX_ENV: Final = "`~/.config/larp/linux.env`"
SWITCH_RE: Final = re.compile(r"^(undo|try)\s+(\d+)\s+(LARP_[A-Z0-9_]+)=(\S+)$")

def help_items(repo: Path, switches: Path, commit: str, carried: set[int]) -> list[Item]:
    """The help-test lines of switches whose PR is in carried: undo lines, then try lines."""
    undo: list[Item] = []
    tries: list[Item] = []
    for no, raw in enumerate(switches.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        head, *texts = (part.strip() for part in line.split("|"))
        m = SWITCH_RE.match(head)
        if m is None or len(texts) != (1 if m.group(1) == "undo" else 2) or not all(texts):
            die(
                f"{switches} line {no}: not 'undo <PR> LARP_<NAME>=<value> | <area>' or"
                " 'try <PR> LARP_<NAME>=<value> | <what it does> | <what to watch for>'"
            )
        kind, n, var, value = m.group(1), int(m.group(2)), m.group(3), m.group(4)
        if n not in carried:
            continue
        found = subprocess.run(
            ["git", "-C", str(repo), "grep", "-q", "-w", "-F", var, commit],
            capture_output=True, check=False,
        )
        if found.returncode != 0:
            die(f"{switches} line {no}: {var} is not in {commit[:12]}, which carries #{n}")
        pr = f"[#{n}]({GH_URL}/{UPSTREAM}/pull/{n})"
        texts = [clean(t) for t in texts]
        if kind == "undo":
            md = (
                f"If {texts[0]} looks wrong, try `{var}={value}` in {LINUX_ENV}:"
                f" if that fixes it, the cause is {pr}."
            )
            undo.append(Item(md=md, plain=plain(md), pr=n))
        else:
            md = (
                f"**Experiment (off by default):** `{var}={value}` in {LINUX_ENV} {texts[0]}."
                f" Watch for {texts[1]}. It comes with {pr}."
            )
            tries.append(Item(md=md, plain=plain(md).replace("**", ""), pr=n))
    return undo + tries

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
    repo, base = Path(a.repo), a.base_commit
    merged = merges(repo, Path(a.list), base, a.commit)
    found = [(r, sha) for r, sha in merged if r not in TOOLING_REFS]
    # PRs the base or an upstream branch line holds whole are never listed.
    known = {int(r.removeprefix("upstream-pr/")) for r in pr_refs_in(repo, base)}
    for ref, sha in found:
        if ref.startswith("upstream/"):
            known |= {int(r.removeprefix("upstream-pr/")) for r in pr_refs_in(repo, sha)}
    lines = [read_line(repo, ref, sha, base, known) for ref, sha in found]
    claimed: set[int] = set()
    for line in lines:
        if line.own in claimed:
            die(f"two lines are about #{line.own}; the second is {line.ref}")
        claimed |= {line.own} - {0}
    for line in lines:
        if HARDEN_RE.match(line.ref.removeprefix("origin/")) and line.carried:
            others = ", ".join(f"#{n}" for n in sorted(line.carried))
            die(
                f"{line.ref} carries {others} besides #{line.own}: a hardened branch is the base"
                " merged with the PR's head, then its own commits"
            )
    items: list[Item] = []
    listed: set[int] = set()
    for line in lines:
        got = line_items(repo, line, base, listed, claimed - {line.own})
        listed |= {i.pr for i in got if i.pr}
        items += stacked(repo, line.ref, base, line.merged, got)
    facts = Facts(
        release=a.release,
        release_url=f"{OFFICIAL_RELEASES}/tag/{a.release}",
        base_commit=a.base_commit,
        commit=a.commit,
        snapshot=a.snapshot,
        snapshot_url=f"{GH_URL}/{FORK}/tree/{a.snapshot}",
        cache=cache_impact(repo, a.base_commit, a.commit),
        items=items,
        help=help_items(repo, Path(a.switches), a.commit, {i.pr for i in items if i.pr}),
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
    d["help"] = [Item(**i) for i in d.get("help", [])]
    return Facts(**d)

GOING_BACK: Final = "Going back"  # the install template's heading

def untested(link: str, going_back: str = GOING_BACK) -> str:
    """The warning for an unplayed snapshot.

    link is the base release as written; going_back is the heading of the
    install text's "Going back" section as that text prints it.
    """
    return (
        "**Not tested locally yet.** This build passed its automated tests and builds,"
        " but has not been run locally yet. If you want a build known to work, use the"
        f" official {link} instead. If something goes wrong, go back as described under"
        f' "{going_back}" below.'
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

def install_md(f: Facts, template: Path, zip_name: str, official_zip: str, exe_sha: str) -> str:
    """The install template with every placeholder filled; exits on a leftover.

    exe_sha is larp.exe's SHA-256, written lower case as sha256sum prints it.
    """
    if GOING_BACK not in template.read_text():
        die(f'{template} has no "{GOING_BACK}" heading for the unplayed warning to point to')
    values = {
        "{exe_sha}": exe_sha.lower(),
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
    md = install_md(f, Path(a.template), a.zip_name, a.official_zip, a.exe_sha)
    if a.unplayed:
        link = f"[LarpCity {f.release}]({f.release_url})"
        # plain_text prints headings upper case: name the heading as printed.
        going_back = GOING_BACK.upper() if a.plain else GOING_BACK
        md = untested(link, going_back).replace("**", "") + "\n\n" + md
    Path(a.out).write_text(plain_text(md) if a.plain else md)

def sha256(path: Path) -> str:
    """Upper-case hex SHA-256 of a file, as upstream's notes write it."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()

def provenance(run_url: str | None, workflow_url: str | None) -> str:
    """How the build was made: the Actions run and its workflow file, or locally."""
    if run_url is None and workflow_url is None:
        return "It was built locally, not by GitHub Actions."
    if run_url is None or workflow_url is None:
        die("--run-url and --workflow-url go together")
    run_id = run_url.rstrip("/").rsplit("/", 1)[-1]
    return (
        f"It was built by [GitHub Actions run {run_id}]({run_url}),"
        f" from [the workflow file]({workflow_url}) at that commit."
    )

def cmd_notes(a: argparse.Namespace) -> None:
    f = load(a.facts)
    zip_path = Path(a.zip)
    base_link = f"[LarpCity {f.release}]({f.release_url})"
    parts = [
        f"## LarpCity `{f.release}` + extra changes: Linux / Proton (unofficial)",
        "",
        *(["> [!WARNING]", f"> {untested(base_link)}", ""] if a.unplayed else []),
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
        *(
            [
                "### Help test",
                "",
                f"Each setting below goes on its own line in {LINUX_ENV} and takes effect"
                " the next time larp starts. Remove the line to go back.",
                "",
                *(f"- {i.md}" for i in f.help),
                "",
            ]
            if f.help
            else []
        ),
        "### Source",
        "",
        f"This build is commit `{f.commit}`, the tip of the branch"
        f" [{f.snapshot}]({f.snapshot_url}). larp is GPL-3.0; that branch is its source.",
        "",
        provenance(a.run_url, a.workflow_url),
        "",
        "### SHA-256",
        "",
        "| File | SHA-256 |",
        "|---|---|",
        f"| `{zip_path.name}` | `{sha256(zip_path)}` |",
        f"| `Larp/bin/larp.exe` | `{a.exe_sha.upper()}` |",
        "",
        install_md(f, Path(a.template), zip_path.name, a.official_zip, a.exe_sha).rstrip("\n"),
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
    for opt in ("repo", "list", "commit", "snapshot", "release", "base-commit", "switches", "out"):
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
    for opt in ("template", "zip-name", "official-zip", "exe-sha", "out"):
        s.add_argument(f"--{opt}", required=True)
    s.add_argument("--plain", action="store_true")
    s.add_argument("--unplayed", action="store_true")
    s.set_defaults(run=cmd_install)
    s = sub.add_parser("notes")
    s.add_argument("facts")
    for opt in ("template", "zip", "exe-sha", "official-zip", "out"):
        s.add_argument(f"--{opt}", required=True)
    s.add_argument("--run-url")
    s.add_argument("--workflow-url")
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
