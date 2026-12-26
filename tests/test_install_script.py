"""contrib/compose/install.sh: the one-command install of the Docker Compose setup.

No test here may touch a real Docker daemon or the network (see .github/workflows/test.yml).
Each test runs the script with a PATH that holds only a few basic tools plus stub `docker`
and `git` commands. The stubs log their argv, one line per call, and fake success: the git
stub "clones" by copying contrib/compose/ from this checkout, and the docker stub answers
`hash-password --stdin` with a fixed hash. So the tests check what the script would run and
which files it writes, not what Docker does with them.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "contrib" / "compose" / "install.sh"
STUB_HASH = "pbkdf2_sha256$600000$c3R1Yg$c3R1Ymhhc2g="
PASSWORD = "correct horse battery staple"

# The host tools the script may use. Anything else it calls fails in the tests, as it would
# on a host that lacks it.
TOOLS = ["bash", "env", "cat", "chmod", "cp", "dirname", "grep", "mkdir", "mv", "rm", "sed",
         "tr", "head", "tail", "ls", "id", "uname"]

DOCKER_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB_DIR/docker.log"
case "$*" in
  "compose version"*)
    if [ -n "${STUB_NO_COMPOSE:-}" ]; then echo "docker: unknown command: docker compose" >&2; exit 1; fi
    echo "Docker Compose version v2.40.3"; exit 0 ;;
  *hash-password*)
    IFS= read -r pw
    printf '%s\n' "$pw" >> "$STUB_DIR/hash-stdin.log"
    echo 'pbkdf2_sha256$600000$c3R1Yg$c3R1Ymhhc2g='; exit 0 ;;
  *" up "*)
    if [ -n "${STUB_UP_FAILS:-}" ]; then echo "container orca-config-cloud is unhealthy" >&2; exit 1; fi ;;
esac
cat > /dev/null 2>&1 < /dev/null
exit 0
"""

GIT_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB_DIR/git.log"
if [ "$1" = clone ]; then
  for dest; do :; done
  mkdir -p "$dest/contrib/compose"
  cp -R "$STUB_REPO/contrib/compose/." "$dest/contrib/compose/"
  rm -f "$dest/contrib/compose/users.json" "$dest/contrib/compose/.env" "$dest/contrib/compose/compose.override.yaml"
fi
exit 0
"""


class Harness:
    def __init__(self, docker=True, git=True):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.bin = self.root / "bin"
        self.stubs = self.root / "stubs"
        self.work = self.root / "work"
        for d in (self.bin, self.stubs, self.work):
            d.mkdir()
        for tool in TOOLS:
            path = shutil.which(tool)
            if path:
                (self.bin / tool).symlink_to(path)
        if docker:
            self._stub("docker", DOCKER_STUB)
        if git:
            self._stub("git", GIT_STUB)

    def _stub(self, name, text):
        p = self.bin / name
        p.write_text(text)
        p.chmod(0o755)

    def cleanup(self):
        self._tmp.cleanup()

    @property
    def install_dir(self):
        return self.work / "orca-config-cloud"

    @property
    def compose_dir(self):
        return self.install_dir / "contrib" / "compose"

    def run(self, *args, stdin="", env=None):
        e = {"PATH": str(self.bin), "HOME": str(self.root), "STUB_DIR": str(self.stubs),
             "STUB_REPO": str(REPO), "LANG": "C"}
        e.update(env or {})
        return subprocess.run([str(self.bin / "bash"), str(SCRIPT), *args], cwd=self.work, env=e,
                              input=stdin, capture_output=True, text=True, timeout=60)

    def log(self, name):
        p = self.stubs / f"{name}.log"
        return p.read_text() if p.exists() else ""

    def calls(self, name):
        return self.log(name).splitlines()

    def users(self):
        return json.loads((self.compose_dir / "users.json").read_text())["users"]


class InstallScriptTestCase(unittest.TestCase):
    def harness(self, **kw):
        h = Harness(**kw)
        self.addCleanup(h.cleanup)
        return h

    def install(self, h, *args, user="me", env=None, stdin=None):
        """A non-interactive install: the password comes from the environment."""
        e = {"OCC_PASSWORD": PASSWORD}
        e.update(env or {})
        r = h.run("--user", user, *args, env=e, stdin=stdin or "")
        return r


class StaticTest(unittest.TestCase):
    def test_bash_syntax(self):
        r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(shutil.which("shellcheck"), "shellcheck is not installed")
    def test_shellcheck_clean(self):
        r = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_strict_mode_and_pinned_version(self):
        text = SCRIPT.read_text()
        self.assertRegex(text, r"(?m)^set -euo pipefail$")
        self.assertRegex(text, r'(?m)^VERSION="?v\d+\.\d+\.\d+"?$')

    def test_compose_file_builds_the_same_version(self):
        version = re.search(r'(?m)^VERSION="?(v[\d.]+)"?$', SCRIPT.read_text()).group(1)
        compose = (REPO / "contrib" / "compose" / "compose.yaml").read_text()
        self.assertIn(f"orca-config-cloud.git#{version}\n", compose)

    def test_never_deletes_volumes_or_uses_sudo(self):
        code = "\n".join(l for l in SCRIPT.read_text().splitlines() if not l.lstrip().startswith("#"))
        self.assertNotRegex(code, r"down\s+-v|--volumes")
        self.assertNotRegex(code, r"\bsudo\b")

    def test_no_site_specific_details(self):
        text = SCRIPT.read_text()
        for bad in ("sirddail", "192.168.", "/mnt/pool", "dvystrcil.", "truenas"):
            self.assertNotIn(bad, text.lower())


class PrerequisiteTest(InstallScriptTestCase):
    def test_missing_docker(self):
        h = self.harness(docker=False)
        r = self.install(h)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("docker", r.stderr)
        self.assertFalse(h.install_dir.exists())

    def test_missing_compose_plugin(self):
        h = self.harness()
        r = self.install(h, env={"STUB_NO_COMPOSE": "1"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("docker compose", r.stderr)
        self.assertFalse(h.install_dir.exists())

    def test_missing_git(self):
        h = self.harness(git=False)
        r = self.install(h)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("git", r.stderr)
        self.assertFalse(h.install_dir.exists())


class FreshInstallTest(InstallScriptTestCase):
    def setUp(self):
        self.h = self.harness()
        self.r = self.install(self.h)
        self.assertEqual(self.r.returncode, 0, self.r.stdout + self.r.stderr)

    def test_clones_the_pinned_tag(self):
        version = re.search(r'(?m)^VERSION="?(v[\d.]+)"?$', SCRIPT.read_text()).group(1)
        clones = [c for c in self.h.calls("git") if c.startswith("clone ")]
        self.assertEqual(len(clones), 1, clones)
        self.assertIn(f"--depth 1 --branch {version} https://github.com/dvystrcil/orca-config-cloud.git", clones[0])
        self.assertTrue(clones[0].endswith(str(self.h.install_dir)))

    def test_builds_the_tag_it_cloned(self):
        # The compose.yaml in a tag was committed before that tag, so its build: line can name
        # an older release.
        for args in ((), ("--version", "v9.8.7")):
            with self.subTest(args=args):
                h = self.harness()
                r = self.install(h, *args)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                tag = re.search(r"clone .*--branch (\S+) ", h.log("git")).group(1)
                builds = re.findall(r"(?m)^    build: (.*)$", (h.compose_dir / "compose.yaml").read_text())
                self.assertEqual(builds, [f"https://github.com/dvystrcil/orca-config-cloud.git#{tag}"])

    def test_prints_the_qfs_steps_before_the_config_file_steps(self):
        out = connect_section(self.r.stdout)
        self.assertIn("Quality-First Slicer", out)
        self.assertLess(out.index('Type http://127.0.0.1:8080 in the "Server" field'), out.index("OrcaSlicer.conf"))

    def test_users_file_holds_the_hash(self):
        self.assertEqual(self.h.users(), [{"username": "me", "password_hash": STUB_HASH, "display_name": "me"}])

    def test_users_file_is_readable_by_the_container_in_a_private_folder(self):
        # The server runs as uid 10001, so a 0600 file owned by the host user would be
        # unreadable in the container. The install folder is 0700 instead.
        mode = stat.S_IMODE((self.h.compose_dir / "users.json").stat().st_mode)
        self.assertEqual(mode, 0o644)
        self.assertEqual(stat.S_IMODE(self.h.install_dir.stat().st_mode), 0o700)

    def test_password_goes_to_hash_password_on_stdin_only(self):
        self.assertEqual(self.h.log("hash-stdin").splitlines(), [PASSWORD])
        hashes = [c for c in self.h.calls("docker") if "hash-password" in c]
        self.assertEqual(len(hashes), 1)
        self.assertIn("--stdin", hashes[0])

    def test_no_password_in_any_argv(self):
        for name in ("docker", "git"):
            self.assertNotIn(PASSWORD, self.h.log(name))
            self.assertNotIn("horse", self.h.log(name))

    def test_starts_without_the_https_profile_and_waits_for_health(self):
        ups = [c for c in self.h.calls("docker") if " up " in f" {c} "]
        self.assertTrue(ups)
        self.assertNotIn("--profile", " ".join(ups))
        self.assertIn("-d", ups[0].split())
        self.assertIn("--build", ups[0].split())
        self.assertIn("--wait", ups[0].split())
        self.assertFalse((self.h.compose_dir / ".env").exists())

    def test_prints_the_orca_settings(self):
        out = self.r.stdout
        for key in ("orca_api_url", "orca_auth_url", "orca_cloud_url"):
            self.assertIn(f'"{key}": "http://127.0.0.1:8080",', out)
        self.assertIn('"stealth_mode": false', out)
        self.assertIn("Connect OrcaSlicer", out)
        self.assertIn("cp OrcaSlicer.conf OrcaSlicer.conf.bak", out)
        self.assertIn("~/.config/OrcaSlicer/OrcaSlicer.conf", out)
        self.assertIn("~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/OrcaSlicer.conf", out)
        self.assertIn("~/Library/Application Support/OrcaSlicer/OrcaSlicer.conf", out)
        self.assertIn("%APPDATA%\\OrcaSlicer\\OrcaSlicer.conf", out)


def connect_section(text):
    """The output from the "Connect OrcaSlicer" heading on."""
    start = text.index("Connect OrcaSlicer")
    return text[start:]


class ConnectOrcaTest(InstallScriptTestCase):
    def test_localhost_url_and_the_https_warning(self):
        h = self.harness()
        r = self.install(h)
        self.assertEqual(r.returncode, 0, r.stderr)
        sec = connect_section(r.stdout)
        self.assertIn('"orca_api_url": "http://127.0.0.1:8080",', sec)
        self.assertNotIn('_url": "https://', sec)
        self.assertIn("another machine", sec)
        self.assertIn("--domain", sec)

    def test_domain_url(self):
        h = self.harness()
        r = self.install(h, "--domain", "orca.example.com")
        self.assertEqual(r.returncode, 0, r.stderr)
        sec = connect_section(r.stdout)
        for key in ("orca_api_url", "orca_auth_url", "orca_cloud_url"):
            self.assertIn(f'"{key}": "https://orca.example.com",', sec)
        self.assertNotIn("127.0.0.1", sec)
        self.assertNotIn("another machine", sec)

    def test_caution_comes_before_the_steps(self):
        h = self.harness()
        sec = connect_section(self.install(h).stdout)
        sec = sec[sec.index("\nStock OrcaSlicer\n"):]
        caution = sec.index("CAUTION: Close OrcaSlicer")
        self.assertLess(caution, sec.index("\n1. "))
        self.assertLess(sec.index("\n1. "), sec.index("\n4. "))
        for n in range(1, 7):
            self.assertIn(f"\n{n}. ", sec)

    def test_login_user_first_sync_and_undo(self):
        h = self.harness()
        sec = connect_section(self.install(h, user="alice").stdout)
        step5 = sec[sec.index("\n5. "):sec.index("\n6. ")]
        self.assertIn("alice", step5)
        self.assertIn("first login", step5)
        step6 = sec[sec.index("\n6. "):]
        self.assertIn("cp OrcaSlicer.conf.bak OrcaSlicer.conf", step6)

    def test_written_to_a_file_in_the_install_dir(self):
        h = self.harness()
        r = self.install(h, "--domain", "orca.example.com")
        f = h.install_dir / "CONNECT-ORCASLICER.txt"
        self.assertTrue(f.exists())
        text = f.read_text()
        self.assertTrue(text.startswith("Connect OrcaSlicer"))
        self.assertIn(text.strip(), r.stdout)
        self.assertIn('"orca_cloud_url": "https://orca.example.com",', text)

    def test_print_orca_config_reprints_without_installing(self):
        h = self.harness()
        self.assertEqual(self.install(h, "--domain", "orca.example.com").returncode, 0)
        (h.bin / "docker").unlink()  # nothing may run Docker now
        (h.stubs / "git.log").unlink()
        r = h.run("--print-orca-config")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("Connect OrcaSlicer"))
        self.assertIn('"orca_api_url": "https://orca.example.com",', r.stdout)
        self.assertEqual(h.calls("git"), [])

    def test_print_orca_config_needs_an_install(self):
        h = self.harness()
        r = h.run("--print-orca-config")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(h.install_dir.exists())


class ReRunTest(InstallScriptTestCase):
    def setUp(self):
        self.h = self.harness()
        r = self.install(self.h)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.users_file = self.h.compose_dir / "users.json"
        self.users_file.write_text('{"users": [{"username": "keep", "password_hash": "x"}]}\n')
        (self.h.stubs / "docker.log").unlink()
        (self.h.stubs / "git.log").unlink()

    def test_existing_users_file_is_kept(self):
        r = self.h.run()  # no user, no password: nothing to ask for
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("keep", self.users_file.read_text())
        self.assertFalse([c for c in self.h.calls("docker") if "hash-password" in c])
        self.assertEqual(self.h.calls("git"), [])  # the files are reused, not cloned again
        self.assertTrue([c for c in self.h.calls("docker") if " up " in f" {c} "])

    def test_force_replaces_it_and_keeps_a_backup(self):
        r = self.install(self.h, "--force", user="new")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([u["username"] for u in self.h.users()], ["new"])
        self.assertIn("keep", (self.h.compose_dir / "users.json.bak").read_text())

    def test_add_user_appends(self):
        r = self.install(self.h, "--add-user", user="friend")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([u["username"] for u in self.h.users()], ["keep", "friend"])
        self.assertEqual(self.h.users()[1]["password_hash"], STUB_HASH)
        self.assertEqual(stat.S_IMODE(self.users_file.stat().st_mode), 0o644)
        # The server reads the file at start: it must be restarted.
        self.assertTrue([c for c in self.h.calls("docker") if "restart orca-config-cloud" in c])

    def test_add_user_refuses_a_duplicate(self):
        r = self.install(self.h, "--add-user", user="keep")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("keep", r.stderr)
        self.assertEqual(len(self.h.users()), 1)

    def test_add_user_to_a_multi_line_file(self):
        self.users_file.write_text('{"users": [\n  {"username": "a", "password_hash": "x"},\n'
                                   '  {"username": "b", "password_hash": "y"}\n]\n}\n')
        r = self.install(self.h, "--add-user", user="c")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([u["username"] for u in self.h.users()], ["a", "b", "c"])


class PasswordTest(InstallScriptTestCase):
    def test_typed_twice_and_matching(self):
        h = self.harness()
        r = h.run("--user", "me", stdin=f"{PASSWORD}\n{PASSWORD}\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(h.users()[0]["password_hash"], STUB_HASH)
        self.assertNotIn(PASSWORD, r.stdout + r.stderr)

    def test_mismatch_is_refused(self):
        h = self.harness()
        r = h.run("--user", "me", stdin=f"{PASSWORD}\nsomething else\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("do not match", r.stderr)
        self.assertFalse((h.compose_dir / "users.json").exists())
        self.assertFalse([c for c in h.calls("docker") if " up " in f" {c} "])

    def test_empty_is_refused(self):
        h = self.harness()
        r = h.run("--user", "me", stdin="\n\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((h.compose_dir / "users.json").exists())

    def test_password_stdin(self):
        h = self.harness()
        r = h.run("--user", "me", "--password-stdin", stdin=f"{PASSWORD}\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(h.log("hash-stdin").splitlines(), [PASSWORD])
        self.assertNotIn(PASSWORD, h.log("docker"))

    def test_no_password_flag(self):
        h = self.harness()
        r = h.run("--user", "me", "--password", PASSWORD)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(h.install_dir.exists())

    def test_bad_username_is_refused(self):
        h = self.harness()
        r = self.install(h, user='me"; rm')
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((h.compose_dir / "users.json").exists())


class DomainTest(InstallScriptTestCase):
    def test_domain_writes_env_and_uses_the_https_profile(self):
        h = self.harness()
        r = self.install(h, "--domain", "orca.example.com")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((h.compose_dir / ".env").read_text(), "OCC_DOMAIN=orca.example.com\n")
        ups = [c for c in h.calls("docker") if " up " in f" {c} "]
        self.assertTrue(ups)
        self.assertIn("--profile https", ups[0])
        self.assertIn('"orca_api_url": "https://orca.example.com"', r.stdout)

    def test_rerun_keeps_the_https_profile(self):
        h = self.harness()
        self.assertEqual(self.install(h, "--domain", "orca.example.com").returncode, 0)
        (h.stubs / "docker.log").unlink()
        r = h.run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("--profile https", [c for c in h.calls("docker") if " up " in f" {c} "][0])

    def test_a_different_domain_needs_force(self):
        h = self.harness()
        self.assertEqual(self.install(h, "--domain", "orca.example.com").returncode, 0)
        r = h.run("--domain", "other.example.com")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--force", r.stderr)
        self.assertEqual((h.compose_dir / ".env").read_text(), "OCC_DOMAIN=orca.example.com\n")

    def test_bad_domain_is_refused(self):
        h = self.harness()
        r = self.install(h, "--domain", "https://orca.example.com/")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(h.install_dir.exists())


class OptionsTest(InstallScriptTestCase):
    def test_version_and_dir(self):
        h = self.harness()
        r = self.install(h, "--version", "v9.9.9", "--dir", "elsewhere")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        clone = [c for c in h.calls("git") if c.startswith("clone ")][0]
        self.assertIn("--branch v9.9.9 ", clone)
        self.assertTrue((h.work / "elsewhere" / "contrib" / "compose" / "users.json").exists())

    def test_src_builds_from_a_local_checkout(self):
        h = self.harness()
        r = self.install(h, "--src", str(REPO))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(h.calls("git"), [])
        self.assertTrue((h.compose_dir / "compose.yaml").exists())
        override = (h.compose_dir / "compose.override.yaml").read_text()
        self.assertRegex(override, rf"(?m)^    build: {re.escape(str(REPO))}$")

    def test_a_non_empty_folder_that_is_not_an_install_is_refused(self):
        h = self.harness()
        h.install_dir.mkdir()
        (h.install_dir / "something").write_text("x")
        r = self.install(h)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(h.calls("git"), [])

    def test_unhealthy_start_points_at_the_logs(self):
        h = self.harness()
        r = self.install(h, env={"STUB_UP_FAILS": "1"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("docker compose logs", r.stderr)

    def test_help(self):
        h = self.harness()
        r = h.run("--help")
        self.assertEqual(r.returncode, 0)
        for flag in ("--dir", "--version", "--src", "--user", "--password-stdin", "--domain", "--force", "--add-user",
                     "--print-orca-config"):
            self.assertIn(flag, r.stdout)


if __name__ == "__main__":
    unittest.main()


class ResetEmailTest(InstallScriptTestCase):
    """--email: the address a password-reset link goes to (#24). Optional, per user."""

    def test_reset_email_is_written_for_the_user(self):
        h = self.harness()
        r = self.install(h, "--email", "me@example.com")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(h.users()[0]["email"], "me@example.com")

    def test_reset_email_is_optional(self):
        h = self.harness()
        r = self.install(h)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("email", h.users()[0])

    def test_reset_email_with_add_user(self):
        h = self.harness()
        self.assertEqual(self.install(h).returncode, 0)
        r = self.install(h, "--add-user", "--email", "friend@example.org", user="friend")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([u.get("email") for u in h.users()], [None, "friend@example.org"])

    def test_reset_email_from_the_environment(self):
        h = self.harness()
        r = self.install(h, env={"OCC_EMAIL": "me@example.com"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(h.users()[0]["email"], "me@example.com")

    def test_reset_bad_email_is_refused_before_anything_is_written(self):
        h = self.harness()
        for bad in ('me"@example.com', "not-an-address", "a@b", "me@example.com\n"):
            r = self.install(h, "--email", bad)
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertFalse(h.install_dir.exists(), bad)

    def test_reset_email_without_a_user_to_write_is_refused(self):
        h = self.harness()
        self.assertEqual(self.install(h).returncode, 0)
        r = h.run("--email", "me@example.com")  # users.json is kept: nothing to put it in
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--email", r.stderr)
