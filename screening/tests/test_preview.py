"""scripts/preview.sh (issue #848): what it says and does when the preview port is free or taken.

Runs the real script inside a throwaway git repository, on a throwaway port. dev-prompt and
Python are stand-ins that only report being started, so no website ever opens.
"""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

SCRIPT = Path(settings.BASE_DIR) / "scripts" / "preview.sh"


def run_git(repo, *args):
    result = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def write_command(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\n{text}\n")
    path.chmod(0o755)


# Listens on a port of its own choosing, prints it, then waits to be killed.
LISTENER = """
import socket, time
server = socket.create_server(("127.0.0.1", 0))
print(server.getsockname()[1], flush=True)
time.sleep(60)
"""


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class PreviewPortTests(SimpleTestCase):
    def setUp(self):
        # Resolved: macOS temporary folders sit behind a symlink (/var -> /private/var).
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.main = self.tmp / "main"
        (self.main / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.main / "scripts" / "preview.sh")
        write_command(self.main / "py313" / "bin" / "python", 'echo "started python $*"')
        run_git(self.main, "init", "-q", "-b", "main")
        run_git(self.main, "add", "scripts")
        run_git(self.main, "commit", "-q", "-m", "start")
        self.mine = self.add_worktree("mine", "feat/mine")
        write_command(self.tmp / "bin" / "dev-prompt", 'echo "started dev-prompt $*"')

    def add_worktree(self, name, branch):
        path = self.tmp / name
        run_git(self.main, "worktree", "add", "-q", "-b", branch, str(path))
        return path

    def preview(self, folder, port, dev_prompt=True):
        # Only the system folders, so a dev-prompt installed on this computer is never found.
        path = "/usr/bin:/bin:/usr/sbin:/sbin"
        if dev_prompt:
            path = f"{self.tmp / 'bin'}:{path}"
        return subprocess.run(
            [str(folder / "scripts" / "preview.sh")],
            env={**os.environ, "PATH": path, "PREVIEW_PORT": str(port)},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def occupy(self, folder):
        """Another program, started from `folder`, listening on a port."""
        process = subprocess.Popen(
            [sys.executable, "-c", LISTENER], cwd=folder, stdout=subprocess.PIPE, text=True
        )
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process, int(process.stdout.readline())

    def assert_refused(self, result, process):
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("started", result.stdout)
        self.assertIsNone(process.poll(), "the program already on the port must keep running")

    # AC1, AC5
    def test_free_port_says_which_folder_and_branch_then_starts(self):
        port = free_port()
        for dev_prompt, started in (
            (True, f"started dev-prompt --port {port} --project {self.mine}"),
            (False, f"started python manage.py runserver {port}"),
        ):
            with self.subTest(dev_prompt=dev_prompt):
                result = self.preview(self.mine, port, dev_prompt)

                self.assertEqual(result.returncode, 0, result.stderr)
                announced, _, after = result.stdout.partition("\n")
                self.assertIn(str(self.mine), announced)
                self.assertIn("feat/mine", announced)
                self.assertIn(started, after)

    # AC2, AC5
    def test_port_taken_by_another_worktree_names_it_and_does_not_start(self):
        other = self.add_worktree("other", "feat/other")
        process, port = self.occupy(other)
        for dev_prompt in (True, False):
            with self.subTest(dev_prompt=dev_prompt):
                result = self.preview(self.mine, port, dev_prompt)

                self.assert_refused(result, process)
                self.assertIn(str(other), result.stderr)
                self.assertIn("feat/other", result.stderr)
                self.assertIn(str(process.pid), result.stderr)

    # AC3, AC5
    def test_port_taken_by_the_same_folder_says_it_is_already_open(self):
        process, port = self.occupy(self.mine)
        for dev_prompt in (True, False):
            with self.subTest(dev_prompt=dev_prompt):
                result = self.preview(self.mine, port, dev_prompt)

                self.assert_refused(result, process)
                self.assertIn("這個資料夾的預覽已經開著", result.stderr)
                self.assertIn(f"http://127.0.0.1:{port}", result.stderr)

    # AC4, AC5
    def test_port_taken_by_an_unknown_folder_still_names_the_program(self):
        not_git = self.tmp / "not-git"
        not_git.mkdir()
        # A worktree removed while its preview was still running.
        removed = self.add_worktree("removed", "feat/removed")
        for folder, removed_later in ((not_git, False), (removed, True)):
            process, port = self.occupy(folder)
            if removed_later:
                shutil.rmtree(folder)
            for dev_prompt in (True, False):
                with self.subTest(folder=folder.name, dev_prompt=dev_prompt):
                    result = self.preview(self.mine, port, dev_prompt)

                    self.assert_refused(result, process)
                    self.assertIn("python", result.stderr.lower())
                    self.assertIn(str(process.pid), result.stderr)
                    self.assertNotIn("fatal", result.stderr)
                    self.assertNotIn("已經開著", result.stderr)

    # AC4
    def test_a_program_whose_folder_cannot_be_read_is_not_given_this_branch(self):
        # The real lsof, except that it cannot tell which folder a program runs in.
        write_command(
            self.tmp / "bin" / "lsof",
            "export PATH=/usr/bin:/bin:/usr/sbin:/sbin\n"
            '[[ " $* " == *" cwd "* ]] && exit 1\n'
            'exec lsof "$@"',
        )
        process, port = self.occupy(self.mine)

        result = self.preview(self.mine, port)

        self.assert_refused(result, process)
        self.assertIn("資料夾 查不到", result.stderr)
        self.assertIn("python", result.stderr.lower())
        self.assertIn(str(process.pid), result.stderr)
        self.assertNotIn("feat/mine", result.stderr)
        self.assertNotIn("已經開著", result.stderr)

    def test_a_folder_on_no_branch_is_named_by_its_commit(self):
        other = self.add_worktree("other", "feat/other")
        run_git(other, "checkout", "-q", "--detach")
        process, port = self.occupy(other)

        result = self.preview(self.mine, port)

        self.assert_refused(result, process)
        self.assertIn(run_git(other, "rev-parse", "--short", "HEAD"), result.stderr)
