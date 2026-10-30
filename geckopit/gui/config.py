"""Workspace configuration management and local branch detection for Geckopit."""

import os
import json
import time
from pathlib import Path


class WorkspaceConfig:
    def __init__(self):
        self._last_save_time = 0.0
        self.active_workspace = "Default"
        self.max_workers = 16
        self.sidebar_width = 500
        self.workspaces = {
            "Default": {
                "stable_path": "",
                "stable_branch": "factory",
                "unstable_path": "",
                "unstable_branch": "next"
            }
        }
        self.load()

    def load(self):
        path = Path.home() / ".config" / "geckopit.json"
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.data = data
                    self.active_workspace = data.get("active_workspace", "Default")
                    self.max_workers = data.get("max_workers", 16)
                    self.sidebar_width = data.get("sidebar_width", 500)
                    self.workspaces = data.get("workspaces", self.workspaces)
                    self.scratch_dir = data.get("scratch_dir")
                    self.default_target_project = data.get("default_target_project")
            except Exception:
                pass

    def save(self):
        path = getattr(self, "config_path", None) or (Path.home() / ".config" / "geckopit.json")
        if os.environ.get("PYTEST_CURRENT_TEST") and path == (Path.home() / ".config" / "geckopit.json"):
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._last_save_time = time.time()
            out_data = dict(getattr(self, "data", {}) or {})
            out_data.update({
                "active_workspace": self.active_workspace,
                "max_workers": self.max_workers,
                "sidebar_width": self.sidebar_width,
                "workspaces": self.workspaces,
            })
            if getattr(self, "scratch_dir", None):
                out_data["scratch_dir"] = self.scratch_dir
            if getattr(self, "default_target_project", None):
                out_data["default_target_project"] = self.default_target_project
            with open(path, "w", encoding="utf-8") as f:
                json.dump(out_data, f, indent=2)
        except Exception:
            pass

    def get_profile_filters(self, ws_name=None):
        name = ws_name or self.active_workspace
        prof = self.workspaces.get(name, {}) if isinstance(self.workspaces, dict) else {}
        default_filters = {
            "needs_action": True,
            "pool": False,
            "stable": False,
            "unstable": False,
            "forwarding": False,
        }
        filters = prof.get("filters", {})
        if not isinstance(filters, dict):
            return default_filters
        return {
            "needs_action": bool(filters.get("needs_action", True)),
            "pool": bool(filters.get("pool", False)),
            "stable": bool(filters.get("stable", False)),
            "unstable": bool(filters.get("unstable", False)),
            "forwarding": bool(filters.get("forwarding", False)),
        }

    def set_profile_filters(self, filters, ws_name=None):
        name = ws_name or self.active_workspace
        if isinstance(self.workspaces, dict) and name in self.workspaces:
            if not isinstance(self.workspaces[name], dict):
                self.workspaces[name] = {}
            self.workspaces[name]["filters"] = {
                "needs_action": bool(filters.get("needs_action", True)),
                "pool": bool(filters.get("pool", False)),
                "stable": bool(filters.get("stable", False)),
                "unstable": bool(filters.get("unstable", False)),
                "forwarding": bool(filters.get("forwarding", False)),
            }
            self.save()

    def get_active_profile(self):
        return self.workspaces.get(self.active_workspace, {
            "stable_path": "",
            "stable_branch": "factory",
            "unstable_path": "",
            "unstable_branch": "next"
        })

    def autodetect_and_migrate(self):
        active_prof = self.get_active_profile()
        if active_prof.get("stable_path"):
            return

        cwd = os.path.abspath('.')
        parent_dir, current_folder_name = os.path.split(cwd)

        is_gnome_style = False
        stable_guess = ""
        unstable_guess = ""

        if current_folder_name == "GNOME":
            stable_guess = cwd
            unstable_sibling = os.path.join(parent_dir, "GNOME:Next")
            if os.path.exists(unstable_sibling):
                unstable_guess = unstable_sibling
            is_gnome_style = True
        elif current_folder_name == "GNOME:Next":
            unstable_guess = cwd
            stable_sibling = os.path.join(parent_dir, "GNOME")
            if os.path.exists(stable_sibling):
                stable_guess = stable_sibling
            is_gnome_style = True

        if is_gnome_style:
            # Autodetection succeeded! Overwrite generic "Default" so we have a clean GNOME profile
            self.workspaces["GNOME"] = {
                "stable_path": stable_guess,
                "stable_branch": "factory",
                "unstable_path": unstable_guess if unstable_guess else None,
                "unstable_branch": "next" if unstable_guess else None
            }
            if "Default" in self.workspaces:
                del self.workspaces["Default"]
            self.active_workspace = "GNOME"
            self.save()
            return

        has_sub_repos = any(os.path.isdir(d) and os.path.exists(os.path.join(d, '.git')) for d in os.listdir('.'))
        if has_sub_repos:
            # Autodetection succeeded for local sub-repos! Overwrite generic "Default"
            folder_name = current_folder_name
            self.workspaces[folder_name] = {
                "stable_path": cwd,
                "stable_branch": "factory",
                "unstable_path": None,
                "unstable_branch": None
            }
            if "Default" in self.workspaces:
                del self.workspaces["Default"]
            self.active_workspace = folder_name
            self.save()


def detect_git_branch(path):
    """Parses .git/HEAD in pure Python to detect the active git branch name without subprocess overhead."""
    if not path or not os.path.exists(path):
        return None
    try:
        git_dir = os.path.join(path, '.git')
        if os.path.isfile(git_dir):
            with open(git_dir, 'r') as f:
                line = f.read().strip()
            if line.startswith('gitdir:'):
                git_dir = line.split(':', 1)[1].strip()
                if not os.path.isabs(git_dir):
                    git_dir = os.path.abspath(os.path.join(path, git_dir))

        head_path = os.path.join(git_dir, 'HEAD')
        if os.path.exists(head_path):
            with open(head_path, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            if content.startswith('ref:'):
                ref_part = content.split('ref:', 1)[1].strip()
                if ref_part.startswith('refs/heads/'):
                    return ref_part.split('refs/heads/', 1)[1].strip()
                return ref_part.split('/')[-1]
            elif len(content) == 40 and all(c in "0123456789abcdefABCDEF" for c in content):
                # Detached HEAD state: return short 7-character commit SHA-1 hash!
                return content[:7]
    except Exception:
        pass
    return None
