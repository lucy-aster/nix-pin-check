"""Check whether an upstream GitHub fix commit is an ancestor of a Nix flake pin."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

SHA = re.compile(r"[0-9a-fA-F]{40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class CheckError(Exception):
    """A check could not establish the requested ancestry."""


@dataclass(frozen=True)
class Pin:
    repository: str
    revision: str


def validate_repo(value: str) -> str:
    if not REPO.fullmatch(value) or any(part in {".", ".."} for part in value.split("/")):
        raise CheckError("repository must have the form OWNER/REPO")
    return value


def validate_sha(value: str) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise CheckError("an exact 40-character commit SHA is required")
    return value.lower()


def lock_pin(lock: dict, input_path: str = "nixpkgs") -> Pin:
    """Resolve a GitHub input, including root-relative Nix follows paths."""
    nodes = lock.get("nodes")
    root = lock.get("root")
    if not isinstance(nodes, dict) or not isinstance(root, str) or root not in nodes:
        raise CheckError("invalid flake.lock: missing root or nodes")

    def resolve(node: str, parts: tuple[str, ...], visiting: frozenset) -> str:
        if not parts:
            return node
        key = (node, parts)
        if key in visiting:
            raise CheckError("cycle while resolving followed inputs")
        inputs = nodes.get(node, {}).get("inputs", {})
        if parts[0] not in inputs:
            raise CheckError(f"input {parts[0]!r} not found in lock node {node!r}")
        ref = inputs[parts[0]]
        if isinstance(ref, str):
            if ref not in nodes:
                raise CheckError(f"lock node {ref!r} does not exist")
            target = ref
        elif isinstance(ref, list) and all(isinstance(p, str) and p for p in ref):
            # Follows arrays are paths relative to the root, not node IDs.
            target = resolve(root, tuple(ref), visiting | {key})
        else:
            raise CheckError("invalid lock input reference")
        return resolve(target, parts[1:], visiting | {key})

    parts = tuple(input_path.split("/"))
    if not parts or not all(parts):
        raise CheckError("input path must contain nonempty slash-separated names")
    node = resolve(root, parts, frozenset())
    locked = nodes[node].get("locked", {})
    if locked.get("type") != "github":
        raise CheckError("only GitHub-backed locked inputs are supported")
    return Pin(validate_repo(f"{locked.get('owner', '')}/{locked.get('repo', '')}"),
               validate_sha(locked.get("rev", "")))


class GitHub:
    """Minimal GitHub REST client. Tokens are optional and never logged."""

    def __init__(self, token: str | None = None, timeout: int = 30):
        self.token = token
        self.timeout = timeout

    def get(self, path: str) -> dict:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "nix-pin-check/0.1",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(f"https://api.github.com/{path}", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429) and exc.headers.get("X-RateLimit-Remaining") == "0":
                raise CheckError("GitHub API rate limit exhausted; retry later or set GH_TOKEN") from exc
            raise CheckError(f"GitHub API returned HTTP {exc.code}; check repository and commit access") from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise CheckError("could not read the GitHub API response") from exc

    def merged_pr(self, repo: str, number: int) -> dict:
        if number < 1:
            raise CheckError("PR number must be positive")
        pr = self.get(f"repos/{validate_repo(repo)}/pulls/{number}")
        if not pr.get("merged"):
            raise CheckError(f"PR #{number} has not merged; no merged fix commit to check")
        return {"number": number, "merge_sha": validate_sha(pr.get("merge_commit_sha")),
                "title": pr.get("title", ""), "merged_at": pr.get("merged_at")}

    def compare(self, repo: str, fix: str, pin: str) -> dict:
        # GitHub compares base...head, so compare fix...pin, NOT pin...fix.
        # per_page limits commit payload; aggregate ahead/behind counts remain available.
        return self.get(
            f"repos/{validate_repo(repo)}/compare/{validate_sha(fix)}...{validate_sha(pin)}?per_page=1"
        )


def check(pin: Pin, client: GitHub, *, pr: int | None = None,
          commit: str | None = None) -> dict:
    if (pr is None) == (commit is None):
        raise CheckError("provide exactly one PR number or commit SHA")
    repo = validate_repo(pin.repository)
    revision = validate_sha(pin.revision)
    source = client.merged_pr(repo, pr) if pr is not None else None
    fix = source["merge_sha"] if source else validate_sha(commit)
    fix = validate_sha(fix)
    comparison = client.compare(repo, fix, revision)
    status = comparison.get("status")
    ahead, behind = comparison.get("ahead_by"), comparison.get("behind_by")
    if status not in {"ahead", "behind", "diverged", "identical"}:
        raise CheckError("unexpected GitHub comparison status")
    if not all(type(n) is int and n >= 0 for n in (ahead, behind)):
        raise CheckError("invalid GitHub comparison counts")
    if (
        (status == "ahead" and not (ahead > 0 and behind == 0))
        or (status == "behind" and not (ahead == 0 and behind > 0))
        or (status == "diverged" and not (ahead > 0 and behind > 0))
        or (status == "identical" and not (ahead == 0 and behind == 0))
    ):
        raise CheckError("GitHub comparison status disagrees with counts")
    return {
        "repository": repo,
        "pin": revision,
        "fix_commit": fix,
        "pr": source,
        "status": status,
        "contains_commit": status in {"ahead", "identical"},
        "ahead_by": ahead,
        "behind_by": behind,
        "compare_url": f"https://github.com/{repo}/compare/{fix}...{revision}",
        "caveat": "Checks exact commit ancestry, not equivalent backports, reverts, builds or runtime behavior.",
    }


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    pin = parser.add_mutually_exclusive_group()
    pin.add_argument("--lock", type=Path, default=None, help="flake.lock path (default: ./flake.lock)")
    pin.add_argument("--rev", help="explicit full GitHub commit SHA, instead of a lock file")
    parser.add_argument("--input", default="nixpkgs", help="root input or slash-separated nested input path")
    parser.add_argument("--repo", help="GitHub OWNER/REPO for --rev (default: NixOS/nixpkgs)")
    fix = parser.add_mutually_exclusive_group(required=True)
    fix.add_argument("--pr", type=int, help="merged pull request number in the pinned repository")
    fix.add_argument("--commit", help="exact upstream fix commit SHA")
    parser.add_argument("--json", action="store_true", help="machine-readable result")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    try:
        if args.rev:
            if args.input != "nixpkgs":
                raise CheckError("--input is only meaningful with a lock file")
            pin = Pin(validate_repo(args.repo or "NixOS/nixpkgs"), validate_sha(args.rev))
        else:
            if args.repo:
                raise CheckError("--repo can only be used with --rev; repository is inferred from the lock")
            path = args.lock or Path("flake.lock")
            with path.open(encoding="utf-8") as file:
                pin = lock_pin(json.load(file), args.input)
        result = check(pin, GitHub(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")),
                       pr=args.pr, commit=args.commit)
    except (CheckError, OSError, ValueError, TypeError, AttributeError, RecursionError) as exc:
        if args.json:
            print(json.dumps({"contains_commit": None, "error": str(exc)}))
        else:
            print(f"Unable to check: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        yes = "YES" if result["contains_commit"] else "NO"
        print(f"{yes}: {result['repository']} pin {result['pin'][:12]}")
        if result["pr"]:
            print(f"PR #{result['pr']['number']}: {result['pr']['title']}")
        print(f"Fix commit {result['fix_commit'][:12]}: {result['status']} "
              f"(pin ahead {result['ahead_by']}, behind {result['behind_by']})")
        print(result["compare_url"])
        print(result["caveat"])
    return 0 if result["contains_commit"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
