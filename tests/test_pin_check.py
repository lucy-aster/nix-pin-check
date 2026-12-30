import unittest

from nix_pin_check import CheckError, GitHub, Pin, check, lock_pin

BASE = "a" * 40
PIN = "b" * 40
REPO = "NixOS/nixpkgs"


def example_lock():
    return {"root": "root", "nodes": {
        "root": {"inputs": {"nixpkgs": "nixpkgs_2", "other": "other"}},
        "nixpkgs_2": {"locked": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "rev": PIN}},
        "other": {"inputs": {"nixpkgs": ["nixpkgs"]}}
    }}


class FakeGitHub(GitHub):
    def __init__(self, status="ahead", ahead=4, behind=0, merged=True):
        self.data = {"status": status, "ahead_by": ahead, "behind_by": behind}
        self.merged = merged
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        if "/pulls/" in path:
            return {"merged": self.merged, "merge_commit_sha": BASE if self.merged else None,
                    "title": "Fix", "merged_at": "2026-12-26T16:00:00Z"}
        return self.data


class LockTests(unittest.TestCase):
    def test_direct_input(self):
        self.assertEqual(lock_pin(example_lock()), Pin(REPO, PIN))

    def test_nested_input_follows_root(self):
        self.assertEqual(lock_pin(example_lock(), "other/nixpkgs"), Pin(REPO, PIN))

    def test_root_follows(self):
        d = example_lock()
        d["nodes"]["root"]["inputs"]["alias"] = ["other", "nixpkgs"]
        self.assertEqual(lock_pin(d, "alias"), Pin(REPO, PIN))

    def test_follows_cycle(self):
        d = example_lock()
        d["nodes"]["root"]["inputs"]["loop"] = ["loop"]
        with self.assertRaisesRegex(CheckError, "cycle"):
            lock_pin(d, "loop")

    def test_non_github(self):
        d = example_lock()
        d["nodes"]["nixpkgs_2"]["locked"]["type"] = "tarball"
        with self.assertRaisesRegex(CheckError, "GitHub-backed"):
            lock_pin(d)

    def test_invalid_input(self):
        with self.assertRaisesRegex(CheckError, "not found"):
            lock_pin(example_lock(), "missing")


class CompareTests(unittest.TestCase):
    def test_merged_pr_included(self):
        client = FakeGitHub()
        result = check(Pin(REPO, PIN), client, pr=607650)
        self.assertTrue(result["contains_commit"])
        self.assertEqual(client.calls, [
            f"repos/{REPO}/pulls/607650",
            f"repos/{REPO}/compare/{BASE}...{PIN}?per_page=1",
        ])

    def test_older_pin(self):
        result = check(Pin(REPO, PIN), FakeGitHub("behind", 0, 7), commit=BASE)
        self.assertFalse(result["contains_commit"])

    def test_diverged_pin(self):
        result = check(Pin(REPO, PIN), FakeGitHub("diverged", 2, 3), commit=BASE)
        self.assertFalse(result["contains_commit"])

    def test_equal_commit(self):
        client = FakeGitHub("identical", 0, 0)
        result = check(Pin(REPO, BASE), client, commit=BASE)
        self.assertTrue(result["contains_commit"])
        self.assertEqual(result["status"], "identical")
        self.assertEqual(client.calls, [f"repos/{REPO}/compare/{BASE}...{BASE}?per_page=1"])

    def test_unmerged_unknown(self):
        with self.assertRaisesRegex(CheckError, "not merged"):
            check(Pin(REPO, PIN), FakeGitHub(merged=False), pr=5)

    def test_inconsistent_status_unknown(self):
        with self.assertRaisesRegex(CheckError, "disagrees"):
            check(Pin(REPO, PIN), FakeGitHub("ahead", 4, 1), commit=BASE)

    def test_abbreviated_shas_not_allowed(self):
        with self.assertRaisesRegex(CheckError, "40-character"):
            check(Pin(REPO, PIN), FakeGitHub(), commit="abc123")

    def test_both_fix_types_not_allowed(self):
        with self.assertRaisesRegex(CheckError, "exactly one"):
            check(Pin(REPO, PIN), FakeGitHub(), pr=1, commit=BASE)


if __name__ == "__main__":
    unittest.main()
