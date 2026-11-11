#!/usr/bin/env python3
import os
import sys
import subprocess
import unittest
import tempfile
import re

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
GECKOPIT_DIR = os.path.dirname(TESTS_DIR)
HELPERS_DIR = os.path.join(GECKOPIT_DIR, "helpers")

for p in [GECKOPIT_DIR, HELPERS_DIR]:
    if p not in sys.path:
        sys.path.insert(0, p)

class TestBashCompletion(unittest.TestCase):
    def test_bash_completion_syntax_and_flag(self):
        comp_path = os.path.join(GECKOPIT_DIR, "completion", "geckopit.bash")
        self.assertTrue(os.path.isfile(comp_path))

        # 1. Test bash syntax validation via bash -n
        res_syntax = subprocess.run(["bash", "-n", comp_path], capture_output=True, text=True)
        self.assertEqual(res_syntax.returncode, 0, f"Bash completion syntax error: {res_syntax.stderr}")

        # 2. Test geckopit-cli --bash-completion flag
        cli_path = os.path.join(GECKOPIT_DIR, "geckopit-cli")
        res_cli = subprocess.run([sys.executable, cli_path, "--bash-completion"], capture_output=True, text=True)
        self.assertEqual(res_cli.returncode, 0)
        self.assertIn("complete -F _geckopit_completion geckopit-cli", res_cli.stdout)
        self.assertIn("_geckopit_get_packages", res_cli.stdout)
        self.assertIn("_geckopit_get_upgrade_targets", res_cli.stdout)
        self.assertIn("_geckopit_get_ignored_versions", res_cli.stdout)
        self.assertIn("--ignore", res_cli.stdout)
        self.assertIn("--unignore", res_cli.stdout)
        self.assertIn("--list-ignored", res_cli.stdout)

    def test_bash_completion_options_exact_parity_with_known_options(self):
        """Validates that all KNOWN_OPTIONS in geckopit-cli match the options in geckopit.bash exactly."""
        comp_path = os.path.join(GECKOPIT_DIR, "completion", "geckopit.bash")
        with open(comp_path, "r", encoding="utf-8") as f:
            bash_text = f.read()

        m = re.search(r"local options=\"([^\"]+)\"", bash_text)
        self.assertIsNotNone(m, "local options string not found in geckopit.bash")
        bash_options = set(m.group(1).split())

        cli_path = os.path.join(GECKOPIT_DIR, "geckopit-cli")
        with open(cli_path, "r", encoding="utf-8") as f:
            cli_text = f.read()
        m_cli = re.search(r"KNOWN_OPTIONS\s*=\s*\{([^}]+)\}", cli_text)
        self.assertIsNotNone(m_cli, "KNOWN_OPTIONS not found in geckopit-cli")
        items = [eval(x.strip()) for x in m_cli.group(1).split(",") if x.strip()]
        known_options = set(items)

        missing_from_bash = known_options - bash_options
        obsolete_in_bash = bash_options - known_options

        self.assertEqual(missing_from_bash, set(), f"Options in KNOWN_OPTIONS missing from geckopit.bash: {sorted(missing_from_bash)}")
        self.assertEqual(obsolete_in_bash, set(), f"Obsolete options in geckopit.bash not in KNOWN_OPTIONS: {sorted(obsolete_in_bash)}")

    def test_bash_completion_simulation(self):
        """Simulates bash completion behavior directly in bash."""
        comp_path = os.path.join(GECKOPIT_DIR, "completion", "geckopit.bash")

        def run_comp(words, cword):
            words_str = " ".join(f"\"{w}\"" for w in words)
            script = (
                f"source \"{comp_path}\"\n"
                f"COMP_WORDS=({words_str})\n"
                f"COMP_CWORD={cword}\n"
                "_geckopit_completion\n"
                "echo \"${COMPREPLY[@]}\"\n"
            )
            res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
            return res.stdout.strip().split()

        # 1. --sub should complete ONLY to --submit (never --submit-pool)
        sub_reply = run_comp(["geckopit-cli", "--sub"], 1)
        self.assertEqual(sub_reply, ["--submit"])

        # 2. --stream options
        stream_reply = run_comp(["geckopit-cli", "--stream", ""], 2)
        self.assertIn("factory", stream_reply)
        self.assertIn("leap-16.1", stream_reply)
        self.assertIn("leap-16.0", stream_reply)

        # 3. branch options
        branch_reply = run_comp(["geckopit-cli", "-b", ""], 2)
        self.assertIn("factory", branch_reply)
        self.assertIn("next", branch_reply)
        self.assertIn("stable", branch_reply)
        self.assertIn("unstable", branch_reply)

        # 4. Patch completion with --rebase-patch
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "fix1.patch"), "w") as f:
                f.write("diff")
            with open(os.path.join(tmpdir, "fix2.patch"), "w") as f:
                f.write("diff")
            script = (
                f"source \"{comp_path}\"\n"
                f"cd \"{tmpdir}\"\n"
                "COMP_WORDS=(geckopit-cli --rebase-patch \"\")\n"
                "COMP_CWORD=2\n"
                "_geckopit_completion\n"
                "echo \"${COMPREPLY[@]}\"\n"
            )
            res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
            patches = res.stdout.strip().split()
            self.assertEqual(sorted(patches), ["fix1.patch", "fix2.patch"])

if __name__ == "__main__":
    unittest.main()
