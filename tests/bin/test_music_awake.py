"""home/dot_bin's music-awake against fake playerctl and systemd-inhibit.

The fake playerctl prints the statuses queued for it, and before each one
notes in the log whether every lock taken so far is still held.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "home/dot_bin/executable_music-awake"


class MusicAwakeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "log"
        self.locks = self.tmp / "locks"
        self.statuses = self.tmp / "statuses"
        self.stub(
            "systemd-inhibit",
            f"""echo "inhibit $*" >> "{self.log}"
echo $$ >> "{self.locks}"
exec sleep 60""",
        )
        self.stub(
            "playerctl",
            f"""echo "playerctl $*" >> "{self.log}"
held() {{
  local pid out=""
  for pid in $(cat "{self.locks}" 2> /dev/null); do
    kill -0 "$pid" 2> /dev/null && out+=" held" || out+=" gone"
  done
  echo "locks:$out" >> "{self.log}"
}}
while IFS= read -r status; do
  sleep 0.3
  held
  printf '%s\\n' "$status"
done < "{self.statuses}"
sleep 0.3
held""",
        )
        system = self.tmp / "system"
        system.mkdir()
        for command in ("bash", "env", "cat", "sleep", "pkill"):
            (system / command).symlink_to(shutil.which(command))
        self.path = f"{self.bin}:{system}"

    def stub(self, name, body):
        script = self.bin / name
        script.write_text(f"#!/usr/bin/env bash\n{body}\n")
        script.chmod(0o755)

    def run_script(self, statuses, *args):
        self.statuses.write_text("".join(s + "\n" for s in statuses))
        result = subprocess.run(
            [str(SCRIPT), *args],
            env={"PATH": self.path},
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.log.read_text().splitlines() if self.log.exists() else []

    def lock_pids(self):
        return [int(p) for p in self.locks.read_text().split()]

    def assert_all_released(self):
        for pid in self.lock_pids():
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_holds_a_lock_only_while_playing(self):
        log = self.run_script(["Playing", "Paused", "Playing", ""])
        self.assertEqual(log[0], "playerctl --player=cliamp --follow status")
        self.assertEqual(
            [line for line in log if line.startswith(("inhibit", "locks"))],
            [
                "locks:",
                "inhibit --what=sleep --mode=block --who=cliamp "
                "--why=Playing music sleep infinity",
                "locks: held",
                "locks: gone",
                "inhibit --what=sleep --mode=block --who=cliamp "
                "--why=Playing music sleep infinity",
                "locks: gone held",
                "locks: gone gone",
            ],
        )
        self.assert_all_released()

    def test_playing_twice_keeps_one_lock(self):
        self.run_script(["Playing", "Playing", "Stopped"])
        self.assertEqual(len(self.lock_pids()), 1)
        self.assert_all_released()

    def test_a_lock_ended_from_outside_is_taken_again(self):
        self.statuses.write_text("")
        self.stub(
            "playerctl",
            f"""echo Playing
sleep 0.3
kill "$(cat "{self.locks}")"
sleep 0.2
echo Playing
sleep 0.3""",
        )
        self.run_script(["Playing"])
        self.assertEqual(len(self.lock_pids()), 2)
        self.assert_all_released()

    def test_follows_another_player_when_named(self):
        log = self.run_script(["Playing", ""], "spotify")
        self.assertEqual(log[0], "playerctl --player=spotify --follow status")
        self.assertIn("--who=spotify", log[2])
        self.assert_all_released()


if __name__ == "__main__":
    unittest.main()
