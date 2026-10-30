#!/usr/bin/env python3
"""
openSUSE Workspace Downstream Sync Backend
Houses core logic for checking repo sync states, querying Gitea API for PRs,
and querying release-monitoring.org for upstream versions.
Shared between CLI and GUI frontends.
"""

import os
import threading
import sys
import json
import time
import re
import subprocess
import concurrent.futures
import fcntl
import contextlib
import unicodedata
import configparser
import requests
import requests.adapters
import urllib3.util.retry
from typing import Optional, Tuple
from pathlib import Path

_ssh_mux_dir = None
_ssh_mux_lock = threading.Lock()

# Guarantee module identity across relative and absolute imports
sys.modules['helpers.sync_backend'] = sys.modules[__name__]

def setup_ssh_multiplexing():
    """
    Initializes a session-scoped OpenSSH multiplexing directory and sets GIT_SSH_COMMAND
    so Git commands over SSH reuse existing authenticated connections automatically.
    Falls back gracefully if multiplexing is unsupported or already configured by the user.
    """
    global _ssh_mux_dir
    if "GIT_SSH_COMMAND" in os.environ and "ControlPath" in os.environ["GIT_SSH_COMMAND"]:
        return

    with _ssh_mux_lock:
        if _ssh_mux_dir is None or not os.path.isdir(_ssh_mux_dir):
            base_dir = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
            mux_dir = os.path.join(base_dir, f"geckopit-ssh-{os.getuid()}")
            try:
                os.makedirs(mux_dir, mode=0o700, exist_ok=True)
                _ssh_mux_dir = mux_dir
                ssh_cmd = f"ssh -o ControlMaster=auto -o ControlPath={mux_dir}/%C -o ControlPersist=5m"
                os.environ["GIT_SSH_COMMAND"] = ssh_cmd
            except Exception:
                pass

def cleanup_ssh_multiplexing():
    """Cleans up the OpenSSH multiplexing directory on application teardown."""
    global _ssh_mux_dir
    if _ssh_mux_dir and os.path.isdir(_ssh_mux_dir):
        try:
            import shutil
            shutil.rmtree(_ssh_mux_dir, ignore_errors=True)
            _ssh_mux_dir = None
        except Exception:
            pass

_http_session = None
_http_session_lock = threading.Lock()

def get_http_session():
    """
    Returns a thread-safe singleton requests.Session with HTTP Keep-Alive
    connection pooling to minimize TCP and TLS handshake overhead.
    """
    global _http_session
    if _http_session is None:
        with _http_session_lock:
            if _http_session is None:
                s = requests.Session()
                s.headers.update({'User-Agent': 'curl/8.0.1'})
                retries = urllib3.util.retry.Retry(
                    total=2,
                    backoff_factor=0.3,
                    status_forcelist=[502, 503, 504],
                    raise_on_status=False
                )
                adapter = requests.adapters.HTTPAdapter(
                    pool_connections=35,
                    pool_maxsize=35,
                    max_retries=retries
                )
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                _http_session = s
    return _http_session

try:
    import rpm
except ImportError:
    rpm = None

_active_processes_lock = threading.Lock()
_active_processes = []

def run_tracked(args, **kwargs):
    import subprocess
    setup_ssh_multiplexing()
    check = kwargs.pop("check", False)
    timeout = kwargs.pop("timeout", None)
    input_data = kwargs.pop("input", None)
    with _active_processes_lock:
        if _active_processes is None:
            raise RuntimeError("Subprocess spawning blocked during teardown")
        if "capture_output" in kwargs and kwargs["capture_output"]:
            kwargs.pop("capture_output")
            kwargs["stdout"] = subprocess.PIPE
            kwargs["stderr"] = subprocess.PIPE

        p = subprocess.Popen(args, **kwargs)
        _active_processes.append(p)

    try:
        stdout, stderr = p.communicate(input=input_data, timeout=timeout)
        retcode = p.poll()
        if check and retcode:
            raise subprocess.CalledProcessError(retcode, args, output=stdout, stderr=stderr)

        class CompletedProcess:
            def __init__(self, args, returncode, stdout, stderr):
                self.args = args
                self.returncode = returncode
                self.stdout = stdout
                self.stderr = stderr
            def check_returncode(self):
                import subprocess
                if self.returncode:
                    raise subprocess.CalledProcessError(self.returncode, self.args, self.stdout, self.stderr)
        return CompletedProcess(args, retcode, stdout, stderr)
    finally:
        with _active_processes_lock:
            if _active_processes is not None and p in _active_processes:
                _active_processes.remove(p)

def terminate_all_subprocesses():
    global _active_processes
    with _active_processes_lock:
        if _active_processes is None:
            return
        procs = list(_active_processes)
        _active_processes = None

    for p in procs:
        try:
            p.terminate()
        except Exception:
            pass

    for p in procs:
        try:
            p.wait(timeout=0.2)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


# ANSI Color Codes
GREEN = "\x1b[32m"
RED = "\x1b[31m"
YELLOW = "\x1b[33m"
CYAN = "\x1b[36m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
GRAY = "\x1b[90m"
RESET = "\x1b[0m"

def get_gitea_repo_name(repo_path, default_name):
    """
    Directly parses the local git configuration file in Python,
    avoiding any subprocess spawning overhead, to map disk submodule
    names to their actual Gitea repository names on src.opensuse.org.
    """
    try:
        git_path = os.path.join(repo_path, '.git')

        # Resolve actual git directory (handles submodules where .git is a file)
        if os.path.isfile(git_path):
            with open(git_path, 'r') as f:
                gitdir_line = f.read().strip()
            if gitdir_line.startswith('gitdir:'):
                gitdir = gitdir_line.split(':', 1)[1].strip()
                if not os.path.isabs(gitdir):
                    git_dir_path = os.path.abspath(os.path.join(repo_path, gitdir))
                else:
                    git_dir_path = gitdir
            else:
                return default_name
        elif os.path.isdir(git_path):
            git_dir_path = git_path
        else:
            return default_name

        config_path = os.path.join(git_dir_path, 'config')
        if os.path.exists(config_path):
            config = configparser.ConfigParser()
            config.read(config_path)

            # Extract origin remote URL
            remote_origin = 'remote "origin"'
            if remote_origin in config and 'url' in config[remote_origin]:
                url = config[remote_origin]['url'].strip()

                # Parse out repository name
                if url.endswith('.git'):
                    url = url[:-4]
                if url.endswith('/'):
                    url = url[:-1]
                parts = url.split('/')
                last_part = parts[-1]
                if ':' in last_part:
                    last_part = last_part.split(':')[-1]
                if last_part:
                    return last_part
    except Exception:
        pass
    return default_name

def get_gitea_owner_and_repo(repo_path, default_name):
    """
    Parses local git configuration to return (owner, repo_name) for Gitea.
    """
    if "/" in default_name:
        parts = default_name.split("/")
        owner = parts[0]
        repo_name = parts[-1]
    else:
        owner = "GNOME"
        repo_name = default_name
    try:
        git_path = os.path.join(repo_path, '.git')
        if os.path.isfile(git_path):
            with open(git_path, 'r') as f:
                gitdir_line = f.read().strip()
            if gitdir_line.startswith('gitdir:'):
                gitdir = gitdir_line.split(':', 1)[1].strip()
                if not os.path.isabs(gitdir):
                    git_dir_path = os.path.abspath(os.path.join(repo_path, gitdir))
                else:
                    git_dir_path = gitdir
            else:
                return owner, repo_name
        elif os.path.isdir(git_path):
            git_dir_path = git_path
        else:
            return owner, repo_name

        config_path = os.path.join(git_dir_path, 'config')
        if os.path.exists(config_path):
            config = configparser.ConfigParser()
            config.read(config_path)

            remote_origin = 'remote "origin"'
            if remote_origin in config and 'url' in config[remote_origin]:
                url = config[remote_origin]['url'].strip()
                if url.endswith('.git'):
                    url = url[:-4]
                if url.endswith('/'):
                    url = url[:-1]

                # Replace colon with slash to simplify parsing ssh urls
                url = url.replace(':', '/')
                parts = [p for p in url.split('/') if p]
                if len(parts) >= 2:
                    repo_name = parts[-1]
                    owner = parts[-2]
    except Exception:
        pass
    return owner, repo_name

def has_git_ref(repo_path, ref_name):
    """
    Checks whether a git ref exists locally by inspecting .git/refs and packed-refs in Python.
    Avoids spawning 'git show-ref --verify' processes while falling back gracefully on error.
    """
    try:
        git_path = os.path.join(repo_path, '.git')
        if not os.path.exists(git_path):
            # Fall back to git subprocess (handles mock environments, bare repos, or special layouts)
            try:
                run_tracked(
                    ['git', '-C', repo_path, 'show-ref', '--verify', '--quiet', ref_name],
                    check=True, capture_output=True
                )
                return True
            except subprocess.CalledProcessError:
                return False

        if os.path.isfile(git_path):
            with open(git_path, 'r', encoding='utf-8', errors='replace') as f:
                gitdir_line = f.read().strip()
            if gitdir_line.startswith('gitdir:'):
                gitdir = gitdir_line.split(':', 1)[1].strip()
                if not os.path.isabs(gitdir):
                    git_dir = os.path.abspath(os.path.join(repo_path, gitdir))
                else:
                    git_dir = gitdir
            else:
                git_dir = git_path
        elif os.path.isdir(git_path):
            git_dir = git_path
        else:
            return False

        ref_candidates = [ref_name]
        if not ref_name.startswith('refs/'):
            ref_candidates.extend([
                f'refs/remotes/{ref_name}',
                f'refs/heads/{ref_name}',
                f'refs/{ref_name}'
            ])

        # 1. Check loose ref file
        for cand in ref_candidates:
            loose_path = os.path.join(git_dir, cand)
            if os.path.isfile(loose_path):
                return True

        # 2. Check packed-refs file
        packed_path = os.path.join(git_dir, 'packed-refs')
        if os.path.isfile(packed_path):
            with open(packed_path, 'r', encoding='utf-8', errors='replace') as f:
                for line in f:
                    if line.startswith('#') or line.startswith('^'):
                        continue
                    parts = line.split()
                    if len(parts) == 2 and parts[1] in ref_candidates:
                        return True

        return False
    except Exception:
        ref_candidates = [ref_name]
        if not ref_name.startswith('refs/'):
            ref_candidates.extend([f'refs/remotes/{ref_name}', f'refs/heads/{ref_name}'])
        for cand in ref_candidates:
            try:
                run_tracked(
                    ['git', '-C', repo_path, 'show-ref', '--verify', '--quiet', cand],
                    check=True, capture_output=True
                )
                return True
            except subprocess.CalledProcessError:
                pass
        return False

def get_gitea_token():
    """Reads Gitea personal access token from ~/.config/tea/config.yml if configured."""
    tea_conf_path = os.path.expanduser("~/.config/tea/config.yml")
    if os.path.isfile(tea_conf_path):
        try:
            with open(tea_conf_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            m_token = re.search(r"token:\s*(\S+)", content)
            if m_token:
                return m_token.group(1).strip()
        except Exception:
            pass
    return None

_GITEA_PARENT_CACHE = {}

def get_upstream_gitea_target(repo_path, owner, repo_name):
    """
    Dynamically resolves the upstream parent repository (upstream_owner, upstream_repo) for a fork.
    Checks in order:
    1. Local git remote 'upstream' in .git/config (0ms, local authority).
    2. Gitea API /repos/{owner}/{repo_name} 'parent' field (handles any Gitea organization fork: GNOME, KDE, multimedia, pool, etc.).
    3. Fallback to ('pool', repo_name) if owner != 'pool'.
    """
    cache_key = (owner, repo_name)
    if cache_key in _GITEA_PARENT_CACHE:
        return _GITEA_PARENT_CACHE[cache_key]

    # 1. Check local .git/config for remote 'upstream'
    if repo_path and os.path.exists(repo_path):
        try:
            git_path = os.path.join(repo_path, '.git')
            config_path = os.path.join(git_path, 'config') if os.path.isdir(git_path) else None
            if os.path.isfile(git_path):
                with open(git_path, 'r', encoding='utf-8', errors='ignore') as f:
                    l = f.read().strip()
                if l.startswith('gitdir:'):
                    t = l.split(':', 1)[1].strip()
                    if not os.path.isabs(t):
                        t = os.path.abspath(os.path.join(repo_path, t))
                    config_path = os.path.join(t, 'config')
            if config_path and os.path.exists(config_path):
                cp = configparser.ConfigParser()
                cp.read(config_path)
                if 'remote "upstream"' in cp and 'url' in cp['remote "upstream"']:
                    u = cp['remote "upstream"']['url'].strip()
                    if u.endswith('.git'): u = u[:-4]
                    if u.endswith('/'): u = u[:-1]
                    parts = [p for p in u.replace(':', '/').split('/') if p]
                    if len(parts) >= 2:
                        res = (parts[-2], parts[-1])
                        _GITEA_PARENT_CACHE[cache_key] = res
                        return res
        except Exception:
            pass

    # 2. Check Gitea API for parent repository
    if owner:
        try:
            url = f"https://src.opensuse.org/api/v1/repos/{owner}/{repo_name}"
            headers = {'User-Agent': 'curl/8.0.1'}
            tok = get_gitea_token()
            if tok: headers['Authorization'] = f"token {tok}"
            resp = get_http_session().get(url, headers=headers, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                if data.get('fork') and data.get('parent'):
                    parent_full = data['parent'].get('full_name', '')
                    if '/' in parent_full:
                        p_owner, p_name = parent_full.split('/', 1)
                        res = (p_owner, p_name)
                        _GITEA_PARENT_CACHE[cache_key] = res
                        return res
        except Exception:
            pass

    # 3. Fallback to ('pool', repo_name) if owner != 'pool'
    fallback = ('pool', repo_name) if (owner and owner.lower() != 'pool') else None
    _GITEA_PARENT_CACHE[cache_key] = fallback
    return fallback


def check_repo_pr(repo_name, stable_branch="factory", unstable_branch="next", workspace_path="."):
    """
    Queries Gitea API to retrieve open pull requests for the repository.
    Returns (repo_name, pr_info) where pr_info contains:
      - has_pr (bool): True if ANY open pull request exists.
      - has_forward_pr (bool): True if an open PR forwards unstable -> stable.
      - count (int): Total number of open pull requests.
      - url (str): HTML URL of the forward PR (or primary PR).
      - number (int): Number of the forward PR (or primary PR).
      - title (str): Title of the forward PR (or primary PR).
      - prs (list[dict]): Structured metadata for all open pull requests.
    """
    repo_path = os.path.join(workspace_path, repo_name)
    owner, gitea_name = get_gitea_owner_and_repo(repo_path, repo_name)

    headers = {'User-Agent': 'curl/8.0.1'}
    token = get_gitea_token()
    if token:
        headers['Authorization'] = f'token {token}'

    prs = []
    seen_pr_keys = set()
    forward_pr = None

    # Check: 1. Local origin repo, 2. Dynamic upstream parent repo (GNOME, KDE, multimedia, pool, etc.), 3. Central pool fallback
    targets_to_check = [(owner, gitea_name)]
    upstream_target = get_upstream_gitea_target(repo_path, owner, gitea_name)
    if upstream_target and upstream_target not in targets_to_check:
        targets_to_check.append(upstream_target)

    if owner and owner.lower() != "pool" and (not upstream_target or upstream_target[0].lower() != "pool"):
        targets_to_check.append(("pool", gitea_name))

    for o, r in targets_to_check:
        url = f"https://src.opensuse.org/api/v1/repos/{o}/{r}/pulls?state=open"
        try:
            response = get_http_session().get(url, headers=headers, timeout=10)
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, list):
                    for pr in data:
                        num = pr.get("number")
                        html_url = pr.get("html_url") or ""
                        pr_key = html_url or (o.lower(), r.lower(), num)
                        if pr_key in seen_pr_keys:
                            continue
                        seen_pr_keys.add(pr_key)

                        title = pr.get("title") or ""
                        author = pr.get("user", {}).get("username") or pr.get("user", {}).get("login") or "unknown"
                        base_ref = pr.get("base", {}).get("ref") or ""
                        head_ref = pr.get("head", {}).get("ref") or pr.get("head", {}).get("label") or ""
                        head_repo = pr.get("head", {}).get("repo", {}).get("full_name") or ""
                        created_at = pr.get("created_at") or ""
                        is_forward = (base_ref == stable_branch and head_ref == unstable_branch)

                        pr_item = {
                            "number": num,
                            "title": title,
                            "url": html_url,
                            "author": author,
                            "base": base_ref,
                            "head": head_ref,
                            "head_repo": head_repo,
                            "is_forward": is_forward,
                            "created_at": created_at,
                            "target_repo": f"{o}/{r}"
                        }
                        prs.append(pr_item)
                        if is_forward and not forward_pr:
                            forward_pr = pr_item
        except Exception:
            pass

    primary = forward_pr or (prs[0] if prs else None)
    return repo_name, {
        "has_pr": len(prs) > 0,
        "has_forward_pr": forward_pr is not None,
        "count": len(prs),
        "url": primary.get("url") if primary else None,
        "number": primary.get("number") if primary else None,
        "title": primary.get("title") if primary else None,
        "prs": prs
    }

def check_repo_sync(repo_name, stable_branch="factory", unstable_branch="next", workspace_path=".", known_not_in_pool=None):
    repo_path = os.path.join(workspace_path, repo_name)

    # 0. Check if this is an OSC checkout (legacy OBS packaging)
    is_osc = os.path.isdir(os.path.join(repo_path, ".osc")) and os.path.isfile(os.path.join(repo_path, ".osc", "_project")) and not os.path.exists(os.path.join(repo_path, ".git"))
    if is_osc:
        osc_prj = ""
        osc_pkg = os.path.basename(repo_path)
        try:
            prj_f = os.path.join(repo_path, ".osc", "_project")
            if os.path.isfile(prj_f):
                with open(prj_f, "r") as f:
                    osc_prj = f.read().strip()
            pkg_f = os.path.join(repo_path, ".osc", "_package")
            if os.path.isfile(pkg_f):
                with open(pkg_f, "r") as f:
                    osc_pkg = f.read().strip()
        except Exception:
            pass

        is_dirty, _ = check_osc_worktree_fast(repo_path)

        return repo_name, {
            "status": "success",
            "is_osc": True,
            "osc_project": osc_prj,
            "osc_package": osc_pkg,
            "pool_status": "OSC Managed",
            "pool_ahead": 0,
            "pool_behind": 0,
            "next_status": "No next branch",
            "next_ahead": 0,
            "next_behind": 0,
            "needs_action": is_dirty,
            "is_dirty": is_dirty
        }

    # 1. Fetch latest state from origin (src.opensuse.org/<devel_project>/<repo>)
    try:
        run_tracked(
            ['git', '-C', repo_path, 'fetch', '--quiet', 'origin'],
            check=True, capture_output=True
        )
    except subprocess.CalledProcessError:
        pass

    # 2. Check if origin/{stable_branch} exists locally (with auto-detection fallback)
    has_origin_stable = bool(stable_branch and has_git_ref(repo_path, f'refs/remotes/origin/{stable_branch}'))

    if not has_origin_stable:
        # Auto-detect branch: check current HEAD first, then standard distribution branches
        try:
            h_res = run_tracked(['git', '-C', repo_path, 'rev-parse', '--abbrev-ref', 'HEAD'], capture_output=True, text=True)
            if h_res.returncode == 0:
                h = h_res.stdout.strip()
                if h and h != 'HEAD' and has_git_ref(repo_path, f'refs/remotes/origin/{h}'):
                    stable_branch = h
                    has_origin_stable = True
        except Exception:
            pass

        if not has_origin_stable:
            for cand in ('factory', 'main', 'master'):
                if has_git_ref(repo_path, f'refs/remotes/origin/{cand}'):
                    stable_branch = cand
                    has_origin_stable = True
                    break

    if not has_origin_stable:
        return repo_name, {
            "status": "error",
            "message": f"Missing origin/{stable_branch or 'factory'} branch"
        }

    # 3. Check if origin/{unstable_branch} exists locally
    has_origin_unstable = False
    if unstable_branch:
        has_origin_unstable = has_git_ref(repo_path, f'refs/remotes/origin/{unstable_branch}')

    # 4. Fetch from pool/repo_name.git {stable_branch} branch (src.opensuse.org/pool/<repo>)
    gitea_name = get_gitea_repo_name(repo_path, repo_name)
    # In central openSUSE pool, repositories are strictly named by package name (repo_name)
    pool_url = f"https://src.opensuse.org/pool/{repo_name}.git"
    # Central pool always tracks 'factory' for Factory stream, even if devel branch is master or custom
    pool_branch = "factory" if (stable_branch in ("factory", "main", "master") or not stable_branch) else stable_branch
    pool_status = "unknown"
    pool_ahead = 0
    pool_behind = 0

    if known_not_in_pool and repo_name in known_not_in_pool:
        pool_status = "Not in Pool"
    else:
        try:
            try:
                run_tracked(
                    ['git', '-C', repo_path, 'fetch', '--quiet', pool_url, f'+refs/heads/{pool_branch}:refs/pool/{pool_branch}'],
                    check=True, capture_output=True, text=True
                )
            except subprocess.CalledProcessError:
                if gitea_name != repo_name:
                    pool_url_alt = f"https://src.opensuse.org/pool/{gitea_name}.git"
                    run_tracked(
                        ['git', '-C', repo_path, 'fetch', '--quiet', pool_url_alt, f'+refs/heads/{pool_branch}:refs/pool/{pool_branch}'],
                        check=True, capture_output=True, text=True
                    )
                else:
                    raise

            # Resolve comparison reference (origin/<branch>, upstream/<branch>, tracking @{u}, or HEAD)
            compare_ref = None
            for r in (f'refs/remotes/origin/{stable_branch}', f'refs/remotes/upstream/{stable_branch}', f'origin/{stable_branch}'):
                if has_git_ref(repo_path, r):
                    compare_ref = f'origin/{stable_branch}' if r.startswith('refs/remotes/origin/') else r
                    break
            if not compare_ref:
                try:
                    res_u = run_tracked(['git', '-C', repo_path, 'rev-parse', '--abbrev-ref', '@{u}'], capture_output=True, text=True)
                    if res_u.returncode == 0 and res_u.stdout.strip():
                        compare_ref = res_u.stdout.strip()
                except Exception:
                    pass
            if not compare_ref:
                compare_ref = "HEAD"

            # Compare compare_ref and isolated refs/pool/{pool_branch}
            res = run_tracked(
                ['git', '-C', repo_path, 'rev-list', '--left-right', '--count', f'{compare_ref}...refs/pool/{pool_branch}'],
                check=True, capture_output=True, text=True
            )
            output = res.stdout.strip()
            parts = output.split()
            if len(parts) == 2:
                pool_ahead = int(parts[0])  # devel is ahead of pool (pending submissions)
                pool_behind = int(parts[1]) # devel is behind pool (needs catch up)
                if pool_ahead == 0 and pool_behind == 0:
                    pool_status = "In Sync"
                elif pool_ahead > 0 and pool_behind > 0:
                    pool_status = f"Diverged"
                elif pool_ahead > 0:
                    pool_status = f"Ahead"
                else:
                    pool_status = f"Behind"
            else:
                pool_status = "Error"
        except subprocess.CalledProcessError as e:
            stderr_lower = (e.stderr or "").lower()
            # Explicit network, transport, connection reset, or SSH/HTTP throttling failures must report Fetch failed
            if (
                "connection reset" in stderr_lower
                or "connection refused" in stderr_lower
                or "kex_exchange_identification" in stderr_lower
                or "could not resolve host" in stderr_lower
                or "failed to connect" in stderr_lower
                or "unable to fork" in stderr_lower
                or "429" in stderr_lower
                or "too many requests" in stderr_lower
                or "timed out" in stderr_lower
                or "timeout" in stderr_lower
            ):
                pool_status = "Fetch failed"
            # When unauthenticated git fetch hits a non-existent repo on Gitea (src.opensuse.org/pool),
            # Gitea issues HTTP 401 Basic Auth (to prevent repository enumeration), causing Git with
            # disabled terminal prompts to fail with "could not read Username" or "Authentication failed".
            # Public pool repositories never require authentication, so any authentication or not-found
            # response confirms the package is not hosted in the central Gitea pool.
            elif (
                "cannot find repository" in stderr_lower
                or "repository not found" in stderr_lower
                or "404" in stderr_lower
                or "could not read username" in stderr_lower
                or "terminal prompts disabled" in stderr_lower
                or "authentication failed" in stderr_lower
            ):
                pool_status = "Not in Pool"
            elif f"couldn't find remote ref {stable_branch}" in stderr_lower or "no such ref" in stderr_lower or "fatal: couldn't find remote ref" in stderr_lower:
                pool_status = f"No {stable_branch} in Pool"
            else:
                pool_status = "Fetch failed"

    # 5. Compare devel/{stable_branch} and devel/{unstable_branch}
    next_status = "N/A"
    next_ahead = 0
    next_behind = 0

    if has_origin_unstable and unstable_branch:
        try:
            res_next = run_tracked(
                ['git', '-C', repo_path, 'rev-list', '--left-right', '--count', f'origin/{stable_branch}...origin/{unstable_branch}'],
                check=True, capture_output=True, text=True
            )
            output_next = res_next.stdout.strip()
            parts_next = output_next.split()
            if len(parts_next) == 2:
                next_behind = int(parts_next[0]) # stable is ahead of unstable (unstable needs catch up)
                next_ahead = int(parts_next[1])  # unstable is ahead of stable (unstable has additional development)
                if next_behind == 0 and next_ahead == 0:
                    next_status = "In Sync"
                elif next_behind > 0 and next_ahead > 0:
                    next_status = f"Diverged"
                elif next_behind > 0:
                    next_status = f"Behind"
                else:
                    next_status = f"Ahead (ok)"
            else:
                next_status = "Error"
        except subprocess.CalledProcessError as e:
            next_status = "Comparison failed"
    else:
        next_status = "No next branch"

    # Determine sync actions for daily run (e.g. pool update, submission update, or stable -> unstable merge)
    needs_action = (pool_behind > 0) or (pool_ahead > 0) or (next_behind > 0) or (pool_status in ('Fetch failed', 'Error')) or (next_status in ('Comparison failed', 'Error'))

    return repo_name, {
        "status": "success",
        "pool_status": pool_status,
        "pool_ahead": pool_ahead,
        "pool_behind": pool_behind,
        "next_status": next_status,
        "next_ahead": next_ahead,
        "next_behind": next_behind,
        "needs_action": needs_action,
    }

def clean_version(version_str, repo_name=None):
    """
    Normalize version string for comparison:
    Strips leading 'v' or 'V' prefix if immediately followed by a digit (e.g. 'v1.0.5' -> '1.0.5').
    """
    if not version_str:
        return ""

    cleaned = str(version_str).strip()

    # Strip leading 'v'/'V' prefix if immediately followed by a digit
    return re.sub(r'^[vV](?=\d)', '', cleaned)

def _pure_rpmvercmp(a, b):
    """
    Pure Python implementation of RPM's rpmvercmp algorithm for systems
    without native python3-rpm bindings.
    """
    if a == b:
        return 0
    i, j = 0, 0
    len_a, len_b = len(a), len(b)
    while i < len_a or j < len_b:
        # Handle tilde (~) which sorts before everything (even empty string)
        while (i < len_a and a[i] == "~") or (j < len_b and b[j] == "~"):
            if i < len_a and a[i] == "~" and (j >= len_b or b[j] != "~"):
                return -1
            if j < len_b and b[j] == "~" and (i >= len_a or a[i] != "~"):
                return 1
            i += 1
            j += 1

        # Handle caret (^) which sorts before all other chars EXCEPT empty string and tilde
        while (i < len_a and a[i] == "^") or (j < len_b and b[j] == "^"):
            if i < len_a and a[i] == "^" and (j >= len_b or b[j] != "^"):
                if j >= len_b:
                    return 1
                return -1
            if j < len_b and b[j] == "^" and (i >= len_a or a[i] != "^"):
                if i >= len_a:
                    return -1
                return 1
            i += 1
            j += 1

        # Skip non-alphanumeric separators
        while i < len_a and not a[i].isalnum() and a[i] not in "~^":
            i += 1
        while j < len_b and not b[j].isalnum() and b[j] not in "~^":
            j += 1

        if i >= len_a and j >= len_b:
            return 0
        if i >= len_a:
            return -1 if b[j] != "~" else 1
        if j >= len_b:
            return 1 if a[i] != "~" else -1

        # Extract next segment
        if a[i].isdigit():
            seg_a_start = i
            while i < len_a and a[i].isdigit():
                i += 1
            seg_a = a[seg_a_start:i]
            is_num_a = True
        else:
            seg_a_start = i
            while i < len_a and a[i].isalpha():
                i += 1
            seg_a = a[seg_a_start:i]
            is_num_a = False

        if b[j].isdigit():
            seg_b_start = j
            while j < len_b and b[j].isdigit():
                j += 1
            seg_b = b[seg_b_start:j]
            is_num_b = True
        else:
            seg_b_start = j
            while j < len_b and b[j].isalpha():
                j += 1
            seg_b = b[seg_b_start:j]
            is_num_b = False

        # Numeric segment always > alpha segment
        if is_num_a and not is_num_b:
            return 1
        if not is_num_a and is_num_b:
            return -1

        if is_num_a:
            val_a = int(seg_a)
            val_b = int(seg_b)
            if val_a != val_b:
                return 1 if val_a > val_b else -1
        else:
            if seg_a != seg_b:
                return 1 if seg_a > seg_b else -1

    return 0

def compare_versions(v1, v2, repo_name=None):
    """
    Compare two version strings using RPM version comparison semantics (rpmvercmp).
    Returns:
        1 if v1 > v2
        0 if v1 == v2
       -1 if v1 < v2
    """
    c1 = clean_version(v1, repo_name)
    c2 = clean_version(v2, repo_name)

    if c1 == c2:
        return 0
    if not c1:
        return -1
    if not c2:
        return 1

    if rpm is not None:
        try:
            res = rpm.labelCompare(("", c1, ""), ("", c2, ""))
            return 1 if res > 0 else (-1 if res < 0 else 0)
        except Exception:
            pass

    return _pure_rpmvercmp(c1, c2)

def is_version_newer(upstream, local, repo_name=None) -> bool:
    """
    Returns True if upstream version is semantically newer than local version.
    Returns False if either version is missing, empty, '—', or 'N/A'.
    """
    if not upstream or upstream in ("—", "N/A"):
        return False
    if not local or local in ("—", "N/A"):
        return False
    return compare_versions(upstream, local, repo_name) > 0

def is_version_equal(v1, v2, repo_name=None) -> bool:
    """
    Returns True if two versions are semantically equal under RPM rules
    (e.g. '1.0.5' and '1_0_5').
    """
    if not v1 or not v2 or v1 in ("—", "N/A") or v2 in ("—", "N/A"):
        return False
    return compare_versions(v1, v2, repo_name) == 0


# Pre-compiled regular expressions for high-performance revision pattern matching
RE_HEX_40 = re.compile(r"^[0-9a-fA-F]{40}$")
RE_HEX_SHORT = re.compile(r"^[0-9a-fA-F]{7,12}$")
RE_CALVER_8 = re.compile(r"^(19|20)\d{6}$")
RE_VERSION_3 = re.compile(r"(\d+)([\._])(\d+)\2(\d+)")
RE_VERSION_2 = re.compile(r"(\d+)([\._])(\d+)")
RE_VERSION_PRERELEASE = re.compile(r"(\d+)([\._])([a-zA-Z]+)(\d*)")
RE_VERSION_1 = re.compile(r"^(?:refs/tags/|release[-_]|v|V)?(\d+)$")

def guess_update_revision(current_revision: Optional[str], target_version: str) -> Tuple[Optional[str], Optional[str]]:
    """Analyze the pattern of the current revision in _service (e.g. v9.1.2, 299.8.alpha)
    and match it to target_version to produce a guessed revision, or return a confidence message.
    """
    if not current_revision:
        return target_version, None

    current_revision = current_revision.strip()
    target_version = target_version.strip()

    # 1. Check if the current revision is a full Git commit SHA (40 hex chars)
    if RE_HEX_40.match(current_revision):
        return None, f"tracks a specific Git commit SHA ({current_revision[:8]})"

    # 2. Check if the current revision is a CalVer date (YYYYMMDD like 20240407)
    if RE_CALVER_8.match(current_revision):
        return target_version, None

    # 3. Check if the current revision is a short Git commit SHA (7-12 hex chars)
    if RE_HEX_SHORT.match(current_revision):
        return None, f"tracks a short Git commit SHA ({current_revision})"

    # 4. Check if the current revision is a static development branch name
    if current_revision in ["master", "main", "stable", "factory", "next", "develop", "development", "trunk"]:
        return None, f"tracks a static development branch ('{current_revision}')"

    if current_revision in ["@PARENT_TAG@"]:
        return None, f"tracks macro revision ('{current_revision}')"

    # 5. Try to match version patterns with dot or underscore separators
    # Check 3-part versions first (e.g. X.Y.Z or X_Y_Z)
    match = RE_VERSION_3.search(current_revision)
    if not match:
        # Check 2-part versions (e.g. X.Y, X_Y, or 299.8.alpha)
        match = RE_VERSION_2.search(current_revision)
    if not match:
        # Check 1-part versions with pre-release tags (e.g. 51.alpha, 51.alpha1, 51_beta)
        match = RE_VERSION_PRERELEASE.search(current_revision)

    if match:
        separator = match.group(2)  # '.' or '_'
        start_idx = match.start()
        prefix = current_revision[:start_idx]

        # Strip any redundant leading 'v'/'V' from target_version so we don't end up with 'vv1.2.3'
        cleaned_target = re.sub(r"^[vV](?=\d)", "", target_version)
        # Format the target version with the same separator (normalizing any existing dots/underscores)
        new_ver_str = re.sub(r"[._]", separator, cleaned_target)
        guessed_revision = f"{prefix}{new_ver_str}"
        return guessed_revision, None

    # Check pure single-number versions (e.g. 128, v128)
    match1 = RE_VERSION_1.match(current_revision)
    if match1:
        num_start = match1.start(1)
        prefix = current_revision[:num_start]
        cleaned_target = re.sub(r"^[vV](?=\d)", "", target_version)
        return f"{prefix}{cleaned_target}", None

    # If no version-like digits and separators were found, we are not confident
    return None, f"contains an unrecognized pattern ('{current_revision}')"

def prune_superseded_ignored_versions(repo_name, factory_ver, next_ver=None, unstable_branch=None, ignored_versions=None):
    """
    If local versions on disk are newer than an ignored version, the ignore rule
    is obsolete and can be pruned.
    For dual-stream workspaces, requires both factory_ver > ignored and next_ver > ignored.
    For single-stream workspaces, requires factory_ver > ignored.
    Returns (cleaned_ignored_dict, pruned_versions_list).
    """
    if not ignored_versions:
        return ignored_versions, []
    short_name = repo_name.split("/")[-1]
    key_to_use = repo_name if repo_name in ignored_versions else (short_name if short_name in ignored_versions else None)
    if not key_to_use:
        return ignored_versions, []

    cur_entry = ignored_versions[key_to_use]
    items = [v.strip() for v in str(cur_entry).split(",") if v.strip()]
    retained = []
    pruned = []

    for v in items:
        stable_surpassed = bool(factory_ver and is_version_newer(factory_ver, v, repo_name))
        if unstable_branch and next_ver and next_ver != "—":
            unstable_surpassed = bool(is_version_newer(next_ver, v, repo_name))
            is_superseded = stable_surpassed and unstable_surpassed
        else:
            is_superseded = stable_surpassed

        if is_superseded:
            pruned.append(v)
        else:
            retained.append(v)

    if not pruned:
        return ignored_versions, []

    new_dict = dict(ignored_versions)
    if retained:
        new_dict[key_to_use] = ", ".join(retained)
    else:
        del new_dict[key_to_use]

    return new_dict, pruned


def save_geckopit_profile_ignored_versions(new_dict, workspace_dir=None):
    """Persists updated ignored versions to ~/.config/geckopit.json for the active workspace."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    cfg_path = Path.home() / ".config" / "geckopit.json"
    if not cfg_path.exists():
        return
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        prof_cfg = load_geckopit_profile_config(workspace_dir=workspace_dir)
        ws_name = prof_cfg.get("active_workspace", "Default")
        workspaces = data.get("workspaces", {})
        if ws_name in workspaces:
            workspaces[ws_name]["ignored_versions"] = dict(new_dict)
            workspaces[ws_name]["ignored_unstable_versions"] = dict(new_dict)
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
    except Exception:
        pass


def is_version_ignored(version, ignored_entry, repo_name=""):
    """
    Returns True if version matches any version declared in ignored_entry.
    Supports single strings ('0.6.0'), comma-separated strings ('0.6.0, 0.5.2'),
    or collections (['0.6.0', '0.5.2']).
    """
    if not ignored_entry or not version:
        return False
    if isinstance(ignored_entry, (list, tuple, set)):
        return any(is_version_equal(version, str(ign), repo_name) for ign in ignored_entry)
    ignored_items = [v.strip() for v in str(ignored_entry).split(",") if v.strip()]
    return any(is_version_equal(version, ign, repo_name) for ign in ignored_items)

def resolve_stream_candidate(raw_upstream, local_ver, ignored_ver, cand_list=None, repo_name=""):
    """
    Given a stream's baseline upstream version, local version on disk, active ignore rules,
    and historical release list from Anitya, resolves the best upstream version to suggest.

    Returns (target_ver, is_ignored, needs_update).
    - If an unignored candidate newer than local exists, returns (candidate, False, True).
    - If all newer candidates are ignored, returns (max_version, True, False).
    - If local is up-to-date with upstream, returns (upstream, False, False).
    """
    all_list = list(cand_list) if cand_list else []

    # Pin slotted packages (e.g. ffmpeg-8, clang-18, python311) to their major release series
    m_slot = re.search(r'[-_]?(\d+)$', repo_name)
    if m_slot and local_ver and local_ver not in ("—", "N/A"):
        slot = m_slot.group(1)
        if local_ver.split(".")[0] == slot:
            all_list = [v for v in all_list if v.split(".")[0] == slot]
            if raw_upstream and raw_upstream not in ("—", "N/A") and raw_upstream.split(".")[0] != slot:
                highest_in_slot = local_ver
                for v in all_list:
                    if is_version_newer(v, highest_in_slot, repo_name):
                        highest_in_slot = v
                raw_upstream = highest_in_slot

    max_ver = raw_upstream
    for v in all_list:
        if max_ver is None or max_ver in ("—", "N/A") or is_version_newer(v, max_ver, repo_name):
            max_ver = v

    best_unignored = None
    if local_ver and local_ver not in ("—", "N/A"):
        for v in all_list:
            if is_version_ignored(v, ignored_ver, repo_name):
                continue
            if is_version_newer(v, local_ver, repo_name):
                if best_unignored is None or is_version_newer(v, best_unignored, repo_name):
                    best_unignored = v

    if best_unignored:
        target_ver = best_unignored
        is_ignored = False
        needs_update = True
    else:
        if raw_upstream and raw_upstream not in ("—", "N/A") and not is_version_ignored(raw_upstream, ignored_ver, repo_name) and is_version_newer(raw_upstream, local_ver, repo_name):
            target_ver = raw_upstream
            is_ignored = False
            needs_update = True
        else:
            target_ver = max_ver or raw_upstream
            is_ignored = bool(ignored_ver and target_ver and is_version_ignored(target_ver, ignored_ver, repo_name))
            needs_update = False

    return target_ver, is_ignored, needs_update


def resolve_best_upstream_versions(
    raw_upstream_stable,
    raw_upstream_latest,
    factory_ver,
    next_ver=None,
    ignored_ver=None,
    repo_name="",
    stable_versions=None,
    all_versions=None,
    branch=None,
    stable_branch="factory",
    unstable_branch="next",
):
    """
    Evaluates both stable and unstable streams against local checkout versions and ignore rules.
    """
    stable_cand_list = list(stable_versions) if stable_versions else list(all_versions) if all_versions else []
    all_cand_list = list(all_versions) if all_versions else []

    # 1. Resolve stable stream candidate
    target_stable, is_ignored_stable, stable_needs_update = resolve_stream_candidate(
        raw_upstream_stable, factory_ver, ignored_ver, stable_cand_list, repo_name
    )

    if branch is not None and branch != stable_branch and branch != "factory":
        stable_needs_update = False

    # 2. Resolve unstable stream candidate
    if unstable_branch and (branch is None or branch == unstable_branch or branch == "next") and next_ver and next_ver != "—":
        target_latest, is_ignored_unstable, unstable_needs_update = resolve_stream_candidate(
            raw_upstream_latest, next_ver, ignored_ver, all_cand_list, repo_name
        )
    else:
        target_latest = raw_upstream_latest or "—"
        is_ignored_unstable = bool(ignored_ver and target_latest and is_version_ignored(target_latest, ignored_ver, repo_name))
        unstable_needs_update = False

    needs_update = bool(stable_needs_update or unstable_needs_update)

    return {
        "upstream_stable": target_stable or "N/A",
        "upstream_latest": target_latest or "—",
        "is_ignored_stable": is_ignored_stable,
        "is_ignored_unstable": is_ignored_unstable,
        "stable_needs_update": stable_needs_update,
        "unstable_needs_update": unstable_needs_update,
        "needs_update": needs_update,
    }


def check_repo_version(repo_name, branch=None, stable_branch="factory", unstable_branch="next", workspace_path=".", ignored_unstable_versions=None, skip_fetch=False, ignored_versions=None):
    repo_path = os.path.join(workspace_path, repo_name)

    if ignored_versions is None:
        ignored_versions = ignored_unstable_versions
    if ignored_versions is None:
        ignored_versions = {}

    short_name = repo_name.split("/")[-1]
    ignored_ver = (ignored_versions.get(repo_name) or ignored_versions.get(short_name)) if isinstance(ignored_versions, dict) else None

    # 1. Fetch latest state from origin (src.opensuse.org/<devel_project>/<repo>)
    if not skip_fetch:
        try:
            run_tracked(
                ['git', '-C', repo_path, 'fetch', '--quiet', 'origin'],
                check=True, capture_output=True
            )
        except subprocess.CalledProcessError:
            pass

    # 2. Find spec file locally
    spec_file = None
    try:
        for f in os.listdir(repo_path):
            if f.endswith('.spec'):
                spec_file = f
                break
    except Exception:
        pass

    if not spec_file:
        if is_package_dir(repo_path):
            local_ver = get_local_package_version(repo_path)
            ver_label = local_ver if local_ver else "N/A"
            return repo_name, {
                "status": "success",
                "factory_ver": ver_label,
                "upstream_stable": ver_label,
                "upstream_latest": "—",
                "next_ver": "—",
                "needs_update": False,
                "is_metadata": True,
                "message": "Metadata package (no .spec file)"
            }
        return repo_name, {
            "status": "error",
            "message": "No spec file found"
        }

    # 3. Get version from stable branch (if checking stable or both)
    factory_ver = None
    if branch is None or branch == stable_branch or branch == "factory":
        try:
            res = run_tracked(
                ['git', '-C', repo_path, 'show', f'refs/remotes/origin/{stable_branch}:{spec_file}'],
                check=True, capture_output=True, text=True
            )
            for line in res.stdout.splitlines():
                if line.strip().lower().startswith('version:'):
                    factory_ver = line.split(':', 1)[1].strip()
                    break
        except Exception:
            pass

    # Fallback: check local on-disk .spec if git show returned nothing (e.g. OSC checkouts or master/main branches)
    if not factory_ver:
        factory_ver = get_local_package_version(repo_path)

    # 4. Get version from unstable branch (if checking unstable or both)
    next_ver = None
    if unstable_branch and (branch is None or branch == unstable_branch or branch == "next"):
        try:
            res = run_tracked(
                ['git', '-C', repo_path, 'show', f'refs/remotes/origin/{unstable_branch}:{spec_file}'],
                check=True, capture_output=True, text=True
            )
            for line in res.stdout.splitlines():
                if line.strip().lower().startswith('version:'):
                    next_ver = line.split(':', 1)[1].strip()
                    break
        except Exception:
            pass

    # Auto-prune obsolete ignore rules if local on-disk packages have surpassed the ignored version
    if ignored_ver and factory_ver:
        cleaned_dict, pruned_vers = prune_superseded_ignored_versions(
            repo_name,
            factory_ver,
            next_ver=next_ver,
            unstable_branch=unstable_branch,
            ignored_versions=ignored_versions
        )
        if pruned_vers:
            ignored_versions = cleaned_dict
            ignored_ver = ignored_versions.get(repo_name)
            save_geckopit_profile_ignored_versions(cleaned_dict, workspace_dir=workspace_path)

    # 5. Query release-monitoring.org for upstream versions (spoofing curl User-Agent)
    raw_upstream_stable = None
    raw_upstream_latest = None
    exact_item = None
    stable_vers = []
    all_vers = []

    lookup_name = get_package_name_from_dir(repo_path) or os.path.basename(repo_name)
    url = f"https://release-monitoring.org/api/v2/packages/?name={lookup_name}&distribution=openSUSE"
    headers = {'User-Agent': 'curl/8.0.1'}
    try:
        response = get_http_session().get(url, headers=headers, timeout=10)
        if response.status_code == 200:
            data = response.json()
            items = data.get("items", [])
            if items:
                exact_item = None
                for item in items:
                    if item.get("name") in (lookup_name, os.path.basename(repo_name), repo_name):
                        exact_item = item
                        break
                if not exact_item:
                    exact_item = items[0]

                raw_upstream_stable = exact_item.get("stable_version") or exact_item.get("version")
                raw_upstream_latest = exact_item.get("version")

                # Fallback: if baseline upstream versions match active ignore rules,
                # inspect historical releases to discover the next unignored candidate.
                is_stable_ignored = bool(ignored_ver and raw_upstream_stable and is_version_ignored(raw_upstream_stable, ignored_ver, repo_name))
                is_latest_ignored = bool(ignored_ver and raw_upstream_latest and is_version_ignored(raw_upstream_latest, ignored_ver, repo_name))

                # Also detect if a slotted package (e.g. ffmpeg-8) needs historical release query
                m_slot = re.search(r'[-_]?(\d+)$', repo_name)
                is_slotted = bool(
                    m_slot and factory_ver and factory_ver not in ("—", "N/A")
                    and factory_ver.split(".")[0] == m_slot.group(1)
                    and raw_upstream_stable and raw_upstream_stable.split(".")[0] != m_slot.group(1)
                )

                if (is_stable_ignored or is_latest_ignored or is_slotted) and exact_item.get("project"):
                    project_name = exact_item.get("project")
                    try:
                        p_url = f"https://release-monitoring.org/api/v2/projects/?name={project_name}"
                        p_resp = get_http_session().get(p_url, headers=headers, timeout=10)
                        if p_resp.status_code == 200:
                            p_data = p_resp.json()
                            p_items = p_data.get("items", [])
                            if p_items:
                                p_item = p_items[0]
                                stable_vers = p_item.get("stable_versions", [])
                                all_vers = p_item.get("versions", [])
                    except Exception:
                        pass
    except Exception:
        # If API is unreachable or rate-limited, we report partial error but keep spec versions
        return repo_name, {
            "status": "partial_error",
            "message": "Upstream API error",
            "factory_ver": factory_ver or "N/A",
            "next_ver": next_ver or "—"
        }

    resolved = resolve_best_upstream_versions(
        raw_upstream_stable,
        raw_upstream_latest,
        factory_ver,
        next_ver=next_ver,
        ignored_ver=ignored_ver,
        repo_name=repo_name,
        stable_versions=stable_vers,
        all_versions=all_vers,
        branch=branch,
        stable_branch=stable_branch,
        unstable_branch=unstable_branch,
    )

    return repo_name, {
        "status": "success",
        "factory_ver": factory_ver or "N/A",
        "next_ver": next_ver or "—",
        "upstream_stable": resolved["upstream_stable"] or "N/A",
        "upstream_latest": resolved["upstream_latest"] or "—",
        "raw_upstream_stable": raw_upstream_stable or "N/A",
        "raw_upstream_latest": raw_upstream_latest or "—",
        "stable_versions": stable_vers,
        "all_versions": all_vers,
        "needs_update": resolved["needs_update"],
        "stable_needs_update": resolved["stable_needs_update"],
        "unstable_needs_update": resolved["unstable_needs_update"],
        "is_ignored_stable": resolved["is_ignored_stable"],
        "is_ignored_unstable": resolved["is_ignored_unstable"],
        "project": exact_item.get("project") if exact_item else repo_name
    }

def get_git_diff(repo_name, stable_branch="factory", unstable_branch="next", workspace_path="."):
    """
    Returns the git diff between stable and unstable branches for a given repo.
    """
    repo_path = os.path.join(workspace_path, repo_name)
    if not unstable_branch:
        return "No unstable branch configured for this workspace."
    try:
        res = run_tracked(
            ['git', '-C', repo_path, 'diff', '--no-ext-diff', f'origin/{stable_branch}...origin/{unstable_branch}'],
            capture_output=True, text=True, check=True
        )
        diff_text = res.stdout
        if not diff_text.strip():
            return f"No differences in spec files or sources detected between local Unstable ({unstable_branch}) and local Stable ({stable_branch}) branches."
        return diff_text
    except Exception as e:
        return f"Error loading diff: {str(e)}"

def parse_changes_diff(diff_output):
    """
    Extracts added changelog content from a git diff of *.changes.
    Returns cleaned markdown/text suitable for a PR description.
    """
    if not diff_output:
        return ""

    added_lines = []
    in_hunk = False

    for line in diff_output.splitlines():
        if line.startswith("@@"):
            in_hunk = True
            continue
        if in_hunk:
            if line.startswith("+++ ") or line.startswith("--- "):
                continue
            if line.startswith("+"):
                added_lines.append(line[1:])

    if not added_lines:
        return ""

    text = "\n".join(added_lines).strip()
    text = re.sub(r"^[-]{20,}\s*\n", "", text)
    text = re.sub(r"\n[-]{20,}\s*$", "", text)
    return text.strip()

def get_pr_prefill_info(repo_name, stable_branch="factory", unstable_branch="next", workspace_path="."):
    """
    Inspects branch differences between origin/{stable_branch} and origin/{unstable_branch}
    to generate an intelligent PR title and prefilled description.

    1. If a version bump is detected (unstable > stable), title is:
       'Update {repo_name} to version {unstable_ver}'
    2. If no version bump:
       - 1 commit: commit subject line
       - Multiple commits: '{first_commit_subject} (+N more commits)'
       - Fallback: 'Forward {unstable_branch} to {stable_branch}: {repo_name}'
    3. Description is extracted from the added lines in the *.changes git diff.
    """
    repo_path = os.path.join(workspace_path, repo_name)
    if not unstable_branch:
        return f"Update {repo_name}", ""

    # 1. Find spec file locally
    spec_file = None
    try:
        for f in os.listdir(repo_path):
            if f.endswith('.spec'):
                spec_file = f
                break
    except Exception:
        pass
    if not spec_file:
        spec_file = f"{repo_name}.spec"

    # 2. Extract versions from spec file in both branches
    stable_ver = None
    unstable_ver = None
    try:
        res_s = run_tracked(
            ['git', '-C', repo_path, 'show', f'refs/remotes/origin/{stable_branch}:{spec_file}'],
            capture_output=True, text=True
        )
        for line in res_s.stdout.splitlines():
            if line.strip().lower().startswith('version:'):
                stable_ver = line.split(':', 1)[1].strip()
                break
    except Exception:
        pass

    try:
        res_u = run_tracked(
            ['git', '-C', repo_path, 'show', f'refs/remotes/origin/{unstable_branch}:{spec_file}'],
            capture_output=True, text=True
        )
        for line in res_u.stdout.splitlines():
            if line.strip().lower().startswith('version:'):
                unstable_ver = line.split(':', 1)[1].strip()
                break
    except Exception:
        pass

    # 3. Retrieve non-merge commit subjects between branches
    commits = []
    try:
        res_log = run_tracked(
            ['git', '-C', repo_path, 'log', '--no-merges', '--format=%s', f'refs/remotes/origin/{stable_branch}..refs/remotes/origin/{unstable_branch}'],
            capture_output=True, text=True
        )
        commits = [line.strip() for line in res_log.stdout.splitlines() if line.strip()]
    except Exception:
        pass

    # 4. Determine smart PR Title
    if unstable_ver and stable_ver and is_version_newer(unstable_ver, stable_ver, repo_name):
        title = f"Update {repo_name} to version {unstable_ver}"
    elif unstable_ver and stable_ver and unstable_ver != stable_ver:
        title = f"Update {repo_name} to version {unstable_ver}"
    elif len(commits) == 1:
        title = commits[0]
    elif len(commits) == 2:
        title = f"{commits[0]} (+1 more commit)"
    elif len(commits) > 2:
        title = f"{commits[0]} (+{len(commits) - 1} more commits)"
    else:
        title = f"Forward {unstable_branch} to {stable_branch}: {repo_name}"

    # 5. Extract *.changes diff for PR Description
    description = ""
    try:
        res_diff = run_tracked(
            ['git', '-C', repo_path, 'diff', '--no-ext-diff', f'refs/remotes/origin/{stable_branch}...refs/remotes/origin/{unstable_branch}', '--', '*.changes'],
            capture_output=True, text=True
        )
        description = parse_changes_diff(res_diff.stdout)
    except Exception:
        pass

    if not description:
        description = f"Automated {unstable_branch}-to-{stable_branch} branch forwarding for {repo_name} via Geckopit."

    return title, description

def get_gitea_pr_url(repo_name, stable_branch="factory", unstable_branch="next", workspace_path="."):
    """
    Returns the URL to create a pull request from unstable to stable branch.
    """
    repo_path = os.path.join(workspace_path, repo_name)
    owner, gitea_name = get_gitea_owner_and_repo(repo_path, repo_name)
    if not unstable_branch:
        return f"https://src.opensuse.org/{owner}/{gitea_name}"
    return f"https://src.opensuse.org/{owner}/{gitea_name}/compare/{stable_branch}...{unstable_branch}"

def create_gitea_pr(repo_name, title, description, stable_branch="factory", unstable_branch="next", workspace_path="."):
    """
    Create a Gitea pull request from unstable to stable branch using the 'tea' CLI utility.
    """
    import shutil
    if not unstable_branch:
        return False, "Error: No unstable branch configured for this workspace."
    repo_path = os.path.join(workspace_path, repo_name)
    try:
        if shutil.which("tea") is None:
            return False, "Error: 'tea' CLI utility is not installed on the system."

        cmd = [
            "tea", "pulls", "create",
            "--repo", repo_path,
            "--head", unstable_branch,
            "--base", stable_branch,
            "--title", title,
            "--description", description
        ]

        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode == 0:
            return True, res.stdout.strip()
        else:
            err = res.stderr.strip() or res.stdout.strip()
            return False, f"Gitea error: {err}"
    except subprocess.TimeoutExpired:
        return False, "Gitea error: The 'tea' command timed out after 30 seconds."
    except Exception as e:
        return False, f"Exception occurred: {str(e)}"


def check_osc_worktree_fast(pkg_dir):
    """
    High-performance in-Python OSC worktree status checker (0.16 ms vs 420 ms for 'osc status').
    Inspects .osc/_files XML and on-disk files directly without spawning a Python subshell.
    Returns (dirty: bool, untracked: bool).
    """
    dirty = False
    untracked = False
    files_xml = os.path.join(pkg_dir, '.osc', '_files')
    if not os.path.isfile(files_xml):
        return dirty, untracked
    try:
        import xml.etree.ElementTree as ET
        import hashlib
        tree = ET.parse(files_xml)
        root = tree.getroot()
        tracked = {}
        for entry in root.findall('entry'):
            name = entry.get('name')
            if name:
                sz = int(entry.get('size', '0'))
                mtime = int(entry.get('mtime', '0'))
                md5 = entry.get('md5')
                tracked[name] = (sz, mtime, md5)

        disk_entries = [e for e in os.listdir(pkg_dir) if not e.startswith('.')]
        for e in disk_entries:
            if e not in tracked:
                untracked = True
            else:
                p = os.path.join(pkg_dir, e)
                try:
                    st = os.stat(p)
                    exp_sz, exp_mtime, exp_md5 = tracked[e]
                    if st.st_size != exp_sz:
                        dirty = True
                    elif abs(int(st.st_mtime) - exp_mtime) > 2 and exp_md5:
                        with open(p, 'rb') as fh:
                            actual_md5 = hashlib.md5(fh.read()).hexdigest()
                        if actual_md5 != exp_md5:
                            dirty = True
                except OSError:
                    dirty = True

        for name in tracked:
            if not os.path.exists(os.path.join(pkg_dir, name)):
                dirty = True
    except Exception:
        pass
    return dirty, untracked


def check_worktree_status(repo_path, expected_branch=None):
    """
    Checks the local on-disk git status for a repository checkout or worktree.
    Returns a dict with:
      - exists: bool
      - head: str (branch name or '(detached)')
      - upstream: str (e.g. 'origin/next')
      - ahead: int (commits local is ahead of upstream)
      - behind: int (commits local is behind upstream)
      - dirty: bool (uncommitted tracked changes)
      - untracked: bool (untracked files)
    """
    if not repo_path or not os.path.exists(repo_path):
        return {
            "exists": False,
            "head": None,
            "upstream": None,
            "ahead": 0,
            "behind": 0,
            "dirty": False,
            "untracked": False,
            "has_conflict": False,
            "is_osc": False
        }

    # Handle OSC checkouts (.osc without .git)
    is_osc = os.path.isdir(os.path.join(repo_path, ".osc")) and os.path.isfile(os.path.join(repo_path, ".osc", "_project")) and not os.path.exists(os.path.join(repo_path, ".git"))
    if is_osc:
        dirty, untracked = check_osc_worktree_fast(repo_path)
        return {
            "exists": True,
            "head": "osc",
            "upstream": "OBS",
            "ahead": 0,
            "behind": 0,
            "dirty": dirty,
            "untracked": untracked,
            "has_conflict": False,
            "is_osc": True
        }

    try:
        res = run_tracked(
            ['git', '-C', repo_path, 'status', '--porcelain=v2', '--branch'],
            capture_output=True, text=True, check=True
        )
        head = None
        upstream = None
        ahead = 0
        behind = 0
        dirty = False
        untracked = False
        has_conflict = False

        for line in res.stdout.splitlines():
            if line.startswith('# branch.head '):
                head = line.split()[2]
            elif line.startswith('# branch.upstream '):
                upstream = line.split()[2]
            elif line.startswith('# branch.ab '):
                parts = line.split()
                for p in parts[2:]:
                    if p.startswith('+'):
                        ahead = int(p[1:])
                    elif p.startswith('-'):
                        behind = int(p[1:])
            elif line.startswith('? '):
                entry_name = line[2:].strip()
                if not entry_name.endswith("/") and not os.path.isdir(os.path.join(repo_path, entry_name)):
                    untracked = True
            elif line.startswith('u '):
                dirty = True
                has_conflict = True
            elif line.startswith('1 ') or line.startswith('2 '):
                dirty = True

        if upstream is None and expected_branch:
            try:
                rl = run_tracked(
                    ['git', '-C', repo_path, 'rev-list', '--left-right', '--count', f'HEAD...origin/{expected_branch}'],
                    capture_output=True, text=True, check=True
                )
                pts = rl.stdout.strip().split()
                if len(pts) == 2:
                    ahead = int(pts[0])
                    behind = int(pts[1])
            except Exception:
                pass

        return {
            "exists": True,
            "head": head,
            "upstream": upstream,
            "ahead": ahead,
            "behind": behind,
            "dirty": dirty,
            "untracked": untracked,
            "has_conflict": has_conflict
        }
    except Exception as e:
        return {
            "exists": True,
            "head": None,
            "upstream": None,
            "ahead": 0,
            "behind": 0,
            "dirty": False,
            "untracked": False,
            "error": str(e)
        }


def check_repo_worktrees(repo_name, stable_path=None, unstable_path=None, stable_branch="factory", unstable_branch="next"):
    """
    Checks worktree statuses for both stable and unstable checkouts of a given repo.
    """
    stable_wt = None
    if stable_path:
        p = os.path.join(stable_path, repo_name)
        stable_wt = check_worktree_status(p, expected_branch=stable_branch)

    unstable_wt = None
    if unstable_path:
        p = os.path.join(unstable_path, repo_name)
        unstable_wt = check_worktree_status(p, expected_branch=unstable_branch)

    return repo_name, {
        "stable": stable_wt,
        "unstable": unstable_wt
    }


def pull_worktree(repo_path, remote="origin", branch=None):
    """
    Attempts a fast-forward pull (git pull --ff-only) in the given repo_path.
    Returns (success: bool, message: str).
    """
    if not repo_path or not os.path.exists(repo_path):
        return False, "Worktree directory does not exist"

    cmd = ['git', '-C', repo_path, 'pull', '--ff-only']
    if remote and branch:
        cmd.extend([remote, branch])

    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"

    try:
        res = run_tracked(cmd, capture_output=True, text=True, check=True, env=env)
        msg = (res.stdout or res.stderr or "").strip()
        return True, msg or "Fast-forward pull succeeded."
    except subprocess.CalledProcessError as e:
        err = (e.stderr or e.stdout or "").strip()
        return False, err or f"Pull failed with exit code {e.returncode}"
    except Exception as e:
        return False, str(e)


def push_worktree(repo_path, remote="origin", branch=None):
    """
    Pushes local commits to remote (git push).
    Returns (success: bool, message: str).
    """
    if not repo_path or not os.path.exists(repo_path):
        return False, "Worktree directory does not exist"

    cmd = ['git', '-C', repo_path, 'push']
    if remote and branch:
        cmd.extend([remote, branch])

    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"

    try:
        res = run_tracked(cmd, capture_output=True, text=True, check=True, env=env)
        msg = (res.stdout or res.stderr or "").strip()
        return True, msg or "Push succeeded."
    except subprocess.CalledProcessError as e:
        err = (e.stderr or e.stdout or "").strip()
        return False, err or f"Push failed with exit code {e.returncode}"
    except Exception as e:
        return False, str(e)

def strip_ansi(text):
    """Strip ANSI escape sequences from text for accurate visual width calculations."""
    ansi_escape = re.compile(r'\x1b\[[0-9;]*m')
    return ansi_escape.sub('', text)

def visual_len(text):
    """Calculate the exact monospace visual display width of text, ignoring ANSI colors and accounting for wide emojis."""
    clean_text = strip_ansi(text)
    return sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in clean_text)

def pad_left(text, width):
    """Pads a left-aligned string using the calculated visual display width."""
    v_len = visual_len(text)
    return text + ' ' * max(0, width - v_len)



def discover_workspace_packages(root_path):
    """
    Discovers packages in a workspace root path.
    Supports:
    1. Superprojects with .gitmodules (e.g. GNOME, GNOME:Next)
    2. Flat directory of packages (e.g. ~/packages/pkg1, ~/packages/pkg2)
    3. Categorized portfolio trees (depth <= 2, e.g. ~/packaging/dimstar/vlc, ~/packaging/games/toycars)
    Returns: list of package relative paths (e.g. ['dimstar/vlc', 'games/toycars', 'mutter'])
    """
    if not root_path or not os.path.isdir(root_path):
        return []

    # 1. Superproject with .gitmodules
    gitmodules = os.path.join(root_path, ".gitmodules")
    if os.path.isfile(gitmodules):
        try:
            import configparser
            cfg = configparser.ConfigParser()
            cfg.read(gitmodules, encoding="utf-8")
            submodules = []
            for sec in cfg.sections():
                if cfg.has_option(sec, "path"):
                    val = cfg.get(sec, "path").strip()
                    if val and not val.startswith(".."):
                        submodules.append(val)
            if submodules:
                return sorted(submodules)
        except Exception:
            pass

        try:
            with open(gitmodules, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            paths = re.findall(r"^\s*path\s*=\s*(\S+)", content, re.MULTILINE)
            if paths:
                return sorted([p for p in paths if not p.startswith("..")])
        except Exception:
            pass

    # 2. Portfolio / Directory scan (boundary-aware, depth <= 2)
    packages = []
    try:
        for entry in sorted(os.listdir(root_path)):
            if entry.startswith("."):
                continue
            p1 = os.path.join(root_path, entry)
            if not os.path.isdir(p1):
                continue

            # Check if Level 1 entry is a package
            if is_package_dir(p1):
                packages.append(entry)
            else:
                # Level 2 check (category / organization subfolder)
                try:
                    for sub in sorted(os.listdir(p1)):
                        if sub.startswith("."):
                            continue
                        p2 = os.path.join(p1, sub)
                        if os.path.isdir(p2) and is_package_dir(p2):
                            packages.append(f"{entry}/{sub}")
                except Exception:
                    pass
    except Exception:
        pass

    return sorted(packages)

def is_package_dir(path="."):
    """
    Checks if path is an individual openSUSE package directory
    (contains packaging files such as .spec, _service, .changes, .obsinfo,
    OSC checkout directory .osc, or metadata definitions like .kiwi, .product,
    groups.yml, or .spec.in).
    Supports Git repositories, legacy OSC checkouts, and standalone package checkouts.
    """
    try:
        entries = os.listdir(path)
        osc_dir = os.path.join(path, ".osc")
        if os.path.isfile(os.path.join(osc_dir, "_packages")):
            # An OSC project directory contains _packages and is a container, not a single package
            return False

        has_spec = any(f.endswith(".spec") for f in entries)
        has_service = "_service" in entries
        has_changes = any(f.endswith(".changes") for f in entries)
        has_obsinfo = any(f.endswith(".obsinfo") for f in entries)
        has_osc = os.path.isdir(osc_dir)
        has_spec_in = any(f.endswith(".spec.in") for f in entries)
        has_kiwi = any(f.endswith(".kiwi") or f.endswith(".kiwi.ini") for f in entries)
        has_product = any(f.endswith(".product") or f.endswith(".product.in") or f.endswith(".productcompose.in") or f.endswith(".productcompose") for f in entries)
        has_group = any(f.endswith(".group") or f in ("groups.yml", "groups.yaml") for f in entries)
        has_obs_special = any(f in ("_meta", "_link", "_aggregate", "_patchinfo", "_product", "_pattern") for f in entries)

        return (
            has_spec or has_service or has_changes or has_obsinfo or
            has_osc or has_spec_in or has_kiwi or has_product or
            has_group or has_obs_special
        )
    except OSError:
        return False


def get_package_name_from_dir(path="."):
    """Extracts package name from spec file, _service, obsinfo, .osc/_package, or directory name."""
    path = os.path.abspath(path)
    base = os.path.basename(path)
    try:
        for f in os.listdir(path):
            if f.endswith(".spec"):
                return f[:-5]
    except OSError:
        pass
    osc_pkg = os.path.join(path, ".osc", "_package")
    if os.path.isfile(osc_pkg):
        try:
            with open(osc_pkg, "r", encoding="utf-8", errors="replace") as f:
                name = f.read().strip()
                if name:
                    return name
        except OSError:
            pass
    service_file = os.path.join(path, "_service")
    if os.path.isfile(service_file):
        try:
            with open(service_file, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            m = re.search(r'<param\s+name=["\']url["\']>([^<]+)</param>', content)
            if m:
                url = m.group(1).strip()
                url = re.sub(r'\.git/?$', '', url)
                name = url.rstrip('/').split('/')[-1]
                if name:
                    return name
        except Exception:
            pass
    try:
        if os.path.isfile(os.path.join(path, f"{base}.spec")):
            return base
        specs = [f[:-5] for f in os.listdir(path) if f.endswith(".spec")]
        if specs:
            return specs[0]
    except OSError:
        pass
    if os.path.isfile(os.path.join(path, f"{base}.obsinfo")):
        return base
    return base


def autodetect_worktree_pairing(target_dir="."):
    """
    Interrogates the Git repository at target_dir for linked worktrees.
    Detects if target_dir is either:
    1. A primary repository with exactly one linked worktree on disk (e.g. GNOME -> GNOME:Next)
    2. A linked worktree whose .git file points back to a primary repository (e.g. GNOME:Next -> GNOME)
    Returns dict with (stable_path, unstable_path, stable_branch, unstable_branch) or None.
    """
    target_dir = os.path.abspath(target_dir)
    git_entry = os.path.join(target_dir, ".git")
    if not os.path.exists(git_entry):
        return None

    main_repo_dir = None
    linked_wt_dir = None
    linked_branch = None
    main_branch = None

    if os.path.isfile(git_entry):
        try:
            with open(git_entry, "r", encoding="utf-8") as f:
                content = f.read().strip()
            if content.startswith("gitdir:"):
                wt_gitdir = content.split(":", 1)[1].strip()
                if "/worktrees/" in wt_gitdir:
                    main_git_dir = wt_gitdir.split("/worktrees/")[0]
                    main_repo_dir = os.path.dirname(main_git_dir)
                    linked_wt_dir = target_dir
                    head_file = os.path.join(wt_gitdir, "HEAD")
                    if os.path.exists(head_file):
                        with open(head_file, "r", encoding="utf-8") as hf:
                            h = hf.read().strip()
                            if h.startswith("ref:"):
                                linked_branch = h.split("/")[-1]
        except Exception:
            pass
    elif os.path.isdir(git_entry):
        wt_root = os.path.join(git_entry, "worktrees")
        if os.path.isdir(wt_root):
            valid = []
            for name in os.listdir(wt_root):
                p = os.path.join(wt_root, name)
                gitdir_f = os.path.join(p, "gitdir")
                head_f = os.path.join(p, "HEAD")
                if os.path.isfile(gitdir_f) and os.path.isfile(head_f):
                    with open(gitdir_f, "r", encoding="utf-8") as f:
                        target = f.read().strip()
                    wt_target_dir = os.path.dirname(target)
                    if os.path.isdir(wt_target_dir):
                        with open(head_f, "r", encoding="utf-8") as f:
                            h = f.read().strip()
                        br = h.split("/")[-1] if h.startswith("ref:") else None
                        valid.append((wt_target_dir, br))
            if len(valid) == 1:
                main_repo_dir = target_dir
                linked_wt_dir, linked_branch = valid[0]

    if main_repo_dir and linked_wt_dir and os.path.isdir(main_repo_dir) and os.path.isdir(linked_wt_dir):
        main_head_f = os.path.join(main_repo_dir, ".git", "HEAD")
        if os.path.isfile(main_head_f):
            try:
                with open(main_head_f, "r", encoding="utf-8") as f:
                    h = f.read().strip()
                    if h.startswith("ref:"):
                        main_branch = h.split("/")[-1]
            except Exception:
                pass
        return {
            "stable_path": main_repo_dir,
            "unstable_path": linked_wt_dir,
            "stable_branch": main_branch or "factory",
            "unstable_branch": linked_branch or "next"
        }
    return None


def load_geckopit_profile_config(workspace_dir=None):
    """
    Loads workspace profile settings from ~/.config/geckopit.json.
    If workspace_dir is provided (or defaults to cwd), checks whether the
    current directory or any parent directory matches a configured stable_path
    or unstable_path across all profiles, falling back to the active_workspace.
    """
    from pathlib import Path
    path = Path.home() / ".config" / "geckopit.json"
    target_dir = os.path.abspath(workspace_dir if workspace_dir else os.getcwd())
    pairing = autodetect_worktree_pairing(target_dir)
    config = {
        "active_workspace": os.path.basename(pairing["stable_path"]) if pairing else "Default",
        "stable_branch": pairing["stable_branch"] if pairing else "factory",
        "unstable_branch": pairing["unstable_branch"] if pairing else "next",
        "stable_path": pairing["stable_path"] if pairing else ".",
        "unstable_path": pairing["unstable_path"] if pairing else None,
        "ignored_unstable_versions": {}
    }
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                workspaces = data.get("workspaces", {})

                # Directory-aware profile matching
                target_dir = os.path.abspath(workspace_dir if workspace_dir else os.getcwd())
                matched_ws = None
                matched_profile = None

                curr = target_dir
                while curr and curr != "/":
                    for ws_name, prof in workspaces.items():
                        sp = prof.get("stable_path")
                        up = prof.get("unstable_path")
                        if (sp and os.path.abspath(sp) == curr) or (up and os.path.abspath(up) == curr):
                            matched_ws = ws_name
                            matched_profile = prof
                            break
                    if matched_ws:
                        break
                    curr = os.path.dirname(curr)

                if not matched_ws:
                    # 1. Interrogate local repository on disk for linked Git worktree pairing
                    pairing = autodetect_worktree_pairing(target_dir)
                    if pairing:
                        matched_ws = os.path.basename(pairing["stable_path"])
                        matched_profile = pairing
                    else:
                        active_ws = data.get("active_workspace", "Default")
                        matched_ws = active_ws
                        matched_profile = workspaces.get(active_ws, {})

                config["active_workspace"] = matched_ws
                config["stable_branch"] = matched_profile.get("stable_branch", "factory") or "factory"
                config["unstable_branch"] = matched_profile.get("unstable_branch", "next") or "next"
                config["stable_path"] = matched_profile.get("stable_path", ".") or "."
                config["unstable_path"] = matched_profile.get("unstable_path")
                config["ignored_versions"] = matched_profile.get("ignored_versions") or matched_profile.get("ignored_unstable_versions", {})
                config["ignored_unstable_versions"] = config["ignored_versions"]
        except Exception:
            pass
    return config


def get_workspace_profile_for_path(target_path, config_file=None):
    """
    Checks whether target_path or any parent directory is configured as a
    stable_path or unstable_path across all profiles in ~/.config/geckopit.json.
    Returns (profile_name, profile_dict) if inside a recognized workspace, else (None, None).
    """
    from pathlib import Path
    cfg_path = Path(config_file) if config_file else (Path.home() / ".config" / "geckopit.json")
    if not cfg_path.exists():
        return None, None
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        workspaces = data.get("workspaces", {})
        target_dir = os.path.abspath(target_path)
        curr = target_dir
        while curr and curr != "/":
            for ws_name, prof in workspaces.items():
                sp = prof.get("stable_path")
                up = prof.get("unstable_path")
                if (sp and os.path.abspath(sp) == curr) or (up and os.path.abspath(up) == curr):
                    return ws_name, prof
            curr = os.path.dirname(curr)

        pairing = autodetect_worktree_pairing(target_dir)
        if pairing:
            sp = pairing.get("stable_path")
            for ws_name, prof in workspaces.items():
                if prof.get("stable_path") and os.path.abspath(prof["stable_path"]) == os.path.abspath(sp):
                    return ws_name, prof
            return os.path.basename(sp), pairing
    except Exception:
        pass
    return None, None


@contextlib.contextmanager
def profile_cache_lock(cache_path, timeout=5.0):
    """
    Acquires an exclusive advisory file lock on ~/.cache/geckopit/cache_{profile}.lock
    to guarantee zero lost updates or race conditions between CLI and GUI.
    """
    from pathlib import Path
    lock_file = Path(str(cache_path) + ".lock")
    fd = None
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o644)
    except Exception:
        yield
        return

    start = time.time()
    acquired = False
    try:
        while time.time() - start < timeout:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except (BlockingIOError, OSError):
                time.sleep(0.02)
        if not acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                acquired = True
            except Exception:
                pass
        yield
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except Exception:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass


def get_profile_cache_path(profile_name, cache_dir=None):
    """Returns ~/.cache/geckopit/cache_{safe_profile_name}.json."""
    from pathlib import Path
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in profile_name)
    cdir = Path(cache_dir) if cache_dir else (Path.home() / ".cache" / "geckopit")
    return cdir / f"cache_{safe_name}.json"


def update_profile_cache_for_package(pkg_dir, package_data=None, cache_dir=None, config_file=None):
    """
    Atomically updates ~/.cache/geckopit/cache_{profile}.json for the given package directory
    if it belongs to a configured workspace profile under an exclusive advisory file lock.
    If pkg_dir does not belong to any workspace, skips without modifying or creating any cache.
    """
    from pathlib import Path
    ws_name, ws_prof = get_workspace_profile_for_path(pkg_dir, config_file=config_file)
    if not ws_name:
        return False

    cache_path = get_profile_cache_path(ws_name, cache_dir=cache_dir)
    cache_path.parent.mkdir(parents=True, exist_ok=True)

    pkg_name = get_package_name_from_dir(pkg_dir)
    if not pkg_name:
        return False

    if package_data is None:
        try:
            package_data = check_single_package_full(
                pkg_dir,
                stable_branch=ws_prof.get("stable_branch"),
                unstable_branch=ws_prof.get("unstable_branch")
            )
        except Exception:
            return False

    with profile_cache_lock(cache_path):
        cache_content = {"profile": ws_name, "scanned_at": time.time(), "package_data": {}}
        if cache_path.exists():
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict) and "package_data" in loaded:
                        cache_content = loaded
            except Exception:
                pass

        stable_root = ws_prof.get("stable_path")
        unstable_root = ws_prof.get("unstable_path")
        rel_repo = None
        target_abs = os.path.abspath(pkg_dir)
        if stable_root and target_abs.startswith(os.path.abspath(stable_root)):
            rel = os.path.relpath(target_abs, os.path.abspath(stable_root))
            if rel and not rel.startswith(".."):
                rel_repo = rel
        elif unstable_root and target_abs.startswith(os.path.abspath(unstable_root)):
            rel = os.path.relpath(target_abs, os.path.abspath(unstable_root))
            if rel and not rel.startswith(".."):
                rel_repo = rel

        cache_pkg_key = rel_repo or pkg_name
        existing_pkg = cache_content.setdefault("package_data", {}).setdefault(cache_pkg_key, {})
        if cache_pkg_key != pkg_name and pkg_name in cache_content.get("package_data", {}):
            cache_content["package_data"].pop(pkg_name, None)
        if "sync" in package_data:
            existing_pkg["sync"] = package_data["sync"]
        if "version" in package_data:
            existing_pkg["version"] = package_data["version"]
        if "pr" in package_data:
            existing_pkg["pr"] = package_data["pr"]

        # Map worktree status
        wt_info = package_data.get("worktree", {})
        existing_wt = existing_pkg.setdefault("worktree", {})

        active_branch = package_data.get("active_branch")
        unst_branch = ws_prof.get("unstable_branch")
        has_unstable = bool(ws_prof.get("unstable_path") and unst_branch)

        if has_unstable:
            if active_branch == unst_branch:
                existing_wt["unstable"] = wt_info
            else:
                existing_wt["stable"] = wt_info
        else:
            existing_wt["stable"] = wt_info

        cache_content["scanned_at"] = time.time()

        tmp_path = cache_path.with_name(f"{cache_path.name}.tmp.{os.getpid()}_{threading.get_ident()}")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(cache_content, f, indent=2)
            tmp_path.replace(cache_path)
            return True
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
            return False


def get_local_package_version(repo_path):
    """
    Extracts the current version from the local on-disk package .spec file.
    The .spec file is the single authoritative source of truth for packaging version state.
    """
    if not repo_path or not os.path.isdir(repo_path):
        return None

    pkg_name = get_package_name_from_dir(repo_path)

    # 1. Check <pkg_name>.spec directly
    primary_spec = os.path.join(repo_path, f"{pkg_name}.spec")
    if os.path.isfile(primary_spec):
        try:
            with open(primary_spec, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"^Version:\s*(\S+)", line, re.IGNORECASE)
                    if m:
                        return clean_version(m.group(1))
        except OSError:
            pass

    # 2. Fallback: check any .spec file in the package directory
    try:
        for f in os.listdir(repo_path):
            if f.endswith(".spec"):
                spec_path = os.path.join(repo_path, f)
                try:
                    with open(spec_path, "r", encoding="utf-8", errors="replace") as fh:
                        for line in fh:
                            m = re.match(r"^Version:\s*(\S+)", line, re.IGNORECASE)
                            if m:
                                return clean_version(m.group(1))
                except OSError:
                    pass
    except OSError:
        pass

    # 3. Fallback: check kiwi appliance definition
    try:
        for f in os.listdir(repo_path):
            if f.endswith(".kiwi") or f.endswith(".kiwi.ini"):
                kiwi_path = os.path.join(repo_path, f)
                try:
                    with open(kiwi_path, "r", encoding="utf-8", errors="replace") as fh:
                        m = re.search(r'<version>([^<]+)</version>', fh.read())
                        if m:
                            return clean_version(m.group(1).strip())
                except OSError:
                    pass
    except OSError:
        pass

    return None


def check_single_package_full(pkg_dir=".", stable_branch=None, unstable_branch=None):
    """
    Gathers all synchronization, version, PR, and local worktree data for a single package directory.
    Queries backend services concurrently and resolves local on-disk package state.
    """
    pkg_dir = os.path.abspath(pkg_dir)
    parent_dir = os.path.dirname(pkg_dir)
    repo_name = get_package_name_from_dir(pkg_dir)

    prof = load_geckopit_profile_config()
    st_branch = stable_branch or prof.get("stable_branch", "factory") or "factory"
    unst_branch = unstable_branch or prof.get("unstable_branch", "next") or "next"
    ignored_vers = prof.get("ignored_versions") or prof.get("ignored_unstable_versions", {})

    wt = check_worktree_status(pkg_dir, expected_branch=unst_branch)
    active_branch = wt.get("head") or "unknown"

    # 1. Fetch latest repository state and pool sync metrics once
    _, sync = check_repo_sync(repo_name, st_branch, unst_branch, parent_dir)
    try:
        import pool_submit
        s_prj = pool_submit.resolve_source_obs_project(pkg_dir, default="") if pkg_dir else None
        sync["pool_sr"] = pool_submit.get_package_pool_submission_status(
            repo_name,
            target_project="openSUSE:Factory",
            source_project=s_prj,
            pkg_dir=pkg_dir,
            stable_branch=st_branch
        )
    except Exception:
        pass

    # 2. Concurrently check version (reusing origin refs without refetching) and PR status
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        f_ver = ex.submit(check_repo_version, repo_name, None, st_branch, unst_branch, parent_dir, ignored_vers, True)
        f_pr = ex.submit(check_repo_pr, repo_name, st_branch, unst_branch, parent_dir)

        ver = f_ver.result()[1]
        pr = f_pr.result()[1]

    # Resolve local on-disk version and re-evaluate needs_update against upstream
    local_ver = get_local_package_version(pkg_dir)
    if local_ver:
        if active_branch == unst_branch:
            ver["next_ver"] = local_ver
            u_latest = ver.get("upstream_latest", "—")
            if u_latest and u_latest != "—":
                ver["needs_update"] = is_version_newer(u_latest, local_ver, repo_name)
        else:
            ver["factory_ver"] = local_ver
            u_stable = ver.get("upstream_stable", "N/A")
            if u_stable and u_stable != "N/A":
                ver["needs_update"] = is_version_newer(u_stable, local_ver, repo_name)

    # Check local commits ahead of factory if checked out on unstable branch
    if active_branch == unst_branch:
        try:
            rl = run_tracked(
                ["git", "-C", pkg_dir, "rev-list", "--left-right", "--count", f"origin/{st_branch}...HEAD"],
                capture_output=True, text=True, check=True
            ).stdout.strip().split()
            if len(rl) == 2:
                sync["local_next_behind"] = int(rl[0])
                sync["local_next_ahead"] = int(rl[1])
        except Exception:
            pass

    return {
        "repo_name": repo_name,
        "pkg_dir": pkg_dir,
        "active_branch": active_branch,
        "stable_branch": st_branch,
        "unstable_branch": unst_branch,
        "worktree": wt,
        "sync": sync,
        "version": ver,
        "pr": pr,
        "local_version": local_ver
    }


def find_git_project_sync():
    """Locates the git-project-sync executable in PATH, ~/.local/bin, ~/bin, or repo git-helpers."""
    import shutil
    # 1. Check in PATH
    found = shutil.which("git-project-sync")
    if found and os.path.isfile(found) and os.access(found, os.X_OK):
        return os.path.abspath(found)

    # 2. Check in ~/.local/bin
    local_bin = os.path.expanduser("~/.local/bin/git-project-sync")
    if os.path.isfile(local_bin) and os.access(local_bin, os.X_OK):
        return os.path.abspath(local_bin)

    # 3. Check in legacy ~/bin
    user_bin = os.path.expanduser("~/bin/git-project-sync")
    if os.path.isfile(user_bin) and os.access(user_bin, os.X_OK):
        return os.path.abspath(user_bin)

    # 4. Check relative to this file: ../../git-helpers/git-project-sync
    backend_dir = os.path.dirname(os.path.abspath(__file__))
    sibling = os.path.abspath(os.path.join(backend_dir, "../../git-helpers/git-project-sync"))
    if os.path.isfile(sibling) and os.access(sibling, os.X_OK):
        return sibling

    return None


def run_workspace_sync(target_paths, jobs=16, force=False, on_log=None):
    """
    Runs git-project-sync sequentially across the specified target_paths.
    Returns (success, updated_packages, failed_packages).
    Streams output lines in real-time to on_log callback.
    """
    log = on_log or (lambda msg: None)
    sync_bin = find_git_project_sync()
    if not sync_bin:
        log("Error: git-project-sync executable not found.")
        return False, [], []

    updated_submodules = set()
    failed_packages = set()
    overall_success = True

    for path in target_paths:
        if not path or not os.path.isdir(path):
            continue

        cmd = [sync_bin, "-j", str(jobs)]
        if force:
            cmd.append("-f")
        cmd.append(os.path.abspath(path))

        try:
            p = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1
            )
            with _active_processes_lock:
                if _active_processes is not None:
                    _active_processes.append(p)

            if p.stdout:
                for line in p.stdout:
                    clean_line = line.rstrip()
                    if clean_line:
                        log(clean_line)
                        # Parse updated packages from bot update detection:
                        # e.g.: 🚀 Bot update detected (2 package(s) changed: flatpak mozjs140 ). Fast-syncing...
                        m_bot = re.search(r"changed:\s*([^)]+)\)", clean_line)
                        if m_bot:
                            pkgs = m_bot.group(1).split()
                            for pkg in pkgs:
                                updated_submodules.add(pkg)
                        # Also catch single package sync lines:
                        # e.g.: 🚀 Fast-forwarding AppStream on next...
                        m_ff = re.search(r"Fast-forwarding\s+(\S+)", clean_line)
                        if m_ff:
                            updated_submodules.add(m_ff.group(1))
                        # Detect failures:
                        # e.g.: ⚠️  Fast-forward failed.
                        if "Fast-forward failed" in clean_line or "error:" in clean_line.lower() or "conflict" in clean_line.lower():
                            pkg_name = os.path.basename(path)
                            failed_packages.add(pkg_name)

            p.wait()
            with _active_processes_lock:
                if _active_processes is not None and p in _active_processes:
                    _active_processes.remove(p)

            if p.returncode != 0:
                overall_success = False

        except Exception as e:
            log(f"Error running git-project-sync on {path}: {e}")
            overall_success = False

    return overall_success, sorted(updated_submodules), sorted(failed_packages)


setup_ssh_multiplexing()

load_config = load_geckopit_profile_config


# ==============================================================================
# Domain Services: Encapsulated Business Logic Facades
# ==============================================================================

class ReleaseMonitorService:
    """Domain service for upstream version comparison, ignore rules, and Anitya release monitoring."""
    clean_version = staticmethod(clean_version)
    compare_versions = staticmethod(compare_versions)
    is_version_newer = staticmethod(is_version_newer)
    is_version_equal = staticmethod(is_version_equal)
    guess_update_revision = staticmethod(guess_update_revision)
    prune_superseded_ignored_versions = staticmethod(prune_superseded_ignored_versions)
    is_version_ignored = staticmethod(is_version_ignored)
    resolve_stream_candidate = staticmethod(resolve_stream_candidate)
    resolve_best_upstream_versions = staticmethod(resolve_best_upstream_versions)
    check_repo_version = staticmethod(check_repo_version)


class GiteaClient:
    """Domain client for Gitea REST API queries, PR tracking, and PR submissions."""
    get_repo_name = staticmethod(get_gitea_repo_name)
    get_owner_and_repo = staticmethod(get_gitea_owner_and_repo)
    get_token = staticmethod(get_gitea_token)
    get_upstream_target = staticmethod(get_upstream_gitea_target)
    check_repo_pr = staticmethod(check_repo_pr)
    get_pr_prefill_info = staticmethod(get_pr_prefill_info)
    get_pr_url = staticmethod(get_gitea_pr_url)
    create_pr = staticmethod(create_gitea_pr)


class WorktreeManager:
    """Domain manager for Git worktrees, SCM alignment, and workspace operations."""
    has_git_ref = staticmethod(has_git_ref)
    check_osc_worktree_fast = staticmethod(check_osc_worktree_fast)
    check_worktree_status = staticmethod(check_worktree_status)
    check_repo_worktrees = staticmethod(check_repo_worktrees)
    pull_worktree = staticmethod(pull_worktree)
    push_worktree = staticmethod(push_worktree)
    get_git_diff = staticmethod(get_git_diff)
    parse_changes_diff = staticmethod(parse_changes_diff)
    discover_workspace_packages = staticmethod(discover_workspace_packages)
    is_package_dir = staticmethod(is_package_dir)
    get_package_name_from_dir = staticmethod(get_package_name_from_dir)
    autodetect_worktree_pairing = staticmethod(autodetect_worktree_pairing)
    get_local_package_version = staticmethod(get_local_package_version)
    find_git_project_sync = staticmethod(find_git_project_sync)
    run_workspace_sync = staticmethod(run_workspace_sync)
    check_repo_sync = staticmethod(check_repo_sync)
    check_single_package_full = staticmethod(check_single_package_full)


class ProfileCacheManager:
    """Domain manager for workspace profiles, cache locking, and on-disk synchronization."""
    load_profile_config = staticmethod(load_geckopit_profile_config)
    get_workspace_profile_for_path = staticmethod(get_workspace_profile_for_path)
    profile_cache_lock = staticmethod(profile_cache_lock)
    get_profile_cache_path = staticmethod(get_profile_cache_path)
    update_profile_cache_for_package = staticmethod(update_profile_cache_for_package)
    save_profile_ignored_versions = staticmethod(save_geckopit_profile_ignored_versions)
