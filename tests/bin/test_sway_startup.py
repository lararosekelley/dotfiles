"""home/dot_bin/executable_sway-startup against a fake swaymsg."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "home/dot_bin/executable_sway-startup"

# Records each call. `exec -- kitty --class startup-NAME ...` adds a window with
# that app_id to the tree, and `exec -- gtk-launch DESKTOP` one named browser
# for zen.desktop and DESKTOP otherwise, unless the name is listed in $NEVER;
# get_tree prints them with pids and ids. Discord opens its updater's window
# before its own.
# With $CRASH set, the browser window is replaced by a new one when the script
# returns to workspace 1 at the end.
SWAYMSG = """\
#!/usr/bin/env bash
echo "$*" >> "{log}"
add() {{ echo "$1 $(($(wc -l < "{windows}") + 1))" >> "{windows}"; }}
case "$*" in
  "-q exec -- kitty --class startup-"*)
    id=$(sed -E 's/.*--class (startup-[a-z-]+).*/\\1/' <<< "$*")
    case " $NEVER " in *" ${{id#startup-}} "*) ;; *) add "$id" ;; esac
    ;;
  "-q exec -- gtk-launch "*)
    name=${{@: -1}}
    [ "$name" = zen.desktop ] && name=browser
    [ "$name" = com.discordapp.Discord ] && add splash
    case " $NEVER " in *" $name "*) ;; *) add "$name" ;; esac
    ;;
  "-q workspace number 1")
    if [ -n "$CRASH" ] && [ -e "{tmp}/started" ]; then
      sed -i 's/^browser /crashed /' "{windows}"
      add browser
    fi
    touch "{tmp}/started"
    ;;
  "-t get_tree")
    jq -R 'split(" ") | {{app_id: .[0], id: (.[1] | tonumber), pid: 1,
        name: (if .[0] == "splash" then "Discord Updater" else .[0] end)}}' \\
      "{windows}" | jq -s '{{nodes: map(select(.app_id != "crashed"))}}'
    ;;
esac
"""


class SwayStartupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "log"
        self.windows = self.tmp / "windows"
        self.windows.write_text("")
        swaymsg = self.bin / "swaymsg"
        swaymsg.write_text(
            SWAYMSG.format(log=self.log, windows=self.windows, tmp=self.tmp)
        )
        swaymsg.chmod(0o755)
        for program in ("callie", "fastfetch", "cliamp", "nvim", "linecast"):
            self.install(program)
        self.stub_settings = self.bin / "xdg-settings"
        self.stub_settings.write_text("#!/usr/bin/env bash\necho zen.desktop\n")
        self.stub_settings.chmod(0o755)
        system = self.tmp / "system"
        system.mkdir()
        for command in (
            "bash",
            "env",
            "jq",
            "rm",
            "sed",
            "seq",
            "sleep",
            "touch",
            "wc",
        ):
            (system / command).symlink_to(shutil.which(command))
        self.path = f"{self.bin}:{system}"

    def install(self, program):
        stub = self.bin / program
        stub.write_text("#!/usr/bin/env bash\n")
        stub.chmod(0o755)

    def run_script(self, *args, never="", crash="", guard="0"):
        env = {
            "PATH": self.path,
            "NEVER": never,
            "CRASH": crash,
            "SWAY_STARTUP_WAIT": "3",
            "SWAY_STARTUP_GUARD": guard,
            "XDG_RUNTIME_DIR": str(self.tmp),
        }
        return subprocess.run(
            [str(SCRIPT), *args], env=env, capture_output=True, text=True
        )

    def calls(self):
        return [c for c in self.log.read_text().splitlines() if c != "-t get_tree"]

    def test_the_layout_is_built_in_order(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.calls(),
            [
                "-q workspace number 1",
                "-q exec -- kitty --class startup-callie --hold callie tui",
                '-q [app_id="startup-callie"] focus, splith',
                "-q exec -- kitty --class startup-fastfetch --hold fastfetch",
                '-q [app_id="startup-fastfetch"] focus, splitv',
                "-q exec -- kitty --class startup-cliamp --hold cliamp",
                "-q workspace number 2",
                "-q exec -- kitty --class startup-nvim --hold nvim",
                "-q workspace number 3",
                "-q exec -- gtk-launch zen.desktop",
                "-q workspace number 4",
                "-q exec -- gtk-launch org.callieapp.Jot",
                "-q [con_id=6] move container to workspace number 4",
                "-q workspace number 5",
                "-q exec -- gtk-launch org.mozilla.thunderbird_esr",
                "-q [con_id=7] move container to workspace number 5",
                "-q workspace number 1",
            ],
        )

    def test_cliamp_waits_for_an_audio_output(self):
        # wpctl finds a default sink from its third call on
        count = self.tmp / "wpctl-calls"
        wpctl = self.bin / "wpctl"
        wpctl.write_text(
            "#!/usr/bin/env bash\n"
            f'echo x >> "{count}"\n'
            f'[ "$(wc -l < "{count}")" -ge 3 ]\n'
        )
        wpctl.chmod(0o755)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(count.read_text().splitlines()), 3)
        self.assertIn(
            "-q exec -- kitty --class startup-cliamp --hold cliamp", self.calls()
        )
        self.assertNotIn("no audio output", result.stderr)

    def test_cliamp_opens_anyway_when_no_audio_output_appears(self):
        wpctl = self.bin / "wpctl"
        wpctl.write_text("#!/usr/bin/env bash\nexit 1\n")
        wpctl.chmod(0o755)
        result = self.run_script()
        self.assertIn("no audio output appeared", result.stderr)
        self.assertIn(
            "-q exec -- kitty --class startup-cliamp --hold cliamp", self.calls()
        )

    def test_it_marks_itself_running_for_autosplit_and_clears_it_after(self):
        # the fake swaymsg's first call is while the script runs
        marker = self.tmp / "sway-startup.pid"
        seen = self.tmp / "seen"
        real = self.bin / "swaymsg"
        real.rename(self.bin / "swaymsg-real")
        real.write_text(
            "#!/usr/bin/env bash\n"
            f'[ -e "{seen}" ] \\\n'
            f'  || {{ read -r pid < "{marker}"; echo "$pid" > "{seen}"; }}\n'
            f'exec "{self.bin}/swaymsg-real" "$@"\n'
        )
        real.chmod(0o755)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(seen.read_text(), r"^[0-9]+\n$")
        self.assertFalse(marker.exists())

    def test_the_wide_layout_adds_jot_linecast_shells_and_the_apps(self):
        result = self.run_script("wide")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.calls(),
            [
                "-q workspace number 1",
                "-q exec -- kitty --class startup-callie --hold callie tui",
                '-q [app_id="startup-callie"] focus, splith',
                "-q exec -- kitty --class startup-fastfetch --hold fastfetch",
                '-q [app_id="startup-fastfetch"] focus, splitv',
                "-q exec -- kitty --class startup-cliamp --hold cliamp",
                '-q [app_id="startup-cliamp"] focus, focus parent',
                "-q exec -- gtk-launch org.callieapp.Jot",
                '-q [app_id="startup-callie"] focus, splith',
                "-q exec -- kitty --class startup-linecast --hold "
                "linecast sky --fov 180",
                '-q [app_id="startup-linecast"] move left, focus, splitv',
                "-q exec -- kitty --class startup-shell-left --hold",
                "-q workspace number 2",
                "-q exec -- kitty --class startup-nvim --hold nvim",
                '-q [app_id="startup-nvim"] focus, splith',
                "-q exec -- kitty --class startup-shell --hold",
                '-q [app_id="startup-shell"] focus, splitv',
                "-q exec -- kitty --class startup-shell-below --hold",
                '-q [app_id="startup-nvim"] resize set width 66 ppt',
                "-q workspace number 3",
                "-q exec -- gtk-launch zen.desktop",
                "-q [con_id=10] move container to workspace number 3, focus, splith",
                "-q exec -- gtk-launch net.thunderbird.Thunderbird",
                "-q [con_id=11] mark --add _sway_startup_mail, "
                "move container to workspace number 3, focus",
                "-q [con_id=10] resize set width 60 ppt",
                "-q workspace number 4",
                "-q exec -- gtk-launch com.slack.Slack",
                "-q [con_id=12] move container to workspace number 4, focus, splith",
                "-q exec -- gtk-launch com.discordapp.Discord",
                "-q [con_id=14] move container to workspace number 4, focus",
                "-q exec -- gtk-launch "
                "chrome-agimnkijcaahngcdmfeangaknmldooml-Default",
                "-q [con_id=15] move container to workspace number 4",
                "-q workspace number 1",
            ],
        )

    def test_an_app_that_never_appears_is_reported(self):
        result = self.run_script("wide", never="net.thunderbird.Thunderbird")
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Thunderbird (net.thunderbird.Thunderbird) never appeared", result.stderr
        )
        calls = self.calls()
        self.assertIn("-q exec -- gtk-launch com.slack.Slack", calls)

    def test_a_browser_that_reopens_after_a_crash_is_put_back(self):
        result = self.run_script("wide", crash="1", guard="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        new_id = len(self.windows.read_text().splitlines())
        self.assertEqual(
            self.calls()[-1],
            f"-q [con_id={new_id}] move container to mark _sway_startup_mail, "
            "move left, resize set width 60 ppt",
        )

    def test_on_a_laptop_a_reopened_browser_goes_back_to_workspace_3(self):
        result = self.run_script(crash="1", guard="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        new_id = len(self.windows.read_text().splitlines())
        self.assertEqual(
            self.calls()[-1],
            f"-q [con_id={new_id}] move container to workspace number 3",
        )

    def test_a_browser_still_open_is_left_alone(self):
        result = self.run_script("wide", guard="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[-1], "-q workspace number 1")

    def test_a_browser_that_never_appears_is_reported_and_the_rest_still_open(self):
        result = self.run_script("wide", never="browser")
        self.assertEqual(result.returncode, 1)
        self.assertIn("the browser (zen.desktop) never appeared", result.stderr)
        self.assertIn("-q exec -- kitty --class startup-nvim --hold nvim", self.calls())
        self.assertEqual(self.calls()[-1], "-q workspace number 1")

    def test_a_missing_program_gets_a_plain_shell(self):
        (self.bin / "callie").unlink()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-q exec -- kitty --class startup-callie --hold", self.calls())

    def test_a_window_that_never_appears_is_reported_and_the_rest_still_open(self):
        result = self.run_script(never="fastfetch")
        self.assertEqual(result.returncode, 1)
        self.assertIn("startup-fastfetch never appeared", result.stderr)
        calls = self.calls()
        self.assertNotIn('-q [app_id="startup-fastfetch"] focus, splitv', calls)
        self.assertIn("-q exec -- kitty --class startup-cliamp --hold cliamp", calls)
        self.assertIn("-q exec -- kitty --class startup-nvim --hold nvim", calls)
        self.assertEqual(calls[-1], "-q workspace number 1")


if __name__ == "__main__":
    unittest.main()
