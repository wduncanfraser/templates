#!/usr/bin/env python3
"""Check that the files the templates share are still the same in every template.

Reads drift.toml, gets each template (a shallow clone of its default branch, or a local checkout with --local),
and compares each check's paths across its repos. Prints a Markdown report of what differs.

Exit status: 0 when nothing differs, 1 on drift, 2 when the check can't run (a clone fails, the manifest is
invalid, a path is missing from every repo, or anything else goes wrong).
"""

from __future__ import annotations

import argparse
import difflib
import re
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPOS = ["kotlin", "go", "rust"]
IMAGE_LINE = re.compile(r"^\s*image:\s*(\S+)")
NAME_LINE = re.compile(r"^\s+name:\s*(\S+)")
SERVICE_LINE = re.compile(r"^  ([A-Za-z0-9._-]+):\s*$")
COMPARE_MODES = ("content", "compose", "networks")


class SetupError(Exception):
    """The check can't run: the manifest or a repo isn't what it expects."""


@dataclass(frozen=True)
class Repo:
    name: str
    github: str
    spec: str


@dataclass(frozen=True)
class Check:
    name: str
    paths: list[str]
    repos: list[str]
    replace_spec: bool = False
    ignore_lines: re.Pattern[str] | None = None
    compare: str = "content"


@dataclass
class Drift:
    """What one check found: a section of the report per drifting path."""

    check: str
    findings: list[str] = field(default_factory=list)


def load_manifest(path: Path) -> tuple[dict[str, Repo], list[Check]]:
    data = tomllib.loads(path.read_text())
    repos = {name: Repo(name, r["github"], r["spec"]) for name, r in data["repos"].items()}
    checks = []
    for c in data["check"]:
        names = c.get("repos", DEFAULT_REPOS)
        unknown = [n for n in names if n not in repos]
        if unknown:
            raise SetupError(f"check {c['name']!r} names unknown repos: {', '.join(unknown)}")
        compare = c.get("compare", "content")
        if compare not in COMPARE_MODES:
            raise SetupError(f"check {c['name']!r} has an unknown compare mode {compare!r}")
        pattern = c.get("ignore_lines")
        checks.append(
            Check(
                name=c["name"],
                paths=c["paths"],
                # Keep the manifest's repo order, so the first repo listed is the reference.
                repos=[n for n in repos if n in names],
                replace_spec=c.get("replace_spec", False),
                ignore_lines=re.compile(pattern) if pattern else None,
                compare=compare,
            )
        )
    return repos, checks


def normalize(text: str, check: Check, repo: Repo) -> list[str]:
    """The lines of a file as the check compares them."""
    if check.replace_spec:
        text = text.replace(repo.spec, "{spec}")
    lines = text.splitlines(keepends=True)
    if check.compare == "compose":
        return compose_services(lines) + compose_images(lines) + compose_networks(lines)
    if check.compare == "networks":
        return compose_networks(lines)
    if check.ignore_lines:
        lines = [line for line in lines if not check.ignore_lines.search(line)]
    return lines


def compose_services(lines: list[str]) -> list[str]:
    """The names of a compose file's top-level `services:`, one line each."""
    names, inside = set(), False
    for line in lines:
        if line and not line[0].isspace() and not line.startswith("#"):
            inside = line.rstrip() == "services:"
        elif inside and (m := SERVICE_LINE.match(line)):
            names.add(f"service: {m.group(1)}\n")
    return sorted(names)


def compose_images(lines: list[str]) -> list[str]:
    """The set of `image:` values in a compose file, one line each."""
    return sorted({f"image: {m.group(1)}\n" for line in lines if (m := IMAGE_LINE.match(line))})


def compose_networks(lines: list[str]) -> list[str]:
    """The `name:` of each network in a compose file's top-level `networks:` section, one line each."""
    names, inside = set(), False
    for line in lines:
        if line and not line[0].isspace() and not line.startswith("#"):
            inside = line.rstrip() == "networks:"
        elif inside and (m := NAME_LINE.match(line)):
            names.add(f"network: {m.group(1)}\n")
    return sorted(names)


def tracked_files(checkout: Path, path: str) -> list[str]:
    """The files at a path (a file or a directory), relative to the path: the ones git tracks, and new ones it
    doesn't ignore, so a local checkout's uncommitted files count too. A tracked file deleted from a local checkout
    is left out, so it counts as missing."""
    out = subprocess.run(
        ["git", "-C", str(checkout), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", path],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    files = sorted({f for f in out.split("\0") if f and (checkout / f).is_file()})
    if files == [path]:
        return [""]
    prefix = path.rstrip("/") + "/"
    return sorted(f.removeprefix(prefix) for f in files)


def compare_path(check: Check, path: str, repos: dict[str, Repo], checkouts: dict[str, Path]) -> list[str]:
    """Compare one path across the check's repos. Returns a report section per difference."""
    names = check.repos
    actual = {n: repos[n].spec if path == "{spec}" else path for n in names}
    files = {n: tracked_files(checkouts[n], actual[n]) for n in names}
    if not any(files.values()):
        raise SetupError(f"{path} isn't in any of {', '.join(names)}")

    findings = []
    for name in names:
        if not files[name]:
            findings.append(f"- `{path}` is missing from {name}.\n")
    # A repo without the path is reported once, above; the others are compared file by file.
    having = [n for n in names if files[n]]
    every = sorted(set().union(*files.values()))
    for rel in every:
        present = [n for n in having if rel in files[n]]
        shown = path if rel == "" else f"{path.rstrip('/')}/{rel}"
        if len(present) != len(having):
            missing = [n for n in having if n not in present]
            findings.append(f"- `{shown}` is in {', '.join(present)} but not {', '.join(missing)}.\n")
            continue
        base = present[0]
        base_lines = read(checkouts[base], actual[base], rel, check, repos[base])
        for other in present[1:]:
            lines = read(checkouts[other], actual[other], rel, check, repos[other])
            if lines != base_lines:
                before = f"{base}/{file_path(actual[base], rel)}"
                after = f"{other}/{file_path(actual[other], rel)}"
                diff = "".join(difflib.unified_diff(base_lines, lines, before, after))
                if not diff.endswith("\n"):
                    diff += "\n"
                findings.append(f"- `{after.split('/', 1)[1]}` in {other} differs from {base}:\n\n```diff\n{diff}```\n")
    return findings


def file_path(path: str, rel: str) -> str:
    return path if rel == "" else f"{path.rstrip('/')}/{rel}"


def read(checkout: Path, path: str, rel: str, check: Check, repo: Repo) -> list[str]:
    return normalize((checkout / file_path(path, rel)).read_text(), check, repo)


def run_checks(repos: dict[str, Repo], checks: list[Check], checkouts: dict[str, Path]) -> list[Drift]:
    drifts = []
    for check in checks:
        drift = Drift(check.name)
        for path in check.paths:
            drift.findings.extend(compare_path(check, path, repos, checkouts))
        if drift.findings:
            drifts.append(drift)
    return drifts


def report(drifts: list[Drift], limit: int | None = None) -> str:
    """The Markdown report. With a limit (in characters), findings past it are counted but not shown."""
    if not drifts:
        return "No drift: every shared file matches.\n"
    count = sum(len(d.findings) for d in drifts)
    out = f"{count} shared {'file differs' if count == 1 else 'files differ'}.\n"
    left_out = 0
    for drift in drifts:
        shown = []
        for finding in drift.findings:
            if limit is not None and len(out) + sum(map(len, shown)) + len(finding) > limit:
                left_out += 1
            else:
                shown.append(finding)
        if shown:
            out += f"\n### {drift.check}\n\n" + "\n".join(shown)
    if left_out:
        out += f"\n{left_out} more not shown here: the full report is in the run's log.\n"
    return out


def clone(repo: Repo, into: Path) -> Path:
    target = into / repo.name
    result = subprocess.run(
        ["git", "clone", "--quiet", "--depth", "1", f"https://github.com/{repo.github}.git", str(target)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SetupError(f"cloning {repo.github} failed: {result.stderr.strip()}")
    return target


def local_checkouts(repos: dict[str, Repo], parent: Path) -> dict[str, Path]:
    checkouts = {}
    for repo in repos.values():
        path = parent / repo.github.split("/")[-1]
        if not (path / ".git").exists():
            raise SetupError(f"no checkout of {repo.github} at {path}")
        checkouts[repo.name] = path
    return checkouts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", type=Path, default=ROOT / "drift.toml")
    parser.add_argument(
        "--local",
        type=Path,
        metavar="DIR",
        help="compare checkouts in DIR (named like the GitHub repos) instead of cloning",
    )
    parser.add_argument(
        "--limit",
        type=int,
        metavar="CHARS",
        help="leave out findings that would make the report longer than CHARS (for an issue body)",
    )
    parser.add_argument("--output", type=Path, metavar="FILE", help="also write the report to FILE")
    args = parser.parse_args(argv)
    try:
        repos, checks = load_manifest(args.manifest)
        if args.local:
            drifts = run_checks(repos, checks, local_checkouts(repos, args.local))
        else:
            with tempfile.TemporaryDirectory() as tmp:
                checkouts = {name: clone(repo, Path(tmp)) for name, repo in repos.items()}
                drifts = run_checks(repos, checks, checkouts)
    except SetupError as e:
        print(f"Drift check couldn't run: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001: a failure of the check itself isn't drift (exit 1)
        print(f"Drift check couldn't run: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(report(drifts), end="")
    if args.output:
        args.output.write_text(report(drifts, args.limit))
    return 1 if drifts else 0


if __name__ == "__main__":
    sys.exit(main())
