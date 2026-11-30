"""scripts/setup/login-screen against fake sudo, dnf, and systemctl."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/setup/login-screen"
THEME = ("config.ini", "config-1.5.ini", "callie-colors.sh", "callie.ini", "pam")
TOOLS = (
    "bash",
    "env",
    "dirname",
    "cmp",
    "git",
    "awk",
    "grep",
    "sort",
    "head",
    "cp",
    "sed",
    "mktemp",
    "rm",
    "install",
    "mkdir",
    "chmod",
    "mv",
    "cat",
)

# Ly's packaged PAM file, in part
PAM = """\
auth       include      login
-session   optional     pam_systemd.so       class=greeter
session    include      login
"""

# A unit is enabled when its name is in the state file; `enable` adds to it and
# `disable` takes it out. sddm is the display manager until it is disabled.
SYSTEMCTL = """\
case "$1" in
  is-enabled) grep -qx -- "${{@: -1}}" "{state}" ;;
  enable) printf '%s\\n' "${{@:2}}" >> "{state}" ;;
  disable)
    for unit in "${{@:2}}"; do
      grep -vx -- "$unit" "{state}" > "{state}.new"; mv "{state}.new" "{state}"
    done
    ;;
  show)
    if grep -qx sddm.service "{state}"; then echo sddm.service
    else echo display-manager.service; fi
    ;;
esac
"""

# installing Ly adds the ly command, of version $LY_VERSION, and the packaged
# /etc/ly
DNF = """\
printf '#!/bin/sh\\necho "info: ly version ${{LY_VERSION:-1.5.0}}"\\n' > "{bin}/ly"
chmod +x "{bin}/ly"
mkdir -p "{etc}/lang"; echo packaged > "{etc}/config.ini"
"""


class LoginScreenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "log"
        self.state = self.tmp / "enabled"
        self.state.write_text("sddm.service\n")
        self.etc = self.tmp / "etc-ly"
        self.pam = self.tmp / "pam-ly"
        self.pam.write_text(PAM)
        self.cmdline = self.tmp / "cmdline"
        self.cmdline.write_text("ro rhgb quiet\n")
        # the theme in a repo of its own, with one older config committed first
        self.source = self.tmp / "theme"
        self.source.mkdir()
        self.git("init", "-q")
        (self.source / "config.ini").write_text("old theme\n")
        self.git("add", ".")
        self.git("commit", "-qm", "old")
        for name in THEME:
            (self.source / name).write_text((REPO / "system/ly" / name).read_text())
        self.git("add", ".")
        self.git("commit", "-qm", "new")
        # a PATH without the machine's own ly, dnf, or systemctl
        self.system = self.tmp / "system"
        self.system.mkdir()
        for command in TOOLS:
            (self.system / command).symlink_to(shutil.which(command))
        self.stub("sudo", '"$@"')
        self.stub("systemctl", SYSTEMCTL.format(state=self.state))
        self.stub("dnf", DNF.format(bin=self.bin, etc=self.etc))
        self.stub("pacman", DNF.format(bin=self.bin, etc=self.etc))
        # the option shows in the kernel's command line as if after a reboot
        self.stub("grubby", f'echo "ro rhgb quiet fbcon=nodefer" > "{self.cmdline}"')

    def git(self, *args):
        subprocess.run(
            [
                "git",
                "-C",
                str(self.source),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "-c",
                "commit.gpgsign=false",
            ]
            + list(args),
            check=True,
        )

    def stub(self, name, body="exit 0"):
        script = self.bin / name
        script.write_text(
            f'#!/usr/bin/env bash\necho "{name} $*" >> "{self.log}"\n{body}\n'
        )
        script.chmod(0o755)

    def run_script(self, *args, machine="desktop", distro="fedora", ly="1.5.0"):
        os_release = self.tmp / "os-release"
        os_release.write_text(f"ID={distro}\n")
        self.log.write_text("")
        env = {
            "PATH": f"{self.bin}:{self.system}",
            "HOME": str(self.tmp),
            "SETUP_MACHINE": machine,
            "SETUP_OS_RELEASE": str(os_release),
            "SETUP_LY_ETC": str(self.etc),
            "SETUP_LY_SOURCE": str(self.source),
            "SETUP_LY_PAM": str(self.pam),
            "SETUP_CMDLINE": str(self.cmdline),
            "LY_VERSION": ly,
        }
        return subprocess.run(
            [str(SCRIPT), *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )

    def sudo(self):
        return [c for c in self.log.read_text().splitlines() if c.startswith("sudo")]

    def enabled(self):
        return self.state.read_text().split()

    def test_a_fresh_desktop_gets_ly_themed_and_enabled(self):
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sudo()[0], "sudo dnf install -y ly")
        self.assertEqual((self.etc / "config.ini.orig").read_text(), "packaged\n")
        for name, dest in zip(
            THEME[1:4], ("config.ini", "callie-colors.sh", "lang/callie.ini")
        ):
            self.assertEqual(
                (self.etc / dest).read_text(), (self.source / name).read_text()
            )
        self.assertTrue((self.etc / "callie-colors.sh").stat().st_mode & 0o111)
        self.assertEqual(self.enabled(), ["ly@tty2.service"])
        self.assertIn("sudo systemctl disable sddm.service", self.sudo())

    def test_the_pam_file_is_replaced_and_the_packaged_one_kept(self):
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pam.read_text(), (self.source / "pam").read_text())
        self.assertEqual(Path(f"{self.pam}.orig").read_text(), PAM)

    def test_a_locally_edited_pam_file_is_left_alone(self):
        self.run_script("--yes")
        self.pam.write_text("my own rules\n")
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pam-ly has changes of its own; left alone", result.stderr)
        self.assertEqual(self.pam.read_text(), "my own rules\n")

    def test_the_desktop_gets_fbcon_nodefer(self):
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "sudo grubby --update-kernel=ALL --args=fbcon=nodefer", self.sudo()
        )

    def test_fbcon_nodefer_already_set_is_left_alone(self):
        self.cmdline.write_text("ro quiet fbcon=nodefer\n")
        result = self.run_script("--yes")
        self.assertIn("present: fbcon=nodefer", result.stdout)
        self.assertFalse([c for c in self.sudo() if "grubby" in c])

    def test_arch_machines_keep_the_kernel_options(self):
        self.run_script("--yes", machine="framework", distro="arch")
        self.assertFalse([c for c in self.sudo() if "grubby" in c])

    def test_a_second_run_changes_nothing(self):
        self.run_script("--yes")
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sudo(), [])
        self.assertIn("present: ly", result.stdout)
        self.assertIn("enabled: ly@tty2.service", result.stdout)

    def test_an_older_theme_is_replaced_and_the_backup_kept(self):
        self.run_script("--yes")
        (self.etc / "config.ini").write_text("old theme\n")
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.etc / "config.ini").read_text(),
            (self.source / "config-1.5.ini").read_text(),
        )
        self.assertEqual((self.etc / "config.ini.orig").read_text(), "packaged\n")

    def test_ly_before_1_5_gets_its_own_config(self):
        self.run_script("--yes", ly="1.4.1")
        self.assertEqual(
            (self.etc / "config.ini").read_text(),
            (self.source / "config.ini").read_text(),
        )

    def test_the_ly_1_4_theme_is_replaced_once_ly_is_1_5(self):
        self.run_script("--yes", ly="1.4.1")
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.etc / "config.ini").read_text(),
            (self.source / "config-1.5.ini").read_text(),
        )
        self.assertEqual((self.etc / "config.ini.orig").read_text(), "packaged\n")

    def test_a_locally_edited_config_is_left_alone(self):
        self.run_script("--yes")
        (self.etc / "config.ini").write_text("my own edits\n")
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("has changes of its own; left alone", result.stderr)
        self.assertEqual((self.etc / "config.ini").read_text(), "my own edits\n")

    def test_a_getty_on_tty2_is_disabled_too(self):
        self.state.write_text("sddm.service\ngetty@tty2.service\n")
        self.run_script("--yes")
        self.assertIn(
            "sudo systemctl disable sddm.service getty@tty2.service", self.sudo()
        )
        self.assertEqual(self.enabled(), ["ly@tty2.service"])

    def test_without_a_terminal_sudo_is_never_run(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sudo(), [])
        self.assertIn("Ly not installed (no terminal, or declined)", result.stderr)

    def test_a_dry_run_changes_nothing(self):
        result = self.run_script("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would run: sudo dnf install -y ly", result.stdout)
        self.assertIn("would run: sudo systemctl enable ly@tty2.service", result.stdout)
        self.assertEqual(self.sudo(), [])
        self.assertFalse(self.etc.exists())
        self.assertEqual(self.pam.read_text(), PAM)
        self.assertEqual(self.enabled(), ["sddm.service"])

    def test_arch_installs_with_pacman(self):
        self.run_script("--yes", machine="framework", distro="arch")
        self.assertEqual(self.sudo()[0], "sudo pacman -S --needed --noconfirm ly")

    def test_other_fedora_machines_are_skipped(self):
        result = self.run_script("--yes", machine="framework")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped", result.stdout)
        self.assertEqual(self.sudo(), [])

    def test_a_failed_install_skips_the_rest(self):
        self.stub("dnf", "exit 1")
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.sudo(), ["sudo dnf install -y ly"])


if __name__ == "__main__":
    unittest.main()
