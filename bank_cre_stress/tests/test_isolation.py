
"""Physical isolation: every repository file stays in clean English with official US sources only.

Forbidden vendor names, domestic mail domains and country-code suffixes are
stored only as SHA-256 digests so no forbidden token appears in plaintext.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import unittest

REPO = Path(__file__).resolve().parents[2]
MODULE = Path(__file__).resolve().parents[1]
SKIP_PARTS = {".git", "local", "__pycache__", ".venv", "node_modules"}
TEXT_SUFFIXES = {".py", ".json", ".md", ".txt", ".html", ".js", ".css", ".svg", ".yml", ".yaml", ".toml",
                 ".gitignore", ".gitattributes"}
CJK = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*")
HOST = re.compile(r"@([A-Za-z0-9.-]+\.[A-Za-z]{2,})|https?://([A-Za-z0-9.-]+)")
BACKSLASH = "\\"
# Local machine paths are assembled at runtime so this file never carries them literally.
LOCAL_PATHS = re.compile("|".join([
    r"[A-Za-z]:" + BACKSLASH * 2 + "Users" + BACKSLASH * 2, "/" + "Users" + "/", "/" + "home" + "/",
    "orca[/\\\\]workspaces", "Down" + "loads",
]), re.I)
BRANCH_NAME = re.compile(r"^[A-Za-z0-9._/-]+$")
BRAND_EMAIL_DOMAIN = "example.org"
# SHA-256 of lower-case vendor names and hosts, domestic mail domains, and country-code suffixes.
FORBIDDEN_WORDS = frozenset("""
076eb97e10eefb6e7469959a278dd3f1979cdae0e3da9c982cf2c89e49d946fa bb880b5de83195f76650615b5331a9ae2c94f7f8e1dc0d05e2f6ee48292030ad
cb4f9267fb864dbd6162123b2a658e82eb0ca1609a163ffa250b05fdf269365f 22484c375ae1e0605305fdcafb40ba177b9410f7d3501fe12232fa9d52ba2975
db8fd859fb1b398b26890091366163f513657be90238f5458e9499770692c168 69e9cfc870b93c860797153e2b48ac52a0f30f7bcc7fe6e8bf5cdb8121bdea72
3e135931def5eec3aed6b61a4ec299b128b2b82b5076ee945d03d4abd7ea2b03 f54ca2c39469937ca1c8a8993eb05c074bc8a50ca07e3e0b5138eaaf1c9a59b1
5811f2f6532a3e7188fd46a17e12788551cbf2535175991fd07a682477937a92 e2d60baf0de528310bc4138eb66a0182aaf78458055e8777fa7954af71b963fd
55d27184dbbc8f532b869a0a5ba495d89ea91e829cb1c28568c491f2bfeea486 3e0c03880923a4ff8e293aa045b9d9376afbaf0898a3127a4ac2242e1542a4eb
77f3e4bca5e8a0be07cf5ad6c4d2f4bff369c458965e6767f59d4a5aa7edfe7c c1adff28035f67f7337edf46a392df14645e9a3e7774d15027729ac82c5c6be1
f2105a9402cdba00b20994a2fc88d44aea2a3f8b82e630447f7c3d6c98692075 c26ffec4b22723e3eca81a3817a18bb05ddbbc1c8ac819987cb4b2cc40ba3377
dc5c34fc587aa0b1b2d15ce7805e6afb3ca37fb00df9249b4dc92cb32402a2f2 1b1791de099844c521306dc1f01f0a862e2c690bc1869d82b167c44ca03d9003
3885078857a5f84f7bb405eeb694a37ee0eff99ce267888fee0235497644c59d 99ad7cddd1136443b0db1f1f6b92a1551a4fb7da677ba5e9de0a4b8e26768686
6a334d4591f57be51388540642b9e55880656d469fa379ce382dd694b20d3080
""".split())
FORBIDDEN_HOST_SUFFIXES = frozenset("""
ff2082aa78aea80a27cb4fb91f0350153702c16dce790a77f0bb0bfbf6899977 d0443902ca6da64b54b4ce12fee771d8ca4a4db13927fd0947da9ff0ba406104
3aac80678b10437fa14159d706885b4a04321721c6d5aaf86d5aff38daf1cb57 40c7406cbb9cecf57250cae5a76900d94b3e7a761ba15700fa3585b6a6b9051d
4c973104132fe7a9ff6ab983fcab31a95a4b0fc42bcd228dd18601bdf2c02f8b f5b0fc853aaecec42bd91267a0104c6f87902f31d2f29f5770d53e22f44ba88a
225bdee0add91cea1fa71e753afdf333c6b157d686197b3708548f70f93e7d4f f2d7b750d078c5817433c26aef785b54715c29a75db89216df6c22d2bb7ac7cd
""".split())
OFFICIAL_HOSTS = {"api.fdic.gov", "banks.data.fdic.gov", "www.fdic.gov", "api.stlouisfed.org", "fred.stlouisfed.org",
                  "www.usa.gov", "json-schema.org"}
EMAIL = re.compile(r"[\w.+-]+@([\w-]+\.[\w.-]+)")


def digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def forbidden_tokens(text, words=FORBIDDEN_WORDS, suffixes=FORBIDDEN_HOST_SUFFIXES):
    """Return the (redacted) forbidden words and host suffixes found in text."""
    hits = []
    for token in {match.group(0).lower() for match in WORD.finditer(text)}:
        parts = {token, *token.split(".")}
        if any(digest(part) in words for part in parts):
            hits.append("vendor-token#" + digest(token)[:12])
    for match in HOST.finditer(text):
        host = (match.group(1) or match.group(2)).lower()
        labels = host.split(".")
        if host.endswith(BRAND_EMAIL_DOMAIN):
            continue
        if digest(labels[-1]) in suffixes or digest(".".join(labels[-2:])) in suffixes:
            hits.append("host-suffix#" + digest(host)[:12])
    return sorted(hits)


def repository_files():
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                            capture_output=True, text=True, cwd=REPO, check=True).stdout
    for relative in sorted(set(listed.splitlines())):
        path = REPO / relative
        if path.is_file() and not SKIP_PARTS & set(path.parts) and (
                path.suffix.lower() in TEXT_SUFFIXES | LOG_SUFFIXES | SHELL_SUFFIXES or path.name in TEXT_SUFFIXES):
            try:
                yield relative, path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue  # binary or non-UTF-8 assets carry no prose


def module_files():
    """Tracked and untracked text files of this module keyed by git-style relative path."""
    return {relative: text for relative, text in repository_files() if relative.startswith("bank_cre_stress/")}


SCRIPT_SUFFIXES = {".py", ".ps1", ".sh", ".bat", ".cmd", ".md", ".txt", ".log"}
LOG_SUFFIXES = {".log", ".txt"}
SHELL_SUFFIXES = {".ps1", ".sh", ".bat", ".cmd"}


def read_text_any(path):
    """Decode UTF-8, then UTF-16 (PowerShell redirection), then, for logs only, the legacy console code page."""
    raw = path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        if path.suffix.lower() in LOG_SUFFIXES:
            try:
                return raw.decode("gbk")
            except UnicodeDecodeError:
                return None
        return None


MODULE_ROOT = "bank_cre_stress"


def worktree_files():
    """Gitignored text-like files on disk that the git-based scan cannot see.

    Scope: root-level ``.log``, ``.cmd``, ``.bat`` and ``.ps1`` files (a runtime
    ``debug.log`` or an ignored shell helper must be caught wherever it lands)
    plus everything under ``bank_cre_stress/``, including its ignored ``local/``
    helper folder, so no helper script with plaintext forbidden tokens or CJK
    can hide there. Sibling catalogs and host-level gitignored notes (such as a
    host ``CLAUDE.md``) are owned by their own suites and are not walked here;
    every tracked and untracked non-ignored file repository-wide is still
    covered by ``repository_files``. Data caches (JSON, CSV, PNG) are skipped.
    """
    skip_dirs = {".git", "__pycache__", ".venv", "node_modules"}
    for directory, subdirectories, filenames in os.walk(REPO):
        subdirectories[:] = sorted(d for d in subdirectories if d not in skip_dirs)
        parts = Path(directory).resolve().relative_to(REPO).parts
        if parts and parts[0] != MODULE_ROOT:
            subdirectories[:] = []  # never descend into sibling modules or other ignored folders
            continue
        if not parts:
            subdirectories[:] = [d for d in subdirectories if d == MODULE_ROOT]  # only this module below root
        ignored = bool(parts) and any(part in {"local", "outputs"} for part in parts)
        for filename in sorted(filenames):
            path = Path(directory) / filename
            suffix = path.suffix.lower()
            if not parts and suffix not in LOG_SUFFIXES | SHELL_SUFFIXES:
                continue
            if ignored and suffix not in SCRIPT_SUFFIXES:
                continue
            if parts and not ignored and suffix not in TEXT_SUFFIXES | LOG_SUFFIXES | SHELL_SUFFIXES \
                    and filename not in TEXT_SUFFIXES:
                continue
            text = read_text_any(path)
            if text is not None:
                yield path.relative_to(REPO).as_posix(), text


class IsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = dict(repository_files())
        cls.required = module_files()

    def test_repository_files_are_discovered_on_tracked_and_untracked_paths(self):
        self.assertGreater(len(self.files), 80)
        self.assertGreater(len(self.required), 20)
        self.assertIn("bank_cre_stress/indicators/us_banks_noncurrent_cre_rate.json", self.required)

    def test_branch_name_is_ascii(self):
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True,
                                cwd=REPO, check=True).stdout.strip()
        self.assertRegex(branch, BRANCH_NAME)
        self.assertEqual(branch, branch.strip())

    def test_forbidden_token_detector_matches_only_digests(self):
        self.assertEqual(forbidden_tokens("FDIC Call Report data are public domain; contact support@example.org"), [])
        self.assertEqual(forbidden_tokens("See https://api.fdic.gov/banks/financials and https://www.usa.gov"), [])
        # Prove the detector on synthetic rule sets built at runtime, so no real forbidden token is written here.
        words = {digest("examplevendor"), digest("example-host.example")}
        suffixes = {digest("example"), digest("co.example")}
        self.assertEqual(forbidden_tokens("uses ExampleVendor daily", words, suffixes),
                         ["vendor-token#" + digest("examplevendor")[:12]])
        host = "example-host" + ".example"
        self.assertEqual(forbidden_tokens("https://" + host + "/v1", words, suffixes),
                         ["host-suffix#" + digest(host)[:12], "vendor-token#" + digest(host)[:12]])
        tld = ".exam" + "ple"
        self.assertEqual(forbidden_tokens(f"mail someone@mail{tld} and " + "https://" + "www.site.co" + tld, words, suffixes),
                         ["host-suffix#" + digest("mail" + tld)[:12], "host-suffix#" + digest("www.site.co" + tld)[:12]])
        self.assertEqual(forbidden_tokens("https://api.fdic.gov/banks/financials", words, suffixes), [])
        for path in ("C:" + BACKSLASH + "Users" + BACKSLASH + "name", "/" + "Users" + "/name/x",
                     "/" + "home" + "/name", "or" + "ca/workspaces/x", "orca" + BACKSLASH + "workspaces" + "/x",
                     "Down" + "loads" + "/x"):
            self.assertIsNotNone(LOCAL_PATHS.search(path), path)
        self.assertIsNone(LOCAL_PATHS.search("bank_cre_stress/local/panel.json"))
        self.assertTrue(all(len(token) == 64 and token.isascii() for token in FORBIDDEN_WORDS | FORBIDDEN_HOST_SUFFIXES))
        self.assertEqual(len(FORBIDDEN_WORDS), 21)
        self.assertEqual(len(FORBIDDEN_HOST_SUFFIXES), 8)
        source = (MODULE / "tests" / "test_isolation.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"[\u3000-\u30ff\u3400-\u9fff]")
        self.assertEqual(forbidden_tokens(source), [])

    def test_zero_chinese_characters_anywhere_in_the_repository(self):
        offenders = [relative for relative, text in self.files.items() if CJK.search(text)]
        self.assertEqual(offenders, [])

    def test_logs_and_ignored_helper_scripts_on_disk_carry_no_cjk_or_forbidden_tokens(self):
        """debug.log dropped by a browser runtime, scratch scripts in local/: nothing on disk is exempt."""
        on_disk = dict(worktree_files())
        self.assertIn("bank_cre_stress/tests/test_isolation.py", on_disk)
        # Scope: this module plus root-level logs and shell helpers only; sibling modules and host notes are not walked.
        self.assertFalse([p for p in on_disk if "/" in p and not p.startswith(MODULE_ROOT + "/")])
        self.assertFalse([p for p in on_disk if "/" not in p and Path(p).suffix.lower() not in LOG_SUFFIXES | SHELL_SUFFIXES])
        for relative, text in on_disk.items():
            with self.subTest(file=relative):
                self.assertIsNone(CJK.search(text), f"CJK characters in {relative}")
                self.assertEqual(forbidden_tokens(text), [], f"forbidden token in {relative}")
                # Local-machine paths: this module, every log and shell script, and ignored helper scripts.
                if relative.startswith("bank_cre_stress/") or Path(relative).suffix.lower() in LOG_SUFFIXES | SHELL_SUFFIXES:
                    self.assertIsNone(LOCAL_PATHS.search(text), f"local machine path in {relative}")
        # Prove the walk reaches root-level logs and shell helpers that .gitignore would hide ...
        probe_log = REPO / "isolation_probe.log"
        probe_cmd = REPO / "isolation_probe.cmd"
        probe_helper = REPO / "bank_cre_stress" / "local" / "isolation_probe.ps1"
        for probe in (probe_log, probe_cmd, probe_helper):
            probe.parent.mkdir(exist_ok=True)
            self.addCleanup(probe.unlink, True)
            probe.write_text("rem harmless probe\n", encoding="utf-8")
        discovered = {relative for relative, _ in worktree_files()}
        for probe in (probe_log, probe_cmd, probe_helper):
            self.assertIn(probe.relative_to(REPO).as_posix(), discovered)
        probe_log.write_bytes(b"\xff\xfe" + "ok".encode("utf-16-le"))
        self.assertEqual(read_text_any(probe_log), "ok")
        probe_log.write_bytes("ok".encode("gbk"))
        self.assertEqual(read_text_any(probe_log), "ok")
        probe_log.write_bytes(bytes.fromhex("d6d0"))  # one CJK character in the legacy console code page
        self.assertIsNotNone(CJK.search(read_text_any(probe_log)))
        # ... and that a digest-matched token or a local path in an ignored helper script is reported.
        probe_helper.write_text("copy x " + "C:" + BACKSLASH + "Users" + BACKSLASH + "name" + BACKSLASH + "run " + "Down" + "loads" + "\n",
                                encoding="utf-8")
        scanned = dict(worktree_files())
        self.assertIn(probe_helper.relative_to(REPO).as_posix(), scanned)
        self.assertIsNotNone(LOCAL_PATHS.search(scanned[probe_helper.relative_to(REPO).as_posix()]))
        self.assertNotIn("bank_cre_stress/local/panel.json", on_disk)  # data caches are not prose

    def test_no_domestic_sources_mail_domains_or_local_paths_by_digest(self):
        for relative, text in self.files.items():
            with self.subTest(file=relative):
                self.assertEqual(forbidden_tokens(text), [])
                # Local machine paths: enforced for this module, logs and shell helpers; sibling catalogs
                # carry their own isolation suites and may describe such paths in prose.
                if relative.startswith("bank_cre_stress/") or Path(relative).suffix.lower() in LOG_SUFFIXES | {".ps1", ".sh", ".bat", ".cmd"}:
                    self.assertIsNone(LOCAL_PATHS.search(text))

    def test_new_module_is_pure_ascii_english_with_official_sources_only(self):
        self.assertTrue(self.required)
        for relative, text in self.required.items():
            with self.subTest(file=relative):
                self.assertTrue(text.isascii(), "non-ASCII character in " + relative)
                for domain in EMAIL.findall(text):
                    self.assertEqual(domain.lower(), BRAND_EMAIL_DOMAIN)
                for host in re.findall(r"https?://([^/\s\"']+)", text):
                    if host.endswith("example.invalid") or host == "localhost":
                        continue
                    self.assertIn(host, OFFICIAL_HOSTS, f"unapproved host {host} in {relative}")

    def test_every_spec_uses_the_fdic_bankfind_financials_endpoint_and_public_domain_rights(self):
        for path in sorted((MODULE / "indicators").glob("*.json")):
            spec = json.loads(path.read_text(encoding="utf-8"))
            for term in spec["components"]:
                primary = term["source"]["primary"]
                self.assertEqual(primary["endpoint"], "https://api.fdic.gov/banks/financials")
                self.assertEqual(primary["rights"]["holder"], "Federal Deposit Insurance Corporation")
                self.assertEqual(primary["rights"]["commercial_use"], "permitted")
                self.assertTrue(all(term_.startswith("https://") for term_ in primary["rights"]["terms"]))

    def test_git_history_of_this_branch_is_english(self):
        log = subprocess.run(["git", "log", "--format=%s%n%b", "HEAD"], capture_output=True, text=True, cwd=REPO,
                             check=True).stdout
        self.assertIsNone(CJK.search(log))


if __name__ == "__main__":
    unittest.main()
