#!/usr/bin/env python3
"""
pool_prs.py / pool-prs: Query open pull requests across all repositories in
a Gitea organization (default: 'pool') targeting a specific branch (default: 'factory').

Examples:
  pool-prs                     # List open PRs against pool/* targeting factory
  pool-prs -b leap-16.1        # List open PRs against pool/* targeting leap-16.1
  pool-prs -b all              # List open PRs across all target branches
  pool-prs gdb                 # Filter PRs for packages matching 'gdb'
  pool-prs -c                  # Only show PRs with merge conflicts
  pool-prs --urls              # Output only PR URLs (one per line, for piping)
  pool-prs --json              # Output machine-readable JSON
"""

import argparse
import fnmatch
import json
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter

try:
    import yaml
except ImportError:
    yaml = None  # Graceful fallback


DEFAULT_GITEA_URL = "https://src.opensuse.org"
DEFAULT_ORG = "pool"
DEFAULT_BRANCH = "factory"
DEFAULT_STATE = "open"
DEFAULT_WORKERS = 25


# ANSI Color Codes
class Colors:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    BOLD_RED = "\033[1;31m"
    BOLD_GREEN = "\033[1;32m"
    BOLD_YELLOW = "\033[1;33m"
    BOLD_CYAN = "\033[1;36m"


def supports_color(no_color_flag: bool = False) -> bool:
    """Check if output supports ANSI colors."""
    if no_color_flag or os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def get_gitea_credentials(login_name: str = "OBS") -> Tuple[str, Optional[str]]:
    """
    Extracts Gitea API URL and token from environment or tea configuration.
    Falls back to unauthenticated public access if no token is found.
    """
    env_token = os.environ.get("GITEA_TOKEN")
    env_url = os.environ.get("GITEA_URL", DEFAULT_GITEA_URL).rstrip("/")
    if env_token:
        return env_url, env_token

    config_path = Path.home() / ".config" / "tea" / "config.yml"
    if yaml and config_path.exists():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f) or {}
            logins = config.get("logins", [])

            # 1. Match explicit profile name
            for login in logins:
                if login.get("name") == login_name:
                    return login.get("url", env_url).rstrip("/"), login.get("token")

            # 2. Match default profile
            for login in logins:
                if login.get("default") is True:
                    return login.get("url", env_url).rstrip("/"), login.get("token")

            # 3. Match any profile pointing to src.opensuse.org
            for login in logins:
                if "src.opensuse.org" in login.get("url", ""):
                    return login.get("url", env_url).rstrip("/"), login.get("token")

            if logins:
                return logins[0].get("url", env_url).rstrip("/"), logins[0].get("token")
        except Exception:
            pass

    return env_url, None


class GiteaPoolClient:
    """Client for querying Gitea PRs across organizations with connection pooling."""

    def __init__(self, base_url: str = DEFAULT_GITEA_URL, token: Optional[str] = None, workers: int = DEFAULT_WORKERS):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.workers = max(1, workers)
        self.session = requests.Session()
        adapter = HTTPAdapter(pool_connections=self.workers + 5, pool_maxsize=self.workers + 5)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

        headers = {
            "User-Agent": "pool-prs/1.0 (openSUSE Helpers)",
            "Accept": "application/json",
        }
        if self.token:
            headers["Authorization"] = f"token {self.token}"
        self.session.headers.update(headers)

    def search_pull_issues(self, org: str = DEFAULT_ORG, state: str = DEFAULT_STATE, limit: int = 100) -> List[Dict[str, Any]]:
        """
        Fetches all pull-request issue stubs in the given organization.
        Handles pagination automatically.
        """
        all_issues: List[Dict[str, Any]] = []
        page = 1
        endpoint = f"{self.base_url}/api/v1/repos/issues/search"

        while True:
            params = {
                "owner": org,
                "type": "pulls",
                "state": state,
                "limit": limit,
                "page": page,
            }
            try:
                res = self.session.get(endpoint, params=params, timeout=15)
                if res.status_code != 200:
                    break
                data = res.json()
                if not data:
                    break
                all_issues.extend(data)
                if len(data) < limit:
                    break
                page += 1
            except Exception as e:
                sys.stderr.write(f"Warning: Failed fetching page {page} from {endpoint}: {e}\n")
                break

        return all_issues

    def fetch_pr_detail(self, owner: str, repo: str, index: int) -> Optional[Dict[str, Any]]:
        """Fetches full PR details for a given repository and PR index."""
        url = f"{self.base_url}/api/v1/repos/{owner}/{repo}/pulls/{index}"
        try:
            res = self.session.get(url, timeout=12)
            if res.status_code == 200:
                return res.json()
        except Exception:
            pass
        return None

    def query_prs(
        self,
        org: str = DEFAULT_ORG,
        target_branch: Optional[str] = DEFAULT_BRANCH,
        state: str = DEFAULT_STATE,
        pkg_pattern: Optional[str] = None,
        conflicts_only: bool = False,
        clean_only: bool = False,
        drafts_only: bool = False,
        no_drafts: bool = False,
        user_filter: Optional[str] = None,
        progress_cb=None,
    ) -> List[Dict[str, Any]]:
        """
        Queries, concurrently resolves, and filters PRs matching all criteria.
        """
        # Step 1: Query issue stubs
        if progress_cb:
            progress_cb("query_stubs", None)
        issue_stubs = self.search_pull_issues(org=org, state=state)

        # Step 2: Apply cheap pre-filters on issue stubs to reduce network roundtrips
        candidates = []
        for issue in issue_stubs:
            repo_info = issue.get("repository", {})
            repo_name = repo_info.get("name", "")

            # Package pattern filter
            if pkg_pattern:
                pat = pkg_pattern.lower()
                name_low = repo_name.lower()
                if any(c in pat for c in ["*", "?", "["]):
                    if not fnmatch.fnmatch(name_low, pat):
                        continue
                else:
                    if pat not in name_low:
                        continue

            # Author / User filter
            if user_filter:
                author = issue.get("user", {}).get("login", "")
                if author.lower() != user_filter.lower():
                    continue

            candidates.append(issue)

        if progress_cb:
            progress_cb("query_details", len(candidates))

        # Step 3: Concurrently fetch full PR details to inspect base branch & mergeability
        def _fetch(item):
            owner = item.get("repository", {}).get("owner", org)
            if isinstance(owner, dict):
                owner = owner.get("login", org)
            repo = item.get("repository", {}).get("name", "")
            idx = item.get("number")
            return self.fetch_pr_detail(owner, repo, idx)

        with ThreadPoolExecutor(max_workers=self.workers) as executor:
            details = list(executor.map(_fetch, candidates))

        # Step 4: Post-filter on resolved PR details
        matching_prs: List[Dict[str, Any]] = []
        target_norm = (target_branch or "").strip().lower()
        match_any_branch = target_norm in ("all", "*", "")

        for pr in details:
            if not pr:
                continue

            base_ref = pr.get("base", {}).get("ref", "")
            if not match_any_branch:
                if base_ref.lower() != target_norm:
                    continue

            mergeable = pr.get("mergeable")
            if conflicts_only and mergeable is not False:
                continue
            if clean_only and mergeable is not True:
                continue

            is_draft = bool(pr.get("draft"))
            if drafts_only and not is_draft:
                continue
            if no_drafts and is_draft:
                continue

            matching_prs.append(pr)

        return matching_prs


def format_status(pr: Dict[str, Any], use_color: bool = True) -> str:
    """Returns a formatted status tag (e.g. clean, conflict, draft)."""
    is_draft = pr.get("draft", False)
    mergeable = pr.get("mergeable")
    state = pr.get("state", "open")

    if state == "closed":
        tag = "closed"
        return f"{Colors.DIM}{tag}{Colors.RESET}" if use_color else tag
    if is_draft:
        tag = "draft"
        return f"{Colors.YELLOW}{tag}{Colors.RESET}" if use_color else tag
    if mergeable is False:
        tag = "conflict"
        return f"{Colors.BOLD_RED}{tag}{Colors.RESET}" if use_color else tag
    if mergeable is True:
        tag = "clean"
        return f"{Colors.GREEN}{tag}{Colors.RESET}" if use_color else tag

    tag = "pending"
    return f"{Colors.DIM}{tag}{Colors.RESET}" if use_color else tag


def format_table(
    prs: List[Dict[str, Any]],
    use_color: bool = True,
    include_url: bool = True,
    base_url: str = DEFAULT_GITEA_URL,
    **kwargs,
) -> str:
    """Formats pull requests into an aligned, readable table with direct URL column."""
    if not prs:
        return ""

    # Backwards compatibility with previous show_urls argument
    if "show_urls" in kwargs and not kwargs["show_urls"]:
        include_url = False

    lines = []
    # Calculate column widths dynamically
    max_pkg_len = max(len(pr.get("base", {}).get("repo", {}).get("name", "")) for pr in prs)
    pkg_w = max(18, min(max_pkg_len, 32))

    max_auth_len = max(len(pr.get("user", {}).get("login", "")) for pr in prs)
    auth_w = max(12, min(max_auth_len, 20))

    target_w = max(9, min(max(len(pr.get("base", {}).get("ref", "")) for pr in prs), 14))

    urls = []
    for pr in prs:
        u = pr.get("html_url")
        if not u:
            repo_name = pr.get("base", {}).get("repo", {}).get("name", "")
            u = f"{base_url}/pool/{repo_name}/pulls/{pr.get('number', '')}"
        urls.append(u)

    url_w = max(len(u) for u in urls) if urls else 45

    if include_url:
        header_cols = (
            f"{'REPOSITORY':<{pkg_w}} "
            f"{'PR':<6} "
            f"{'TARGET':<{target_w}} "
            f"{'STATUS':<10} "
            f"{'AUTHOR':<{auth_w}} "
            f"{'UPDATED':<10} "
            f"{'URL':<{url_w}} "
            f"TITLE"
        )
        sep_cols = (
            f"{'-'*pkg_w:<{pkg_w}} "
            f"{'-'*6:<6} "
            f"{'-'*target_w:<{target_w}} "
            f"{'-'*10:<10} "
            f"{'-'*auth_w:<{auth_w}} "
            f"{'-'*10:<10} "
            f"{'-'*url_w:<{url_w}} "
            f"{'-'*30}"
        )
    else:
        header_cols = (
            f"{'REPOSITORY':<{pkg_w}} "
            f"{'PR':<6} "
            f"{'TARGET':<{target_w}} "
            f"{'STATUS':<10} "
            f"{'AUTHOR':<{auth_w}} "
            f"{'UPDATED':<10} "
            f"TITLE"
        )
        sep_cols = (
            f"{'-'*pkg_w:<{pkg_w}} "
            f"{'-'*6:<6} "
            f"{'-'*target_w:<{target_w}} "
            f"{'-'*10:<10} "
            f"{'-'*auth_w:<{auth_w}} "
            f"{'-'*10:<10} "
            f"{'-'*30}"
        )

    if use_color:
        lines.append(f"{Colors.BOLD}{header_cols}{Colors.RESET}")
        lines.append(f"{Colors.DIM}{sep_cols}{Colors.RESET}")
    else:
        lines.append(header_cols)
        lines.append(sep_cols)

    term_width = shutil.get_terminal_size(fallback=(140, 24)).columns

    for pr, url in zip(prs, urls):
        repo_name = pr.get("base", {}).get("repo", {}).get("name", "unknown")
        if len(repo_name) > pkg_w:
            repo_disp = repo_name[:pkg_w - 1] + "…"
        else:
            repo_disp = repo_name

        pr_num = f"#{pr.get('number', '')}"
        target_branch = pr.get("base", {}).get("ref", "")
        status_disp = format_status(pr, use_color=use_color)
        status_raw = "conflict" if pr.get("mergeable") is False else ("draft" if pr.get("draft") else ("clean" if pr.get("mergeable") is True else "pending"))
        padding_status = " " * (10 - len(status_raw))

        author = pr.get("user", {}).get("login", "")
        if len(author) > auth_w:
            author_disp = author[:auth_w - 1] + "…"
        else:
            author_disp = author

        updated = (pr.get("updated_at") or "")[:10]
        title = " ".join(pr.get("title", "").split())

        # Terminal width truncation for title
        if include_url:
            fixed_len = pkg_w + 1 + 6 + 1 + target_w + 1 + 10 + 1 + auth_w + 1 + 10 + 1 + url_w + 1
        else:
            fixed_len = pkg_w + 1 + 6 + 1 + target_w + 1 + 10 + 1 + auth_w + 1 + 10 + 1

        available_title_len = max(20, term_width - fixed_len)
        if len(title) > available_title_len:
            title_disp = title[:available_title_len - 1] + "…"
        else:
            title_disp = title

        if use_color:
            repo_str = f"{Colors.BOLD_CYAN}{repo_disp:<{pkg_w}}{Colors.RESET}"
            pr_str = f"{Colors.YELLOW}{pr_num:<6}{Colors.RESET}"
            branch_str = f"{Colors.BLUE}{target_branch:<{target_w}}{Colors.RESET}"
            url_str = f"{Colors.CYAN}{url:<{url_w}}{Colors.RESET}"
            if include_url:
                line = f"{repo_str} {pr_str} {branch_str} {status_disp}{padding_status} {author_disp:<{auth_w}} {Colors.DIM}{updated:<10}{Colors.RESET} {url_str} {title_disp}"
            else:
                line = f"{repo_str} {pr_str} {branch_str} {status_disp}{padding_status} {author_disp:<{auth_w}} {Colors.DIM}{updated:<10}{Colors.RESET} {title_disp}"
        else:
            if include_url:
                line = f"{repo_disp:<{pkg_w}} {pr_num:<6} {target_branch:<{target_w}} {status_disp:<10} {author_disp:<{auth_w}} {updated:<10} {url:<{url_w}} {title_disp}"
            else:
                line = f"{repo_disp:<{pkg_w}} {pr_num:<6} {target_branch:<{target_w}} {status_disp:<10} {author_disp:<{auth_w}} {updated:<10} {title_disp}"

        lines.append(line)

    return chr(10).join(lines)


def format_short(prs: List[Dict[str, Any]], use_color: bool = True) -> str:
    """Formats PRs in short single-line format: repo#num: title (author)"""
    lines = []
    for pr in prs:
        repo = pr.get("base", {}).get("repo", {}).get("name", "unknown")
        num = pr.get("number", "")
        title = pr.get("title", "").strip()
        author = pr.get("user", {}).get("login", "")
        branch = pr.get("base", {}).get("ref", "")
        status = format_status(pr, use_color=use_color)
        if use_color:
            lines.append(f"{Colors.BOLD_CYAN}{repo}{Colors.RESET}#{Colors.YELLOW}{num}{Colors.RESET} ({Colors.BLUE}{branch}{Colors.RESET}, {status}): {title} {Colors.DIM}(@{author}){Colors.RESET}")
        else:
            lines.append(f"{repo}#{num} ({branch}, {status}): {title} (@{author})")
    return "\n".join(lines)


def sort_prs(prs: List[Dict[str, Any]], sort_key: str = "repo", reverse: bool = False) -> List[Dict[str, Any]]:
    """Sorts PRs according to the requested sort field."""
    if sort_key == "repo":
        return sorted(prs, key=lambda x: (x.get("base", {}).get("repo", {}).get("name", "").lower(), x.get("number", 0)), reverse=reverse)
    elif sort_key == "number":
        return sorted(prs, key=lambda x: x.get("number", 0), reverse=reverse)
    elif sort_key == "updated":
        return sorted(prs, key=lambda x: x.get("updated_at", ""), reverse=reverse)
    elif sort_key == "created":
        return sorted(prs, key=lambda x: x.get("created_at", ""), reverse=reverse)
    elif sort_key == "author":
        return sorted(prs, key=lambda x: (x.get("user", {}).get("login", "").lower(), x.get("number", 0)), reverse=reverse)
    return prs


def main():
    parser = argparse.ArgumentParser(
        prog="pool-prs",
        description="Query open pull requests across all repositories in a Gitea organization (default: 'pool') targeting a specific branch (default: 'factory').",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  pool-prs                           List open PRs against pool/* targeting factory
  pool-prs gdb                       List PRs for packages matching 'gdb'
  pool-prs "perl-*"                  List PRs for packages matching 'perl-*'
  pool-prs -b leap-16.1              List PRs targeting leap-16.1
  pool-prs -b all                    List PRs across all target branches
  pool-prs -c                        Show only PRs with merge conflicts
  pool-prs --clean                   Show only mergeable clean PRs
  pool-prs -u, --urls                Print only PR URLs (ideal for xargs / piping)
  pool-prs -s, --short               Print concise one-line summaries
  pool-prs --json                    Output raw JSON for scripting
  pool-prs -U, --show-urls           Include PR URLs in table output
""",
    )

    parser.add_argument("package", nargs="?", default=None, help="Optional package name or pattern (e.g. 'gdb', 'tomcat*', '*python*')")
    parser.add_argument("-b", "--branch", default=DEFAULT_BRANCH, help=f"Target branch to filter by (default: '{DEFAULT_BRANCH}', use 'all' or '*' for any)")
    parser.add_argument("-o", "--org", default=DEFAULT_ORG, help=f"Gitea organization to query (default: '{DEFAULT_ORG}')")
    parser.add_argument("--state", choices=["open", "closed", "all"], default=DEFAULT_STATE, help=f"PR state (default: '{DEFAULT_STATE}')")
    parser.add_argument("-c", "--conflicts", action="store_true", help="Show only PRs with merge conflicts")
    parser.add_argument("--clean", action="store_true", help="Show only mergeable clean PRs (no conflicts)")
    parser.add_argument("--drafts", action="store_true", help="Show only draft PRs")
    parser.add_argument("--no-drafts", action="store_true", help="Exclude draft PRs")
    parser.add_argument("-a", "--author", "--user", dest="user_filter", default=None, help="Filter PRs submitted by a specific user")
    parser.add_argument("-u", "--urls", action="store_true", help="Print only PR URLs, one per line")
    parser.add_argument("--no-url", action="store_true", help="Omit the URL column from the table output")
    parser.add_argument("-U", "--show-urls", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("-s", "--short", action="store_true", help="Print concise one-line summaries")
    parser.add_argument("-j", "--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument("--sort", choices=["repo", "number", "updated", "created", "author"], default="repo", help="Sort results by field (default: repo)")
    parser.add_argument("-r", "--reverse", action="store_true", help="Reverse sort order")
    parser.add_argument("-w", "--workers", type=int, default=DEFAULT_WORKERS, help=f"Worker concurrency for fetching PR details (default: {DEFAULT_WORKERS})")
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress progress indicators and summary footers")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color output")
    parser.add_argument("--url", default=None, help="Gitea base URL (defaults to GITEA_URL or tea config or https://src.opensuse.org)")
    parser.add_argument("--token", default=None, help="Gitea API token (defaults to GITEA_TOKEN or ~/.config/tea/config.yml)")

    args = parser.parse_args()

    use_color = supports_color(args.no_color)

    # Resolve URL and Token
    base_url, token = get_gitea_credentials()
    if args.url:
        base_url = args.url
    if args.token:
        token = args.token

    client = GiteaPoolClient(base_url=base_url, token=token, workers=args.workers)

    t0 = time.time()
    num_stubs = [0]

    def _progress(stage, info):
        if args.quiet or args.urls or args.json or not sys.stderr.isatty():
            return
        if stage == "query_stubs":
            sys.stderr.write(f"Fetching {args.state} PRs in {args.org}/...")
            sys.stderr.flush()
        elif stage == "query_details":
            num_stubs[0] = info
            sys.stderr.write(f"\rResolving {info} PR details ({args.workers} workers)...")
            sys.stderr.flush()

    prs = client.query_prs(
        org=args.org,
        target_branch=args.branch,
        state=args.state,
        pkg_pattern=args.package,
        conflicts_only=args.conflicts,
        clean_only=args.clean,
        drafts_only=args.drafts,
        no_drafts=args.no_drafts,
        user_filter=args.user_filter,
        progress_cb=_progress,
    )
    t1 = time.time()

    # Clear progress line
    if not (args.quiet or args.urls or args.json) and sys.stderr.isatty():
        sys.stderr.write("\r" + " " * 60 + "\r")
        sys.stderr.flush()

    # Sort matching PRs
    sorted_prs = sort_prs(prs, sort_key=args.sort, reverse=args.reverse)

    # Output: URLs only
    if args.urls:
        for pr in sorted_prs:
            url = pr.get("html_url")
            if not url:
                repo = pr.get("base", {}).get("repo", {}).get("name", "")
                url = f"{base_url}/{args.org}/{repo}/pulls/{pr.get('number')}"
            print(url)
        return 0

    # Output: JSON
    if args.json:
        print(json.dumps(sorted_prs, indent=2))
        return 0

    # Output: Short or Table
    if not sorted_prs:
        if not args.quiet:
            branch_desc = f"targeting '{args.branch}'" if args.branch not in ("all", "*") else "across all branches"
            pkg_desc = f" matching '{args.package}'" if args.package else ""
            print(f"No {args.state} pull requests found against {args.org}/{pkg_desc} {branch_desc}.")
        return 0

    if args.short:
        print(format_short(sorted_prs, use_color=use_color))
    else:
        include_url = not args.no_url
        print(format_table(sorted_prs, use_color=use_color, include_url=include_url, base_url=base_url))

    # Summary footer
    if not args.quiet:
        branch_desc = f"targeting '{args.branch}'" if args.branch not in ("all", "*") else "across all branches"
        pkg_desc = f" matching '{args.package}'" if args.package else ""
        elapsed = t1 - t0
        summary = f"\nFound {len(sorted_prs)} {args.state} PR(s) against {args.org}/{pkg_desc} {branch_desc} (scanned in {elapsed:.1f}s)."
        if use_color:
            print(f"{Colors.DIM}{summary}{Colors.RESET}")
        else:
            print(summary)

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
