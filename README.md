# nix-pin-check

**Is the upstream fix already in my flake.lock?**

A small Python command-line tool for checking whether an upstream GitHub pull request's merge commit (or a specific commit SHA) is an ancestor of a locked Nix flake input. Useful when deciding whether a temporary package override or patch can be removed.

No runtime dependencies, no Nix installation required, and no changes to your lockfile.

## Use it

Python 3.10+ is sufficient. From your configuration's directory:

```sh
python3 /path/to/nix-pin-check/nix_pin_check.py --pr 607650
```

Or install locally from this repository:

```sh
python3 -m pip install .
nix-pin-check --lock ~/config/flake.lock --pr 607650
```

By default the tool reads `./flake.lock` and resolves the `nixpkgs` root input. A differently named input or nested follows path can be selected explicitly:

```sh
nix-pin-check --input nixpkgs-unstable --pr 607650
nix-pin-check --input home-manager/nixpkgs --commit 71f7d8940d87b4f5940ca1acaa635d464f3cba89
```

You can also check a public revision without a lockfile:

```sh
nix-pin-check --rev 71f7d8940d87b4f5940ca1acaa635d464f3cba89 --pr 607650
```

This example checks the merged [Nixpkgs devenv fix #607650](https://github.com/NixOS/nixpkgs/pull/607650) against the exact merge commit, so the pin includes the fix. Before removing a workaround, run the relevant build or tests at your actual pin.

## Script it

```sh
nix-pin-check --pr 607650 --json
```

The JSON result includes the pinned repository and revision, fix commit, comparison status, exact inclusion Boolean, ahead/behind counts, and a clickable GitHub comparison URL. Use the exit code:

| Code | Meaning |
|---:|---|
| 0 | Fix commit is an ancestor of (or identical to) the pin |
| 1 | Fix commit is not an ancestor of the pin |
| 2 | Unknown or invalid check: e.g. unmerged PR, unsupported input, unavailable API |

Do not interpret exit 2 as a negative result. In JSON mode, unknown results return `contains_commit: null` and an error message.

Optional: export a scoped GitHub token as `GH_TOKEN` or `GITHUB_TOKEN` for API rate limits or authorized private repositories. Tokens are sent only to the GitHub API and never printed. Without a token, the tool works with public repositories subject to unauthenticated rate limits.

## What it checks

1. Resolve the requested lock input, including root-relative `follows` paths, to its `locked.owner`, `locked.repo`, and exact `locked.rev`.
2. For a PR, read GitHub's recorded merge SHA after confirming the PR actually merged. For a direct commit, use the supplied exact SHA.
3. Call the GitHub [compare endpoint](https://docs.github.com/en/rest/commits/commits?apiVersion=2022-11-28#compare-two-commits) in the direction **fix...pin**. If the pin is `ahead` or `identical`, the fix commit is included.

It reads the lockfile locally and sends only the selected repository, commit SHA and PR number to GitHub, not the whole lockfile.

### Limitations

- Exact Git ancestry does not establish that the package builds, that the fix survived a later revert, or that an application-level workaround is safe to remove.
- A cherry-picked or otherwise equivalent backport may produce different commit IDs. A diverged or behind result therefore does not establish absence of the underlying semantic fix.
- Only GitHub-backed flake inputs are supported. Non-GitHub inputs, missing revisions, unmerged PRs and API errors are reported as unknown; no ref is silently substituted.
- For PR checks, use the repository that owns the PR and its merged commits. The tool does not infer an upstream from a fork's lockfile.
- The tool does not update `flake.lock`, install packages, remove overrides, or run builds.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

Unit tests cover direct and nested followed inputs, missing/unsupported inputs, cycles, both inclusion directions, divergent ancestry, exact identity, unmerged PRs, and inconsistent API responses. The actual #607650 PR and GitHub comparison endpoint were also checked during development.

MIT licensed.
