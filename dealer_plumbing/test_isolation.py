
"""Physical isolation guard: tracked files stay in clean English with no domestic sources.

Vendor names and local machine paths are matched by SHA-256 digest only, so this file never
carries the plaintext tokens it forbids. Paths are compared in POSIX form on every platform.
"""
import hashlib
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
CJK = re.compile("[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]")
TOKEN = re.compile(r"[A-Za-z0-9_.\-]+(?:[./][A-Za-z0-9_.\-]+)*")
SEGMENT = re.compile(r"[A-Za-z0-9]+")
BRANCH_NAME = re.compile(r"[A-Za-z0-9._/-]+")
# SHA-256 of lower-case tokens: domestic market-data vendors, domestic messaging/cloud tooling,
# consumer mail domains, and this machine's workspace locations.
FORBIDDEN_DIGESTS = {
    "bb880b5de83195f76650615b5331a9ae2c94f7f8e1dc0d05e2f6ee48292030ad", "076eb97e10eefb6e7469959a278dd3f1979cdae0e3da9c982cf2c89e49d946fa",
    "3675a8635eac19ea0ce80d5ba929d96dbf8b1478b593fb152f661fbdaa3205f5", "c68393f96714d309d9fefc59cf302a5c5b0bef5f7cc6f9435cf729cc1b4fdbf6",
    "cb4f9267fb864dbd6162123b2a658e82eb0ca1609a163ffa250b05fdf269365f", "3e135931def5eec3aed6b61a4ec299b128b2b82b5076ee945d03d4abd7ea2b03",
    "f54ca2c39469937ca1c8a8993eb05c074bc8a50ca07e3e0b5138eaaf1c9a59b1", "22484c375ae1e0605305fdcafb40ba177b9410f7d3501fe12232fa9d52ba2975",
    "55d27184dbbc8f532b869a0a5ba495d89ea91e829cb1c28568c491f2bfeea486", "3e0c03880923a4ff8e293aa045b9d9376afbaf0898a3127a4ac2242e1542a4eb",
    "c1adff28035f67f7337edf46a392df14645e9a3e7774d15027729ac82c5c6be1", "f2105a9402cdba00b20994a2fc88d44aea2a3f8b82e630447f7c3d6c98692075",
    "77f3e4bca5e8a0be07cf5ad6c4d2f4bff369c458965e6767f59d4a5aa7edfe7c", "c26ffec4b22723e3eca81a3817a18bb05ddbbc1c8ac819987cb4b2cc40ba3377",
    "5ed0d740eb0d2ce6914f0f31415d8fc512dcaa579ff541bcc922459cde90e512", "8d556e55357735d313ba52c325940c390b6bd0ba7d2f080e0ec0c4cdfb93b434",
    "f01ea329ad9fc5d007b0e0442ad991f93b0c4be9f0ee729cffd1194774a1eeaf", "816435ba8654c616c5ee0f3c6aa30e112d8f9d4eacc5d17cb3cbf9ff9ef1c8e5",
    "3b7da2e39caf0119391341148ade6b96403cd66bd84ee5acd2cd238e10724d40", "8d8b6fa96ad925650e5236a974995cce4c550a9de5b1499788d9ac228672401f",
    "5388bc10736a0eff09be2ab9c8369a9c1cd14ef7916dafe4e177da6903aefdec", "6993135a046fe0306f010f7722a8da96e63f1fde090e5241610ccf4aa22dc847",
    "4aaf1d6ed12635e640eabd90fd1faadfe7035c2b320d4961d1a8ccc8106504ea",
}
BINARY_MAGIC = (b"\x89PNG", b"\x00\x00\x00 ftyp", b"\xd0\xcf\x11\xe0", b"GIF8", b"%PDF")
SKIP = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".xls", ".xlsx", ".woff", ".woff2"}
OFFICIAL_HOSTS = {"markets.newyorkfed.org", "home.treasury.gov", "api.fiscaldata.treasury.gov",
                  "fiscaldata.treasury.gov", "www.law.cornell.edu", "www.newyorkfed.org"}


def digest(token):
    return hashlib.sha256(token.lower().encode("utf-8")).hexdigest()


def candidates(text):
    """Whole tokens plus every separator-bounded prefix and segment, all lower-cased.

    Prefixes catch embedded paths and dotted identifiers (``c:/users/<name>/...`` yields
    ``c:/users``; ``api.<vendor>.pro`` and ``import <vendor>.pro`` yield the vendor host) without
    this file ever spelling the forbidden names.
    """
    text = text.lower()
    found = set()
    for token in TOKEN.findall(text):
        found.add(token)
        for position, character in enumerate(token):
            if character in "./:-_":
                found.add(token[:position])
        found.update(SEGMENT.findall(token))
    return found


def tracked_files():
    # Tracked files plus untracked, non-ignored files, so the guard also covers work before it is committed.
    listed = subprocess.run(["git", "ls-files", "-c", "-o", "--exclude-standard", "-z"], cwd=ROOT, capture_output=True,
                            check=True).stdout
    return [ROOT / name.decode("utf-8") for name in listed.split(b"\0") if name]


def text_files():
    return [path for path in tracked_files()
            if path.is_file() and path.suffix.lower() not in SKIP and not path.read_bytes().startswith(BINARY_MAGIC)]


class IsolationTests(unittest.TestCase):
    def test_tracked_files_contain_zero_cjk_characters(self):
        files = text_files()
        self.assertGreater(len(files), 50)
        offenders = {}
        for path in files:
            hits = [number for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if CJK.search(line)]
            if hits:
                offenders[path.relative_to(ROOT).as_posix()] = hits[:5]
        self.assertEqual(offenders, {})

    def test_tracked_files_name_no_domestic_sources_or_local_machine_paths(self):
        offenders = []
        for path in text_files():
            text = path.read_bytes().decode("utf-8").replace("\\", "/").lower()
            for token in candidates(text):
                if digest(token) in FORBIDDEN_DIGESTS:
                    offenders.append(f"{path.relative_to(ROOT).as_posix()}: forbidden token with digest {digest(token)[:12]}")
        self.assertEqual(offenders, [])

    def test_this_file_never_carries_plaintext_tokens(self):
        source = Path(__file__).read_text(encoding="utf-8")
        plaintext = [token for token in candidates(source) if digest(token) in FORBIDDEN_DIGESTS]
        self.assertEqual(plaintext, [])
        self.assertGreaterEqual(len(FORBIDDEN_DIGESTS), 20)

    def test_commit_messages_and_branch_are_english(self):
        log = subprocess.run(["git", "log", "--format=%s", "-20"], cwd=ROOT, capture_output=True, check=True).stdout
        self.assertIsNone(CJK.search(log.decode("utf-8")))
        # Any branch is fine after a merge as long as its name is plain ASCII (empty on a detached HEAD).
        branch = subprocess.run(["git", "branch", "--show-current"], cwd=ROOT, capture_output=True, check=True).stdout
        name = branch.decode("utf-8").strip()
        self.assertTrue(not name or BRANCH_NAME.fullmatch(name), f"Branch name is not ASCII English: {name!r}")

    def test_specs_only_use_official_united_states_hosts(self):
        for path in sorted((ROOT / "dealer_plumbing" / "indicators").glob("*.json")):
            text = path.read_text(encoding="utf-8")
            hosts = set(re.findall(r"https://([^/\"]+)", text))
            self.assertTrue(hosts <= OFFICIAL_HOSTS, (path.name, hosts))


if __name__ == "__main__":
    unittest.main()
