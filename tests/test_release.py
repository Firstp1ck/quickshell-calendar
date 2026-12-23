"""Exercise release retries against a private local Git remote."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.remote = self.root / "remote.git"
        self.env = dict(os.environ, GIT_CONFIG_COUNT="4", GIT_CONFIG_KEY_0="user.name",
                        GIT_CONFIG_VALUE_0="Release Test", GIT_CONFIG_KEY_1="user.email",
                        GIT_CONFIG_VALUE_1="release@example.invalid", GIT_CONFIG_KEY_2="commit.gpgsign",
                        GIT_CONFIG_VALUE_2="false", GIT_CONFIG_KEY_3="tag.gpgsign",
                        GIT_CONFIG_VALUE_3="false")
        self.git("init", "--bare", str(self.remote))
        self.git("init", "-b", "main")
        for directory in ("scripts", "quickshell/calendar", "releases", "bin"):
            (self.checkout / directory).mkdir(parents=True)
        shutil.copyfile(REPO / "scripts/release.sh", self.checkout / "scripts/release.sh")
        (self.checkout / "quickshell/calendar/version.py").write_text('__version__ = "0.1.0"\n')
        (self.checkout / "releases/v0.1.0.md").write_text("Release notes\n")
        fake = self.checkout / "bin/gh"
        fake.write_text('''#!/bin/sh
set -eu
case "$1" in
    api)
        test "${RELEASE_API_FAIL:-0}" = 0
        case "$*" in
            *'map('*) test -z "${RELEASE_STATE:-}" && echo 0 || echo 1 ;;
            *) printf '%s\\n' "${RELEASE_STATE:-}" ;;
        esac ;;
    workflow) printf '%s\\n' "$*" > "$RELEASE_DISPATCH" ;;
    *) exit 2 ;;
esac
''')
        fake.chmod(0o755)
        self.env.update(PATH=str(fake.parent) + os.pathsep + self.env["PATH"],
                        PYTHONDONTWRITEBYTECODE="1", RELEASE_DISPATCH=str(self.root / "dispatch"))
        self.git("add", ".")
        self.git("commit", "-m", "Initial release")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "origin", "main")
        self.git("tag", "-a", "v0.1.0", "-m", "Initial tag")
        self.git("push", "origin", "v0.1.0")
        self.original_tag = self.git("rev-parse", "refs/tags/v0.1.0").stdout.strip()
        (self.checkout / "releases/v0.1.0.md").write_text("Updated release notes\n")
        self.git("commit", "-am", "Update notes")
        self.git("push", "origin", "main")

    def git(self, *arguments):
        return subprocess.run(["git", *arguments], cwd=self.checkout, env=self.env,
                              check=True, capture_output=True, text=True, timeout=10)

    def release(self, state, *arguments, **environment):
        return subprocess.run(["bash", "scripts/release.sh", "v0.1.0", *arguments],
                              cwd=self.checkout,
                              env=dict(self.env, RELEASE_STATE=state, **environment),
                              capture_output=True, text=True, timeout=10)

    def remote_tag(self):
        return self.git("ls-remote", "origin", "refs/tags/v0.1.0").stdout.split()[0]

    def test_explicit_draft_retry_dispatches_main(self):
        result = self.release("true", "--replace-unpublished-tag")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.remote_tag(), self.original_tag)
        self.assertEqual(self.git("rev-parse", "v0.1.0^{commit}").stdout,
                         self.git("rev-parse", "HEAD").stdout)
        self.assertEqual((self.root / "dispatch").read_text(),
                         "workflow run appimage.yml --ref main -f release_tag=v0.1.0\n")

    def test_published_release_cannot_move_tag(self):
        result = self.release("false", "--replace-unpublished-tag")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.remote_tag(), self.original_tag)
        self.assertFalse((self.root / "dispatch").exists())

    def test_retry_before_draft_exists(self):
        result = self.release("", "--replace-unpublished-tag")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.remote_tag(), self.original_tag)
        self.assertTrue((self.root / "dispatch").exists())

    def test_draft_requires_explicit_retry(self):
        result = self.release("true")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.remote_tag(), self.original_tag)
        self.assertFalse((self.root / "dispatch").exists())

    def test_api_failure_cannot_move_tag(self):
        result = self.release("", "--replace-unpublished-tag", RELEASE_API_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.remote_tag(), self.original_tag)
        self.assertFalse((self.root / "dispatch").exists())


class PublishTest(unittest.TestCase):
    FILES = [f"Quickshell_Calendar-{name}{end}" for name in ("0.1.0-x86_64.AppImage", "corresponding-sources.tar") for end in ("", ".sha256")]

    def publish(self, state):
        """Run the script against a gh that keeps the uploaded names. Return its result and those names."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for directory in ("packaging", "quickshell/calendar", "releases", "bin", "dist"):
                (root / directory).mkdir(parents=True)
            shutil.copyfile(REPO / "packaging/publish-release.sh", root / "packaging/publish-release.sh")
            (root / "quickshell/calendar/version.py").write_text('__version__ = "0.1.0"\n')
            (root / "releases/v0.1.0.md").write_text("Release notes\n")
            for name in self.FILES[::2]:
                (root / "dist" / name).write_text(name)
                with (root / "dist" / f"{name}.sha256").open("w") as checksum:
                    subprocess.run(["sha256sum", name], cwd=root / "dist", stdout=checksum, check=True, timeout=10)
            fake = root / "bin/gh"
            fake.write_text('''#!/bin/bash
set -eu
case "$1 $2" in
    "api "*) printf '%s\\n' "$RELEASE_STATE" ;;
    "release create"|"release upload") for each in "${@:4}"; do case $each in Quickshell*) [[ $each == *' '* ]] || { test -f "$each"; echo "$each"; } ;; esac; done > "$UPLOADED" ;;
    "release view") cat "$UPLOADED" ;;
    "release edit") ;;
    *) exit 2 ;;
esac
''')
            fake.chmod(0o755)
            uploaded = root / "uploaded"
            result = subprocess.run(["bash", "packaging/publish-release.sh", "v0.1.0", "dist"], cwd=root, capture_output=True, text=True, timeout=10,
                                    env=dict(os.environ, PATH=str(fake.parent) + os.pathsep + os.environ["PATH"], PYTHONDONTWRITEBYTECODE="1",
                                             RELEASE_STATE=state, UPLOADED=str(uploaded)))
            return result, uploaded.read_text().split() if uploaded.exists() else []

    def test_the_appimage_and_the_sources_are_separate_downloads(self):
        for state in ("", "true"):
            with self.subTest(draft=state):
                result, uploaded = self.publish(state)
                self.assertEqual((result.returncode, uploaded), (0, self.FILES), result.stderr)

    def test_a_published_release_is_not_replaced(self):
        result, uploaded = self.publish("false")
        self.assertEqual((result.returncode, uploaded), (1, []))
