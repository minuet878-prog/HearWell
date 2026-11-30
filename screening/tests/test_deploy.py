import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.utils import get_random_secret_key
from django.test import SimpleTestCase
from django.urls import Resolver404, resolve

from config.test_settings import worktree_test_database


class DevChecksTests(SimpleTestCase):
    """Spec docs/specs/phase-00/phase0_dev_checks.md, acceptance 2-9 and the Python version."""

    ROOT = Path(__file__).resolve().parent.parent.parent
    # Settings are computed when the module loads, so DEBUG=False is checked in a fresh process.
    # Only settings are read; nothing touches the database.
    DUMP = """
import json, sys
if sys.argv[1] == "without-toolbar":
    sys.modules["debug_toolbar"] = None  # as if requirements-dev.txt was not installed
import django
django.setup()
from django.conf import settings
from django.core.management import call_command
from django.test import Client
from django.urls import Resolver404, resolve
call_command("check")
try:
    resolve("/__debug__/render_panel/")
    debug_url = True
except Resolver404:
    debug_url = False
# An API URL: answers 403 without touching the database or static files.
response = Client().get("/api/questionnaires/", secure=True, HTTP_HOST="localhost")
print(json.dumps({
    "debug_url": debug_url,
    "hsts_header": response.headers.get("Strict-Transport-Security"),
    "apps": settings.INSTALLED_APPS,
    "middleware": settings.MIDDLEWARE,
    "hsts_seconds": getattr(settings, "SECURE_HSTS_SECONDS", 0),
    "hsts_subdomains": getattr(settings, "SECURE_HSTS_INCLUDE_SUBDOMAINS", False),
    "hsts_preload": getattr(settings, "SECURE_HSTS_PRELOAD", False),
    "silenced": settings.SILENCED_SYSTEM_CHECKS,
    "email_backend": settings.EMAIL_BACKEND,
    "from_email": settings.DEFAULT_FROM_EMAIL,
    "resend_key": getattr(settings, "ANYMAIL", {}).get("RESEND_API_KEY"),
}))
"""

    def _run(self, args, debug, module="config.settings", hsts="3600", drop=(), blank=()):
        env = {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": module,
            "DEBUG": "True" if debug else "False",
            # A throwaway key for this process only; never written anywhere.
            "SECRET_KEY": get_random_secret_key(),
            # Production settings refuse to start without these; DUMP's request uses this host.
            "ALLOWED_HOSTS": "localhost",
            # A made-up key: these tests never send an email (spec #355).
            "RESEND_API_KEY": "re_test_only",
            "DEFAULT_FROM_EMAIL": "noreply@tingpal.tw",
            "SITE_URL": "https://tingpal.test",
        }
        for name in drop:
            env.pop(name)
        # Set but empty, for names that may or may not be in the environment.
        env.update(dict.fromkeys(blank, ""))
        env.pop("SECURE_HSTS_SECONDS", None)
        if hsts is not None:
            env["SECURE_HSTS_SECONDS"] = hsts
        return subprocess.run(
            [sys.executable, *args], cwd=self.ROOT, env=env, capture_output=True, text=True
        )

    def _settings(
        self, debug, toolbar="as-installed", module="config.settings", hsts="3600", drop=()
    ):
        result = self._run(["-c", self.DUMP, toolbar], debug, module, hsts, drop)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def _uses_toolbar(self, dumped):
        return "debug_toolbar" in dumped["apps"] or any(
            m.startswith("debug_toolbar") for m in dumped["middleware"]
        )

    # 2, 6
    def test_production_settings(self):
        dumped = self._settings(debug=False)
        self.assertFalse(self._uses_toolbar(dumped))
        self.assertFalse(dumped["debug_url"])
        self.assertEqual(dumped["hsts_header"], "max-age=3600; includeSubDomains")
        self.assertEqual(dumped["hsts_seconds"], 3600)
        self.assertIs(dumped["hsts_subdomains"], True)
        self.assertIs(dumped["hsts_preload"], False)

    # Issue #451: Render and the VPS each set their own seconds.
    def test_hsts_seconds_follow_the_environment(self):
        dumped = self._settings(debug=False, hsts="86400")
        self.assertEqual(dumped["hsts_header"], "max-age=86400; includeSubDomains")
        self.assertEqual(dumped["hsts_seconds"], 86400)

    # Issue #451: a forgotten variable stops the site instead of guessing a value.
    def test_production_requires_hsts_seconds(self):
        # AllowedHostsTests.LOAD stubs out dotenv, so a local .env cannot fill the variable in.
        result = self._run(["-c", AllowedHostsTests.LOAD], debug=False, hsts=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        error = json.loads(result.stdout.strip().splitlines()[-1])["error"]
        self.assertIn("缺少 SECURE_HSTS_SECONDS 環境變數", error)
        self.assertIn("部署平台", error)

    # Spec #355: the 重設密碼信 goes through Resend's HTTPS API, from 聽伴's noreply address.
    def test_production_sends_email_through_resend(self):
        dumped = self._settings(debug=False)
        self.assertEqual(dumped["email_backend"], "anymail.backends.resend.EmailBackend")
        self.assertEqual(dumped["resend_key"], "re_test_only")
        self.assertEqual(dumped["from_email"], "聽伴 <noreply@tingpal.tw>")

    # Spec #355: a forgotten variable stops the site instead of failing to send later.
    def test_production_requires_the_resend_key_and_the_sender(self):
        for name in ("RESEND_API_KEY", "DEFAULT_FROM_EMAIL"):
            with self.subTest(name=name):
                result = self._run(["-c", AllowedHostsTests.LOAD], debug=False, drop=(name,))
                self.assertEqual(result.returncode, 0, result.stderr)
                error = json.loads(result.stdout.strip().splitlines()[-1])["error"]
                self.assertIn(f"缺少 {name} 環境變數", error)
                self.assertIn("部署平台", error)

    # Spec #656: the 重測提醒信 is sent by a schedule, so its links come from SITE_URL alone.
    def test_production_requires_the_site_url(self):
        # Google's and LINE's keys off (the local .env may have them), so their own check for
        # SITE_URL does not answer first.
        blank = ("SITE_URL", "GOOGLE_CLIENT_ID", "LINE_CHANNEL_ID")
        result = self._run(["-c", AllowedHostsTests.LOAD], debug=False, blank=blank)
        self.assertEqual(result.returncode, 0, result.stderr)
        error = json.loads(result.stdout.strip().splitlines()[-1])["error"]
        self.assertIn("缺少 SITE_URL 環境變數", error)
        self.assertIn("部署平台", error)

    def test_development_needs_no_site_url(self):
        blank = ("SITE_URL", "GOOGLE_CLIENT_ID", "LINE_CHANNEL_ID")
        result = self._run(["-c", AllowedHostsTests.LOAD], debug=True, hsts=None, blank=blank)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("error", json.loads(result.stdout.strip().splitlines()[-1]))

    # Spec #355: on the developer's computer the email is printed in the terminal, never sent.
    def test_development_prints_email_in_the_terminal(self):
        dumped = self._settings(debug=True, hsts=None, drop=("RESEND_API_KEY",))
        self.assertEqual(dumped["email_backend"], "django.core.mail.backends.console.EmailBackend")
        self.assertEqual(dumped["from_email"], "聽伴 <noreply@tingpal.tw>")

    # 4, 7
    def test_debug_without_dev_packages_still_works(self):
        # Issue #451: development needs no SECURE_HSTS_SECONDS.
        dumped = self._settings(debug=True, toolbar="without-toolbar", hsts=None)
        self.assertFalse(self._uses_toolbar(dumped))
        self.assertFalse(dumped["debug_url"])
        self.assertIsNone(dumped["hsts_header"])
        self.assertEqual(dumped["hsts_seconds"], 0)

    # 3
    def test_tests_never_load_toolbar(self):
        # Set DEBUG=True explicitly instead of relying on a local .env.
        dev = self._settings(debug=True)
        if not self._uses_toolbar(dev):
            self.skipTest("requirements-dev.txt is not installed, nothing to leave out")
        self.assertTrue(dev["debug_url"])
        tests = self._settings(debug=True, module="config.test_settings")
        self.assertFalse(self._uses_toolbar(tests))
        self.assertFalse(tests["debug_url"])
        self.assertNotIn("debug_toolbar", settings.INSTALLED_APPS)
        self.assertFalse([m for m in settings.MIDDLEWARE if m.startswith("debug_toolbar")])
        with self.assertRaises(Resolver404):
            resolve("/__debug__/render_panel/")

    # 5
    def test_toolbar_only_in_dev_requirements(self):
        production = (self.ROOT / "requirements.txt").read_text(encoding="utf-8")
        dev = (self.ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
        self.assertNotIn("debug-toolbar", production.lower())
        self.assertEqual(dev.splitlines()[0], "-r requirements.txt")
        self.assertRegex(dev, r"(?m)^django-debug-toolbar==\d+\.\d+\.\d+$")

    # 8
    def test_deploy_check_passes_with_warnings_as_errors(self):
        result = self._run(["manage.py", "check", "--deploy", "--fail-level", "WARNING"], False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("no issues (1 silenced)", result.stdout)
        self.assertEqual(self._settings(debug=False)["silenced"], ["security.W021"])

    # 9
    def test_deploy_runs_deploy_check_before_anything_changes(self):
        lines = (self.ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8").splitlines()
        self.assertIn("set -euo pipefail", lines)
        check = lines.index('"$PY" manage.py check --deploy --fail-level WARNING')
        for step in (
            "npm run build --prefix frontend",
            '"$PY" manage.py collectstatic --no-input',
            '"$PY" manage.py migrate',
            '"$PY" manage.py loaddata questions_fixture.json',
        ):
            with self.subTest(step=step):
                self.assertLess(check, lines.index(step))

    def test_deploy_seeds_questionnaires_after_the_fixture(self):
        # Issue #103: one generic seed after loaddata, so fixed fixture ids are taken first.
        lines = (self.ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8").splitlines()
        seed = lines.index('"$PY" manage.py seed_questionnaires')
        self.assertLess(lines.index('"$PY" manage.py loaddata questions_fixture.json'), seed)
        script = "\n".join(lines)
        self.assertNotIn("seed_hhia_s", script)
        self.assertNotIn("seed_ssq12", script)

    def test_deploy_creates_the_cache_table_after_migrating(self):
        # #528: the forgot-password page's attempt counts live in a database cache table.
        lines = (self.ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8").splitlines()
        table = lines.index('"$PY" manage.py createcachetable')
        self.assertLess(lines.index('"$PY" manage.py migrate'), table)

    def test_production_python_matches_tests(self):
        pinned = (self.ROOT / ".python-version").read_text(encoding="utf-8").strip()
        self.assertEqual(pinned, platform.python_version())

    def test_deploy_restarts_mcp_after_the_main_site_health_check(self):
        lines = (self.ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8").splitlines()
        site_check = next(
            index
            for index, line in enumerate(lines)
            if line.startswith("curl ") and line.endswith("https://tingpal.tw/")
        )
        restart_mcp = lines.index('bash scripts/restart_mcp.sh "$PY"')
        self.assertLess(lines.index("sudo systemctl reload hearwell"), site_check)
        self.assertLess(site_check, restart_mcp)
        self.assertLess(restart_mcp, lines.index('echo "==> deploy done ✅"'))

    def test_mcp_restart_checks_enabled_service_and_tool_list(self):
        script = """
            systemctl() {
                echo "systemctl $*" >&2
                [[ "$*" == "is-enabled --quiet hearwell-mcp.service" && "$MCP_ENABLED" == yes ]]
            }
            sudo() { echo "sudo $*" >&2; }
            curl() { echo "curl $*" >&2; printf '%s' "$MCP_REPLY"; }
            export -f systemctl sudo curl
            exec bash "$1" "$2"
        """
        path = self.ROOT / "scripts" / "restart_mcp.sh"
        for enabled, reply, success in (
            ("no", "", True),
            ("yes", '{"result":{"tools":[{"name":"estimate_hearing_aid_subsidy"}]}}', True),
            ("yes", '{"error":{"code":-32601}}', False),
        ):
            with self.subTest(enabled=enabled, reply=reply):
                result = subprocess.run(
                    ["bash", "-c", script, "mcp-test", str(path), sys.executable],
                    env={**os.environ, "MCP_ENABLED": enabled, "MCP_REPLY": reply},
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode == 0, success, result.stderr)
                self.assertIn("systemctl is-enabled --quiet hearwell-mcp.service", result.stderr)
                if enabled == "yes":
                    self.assertIn("sudo -n systemctl restart hearwell-mcp.service", result.stderr)
                    self.assertIn('"method":"tools/list"', result.stderr)
                    self.assertIn("http://127.0.0.1:8765/mcp", result.stderr)
                else:
                    self.assertNotIn("sudo", result.stderr)
                    self.assertNotIn("curl", result.stderr)


class AllowedHostsTests(SimpleTestCase):
    """Spec docs/specs/phase-06/phase6_allowed_hosts.md, acceptance 1-5 and 8-10."""

    ROOT = Path(__file__).resolve().parent.parent.parent
    # Settings are computed when the module loads, so each case runs in a fresh process.
    # dotenv is stubbed out: a local .env must not fill in the variable the test leaves unset.
    LOAD = """
import json, sys, types
dotenv = types.ModuleType("dotenv")
dotenv.load_dotenv = lambda *args, **kwargs: None
sys.modules["dotenv"] = dotenv
from django.core.exceptions import ImproperlyConfigured
try:
    import config.settings
except ImproperlyConfigured as error:
    print(json.dumps({"error": str(error)}))
else:
    print(json.dumps({"hosts": config.settings.ALLOWED_HOSTS}))
"""

    def _run(self, args, hosts, debug):
        env = {
            **os.environ,
            "DEBUG": "True" if debug else "False",
            # A throwaway key for this process only; never written anywhere.
            "SECRET_KEY": get_random_secret_key(),
            # Production settings refuse to start without them.
            "SECURE_HSTS_SECONDS": "3600",
            "RESEND_API_KEY": "re_test_only",
            "DEFAULT_FROM_EMAIL": "noreply@tingpal.tw",
            "SITE_URL": "https://tingpal.test",
        }
        env.pop("ALLOWED_HOSTS", None)
        if hosts is not None:
            env["ALLOWED_HOSTS"] = hosts
        return subprocess.run(
            [sys.executable, *args], cwd=self.ROOT, env=env, capture_output=True, text=True
        )

    def _load(self, hosts, debug=False):
        result = self._run(["-c", self.LOAD], hosts, debug)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    # 1, 2
    def test_production_rejects_empty_values(self):
        for value in ("", "   ", ","):
            with self.subTest(value=value):
                error = self._load(value)["error"]
                self.assertIn("ALLOWED_HOSTS", error)
                self.assertIn("是空的", error)

    # 3
    def test_spaces_around_hosts_are_removed(self):
        loaded = self._load("hearwell.onrender.com, localhost")
        self.assertEqual(loaded["hosts"], ["hearwell.onrender.com", "localhost"])

    # 4
    def test_empty_items_are_dropped(self):
        self.assertEqual(self._load("a.com,,b.com,")["hosts"], ["a.com", "b.com"])

    # 5
    def test_local_default_when_unset(self):
        self.assertEqual(self._load(None, debug=True)["hosts"], ["127.0.0.1", "localhost"])

    # 8
    def test_production_requires_the_variable(self):
        error = self._load(None)["error"]
        self.assertIn("ALLOWED_HOSTS", error)
        self.assertIn("缺少", error)

    # 9
    def test_local_rejects_empty_value(self):
        error = self._load("", debug=True)["error"]
        self.assertIn("ALLOWED_HOSTS", error)
        self.assertIn("是空的", error)

    # 10
    def test_render_value_passes_deploy_check(self):
        result = self._run(
            ["manage.py", "check", "--deploy", "--fail-level", "WARNING"],
            "hearwell.onrender.com",
            debug=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class WorktreeTestDatabaseTests(SimpleTestCase):
    """Retro #99: tests in a worktree use their own test database beside the main folder."""

    def test_worktree_gets_its_own_name(self):
        base_dir = Path("/home/me/HearWell/.claude/worktrees/q100")
        self.assertEqual(worktree_test_database(base_dir, "hearwell"), "test_hearwell_q100")

    def test_main_folder_keeps_the_default(self):
        self.assertIsNone(worktree_test_database(Path("/home/me/HearWell"), "hearwell"))
