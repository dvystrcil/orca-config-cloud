"""contrib/compose/: the Docker Compose setup for running the server yourself.

The tests must not need Docker (see .github/workflows/test.yml) and may use only the
standard library, so there is no YAML parser here. These tests read the compose file as text,
split it into its services by indentation, and check the settings a self-hoster depends on,
each inside the right service. Comment lines are dropped first, so a commented-out example
can't satisfy a check. Where the `docker compose` CLI is installed, the file is also checked
by `docker compose config`, which is the real parser and needs no Docker daemon.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

COMPOSE_DIR = Path(__file__).resolve().parent.parent / "contrib" / "compose"
COMPOSE = COMPOSE_DIR / "compose.yaml"


def _uncommented(text):
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def service_block(name):
    """The lines of one service under `services:`, comments dropped."""
    lines = _uncommented(COMPOSE.read_text())
    try:
        start = lines.index("services:")
    except ValueError:
        raise AssertionError("no top-level services: key") from None
    block, inside = [], False
    for line in lines[start + 1:]:
        if not line.startswith(" "):
            break  # the next top-level key
        if re.match(r"^  \S", line):  # a service name, two spaces in
            inside = line.strip() == f"{name}:"
            continue
        if inside:
            block.append(line)
    if not block:
        raise AssertionError(f"no service {name!r} in {COMPOSE}")
    return "\n".join(block)


class AppServiceTest(unittest.TestCase):
    def setUp(self):
        self.svc = service_block("orca-config-cloud")

    def test_builds_from_a_release_tag_of_the_public_repo(self):
        self.assertRegex(self.svc, r"(?m)^    build: https://github\.com/dvystrcil/orca-config-cloud\.git#v\d+\.\d+\.\d+$")

    def test_runs_as_the_image_user_on_a_read_only_root(self):
        self.assertRegex(self.svc, r'(?m)^    user: "10001:10001"$')
        self.assertRegex(self.svc, r"(?m)^    read_only: true$")
        self.assertRegex(self.svc, r"(?m)^      - /tmp\b")  # tmpfs: HOME is /tmp

    def test_keeps_data_in_a_named_volume(self):
        self.assertRegex(self.svc, r"(?m)^      - occ-data:/data$")
        self.assertRegex(COMPOSE.read_text(), r"(?m)^volumes:\n(  \S.*\n|\s*#.*\n)*  occ-data:")

    def test_mounts_the_users_file_read_only_and_never_creates_it(self):
        # A missing bind source would otherwise become an empty *directory* named users.json.
        m = re.search(r"(?ms)^      - type: bind\n(        .*\n?)+", self.svc)
        self.assertIsNotNone(m, "the users file needs the long bind syntax")
        bind = m.group(0)
        self.assertIn("source: ./users.json", bind)
        self.assertIn("target: /etc/orca-config-cloud/users.json", bind)
        self.assertRegex(bind, r"read_only: true")
        self.assertRegex(bind, r"create_host_path: false")

    def test_health_is_checked_and_the_service_restarts(self):
        self.assertIn("/api/v1/health", self.svc)
        self.assertRegex(self.svc, r"(?m)^    restart: unless-stopped$")

    def test_the_port_is_published_on_localhost_only(self):
        # Orca needs HTTPS: plain HTTP must not be reachable from the network.
        ports = re.findall(r'(?m)^      - "?([\d.]*:?\d+:\d+)"?$', self.svc)
        self.assertEqual(ports, ["127.0.0.1:8080:8080"])


class ResetMailExampleTest(unittest.TestCase):
    """The commented SMTP settings for password reset by email (#24), mirror_key's pattern."""

    def setUp(self):
        self.text = COMPOSE.read_text()

    def test_reset_smtp_settings_are_commented_examples(self):
        for name in ("ORCA_CLOUD_SMTP_HOST", "ORCA_CLOUD_SMTP_PORT", "ORCA_CLOUD_SMTP_USER",
                     "ORCA_CLOUD_MAIL_FROM", "ORCA_CLOUD_PUBLIC_URL"):
            self.assertRegex(self.text, rf"(?m)^ +# {name}: \S", name)
        self.assertRegex(self.text, r"(?m)^ +# ORCA_CLOUD_SMTP_PASSWORD_FILE: /run/secrets/smtp_password$")
        self.assertNotRegex(self.text, r"ORCA_CLOUD_SMTP_PASSWORD:", "never the password itself")

    def test_reset_smtp_password_is_a_commented_secret(self):
        self.assertRegex(self.text, r"(?m)^ +# - smtp_password$")
        self.assertRegex(self.text, r"(?m)^  # smtp_password:\n    # file: ./smtp_password$")

    def test_reset_example_users_file_has_an_email(self):
        import json
        users = json.loads((COMPOSE_DIR / "users.json.example").read_text())["users"]
        self.assertTrue(users[0]["email"].endswith("@example.com"))


class CaddyServiceTest(unittest.TestCase):
    def setUp(self):
        self.svc = service_block("caddy")

    def test_is_optional(self):
        self.assertRegex(self.svc, r'(?m)^    profiles: \["https"\]$')

    def test_image_is_pinned_by_digest_with_its_version(self):
        # Third-party images: full digest plus a version comment (Renovate updates both).
        self.assertRegex(self.svc, r"(?m)^    image: caddy:(\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}  # \1$")

    def test_a_missing_domain_does_not_break_the_profile_less_start(self):
        # `${VAR:?}` is checked for every service, profile or not: it would stop `docker compose up`.
        self.assertNotIn(":?", self.svc)

    def test_caddyfile_proxies_the_domain_to_the_app_service(self):
        caddyfile = "\n".join(_uncommented((COMPOSE_DIR / "Caddyfile").read_text()))
        self.assertRegex(caddyfile, r"(?m)^\{\$OCC_DOMAIN\} \{$")
        self.assertRegex(caddyfile, r"(?m)^\s+reverse_proxy orca-config-cloud:8080$")
        self.assertIn("./Caddyfile:/etc/caddy/Caddyfile:ro", self.svc)


def _docker_compose():
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "compose", "version"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(_docker_compose(), "docker compose is not installed")
class DockerComposeConfigTest(unittest.TestCase):
    """`docker compose config` on a copy, with a users.json and no .env, as on a first start."""

    def config(self, *args):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "compose"
            shutil.copytree(COMPOSE_DIR, d, ignore=shutil.ignore_patterns("users.json", ".env"))
            (d / "users.json").write_text("{}")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("OCC_", "COMPOSE_"))}
            return subprocess.run(["docker", "compose", *args, "config", "-q"], cwd=d, env=env,
                                  capture_output=True, text=True, timeout=60)

    def test_the_file_is_valid_compose(self):
        r = self.config()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_https_profile_is_valid_compose(self):
        r = self.config("--profile", "https")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
