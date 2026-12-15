"""Tests for queue selection without touching systemd or a production database."""
import os
import hashlib
import shutil
from pathlib import Path
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "scripts/rd-deploy.sh"
CANON = "/opt/veles/data/rd"
LEGACY = "/opt/veles/backend/data/rd"


class RdDeployTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "bin").mkdir()
        self.proc = self.root / "proc"
        for pid in ("11", "12"):
            (self.proc / pid).mkdir(parents=True)
        self.systemd = self.root / "system"
        self.mock = self.root / "bin/systemctl"
        self.mock.write_text('''#!/bin/bash
if [ "$1" = "is-active" ]; then exit 0; fi
if [ "$1" = "show" ]; then
  if [ "$2" = "veles" ]; then echo 11; else echo 12; fi
  exit 0
fi
exit 1
''')
        self.mock.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}

    def run_helper(self, command, *args):
        return subprocess.run(
            ["bash", "-c", 'source "$1"; shift; ' + command, "test", str(HELPER), *map(str, args)],
            env=self.env, capture_output=True, text=True,
        )

    def set_process_dir(self, pid, path):
        (self.proc / pid / "environ").write_bytes(f"RD_DATA_DIR={path}\0X=1\0".encode())

    def test_running_api_selects_queue_and_overrides_old_worker(self):
        self.set_process_dir("11", CANON)
        self.set_process_dir("12", LEGACY)
        old = self.systemd / "veles-rd-worker.service.d/queue-path.conf"
        old.parent.mkdir(parents=True)
        old.write_text(f'[Service]\nEnvironment="RD_DATA_DIR={LEGACY}"\nReadWritePaths=\nReadWritePaths="{LEGACY}"\n')
        selected = self.run_helper('rd_api_dir "$1"', self.proc)
        self.assertEqual((selected.returncode, selected.stdout.strip()), (0, CANON))
        result = self.run_helper('rd_write_overrides "$1" "$2"', self.systemd, CANON)
        self.assertEqual(result.returncode, 0, result.stderr)
        again = self.run_helper('rd_write_overrides "$1" "$2"', self.systemd, CANON)
        self.assertEqual(again.returncode, 0, again.stderr)
        for unit in ("veles", "veles-rd-worker"):
            unit_dir = self.systemd / f"{unit}.service.d"
            override = (unit_dir / "zzzz-veles-rd-queue.conf").read_text()
            env_file = unit_dir / "zzzz-veles-rd-queue.env"
            self.assertIn(f'EnvironmentFile={env_file}', override)
            self.assertEqual(env_file.read_text(), f'RD_DATA_DIR="{CANON}"\n')
            self.assertIn(f'ReadWritePaths="{CANON}"', override)
        self.assertIn(LEGACY, old.read_text())
        mismatch = self.run_helper('rd_verify_process veles-rd-worker "$1" "$2"', CANON, self.proc)
        self.assertNotEqual(mismatch.returncode, 0)
        self.set_process_dir("12", CANON)
        for unit in ("veles", "veles-rd-worker"):
            checked = self.run_helper('rd_verify_process "$1" "$2" "$3"', unit, CANON, self.proc)
            self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_existing_legacy_api_is_preserved_and_unknown_path_rejected(self):
        self.set_process_dir("11", LEGACY)
        result = self.run_helper('rd_api_dir "$1"', self.proc)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, LEGACY))
        result = self.run_helper('rd_write_overrides "$1" "$2"', self.systemd, LEGACY)
        self.assertEqual(result.returncode, 0, result.stderr)
        for unit in ("veles", "veles-rd-worker"):
            env_file = self.systemd / f"{unit}.service.d/zzzz-veles-rd-queue.env"
            self.assertEqual(env_file.read_text(), f'RD_DATA_DIR="{LEGACY}"\n')
        self.set_process_dir("11", "/other/location")
        result = self.run_helper('rd_api_dir "$1"', self.proc)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(env_file.read_text(), f'RD_DATA_DIR="{LEGACY}"\n')

    def test_unset_api_path_uses_original_default(self):
        (self.proc / "11/environ").write_bytes(b"X=1\0")
        result = self.run_helper('rd_api_dir "$1"', self.proc)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, LEGACY))

    def test_empty_api_path_does_not_silently_select_another_queue(self):
        self.set_process_dir("11", "")
        result = self.run_helper('rd_api_dir "$1"', self.proc)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("Пустой RD_DATA_DIR", result.stderr)

    def test_running_api_with_inaccessible_environment_fails(self):
        (self.proc / "11").rmdir()
        result = self.run_helper('rd_api_dir "$1"', self.proc)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Не удалось прочитать", result.stderr)

    def test_deploy_loads_updated_helper_after_pull(self):
        project = self.root / "project"
        scripts = project / "scripts"
        scripts.mkdir(parents=True)
        helper = scripts / "rd-deploy.sh"
        helper.write_text(f'rd_api_dir() {{ echo {CANON}; }}\n')
        new_helper = self.root / "updated-helper"
        new_helper.write_text('echo "updated helper loaded"\nexit 42\n')
        script = (ROOT / "scripts/deploy.sh").read_text()
        script = script.replace('APP=/opt/veles', f'APP={project}', 1)
        script = script.replace('/root/veles-prev-commit.txt', str(self.root / "previous"))
        script = script.replace('/root/veles-env-', str(self.root / "env-"))
        deploy = scripts / "deploy.sh"
        deploy.write_text(script)
        for command, content in {
            "id": 'echo 0',
            "sudo": 'exit 0',
            "cp": 'exit 0',
            "git": '''case "$1" in
  rev-parse) echo 1234 ;;
  pull) cat "$NEXT_HELPER" > "$TEST_PROJECT/scripts/rd-deploy.sh" ;;
esac''',
        }.items():
            path = self.root / "bin" / command
            path.write_text(f'#!/bin/bash\n{content}\n')
            path.chmod(0o755)
        env = {**self.env, "NEXT_HELPER": str(new_helper), "TEST_PROJECT": str(project)}
        result = subprocess.run(["bash", str(deploy)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertIn("updated helper loaded", result.stdout)
        self.assertIn(f"Очередь РД: {CANON}", result.stdout)

    def test_startup_mismatch_is_retried_until_three_consecutive_matches(self):
        self.set_process_dir("11", "")
        self.set_process_dir("12", CANON)
        self.env.update(MOCK_STATE=str(self.root / "state"), MOCK_PROC=str(self.proc))
        self.mock.write_text('''#!/bin/bash
if [ "$1" = "is-active" ]; then
  if [ "$3" = "veles" ]; then
    n=0; [ ! -f "$MOCK_STATE" ] || read -r n < "$MOCK_STATE"
    n=$((n+1)); printf '%s\\n' "$n" > "$MOCK_STATE"
    if [ "$n" -eq 1 ] || [ "$n" -eq 4 ]; then
      printf 'RD_DATA_DIR=\\0' > "$MOCK_PROC/11/environ"
    else
      printf 'RD_DATA_DIR=/opt/veles/data/rd\\0' > "$MOCK_PROC/11/environ"
    fi
  fi
  exit 0
fi
if [ "$1" = "show" ]; then
  if [ "$2" = "veles" ]; then echo 11; else echo 12; fi
  exit 0
fi
exit 1
''')
        result = self.run_helper('rd_wait_for_processes "$1" "$2" 8 0', CANON, self.proc)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "state").read_text().strip(), "7")

    def test_persistent_mismatch_and_inactive_service_fail(self):
        self.set_process_dir("11", CANON)
        self.set_process_dir("12", LEGACY)
        result = self.run_helper('rd_wait_for_processes "$1" "$2" 4 0', CANON, self.proc)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("veles-rd-worker использует", result.stderr)
        self.set_process_dir("12", CANON)
        self.mock.write_text(self.mock.read_text().replace('if [ "$1" = "is-active" ]; then exit 0; fi',
                                                          'if [ "$1" = "is-active" ]; then exit 1; fi'))
        result = self.run_helper('rd_wait_for_processes "$1" "$2" 4 0', CANON, self.proc)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("не активен", result.stderr)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze unavailable")
    def test_generated_systemd_files_are_accepted(self):
        result = self.run_helper('rd_write_overrides "$1" "$2"', self.systemd, CANON)
        self.assertEqual(result.returncode, 0, result.stderr)
        base_env = self.root / "base.env"
        base_env.write_text("RD_DATA_DIR=\n")
        units = []
        for unit in ("veles", "veles-rd-worker"):
            path = self.systemd / f"{unit}.service"
            path.write_text(f"[Unit]\nDescription=RD test\n[Service]\nEnvironmentFile={base_env}\nExecStart=/usr/bin/true\n")
            units.append(str(path))
        result = subprocess.run(["systemd-analyze", "verify", *units], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ignoring", result.stderr.lower())

    def test_backup_targets_explicit_api_queue_despite_env_file(self):
        project = self.root / "project"
        scripts = project / "scripts"
        scripts.mkdir(parents=True)
        backup = scripts / "backup_db.sh"
        backup.write_bytes((ROOT / "scripts/backup_db.sh").read_bytes())
        db = project / "main.sqlite"
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE sample(id INTEGER)")
        old, active = project / "old", project / "active"
        for directory, data in ((old, b"old PDF"), (active, b"active PDF")):
            directory.mkdir()
            digest = hashlib.sha256(data).hexdigest()
            (directory / digest[:2]).mkdir()
            (directory / digest[:2] / f"{digest}.pdf").write_bytes(data)
            with sqlite3.connect(directory / "rd.sqlite3") as conn:
                conn.execute("CREATE TABLE rd_revision(file_sha256 TEXT)")
                conn.execute("INSERT INTO rd_revision VALUES(?)", (digest,))
        (project / ".env").write_text(f"RD_DATA_DIR={old}\n")
        env = {**self.env, "DATABASE_URL": f"sqlite:///{db}", "RD_DATA_DIR": str(active),
               "BACKUPS_DIR": str(project / "backups")}
        result = subprocess.run(["bash", str(backup)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        archive, = (project / "backups/db").glob("rd_*.tar.gz")
        with tarfile.open(archive) as bundle:
            active_sha = hashlib.sha256(b"active PDF").hexdigest()
            self.assertEqual(bundle.extractfile(f"{active_sha[:2]}/{active_sha}.pdf").read(), b"active PDF")
            old_sha = hashlib.sha256(b"old PDF").hexdigest()
            self.assertNotIn(f"{old_sha[:2]}/{old_sha}.pdf", bundle.getnames())


if __name__ == "__main__":
    unittest.main()
