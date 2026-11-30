"""home/dot_bin's sleep-blockers against fake logind, sway, and rofi.

The fake rofi answers each prompt with the first entry containing the text
queued for it, printing its index when asked for one (-format i).
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "home/dot_bin/executable_sleep-blockers"
ME = os.getuid()


def inhibitor(what, who, why, mode, uid, pid):
    return [what, who, why, mode, uid, pid]


class SleepBlockersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "log"
        self.log.write_text("")
        self.answers = self.tmp / "answers"
        self.answers.write_text("")
        self.inhibitors = self.tmp / "inhibitors.json"
        self.tree = self.tmp / "tree.json"
        self.comms = self.tmp / "comms"
        self.comms.write_text("")
        # a process standing in for a systemd-inhibit holding a lock
        self.holder = subprocess.Popen(["sleep", "60"])
        self.addCleanup(self.holder.kill)
        self.set_blockers([], [])
        inhibitors = f'"$(cat "{self.inhibitors}")"'
        self.stub("busctl", f"printf '{{\"data\":[%s]}}' {inhibitors}")
        self.stub(
            "swaymsg",
            f"""if [ "$1" = -t ]; then cat "{self.tree}"
else echo "swaymsg $*" >> "{self.log}"; fi""",
        )
        # ps -o comm= -p PID prints the comm listed for PID, or nothing
        self.stub(
            "ps", f'awk -v p="${{@: -1}}" \'$1 == p {{ print $2 }}\' "{self.comms}"'
        )
        self.stub(
            "rofi",
            f"""lines=$(cat)
printf '%s\\n---\\n' "$lines" >> "{self.tmp}/shown"
answer=$(head -n 1 "{self.answers}")
sed -i 1d "{self.answers}"
[ -n "$answer" ] || exit 1
if [[ " $* " == *" -format i "* ]]; then
  n=$(grep -n -F -m 1 -- "$answer" <<< "$lines" | cut -d: -f1)
  echo $((n - 1))
else
  grep -F -m 1 -- "$answer" <<< "$lines"
fi""",
        )
        for name in ("pkill", "notify-send", "waybar-refresh"):
            self.stub(name, f'echo "{name} $*" >> "{self.log}"')
        system = self.tmp / "system"
        system.mkdir()
        for command in (
            "bash",
            "env",
            "cat",
            "grep",
            "sed",
            "head",
            "cut",
            "awk",
            "jq",
            "id",
        ):
            (system / command).symlink_to(shutil.which(command))
        self.path = f"{self.bin}:{system}"

    def stub(self, name, body):
        script = self.bin / name
        script.write_text(f"#!/usr/bin/env bash\n{body}\n")
        script.chmod(0o755)

    def set_blockers(self, inhibitors, windows):
        self.inhibitors.write_text(json.dumps(inhibitors))
        self.tree.write_text(json.dumps({"nodes": windows}))

    def window(self, con_id, app_id, inhibiting, application="none"):
        return {
            "id": con_id,
            "pid": 100 + con_id,
            "app_id": app_id,
            "name": f"{app_id} title",
            "inhibit_idle": inhibiting,
            "idle_inhibitors": {"user": "fullscreen", "application": application},
        }

    def agent_lock(self):
        pid = self.holder.pid
        self.comms.write_text(f"{pid} systemd-inhibit\n")
        return inhibitor(
            "sleep:idle", "Agent Awake (claude, ~/x)", "Coding agent", "block", ME, pid
        )

    def run_script(self, *args, answers=()):
        self.answers.write_text("".join(a + "\n" for a in answers))
        return subprocess.run(
            [str(SCRIPT), *args],
            env={"PATH": self.path, "HOME": str(self.tmp)},
            capture_output=True,
            text=True,
        )

    def status(self):
        result = self.run_script("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def calls(self):
        return self.log.read_text().splitlines()

    def test_nothing_blocking_hides_the_pill(self):
        self.set_blockers(
            [inhibitor("sleep", "NetworkManager", "networks", "delay", 0, 1)],
            [self.window(5, "kitty", False)],
        )
        self.assertEqual(self.status(), {"text": ""})

    def test_blockers_show_in_the_tooltip(self):
        self.set_blockers(
            [
                self.agent_lock(),
                inhibitor("shutdown", "updates", "installing", "block", 0, 2),
            ],
            [self.window(5, "mpv", True)],
        )
        status = self.status()
        self.assertEqual(status["class"], "blocking")
        self.assertEqual(
            status["tooltip"].splitlines(),
            [
                "Blocking sleep:",
                "Agent Awake (claude, ~/x): Coding agent",
                "mpv: mpv title",
                "Click to disallow one",
            ],
        )

    def test_disallowing_a_systemd_inhibit_lock_ends_it(self):
        self.set_blockers([self.agent_lock()], [])
        result = self.run_script(answers=("Agent Awake", "no"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.holder.wait(timeout=5), -15)
        self.assertIn(f"pkill -TERM -P {self.holder.pid}", self.calls())
        self.assertIn("waybar-refresh 12", self.calls())

    def test_allowing_leaves_the_lock_alone(self):
        self.set_blockers([self.agent_lock()], [])
        self.run_script(answers=("Agent Awake", "yes"))
        self.assertIsNone(self.holder.poll())
        self.assertEqual(self.calls(), [])

    def test_disallowing_sways_rule_turns_it_off_for_the_window(self):
        self.set_blockers([], [self.window(7, "mpv", True)])
        result = self.run_script(answers=("mpv", "no"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("swaymsg -q [con_id=7] inhibit_idle none", self.calls())

    def test_an_apps_own_inhibitor_cant_be_disallowed(self):
        self.set_blockers([], [self.window(7, "zen", True, application="enabled")])
        self.run_script(answers=("zen",))
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].startswith("notify-send Can't disallow zen"))

    def test_another_processs_lock_cant_be_disallowed(self):
        self.set_blockers([inhibitor("sleep", "backup", "copying", "block", 0, 1)], [])
        self.run_script(answers=("backup",))
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].startswith("notify-send Can't disallow backup"))

    def test_picking_the_second_of_two_ends_only_that_one(self):
        other = subprocess.Popen(["sleep", "60"])
        self.addCleanup(other.kill)
        first = self.agent_lock()
        self.comms.write_text(
            f"{self.holder.pid} systemd-inhibit\n{other.pid} systemd-inhibit\n"
        )
        second = inhibitor(
            "sleep", "Agent Awake (codex, ~/y)", "Coding", "block", ME, other.pid
        )
        self.set_blockers([first, second], [])
        self.run_script(answers=("codex", "no"))
        self.assertEqual(other.wait(timeout=5), -15)
        self.assertIsNone(self.holder.poll())

    def test_cancelling_the_menu_does_nothing(self):
        self.set_blockers([self.agent_lock()], [])
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertIsNone(self.holder.poll())

    def test_with_nothing_blocking_a_click_says_so(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.calls(), ["notify-send -t 3000 Nothing is blocking sleep"]
        )


if __name__ == "__main__":
    unittest.main()
