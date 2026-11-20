#!/usr/bin/env python3
import os
import sys
import io
import unittest
from unittest.mock import patch
import importlib.util
from importlib.machinery import SourceFileLoader

import os
import sys

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
GECKOPIT_DIR = os.path.dirname(TESTS_DIR)
HELPERS_DIR = os.path.join(GECKOPIT_DIR, "helpers")

for p in [GECKOPIT_DIR, HELPERS_DIR]:
    if p not in sys.path:
        sys.path.insert(0, p)

class TestSinglePackageDashboardFormatting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        import importlib.util
        from importlib.machinery import SourceFileLoader
        cli_path = os.path.join(GECKOPIT_DIR, "geckopit-cli")
        loader = SourceFileLoader("geckopit_cli", cli_path)
        spec = importlib.util.spec_from_file_location("geckopit_cli", cli_path, loader=loader)
        cls.cli = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.cli)

    def test_dashboard_single_forward_pr_formatting(self):
        import io
        from unittest.mock import patch

        data = {
            'repo_name': 'testpkg',
            'pkg_dir': '/path/to/testpkg',
            'active_branch': 'next',
            'stable_branch': 'factory',
            'unstable_branch': 'next',
            'worktree': {'ahead': 0, 'behind': 0, 'dirty': False, 'untracked': False},
            'sync': {'pool_ahead': 2, 'pool_behind': 0, 'pool_status': 'In Sync', 'next_ahead': 1, 'next_behind': 0, 'next_status': 'Ahead (ok)'},
            'version': {'factory_ver': '51.0.8', 'upstream_stable': '51.0.9', 'next_ver': '51.0.9', 'upstream_latest': '51.0.9', 'needs_update': False},
            'pr': {
                'has_pr': True,
                'has_forward_pr': True,
                'count': 1,
                'number': 2,
                'url': 'https://src.opensuse.org/GNOME/testpkg/pulls/2',
                'prs': [
                    {
                        'number': 2,
                        'title': 'Update testpkg to version 51.0.9',
                        'author': 'dimstar',
                        'base': 'factory',
                        'head': 'next',
                        'url': 'https://src.opensuse.org/GNOME/testpkg/pulls/2',
                        'is_forward': True
                    }
                ]
            }
        }

        buf = io.StringIO()
        with patch('sys.stdout', buf):
            self.cli.render_single_package_dashboard(data)
        out = buf.getvalue()

        # 1. Verify Branch Sync states (PR #2 pending) rather than (Ready for PR)
        self.assertIn("next ahead of factory by 1 commit (PR #2 pending)", out)
        self.assertNotIn("Ready for PR", out)

        # 2. Verify singular 'commit'
        self.assertIn("1 commit", out)
        self.assertNotIn("1 commits", out)

        # 3. Verify Active PR shows PR #2 on line 1 and URL on line 2 with no repeated sub-bullet
        self.assertIn('Active PR:     [32m🟢 PR #2[0m by @dimstar: "Update testpkg to version 51.0.9" (➔ factory) [32m[Forward][0m', out)
        self.assertIn('                    https://src.opensuse.org/GNOME/testpkg/pulls/2', out)
        self.assertNotIn('• PR #2', out)

    def test_dashboard_multi_pr_formatting(self):
        import io
        from unittest.mock import patch

        data = {
            'repo_name': 'testpkg',
            'pkg_dir': '/path/to/testpkg',
            'active_branch': 'next',
            'stable_branch': 'factory',
            'unstable_branch': 'next',
            'worktree': {'ahead': 0, 'behind': 0, 'dirty': False, 'untracked': False},
            'sync': {'pool_ahead': 0, 'pool_behind': 0, 'pool_status': 'In Sync', 'next_ahead': 1, 'next_behind': 0, 'next_status': 'Ahead (ok)'},
            'version': {'factory_ver': '51.0.9', 'upstream_stable': '51.0.9', 'next_ver': '51.0.9', 'upstream_latest': '51.0.9', 'needs_update': False},
            'pr': {
                'has_pr': True,
                'has_forward_pr': True,
                'count': 2,
                'number': 2,
                'url': 'https://src.opensuse.org/GNOME/testpkg/pulls/2',
                'prs': [
                    {
                        'number': 2,
                        'title': 'Forward next to factory',
                        'author': 'dimstar',
                        'base': 'factory',
                        'head': 'next',
                        'url': 'https://src.opensuse.org/GNOME/testpkg/pulls/2',
                        'is_forward': True
                    },
                    {
                        'number': 5,
                        'title': 'Fix riscv64 build',
                        'author': 'schwab',
                        'base': 'factory',
                        'head': 'riscv',
                        'url': 'https://src.opensuse.org/GNOME/testpkg/pulls/5',
                        'is_forward': False
                    }
                ]
            }
        }

        buf = io.StringIO()
        with patch('sys.stdout', buf):
            self.cli.render_single_package_dashboard(data)
        out = buf.getvalue()

        self.assertIn("Active PR:     [32m🟢 2 Active PRs:[0m", out)
        self.assertIn('• PR #2 by @dimstar: "Forward next to factory" (➔ factory) [32m[Forward][0m', out)
        self.assertIn('                   https://src.opensuse.org/GNOME/testpkg/pulls/2', out)
        self.assertIn('• PR #5 by @schwab: "Fix riscv64 build" (➔ factory)', out)
        self.assertIn('                   https://src.opensuse.org/GNOME/testpkg/pulls/5', out)

    def test_dashboard_no_pr_shows_ready_for_pr(self):
        import io
        from unittest.mock import patch

        data = {
            'repo_name': 'testpkg',
            'pkg_dir': '/path/to/testpkg',
            'active_branch': 'next',
            'stable_branch': 'factory',
            'unstable_branch': 'next',
            'worktree': {'ahead': 0, 'behind': 0, 'dirty': False, 'untracked': False},
            'sync': {'pool_ahead': 0, 'pool_behind': 0, 'pool_status': 'In Sync', 'next_ahead': 3, 'next_behind': 0, 'next_status': 'Ahead (ok)'},
            'version': {'factory_ver': '51.0.8', 'upstream_stable': '51.0.9', 'next_ver': '51.0.9', 'upstream_latest': '51.0.9', 'needs_update': False},
            'pr': {'has_pr': False, 'has_forward_pr': False, 'count': 0, 'prs': []}
        }

        buf = io.StringIO()
        with patch('sys.stdout', buf):
            self.cli.render_single_package_dashboard(data)
        out = buf.getvalue()

        self.assertIn("next ahead of factory by 3 commits (Ready for PR)", out)
        self.assertIn("Create Gitea Pull Request from next to factory:", out)
        self.assertIn("geckopit-cli --submit", out)
        self.assertNotIn("Active PR:", out)



    def test_dashboard_in_sync_and_pool_ahead_action(self):
        import io
        from unittest.mock import patch

        data = {
            'repo_name': 'testpkg',
            'pkg_dir': '/path/to/pkg',
            'active_branch': 'factory',
            'stable_branch': 'factory',
            'unstable_branch': 'next',
            'worktree': {'head': 'factory', 'ahead': 0, 'behind': 0, 'dirty': False, 'untracked': False},
            'sync': {'pool_ahead': 3, 'pool_behind': 0, 'pool_status': 'In Sync', 'next_ahead': 0, 'next_behind': 0, 'next_status': 'In Sync'},
            'version': {'factory_ver': '51.0.9', 'upstream_stable': '51.0.9', 'next_ver': '51.0.9', 'upstream_latest': '51.0.9', 'needs_update': False},
            'pr': {'has_pr': False, 'has_forward_pr': False, 'count': 0, 'prs': []}
        }

        # 1. Test unsubmitted package
        buf = io.StringIO()
        with patch('pool_submit.get_package_pool_submission_status', return_value={'status': 'unsubmitted'}):
            with patch('sys.stdout', buf):
                self.cli.render_single_package_dashboard(data)
        out = buf.getvalue()

        self.assertIn("Branch Sync:   [32m✅ In Sync[0m", out)
        self.assertNotIn("(no unforwarded commits)", out)
        self.assertNotIn("Active PR:", out)
        self.assertIn("Ahead of central pool by 3 commits (Submit needed)", out)
        self.assertIn("📤 Submit changes to central pool (openSUSE:Factory)", out)

        # 2. Test pending SR
        buf_pending = io.StringIO()
        with patch('pool_submit.get_package_pool_submission_status', return_value={
            'status': 'pending',
            'request': {'id': '1386637', 'state': 'review', 'source_project': 'GNOME:Factory'},
            'request_id': '1386637',
            'state': 'review'
        }):
            with patch('sys.stdout', buf_pending):
                self.cli.render_single_package_dashboard(data)
        out_pending = buf_pending.getvalue()
        self.assertIn("⏳ Pending SR #1386637 (review from GNOME:Factory)", out_pending)
        self.assertIn("No action needed (SR #1386637 in review in openSUSE:Factory)", out_pending)
        self.assertNotIn("Submit changes to central pool", out_pending)

        # 3. Test accepted SR awaiting sync
        buf_acc = io.StringIO()
        with patch('pool_submit.get_package_pool_submission_status', return_value={
            'status': 'accepted_pending_sync',
            'request': {'id': '1384945', 'state': 'accepted'},
            'request_id': '1384945'
        }):
            with patch('sys.stdout', buf_acc):
                self.cli.render_single_package_dashboard(data)
        out_acc = buf_acc.getvalue()
        self.assertIn("SR #1384945 accepted", out_acc)
        self.assertIn("No action needed (SR #1384945 accepted in openSUSE:Factory, awaiting mirror sync to central pool)", out_acc)
        self.assertNotIn("Submit changes to central pool", out_acc)

    def test_version_check_single_stream_table_formatting(self):
        import io
        from unittest.mock import patch

        fake_results = {
            "gstreamer-docs": {
                "status": "success",
                "factory_ver": "1.28.8",
                "next_ver": "—",
                "upstream_stable": "1.29.2",
                "upstream_latest": "1.29.2",
                "needs_update": True,
                "stable_needs_update": True,
                "unstable_needs_update": False,
            }
        }

        buf = io.StringIO()
        with patch.object(self.cli.sb, 'load_geckopit_profile_config', return_value={'unstable_path': None}):
            with patch.object(self.cli.sb, 'check_repo_version', side_effect=lambda r, *args, **kwargs: (r, fake_results[r])):
                with patch('sys.stdout', buf):
                    self.cli.run_version_check(["gstreamer-docs"])
        out = buf.getvalue()

        self.assertIn("Local Version", out)
        self.assertIn("Upstream Version", out)
        self.assertNotIn("Local (unstable)", out)
        self.assertNotIn("Upstream (unstable)", out)
        self.assertIn("gstreamer-docs", out)
        self.assertIn("1.28.8", out)
        self.assertIn("1.29.2", out)

    def test_dashboard_pure_metadata_package_formatting(self):
        """Tests single-package dashboard formatting for a spec-less metadata package."""
        import io
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            pkg_dir = os.path.join(tmpdir, '000package-groups')
            os.makedirs(os.path.join(pkg_dir, '.osc'))

            data = {
                'repo_name': '000package-groups',
                'pkg_dir': pkg_dir,
                'active_branch': 'factory',
                'stable_branch': 'factory',
                'unstable_branch': None,
                'worktree': {'ahead': 0, 'behind': 0, 'dirty': False, 'untracked': False, 'is_osc': True},
                'sync': {'pool_ahead': 0, 'pool_behind': 0, 'pool_status': 'OSC Managed', 'is_osc': True, 'needs_action': False},
                'version': {'status': 'success', 'is_metadata': True, 'factory_ver': 'N/A', 'upstream_stable': 'N/A', 'needs_update': False},
                'pr': {'has_pr': False, 'has_forward_pr': False, 'count': 0, 'prs': []}
            }

            buf = io.StringIO()
            with patch('sys.stdout', buf):
                self.cli.render_single_package_dashboard(data)
            out = buf.getvalue()

            self.assertIn("Pure Metadata Package (No .spec file)", out)
            self.assertNotIn("https://release-monitoring.org/project/", out)
            self.assertIn("Metadata Package (No .spec / Upstream tracking N/A)", out)
            self.assertIn("OSC checkout", out)

    def test_dashboard_osc_package_with_pending_devel_sr(self):
        """Tests rendering dashboard for an OSC package with a pending SR targeting a devel project."""
        import io
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            pkg_dir = os.path.join(tmpdir, 'ibus')
            os.makedirs(os.path.join(pkg_dir, '.osc'))

            sr_data = {
                'status': 'pending',
                'request_id': '1393059',
                'state': 'new',
                'source_project': 'home:dimstar:Factory',
                'target_project': 'M17N',
                'request': {'id': '1393059', 'state': 'new', 'source_project': 'home:dimstar:Factory', 'target_project': 'M17N'}
            }
            data = {
                'repo_name': 'ibus',
                'pkg_dir': pkg_dir,
                'active_branch': 'factory',
                'stable_branch': 'factory',
                'unstable_branch': None,
                'worktree': {'ahead': 0, 'behind': 0, 'dirty': False, 'untracked': False, 'is_osc': True},
                'sync': {'pool_ahead': 0, 'pool_behind': 0, 'pool_status': 'OSC Managed', 'osc_project': 'home:dimstar:Factory', 'is_osc': True, 'needs_action': False, 'pool_sr': sr_data},
                'version': {'status': 'success', 'is_metadata': False, 'factory_ver': '1.5.35', 'upstream_stable': '1.5.35', 'needs_update': False},
                'pr': {'has_pr': False, 'has_forward_pr': False, 'count': 0, 'prs': []}
            }

            buf = io.StringIO()
            with patch('sys.stdout', buf):
                self.cli.render_single_package_dashboard(data)
            out = buf.getvalue()

            self.assertIn("Pending SR #1393059", out)
            self.assertIn("M17N", out)
            self.assertIn("No action needed (SR #1393059 in new in M17N)", out)

    def test_dashboard_osc_package_with_incoming_contributor_sr(self):
        """Tests rendering dashboard for an OSC package with an incoming contributor SR."""
        import io
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            pkg_dir = os.path.join(tmpdir, "wayland-protocols")
            os.makedirs(os.path.join(pkg_dir, ".osc"))

            sr_data = {
                "status": "pending",
                "request_id": "1393806",
                "state": "new",
                "source_project": "home:iznogood:branches:X11:Wayland",
                "target_project": "X11:Wayland",
                "request": {
                    "id": "1393806",
                    "creator": "iznogood",
                    "state": "new",
                    "source_project": "home:iznogood:branches:X11:Wayland",
                    "target_project": "X11:Wayland"
                }
            }
            data = {
                "repo_name": "wayland-protocols",
                "pkg_dir": pkg_dir,
                "active_branch": "osc",
                "stable_branch": "factory",
                "unstable_branch": None,
                "worktree": {"ahead": 0, "behind": 0, "dirty": False, "untracked": False, "is_osc": True, "head": "osc"},
                "sync": {"pool_ahead": 0, "pool_behind": 0, "pool_status": "OSC Managed", "osc_project": "X11:Wayland", "is_osc": True, "needs_action": False, "pool_sr": sr_data},
                "version": {"status": "success", "is_metadata": False, "factory_ver": "1.49", "upstream_stable": "1.50", "needs_update": True},
                "pr": {"has_pr": False, "has_forward_pr": False, "count": 0, "prs": []}
            }

            buf = io.StringIO()
            with patch("helpers.pool_submit.get_obs_user", return_value="dimstar"):
                with patch("sys.stdout", buf):
                    self.cli.render_single_package_dashboard(data)
            out = buf.getvalue()

            self.assertIn("Pending Contributor SR #1393806", out)
            self.assertIn("iznogood", out)
            self.assertIn("X11:Wayland", out)
            self.assertIn("[SR #1393806 pending]", out)
            self.assertIn("Review Contributor SR #1393806 from iznogood", out)
            self.assertIn("osc rq show 1393806", out)
            self.assertNotIn("geckopit-cli --upgrade", out)

    def test_dashboard_stream_branch_with_pending_pr(self):
        """Verifies that a stream branch with pending PR displays [PR #N pending] and avoids redundant PR actions."""
        import io
        from unittest.mock import patch

        pr_info = {
            'number': 4,
            'title': 'Update vlc for leap-16.0',
            'url': 'https://src.opensuse.org/pool/vlc/pulls/4',
            'author': 'dimstar',
            'base': 'leap-16.0',
            'head': 'leap-16.0',
            'target_repo': 'pool/vlc'
        }
        data = {
            'repo_name': 'vlc',
            'pkg_dir': '/path/to/vlc',
            'active_branch': 'leap-16.0',
            'stable_branch': 'factory',
            'unstable_branch': None,
            'worktree': {'ahead': 0, 'behind': 0, 'dirty': False, 'untracked': False, 'head': 'leap-16.0'},
            'sync': {'pool_ahead': 0, 'pool_behind': 0, 'pool_status': 'In Sync', 'is_osc': False, 'needs_action': False},
            'version': {'status': 'success', 'is_metadata': False, 'factory_ver': '3.0.24', 'upstream_stable': '3.0.24', 'needs_update': False},
            'pr': {'has_pr': True, 'has_forward_pr': False, 'count': 1, 'prs': [pr_info]}
        }

        with patch('pool_submit.check_pool_stream_sync', return_value={'exists': True, 'ahead': 410, 'behind': 0}):
            buf = io.StringIO()
            with patch('sys.stdout', buf):
                self.cli.render_single_package_dashboard(data)
            out = buf.getvalue()

            self.assertIn("Ahead of central pool (leap-16.0) by 410 commits [PR #4 pending]", out)
            self.assertNotIn("(PR needed)", out)
            self.assertNotIn("Create Gitea Pull Request to central pool", out)
            self.assertIn("No action needed (PR #4 in-flight to pool/vlc)", out)

    def test_forward_check_superproject_staging_detection(self):
        """Verifies run_forward_check detects superproject _ObsPrj PRs and differentiates staging status."""
        import io
        from unittest.mock import patch

        fake_sync_results = {
            'glycin': {'status': 'success', 'next_status': 'Ahead', 'next_ahead': 1, 'next_behind': 0},
            'flatpak': {'status': 'success', 'next_status': 'Ahead', 'next_ahead': 5, 'next_behind': 0},
        }

        forwarded_map = {
            ('glycin', 11): {'obsprj_pr': 1181, 'obsprj_target': 'factory', 'obsprj_title': 'Update glycin'},
        }

        with patch('helpers.sync_backend.get_gitea_owner_and_repo', return_value=('GNOME', '_ObsPrj')), \
             patch('helpers.pr_helper.get_obsprj_forwarded_prs', return_value=(forwarded_map, [])), \
             patch('helpers.sync_backend.check_repo_sync', side_effect=lambda r: (r, fake_sync_results[r])):

            buf = io.StringIO()
            with patch('sys.stdout', buf):
                self.cli.run_forward_check(['glycin', 'flatpak'])
            out = buf.getvalue()

            self.assertIn("Ready to Forward: 1 | In Staging: 1", out)
            self.assertIn("In Staging (PR #1181 on GNOME/_ObsPrj)", out)
            self.assertIn("Ready (Clean Forward)", out)

    def test_forward_check_differentiates_pool_pr_from_forward_pr(self):
        """Verifies run_forward_check recognizes unrelated pool PRs as still needing forward."""
        import io
        from unittest.mock import patch

        fake_sync_results = {
            'epiphany': {'status': 'success', 'next_status': 'Ahead', 'next_ahead': 1, 'next_behind': 0},
            'calls': {'status': 'success', 'next_status': 'Ahead', 'next_ahead': 2, 'next_behind': 0},
        }

        fake_pr_results = {
            'epiphany': (
                'epiphany',
                {
                    'has_pr': True,
                    'has_forward_pr': False,
                    'number': 3,
                    'prs': [{'number': 3, 'is_forward': False, 'base': 'leap-16.1', 'target_repo': 'pool/epiphany'}]
                }
            ),
            'calls': (
                'calls',
                {
                    'has_pr': True,
                    'has_forward_pr': True,
                    'number': 6,
                    'prs': [{'number': 6, 'is_forward': True, 'base': 'factory', 'target_repo': 'GNOME/calls'}]
                }
            )
        }

        with patch('helpers.sync_backend.get_gitea_owner_and_repo', return_value=('GNOME', '_ObsPrj')),              patch('helpers.pr_helper.get_obsprj_forwarded_prs', return_value=({}, [])),              patch('helpers.sync_backend.check_repo_sync', side_effect=lambda r: (r, fake_sync_results[r])),              patch('helpers.sync_backend.check_repo_pr', side_effect=lambda r, **kw: fake_pr_results[r]):

            buf = io.StringIO()
            with patch('sys.stdout', buf):
                self.cli.run_forward_check(['epiphany', 'calls'], show_pr=True)
            out = buf.getvalue()

            self.assertIn("PR #6", out)
            self.assertIn("(PR #3 on other branch)", out)

    def test_dashboard_factory_checkout_does_not_recommend_factory_to_factory_pr(self):
        """Verifies checking out factory when next is ahead does not recommend self-PR from factory to factory."""
        import io
        from unittest.mock import patch

        data = {
            'repo_name': 'malcontent',
            'pkg_dir': '/path/to/malcontent',
            'active_branch': 'factory',
            'stable_branch': 'factory',
            'unstable_branch': 'next',
            'worktree': {
                'exists': True,
                'head': 'factory',
                'upstream': 'origin/factory',
                'ahead': 0,
                'behind': 0,
                'dirty': False,
                'untracked': False,
                'has_conflict': False
            },
            'sync': {
                'status': 'success',
                'pool_status': 'In Sync',
                'pool_ahead': 0,
                'pool_behind': 0,
                'next_status': 'Ahead',
                'next_ahead': 6,
                'next_behind': 0
            },
            'version': {
                'status': 'success',
                'factory_ver': '0.14.0',
                'next_ver': '0.14.0+8',
                'upstream_stable': '0.14.0',
                'upstream_latest': '0.14.0',
                'needs_update': False
            },
            'pr': {'has_pr': False, 'has_forward_pr': False, 'count': 0, 'prs': []}
        }

        buf = io.StringIO()
        with patch('sys.stdout', buf):
            self.cli.render_single_package_dashboard(data)
        out = buf.getvalue()

        self.assertIn("next ahead of factory by 6 commits (Ready for PR)", out)
        self.assertIn("Unstable branch 'next' has 6 unforwarded commits ready to forward.", out)
        self.assertNotIn("Create Gitea Pull Request from factory to factory", out)

    def test_run_package_upgrade_auto_guessing_obs_scm_and_tarball(self):
        """Verifies run_package_upgrade auto-guesses target revision/version when None is provided."""
        import tempfile, io
        from unittest.mock import patch, MagicMock

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Test obs_scm package auto-detection
            service_path = os.path.join(tmpdir, "_service")
            with open(service_path, "w") as f:
                f.write("""<services>
  <service name="obs_scm" mode="manual">
    <param name="url">https://gitlab.example.org/foo/mypkg.git</param>
    <param name="revision">v1.0.0</param>
  </service>
</services>""")
            spec_path = os.path.join(tmpdir, "mypkg.spec")
            with open(spec_path, "w") as f:
                f.write("Name: mypkg\nVersion: 1.0.0\n")

            fake_ver = {
                'status': 'success',
                'upstream_latest': '1.2.0',
                'upstream_stable': '1.1.0'
            }

            with patch('sync_backend.check_repo_version', return_value=(None, fake_ver)):
                with patch('sync_backend.check_worktree_status', return_value={'head': 'next'}):
                    buf = io.StringIO()
                    with patch('sys.stdout', buf):
                        with patch('upgrade.obs_scm.ObsScmUpgradeHelper.execute_upgrade') as mock_exec:
                            mock_exec.return_value = MagicMock(success=True, message="Updated", removed_files=[], fixed_meson_drifts=[])
                            ret = self.cli.run_package_upgrade(tmpdir, revision=None, dry_run=True)
                            self.assertEqual(ret, 0)
                            mock_exec.assert_called_once()
                            self.assertEqual(mock_exec.call_args[1]['target_revision'], "v1.2.0")

                    out = buf.getvalue()
                    self.assertIn("v1.2.0 (auto-detected from upstream release 1.2.0)", out)

            # 2. Test tarball package auto-detection
            os.remove(service_path)
            with patch('sync_backend.check_repo_version', return_value=(None, fake_ver)):
                with patch('sync_backend.check_worktree_status', return_value={'head': 'factory'}):
                    buf = io.StringIO()
                    with patch('sys.stdout', buf):
                        with patch('upgrade.tarball.TarballUpgradeHelper.execute_upgrade') as mock_exec:
                            mock_exec.return_value = MagicMock(success=True, message="Updated", removed_files=[], fixed_meson_drifts=[])
                            ret = self.cli.run_package_upgrade(tmpdir, revision=None, dry_run=True)
                            self.assertEqual(ret, 0)
                            mock_exec.assert_called_once()
                            self.assertEqual(mock_exec.call_args[1]['target_revision'], "1.1.0")

                    out = buf.getvalue()
                    self.assertIn("1.1.0 (auto-detected from upstream release 1.1.0)", out)


    def test_dashboard_git_package_with_incoming_contributor_sr(self):
        """Tests rendering dashboard for a Git package with an incoming contributor SR."""
        import io
        from unittest.mock import patch

        sr_data = {
            "status": "pending",
            "request_id": "1397076",
            "state": "review",
            "source_project": "home:iznogood:branches:GNOME:Factory",
            "target_project": "GNOME:Factory",
            "request": {
                "id": "1397076",
                "creator": "iznogood",
                "state": "review",
                "source_project": "home:iznogood:branches:GNOME:Factory",
                "target_project": "GNOME:Factory"
            }
        }
        data = {
            "repo_name": "libblockdev",
            "pkg_dir": "/mock/libblockdev",
            "active_branch": "factory",
            "stable_branch": "factory",
            "unstable_branch": None,
            "worktree": {"ahead": 0, "behind": 0, "dirty": False, "untracked": False, "head": "factory"},
            "sync": {"pool_ahead": 0, "pool_behind": 0, "pool_status": "In Sync", "is_osc": False, "needs_action": False, "pool_sr": sr_data},
            "version": {"status": "success", "is_metadata": False, "factory_ver": "3.5.0", "upstream_stable": "3.6.0", "needs_update": True},
            "pr": {"has_pr": False, "has_forward_pr": False, "count": 0, "prs": []}
        }

        buf = io.StringIO()
        with patch("helpers.pool_submit.get_obs_user", return_value="dimstar"):
            with patch("sys.stdout", buf):
                self.cli.render_single_package_dashboard(data)

        out = buf.getvalue()
        self.assertIn("[SR #1397076 pending]", out)
        self.assertIn("Review Contributor SR #1397076 from iznogood", out)
        self.assertIn("osc rq show 1397076", out)
        self.assertNotIn("geckopit-cli --upgrade", out)

    def test_run_single_package_version_with_pending_sr(self):
        """Tests run_single_package_version displays [SR #N pending] annotation when an SR is pending."""
        import io
        from unittest.mock import patch
        import cli.dashboard as cli_dash

        fake_ver = {
            "status": "success",
            "factory_ver": "3.5.0",
            "upstream_stable": "3.6.0",
            "next_ver": "—",
            "upstream_latest": "—",
            "needs_update": True
        }
        fake_sr = {
            "status": "pending",
            "request_id": "1396941",
            "request": {"id": "1396941", "creator": "iznogood"}
        }

        buf = io.StringIO()
        with patch.object(cli_dash.sb, "check_repo_version", return_value=("libblockdev", fake_ver)):
            with patch.object(cli_dash.pool_submit, "get_package_pool_submission_status", return_value=fake_sr):
                with patch("sys.stdout", buf):
                    cli_dash.run_single_package_version("/mock/libblockdev", branch="factory")

        out = buf.getvalue()
        self.assertIn("Update available: 3.5.0 ➔ 3.6.0", out)
        self.assertIn("[SR #1396941 pending]", out)

if __name__ == '__main__':




    unittest.main()
