#!/usr/bin/env python3
"""
Unit tests for pool_prs.py.
Covers Gitea API pagination, branch and package filtering, merge conflict detection,
formatting modes (table, short, urls, json), and sorting.
"""

import io
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

# Add parent directory to path to import pool_prs
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pool_prs


class TestPoolPrs(unittest.TestCase):

    def setUp(self):
        self.sample_issues = [
            {
                "id": 1,
                "number": 10,
                "title": "Fix bug in gdb",
                "user": {"login": "user1"},
                "repository": {"name": "gdb", "owner": "pool", "full_name": "pool/gdb"},
                "pull_request": {"merged": False, "draft": False},
            },
            {
                "id": 2,
                "number": 20,
                "title": "Update tomcat to 10.1",
                "user": {"login": "user2"},
                "repository": {"name": "tomcat10", "owner": "pool", "full_name": "pool/tomcat10"},
                "pull_request": {"merged": False, "draft": False},
            },
            {
                "id": 3,
                "number": 30,
                "title": "Leap migration script update",
                "user": {"login": "user3"},
                "repository": {"name": "migration-tool", "owner": "pool", "full_name": "pool/migration-tool"},
                "pull_request": {"merged": False, "draft": True},
            },
        ]

        self.sample_pr_details = {
            10: {
                "id": 1001,
                "number": 10,
                "title": "Fix bug in gdb",
                "state": "open",
                "draft": False,
                "mergeable": True,
                "html_url": "https://src.opensuse.org/pool/gdb/pulls/10",
                "updated_at": "2026-11-03T10:00:00Z",
                "created_at": "2026-11-01T10:00:00Z",
                "user": {"login": "user1"},
                "base": {"ref": "factory", "repo": {"name": "gdb"}},
            },
            20: {
                "id": 1002,
                "number": 20,
                "title": "Update tomcat to 10.1",
                "state": "open",
                "draft": False,
                "mergeable": False,  # conflict!
                "html_url": "https://src.opensuse.org/pool/tomcat10/pulls/20",
                "updated_at": "2026-11-04T12:00:00Z",
                "created_at": "2026-11-02T12:00:00Z",
                "user": {"login": "user2"},
                "base": {"ref": "factory", "repo": {"name": "tomcat10"}},
            },
            30: {
                "id": 1003,
                "number": 30,
                "title": "Leap migration script update",
                "state": "open",
                "draft": True,
                "mergeable": True,
                "html_url": "https://src.opensuse.org/pool/migration-tool/pulls/30",
                "updated_at": "2026-11-05T08:00:00Z",
                "created_at": "2026-11-05T08:00:00Z",
                "user": {"login": "user3"},
                "base": {"ref": "leap-16.1", "repo": {"name": "migration-tool"}},
            },
        }

    def test_get_gitea_credentials_env(self):
        with patch.dict(os.environ, {"GITEA_TOKEN": "mysecrettoken", "GITEA_URL": "https://git.example.com"}):
            url, token = pool_prs.get_gitea_credentials()
            self.assertEqual(url, "https://git.example.com")
            self.assertEqual(token, "mysecrettoken")

    def test_search_pull_issues_pagination(self):
        client = pool_prs.GiteaPoolClient()
        mock_res1 = MagicMock()
        mock_res1.status_code = 200
        mock_res1.json.return_value = [{"id": i} for i in range(100)]

        mock_res2 = MagicMock()
        mock_res2.status_code = 200
        mock_res2.json.return_value = [{"id": 100 + i} for i in range(25)]

        client.session.get = MagicMock(side_effect=[mock_res1, mock_res2])
        issues = client.search_pull_issues(org="pool", limit=100)
        self.assertEqual(len(issues), 125)
        self.assertEqual(client.session.get.call_count, 2)

    def test_query_prs_branch_filtering(self):
        client = pool_prs.GiteaPoolClient()
        client.search_pull_issues = MagicMock(return_value=self.sample_issues)
        client.fetch_pr_detail = MagicMock(side_effect=lambda owner, repo, num: self.sample_pr_details.get(num))

        # Default branch factory (case insensitive)
        factory_prs = client.query_prs(target_branch="Factory")
        self.assertEqual(len(factory_prs), 2)
        numbers = {p["number"] for p in factory_prs}
        self.assertEqual(numbers, {10, 20})

        # Branch leap-16.1
        leap_prs = client.query_prs(target_branch="leap-16.1")
        self.assertEqual(len(leap_prs), 1)
        self.assertEqual(leap_prs[0]["number"], 30)

        # Branch all / *
        all_prs = client.query_prs(target_branch="all")
        self.assertEqual(len(all_prs), 3)

    def test_query_prs_pkg_filter(self):
        client = pool_prs.GiteaPoolClient()
        client.search_pull_issues = MagicMock(return_value=self.sample_issues)
        client.fetch_pr_detail = MagicMock(side_effect=lambda owner, repo, num: self.sample_pr_details.get(num))

        # Substring / pattern matching
        prs = client.query_prs(target_branch="all", pkg_pattern="tomcat*")
        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0]["base"]["repo"]["name"], "tomcat10")

        # Non-matching
        prs_none = client.query_prs(target_branch="all", pkg_pattern="nonexistent")
        self.assertEqual(len(prs_none), 0)

    def test_query_prs_conflicts_and_drafts(self):
        client = pool_prs.GiteaPoolClient()
        client.search_pull_issues = MagicMock(return_value=self.sample_issues)
        client.fetch_pr_detail = MagicMock(side_effect=lambda owner, repo, num: self.sample_pr_details.get(num))

        # Conflicts only
        conflicts = client.query_prs(target_branch="factory", conflicts_only=True)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["number"], 20)

        # Clean only
        clean = client.query_prs(target_branch="factory", clean_only=True)
        self.assertEqual(len(clean), 1)
        self.assertEqual(clean[0]["number"], 10)

        # Drafts only
        drafts = client.query_prs(target_branch="all", drafts_only=True)
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["number"], 30)

        # No drafts
        no_drafts = client.query_prs(target_branch="all", no_drafts=True)
        self.assertEqual(len(no_drafts), 2)
        self.assertEqual({p["number"] for p in no_drafts}, {10, 20})

    def test_format_status(self):
        pr_clean = {"mergeable": True, "draft": False, "state": "open"}
        self.assertIn("clean", pool_prs.format_status(pr_clean, use_color=False))

        pr_conflict = {"mergeable": False, "draft": False, "state": "open"}
        self.assertIn("conflict", pool_prs.format_status(pr_conflict, use_color=False))

        pr_draft = {"mergeable": True, "draft": True, "state": "open"}
        self.assertIn("draft", pool_prs.format_status(pr_draft, use_color=False))

        pr_closed = {"mergeable": None, "draft": False, "state": "closed"}
        self.assertIn("closed", pool_prs.format_status(pr_closed, use_color=False))

    def test_format_table_and_short(self):
        prs = list(self.sample_pr_details.values())
        table_output = pool_prs.format_table(prs, use_color=False, show_urls=True)
        self.assertIn("REPOSITORY", table_output)
        self.assertIn("gdb", table_output)
        self.assertIn("tomcat10", table_output)
        self.assertIn("migration-tool", table_output)
        self.assertIn("URL", table_output)
        self.assertIn("https://src.opensuse.org/pool/gdb/pulls/10", table_output)

        # Test omitting URL
        table_no_url = pool_prs.format_table(prs, use_color=False, include_url=False)
        self.assertNotIn("URL", table_no_url)
        self.assertNotIn("https://src.opensuse.org/pool/gdb/pulls/10", table_no_url)

        short_output = pool_prs.format_short(prs, use_color=False)
        self.assertIn("gdb#10 (factory, clean): Fix bug in gdb (@user1)", short_output)
        self.assertIn("tomcat10#20 (factory, conflict): Update tomcat to 10.1 (@user2)", short_output)

    def test_sort_prs(self):
        prs = list(self.sample_pr_details.values())

        # Sort by number descending
        sorted_num_desc = pool_prs.sort_prs(prs, sort_key="number", reverse=True)
        self.assertEqual([p["number"] for p in sorted_num_desc], [30, 20, 10])

        # Sort by repo name
        sorted_repo = pool_prs.sort_prs(prs, sort_key="repo")
        self.assertEqual([p["base"]["repo"]["name"] for p in sorted_repo], ["gdb", "migration-tool", "tomcat10"])

        # Sort by updated
        sorted_updated = pool_prs.sort_prs(prs, sort_key="updated", reverse=True)
        self.assertEqual([p["number"] for p in sorted_updated], [30, 20, 10])

    def test_cli_execution_urls_and_json(self):
        test_prs = [self.sample_pr_details[10]]

        with patch.object(pool_prs.GiteaPoolClient, "query_prs", return_value=test_prs):
            # Test --urls
            with patch("sys.argv", ["pool-prs", "--urls"]), patch("sys.stdout", new_callable=io.StringIO) as mock_out:
                ret = pool_prs.main()
                self.assertEqual(ret, 0)
                self.assertEqual(mock_out.getvalue().strip(), "https://src.opensuse.org/pool/gdb/pulls/10")

            # Test --json
            with patch("sys.argv", ["pool-prs", "--json"]), patch("sys.stdout", new_callable=io.StringIO) as mock_out:
                ret = pool_prs.main()
                self.assertEqual(ret, 0)
                loaded = json.loads(mock_out.getvalue())
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0]["number"], 10)


if __name__ == "__main__":
    unittest.main()
