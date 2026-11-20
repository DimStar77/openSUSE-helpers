"""GTK4 / Libadwaita modal dialogs for Geckopit SCM Cockpit."""

import os
import sys
import subprocess
import webbrowser
import re
import json
import shlex
import html
import threading
import time
import copy
from pathlib import Path

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Pango', '1.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gtk, Adw, GLib, GObject, Gdk, Pango, Gio

try:
    gi.require_version('GtkSource', '5')
    from gi.repository import GtkSource
except ValueError:
    try:
        gi.require_version('GtkSource', '4')
        from gi.repository import GtkSource
    except ValueError:
        GtkSource = None

# Import backend helpers
import sync_backend as sb
import pool_submit
import onboarding
import fork_helper
from upgrade import get_upgrade_helper
from .config import WorkspaceConfig, detect_git_branch


def apply_source_view_style_scheme(buffer):
    """Dynamically applies GtkSourceView style schemes based on system dark/light preference."""
    if not GtkSource or not buffer or not hasattr(buffer, "set_style_scheme"):
        return
    style_manager = Adw.StyleManager.get_default()
    is_dark = style_manager.get_dark()
    scheme_id = "oblivion" if is_dark else "classic"

    scheme_manager = GtkSource.StyleSchemeManager.get_default()
    scheme = scheme_manager.get_scheme(scheme_id)
    if scheme:
        buffer.set_style_scheme(scheme)


class SyncCreatePRDialog(Gtk.Window):
    """Modal dialog to prefill, review branch changes, and programmatically create a Gitea PR."""
    def __init__(self, parent, package_name):
        super().__init__(transient_for=parent, modal=True, title=f"Create Pull Request - {package_name}")
        self.set_default_size(840, 680)

        self.package_name = package_name
        self.parent = parent
        self.is_destroyed = False

        self.connect("destroy", self.on_destroy)

        # Main layout
        main_layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        main_layout.set_margin_top(12)
        main_layout.set_margin_bottom(12)
        main_layout.set_margin_start(18)
        main_layout.set_margin_end(18)

        # Header Title
        title_lbl = Gtk.Label(halign=Gtk.Align.START)
        title_lbl.set_markup(f"<span size='large' weight='bold'>Prefill Pull Request for {package_name}</span>")
        main_layout.append(title_lbl)

        # Grid for prefilled branch mapping & PR Title
        grid = Gtk.Grid(column_spacing=18, row_spacing=12)
        grid.set_margin_top(6)
        grid.set_margin_bottom(6)

        # 1. Source Branch (Head)
        src_lbl = Gtk.Label(halign=Gtk.Align.START)
        src_lbl.set_markup("<span weight='bold'>Source Branch (Head):</span>")
        src_val = Gtk.Label(label=self.parent.unstable_b, halign=Gtk.Align.START)
        grid.attach(src_lbl, 0, 0, 1, 1)
        grid.attach(src_val, 1, 0, 1, 1)

        # 2. Target Branch (Base)
        tgt_lbl = Gtk.Label(halign=Gtk.Align.START)
        tgt_lbl.set_markup("<span weight='bold'>Target Branch (Base):</span>")
        tgt_val = Gtk.Label(label=self.parent.stable_b, halign=Gtk.Align.START)
        grid.attach(tgt_lbl, 2, 0, 1, 1)
        grid.attach(tgt_val, 3, 0, 1, 1)

        # 3. PR Title
        title_input_lbl = Gtk.Label(halign=Gtk.Align.START)
        title_input_lbl.set_markup("<span weight='bold'>PR Title:</span>")
        self.default_title = f"Forward {self.parent.unstable_b} to {self.parent.stable_b}: {package_name}"
        self.title_entry = Gtk.Entry()
        self.title_entry.set_hexpand(True)
        self.title_entry.set_text(self.default_title)
        grid.attach(title_input_lbl, 0, 1, 1, 1)
        grid.attach(self.title_entry, 1, 1, 3, 1)

        # 4. PR Description
        desc_input_lbl = Gtk.Label(halign=Gtk.Align.START)
        desc_input_lbl.set_markup("<span weight='bold'>Description:</span>")

        self.default_desc = f"Automated {self.parent.unstable_b}-to-{self.parent.stable_b} branch forwarding for {package_name} via Geckopit."
        self.desc_buffer = Gtk.TextBuffer()
        self.desc_buffer.set_text(self.default_desc)
        self.desc_view = Gtk.TextView(buffer=self.desc_buffer)
        self.desc_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)

        desc_scroll = Gtk.ScrolledWindow()
        desc_scroll.set_child(self.desc_view)
        desc_scroll.set_size_request(-1, 140)
        grid.attach(desc_input_lbl, 0, 2, 1, 1)
        grid.attach(desc_scroll, 1, 2, 3, 1)

        main_layout.append(grid)

        # Diff View Label
        diff_lbl = Gtk.Label(halign=Gtk.Align.START)
        diff_lbl.set_markup("<span size='medium' weight='bold'>Review Branch Changes (Diff):</span>")
        main_layout.append(diff_lbl)

        # Diff View Scrolled Window
        diff_scroll = Gtk.ScrolledWindow()
        diff_scroll.set_hexpand(True)
        diff_scroll.set_vexpand(True)

        if GtkSource:
            lang_manager = GtkSource.LanguageManager.get_default()
            lang = lang_manager.get_language('diff')
            self.diff_buffer = GtkSource.Buffer()
            self.diff_buffer.set_language(lang)
            self.diff_buffer.set_highlight_syntax(True)
            self.diff_view = GtkSource.View(buffer=self.diff_buffer)
            self.diff_view.set_show_line_numbers(True)
            self.diff_view.set_highlight_current_line(True)
        else:
            self.diff_buffer = Gtk.TextBuffer()
            self.diff_view = Gtk.TextView(buffer=self.diff_buffer)

        self.diff_view.set_monospace(True)
        self.diff_view.set_editable(False)
        diff_scroll.set_child(self.diff_view)
        main_layout.append(diff_scroll)

        # Synchronize GtkSourceView theme with system dark/light mode preference!
        style_manager = Adw.StyleManager.get_default()
        style_manager.connect("notify::dark", lambda sm, pspec: apply_source_view_style_scheme(self.diff_buffer))
        apply_source_view_style_scheme(self.diff_buffer)

        # Footer Button Action Bar
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        footer.set_halign(Gtk.Align.END)

        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda btn: self.destroy())
        footer.append(cancel_btn)

        self.create_btn = Gtk.Button(label="Create Pull Request")
        self.create_btn.add_css_class("suggested-action")
        self.create_btn.connect("clicked", self.on_create_pr_clicked)
        footer.append(self.create_btn)

        main_layout.append(footer)
        self.set_child(main_layout)

        # Start loading diff asynchronously on a priority thread to bypass the background executor queue!
        self.diff_buffer.set_text("Connecting to pool & loading differences...")
        threading.Thread(target=self.load_diff_data, daemon=True).start()

    def on_destroy(self, widget):
        self.is_destroyed = True

    def load_diff_data(self):
        diff_text = sb.get_git_diff(self.package_name, stable_branch=self.parent.stable_b, unstable_branch=self.parent.unstable_b, workspace_path=self.parent.stable_p)
        prefill_title, prefill_desc = sb.get_pr_prefill_info(self.package_name, stable_branch=self.parent.stable_b, unstable_branch=self.parent.unstable_b, workspace_path=self.parent.stable_p)
        GLib.idle_add(self.update_diff_and_prefill, diff_text, prefill_title, prefill_desc)

    def update_diff_text(self, text):
        if not self.is_destroyed:
            self.diff_buffer.set_text(text)

    def update_diff_and_prefill(self, diff_text, prefill_title, prefill_desc):
        if not self.is_destroyed:
            self.diff_buffer.set_text(diff_text)
            current_title = self.title_entry.get_text().strip()
            if not current_title or current_title == self.default_title:
                if prefill_title:
                    self.title_entry.set_text(prefill_title)

            start_iter = self.desc_buffer.get_start_iter()
            end_iter = self.desc_buffer.get_end_iter()
            current_desc = self.desc_buffer.get_text(start_iter, end_iter, True).strip()
            if not current_desc or current_desc == self.default_desc:
                if prefill_desc:
                    self.desc_buffer.set_text(prefill_desc)

    def on_create_pr_clicked(self, btn):
        title = self.title_entry.get_text().strip()

        start_iter = self.desc_buffer.get_start_iter()
        end_iter = self.desc_buffer.get_end_iter()
        description = self.desc_buffer.get_text(start_iter, end_iter, True).strip()

        if not title:
            toast = Adw.Toast.new("Pull Request title cannot be empty.")
            self.parent.toast_overlay.add_toast(toast)
            return

        self.create_btn.set_sensitive(False)
        self.create_btn.set_label("Creating PR...")
        self.title_entry.set_sensitive(False)
        self.desc_view.set_sensitive(False)

        # Final pre-submit double-check to prevent race conditions (run on priority thread to bypass background queue)
        threading.Thread(target=self.run_bg_pre_submit_check, args=(title, description), daemon=True).start()

    def run_bg_pre_submit_check(self, title, description):
        _, pr_data = sb.check_repo_pr(self.package_name, stable_branch=self.parent.stable_b, unstable_branch=self.parent.unstable_b, workspace_path=self.parent.stable_p)
        GLib.idle_add(self.on_pre_submit_check_result, pr_data, title, description)

    def on_pre_submit_check_result(self, pr_data, title, description):
        if self.is_destroyed:
            return

        has_forward = pr_data.get("has_forward_pr") if "has_forward_pr" in pr_data else pr_data.get("has_pr")
        if has_forward:
            # A forward PR was created in the meantime by someone else!
            toast = Adw.Toast.new("A forward Pull Request has just been created by someone else!")
            forward_pr = next((p for p in pr_data.get("prs", []) if p.get("is_forward")), None)
            pr_url = forward_pr.get("url") if forward_pr else pr_data.get("url")
            if pr_url:
                toast.set_button_label("Open PR")
                toast.connect("button-clicked", lambda t, u: webbrowser.open(u), pr_url)
            self.parent.toast_overlay.add_toast(toast)
            self.destroy()
            self.parent.refresh_single_package_priority(self.package_name)
        else:
            # No existing forward PR, proceed to submit (run on priority thread to bypass background queue)
            threading.Thread(target=self.run_bg_create_pr, args=(title, description), daemon=True).start()

    def run_bg_create_pr(self, title, description):
        success, res_msg = sb.create_gitea_pr(self.package_name, title, description, stable_branch=self.parent.stable_b, unstable_branch=self.parent.unstable_b, workspace_path=self.parent.stable_p)
        GLib.idle_add(self.on_pr_created_result, success, res_msg)

    def on_pr_created_result(self, success, res_msg):
        if self.is_destroyed:
            return

        if success:
            toast = Adw.Toast.new("Pull Request created successfully!")

            # Clean ANSI escape sequences and OSC 8 hyperlinks to prevent duplicate/invalid URLs
            clean_msg = res_msg
            # 1. Clean OSC 8 hyperlink wrapper: OSC starts with ESC ], contains no ESC or BEL, ends with BEL or ESC \
            clean_msg = re.sub(r'\x1b\][0-9]*;[^\x07\x1b]*(?:\x07|\x1b\\)', '', clean_msg)
            # 2. Clean CSI color sequences (e.g. \x1b[32m)
            clean_msg = re.sub(r'\x1b\[[0-9;?]*[a-zA-Z]', '', clean_msg)
            # 3. Clean any other control characters except standard whitespace
            clean_msg = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]', '', clean_msg)

            url_match = re.search(r'https?://[^\s]+', clean_msg)
            if url_match:
                pr_url = url_match.group(0)
                toast.set_button_label("Open PR")
                toast.connect("button-clicked", lambda t, u: webbrowser.open(u), pr_url)

            self.parent.toast_overlay.add_toast(toast)
            self.destroy()
            self.parent.refresh_single_package_priority(self.package_name)
        else:
            self.create_btn.set_sensitive(True)
            self.create_btn.set_label("Create Pull Request")
            self.title_entry.set_sensitive(True)
            self.desc_view.set_sensitive(True)

            toast = Adw.Toast.new(f"Failed to create PR: {res_msg}")
            self.parent.toast_overlay.add_toast(toast)


class SyncDiffDialog(Gtk.Window):
    """Modal dialog displaying syntax-highlighted git diffs for a selected sync state."""
    def __init__(self, parent, package_name, data):
        super().__init__(transient_for=parent, modal=True, title=f"Sync Diff - {package_name}")
        self.set_default_size(840, 600)

        self.package_name = package_name
        self.data = data
        self.parent = parent
        self.is_destroyed = False

        self.connect("destroy", self.on_destroy)

        # Main layout
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        # Title/Description header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        header.set_margin_start(18)
        header.set_margin_end(18)
        header.set_margin_top(12)
        header.set_margin_bottom(12)

        self.title_label = Gtk.Label(halign=Gtk.Align.START)
        self.title_label.set_hexpand(True)
        self.title_label.set_markup("<span size='large' weight='bold'>Loading repository diff...</span>")
        header.append(self.title_label)

        # Copy button
        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.set_tooltip_text("Copy Diff to Clipboard")
        copy_btn.connect("clicked", self.on_copy_diff_clicked)
        header.append(copy_btn)

        # Close button
        close_btn = Gtk.Button(label="Close")
        close_btn.connect("clicked", lambda btn: self.destroy())
        header.append(close_btn)

        box.append(header)

        # Text ScrolledWindow
        scroll = Gtk.ScrolledWindow()
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)

        if GtkSource:
            lang_manager = GtkSource.LanguageManager.get_default()
            self.lang = lang_manager.get_language('diff')
            self.buffer = GtkSource.Buffer()
            self.buffer.set_language(self.lang)
            self.buffer.set_highlight_syntax(True)
            self.view = GtkSource.View(buffer=self.buffer)
            self.view.set_show_line_numbers(True)
            self.view.set_highlight_current_line(True)
            self.view.set_editable(False)
        else:
            self.buffer = Gtk.TextBuffer()
            self.view = Gtk.TextView(buffer=self.buffer)
            self.view.set_editable(False)

        self.view.set_monospace(True)
        scroll.set_child(self.view)
        box.append(scroll)

        # Synchronize GtkSourceView theme with system dark/light mode preference!
        style_manager = Adw.StyleManager.get_default()
        style_manager.connect("notify::dark", lambda sm, pspec: apply_source_view_style_scheme(self.buffer))
        apply_source_view_style_scheme(self.buffer)

        self.set_child(box)

        # Load diff text asynchronously on a priority thread to bypass the background queue!
        threading.Thread(target=self.load_diff_data, daemon=True).start()

    def on_copy_diff_clicked(self, btn):
        start_iter = self.buffer.get_start_iter()
        end_iter = self.buffer.get_end_iter()
        text = self.buffer.get_text(start_iter, end_iter, True).strip()
        if text and not text.startswith("Loading"):
            self.get_clipboard().set(text)
            toast = Adw.Toast.new("Diff copied to clipboard!")
            if hasattr(self.parent, "toast_overlay"):
                self.parent.toast_overlay.add_toast(toast)

    def on_destroy(self, widget):
        self.is_destroyed = True

    def load_diff_data(self):
        """Asynchronously retrieves local git diff based on sync states."""
        repo_path = os.path.join('.', self.package_name)
        if not os.path.exists(repo_path):
            if not self.is_destroyed:
                GLib.idle_add(self.update_ui, "Error", "Package directory not found.")
            return

        pool_status = self.data.get("pool_status", "unknown")
        pool_behind = self.data.get("pool_behind", 0)
        pool_ahead = self.data.get("pool_ahead", 0)
        next_behind = self.data.get("next_behind", 0)

        comparison_desc = "Repository Sync Details"
        diff_text = ""

        try:
            if pool_behind > 0:
                c_s = 's' if pool_behind != 1 else ''
                comparison_desc = f"Pool (Upstream) vs local Factory  [Behind by {pool_behind} commit{c_s}]"
                gitea_name = sb.get_gitea_repo_name(repo_path, self.package_name)
                pool_url = f"https://src.opensuse.org/pool/{gitea_name}.git"
                sb.run_tracked(
                    ['git', '-C', repo_path, 'fetch', '--quiet', pool_url, '+refs/heads/factory:refs/pool/factory'],
                    check=True, capture_output=True
                )
                res = sb.run_tracked(
                    ['git', '-C', repo_path, 'diff', 'origin/factory...refs/pool/factory'],
                    check=True, capture_output=True, text=True
                )
                diff_text = res.stdout
                if not diff_text.strip():
                    diff_text = "No differences in spec files or sources detected."
            elif pool_ahead > 0:
                c_s = 's' if pool_ahead != 1 else ''
                comparison_desc = f"local Factory vs Pool (Upstream)  [Ahead by {pool_ahead} commit{c_s}]"
                gitea_name = sb.get_gitea_repo_name(repo_path, self.package_name)
                pool_url = f"https://src.opensuse.org/pool/{gitea_name}.git"
                sb.run_tracked(
                    ['git', '-C', repo_path, 'fetch', '--quiet', pool_url, '+refs/heads/factory:refs/pool/factory'],
                    check=True, capture_output=True
                )
                res = sb.run_tracked(
                    ['git', '-C', repo_path, 'diff', 'refs/pool/factory...origin/factory'],
                    check=True, capture_output=True, text=True
                )
                diff_text = res.stdout
                if not diff_text.strip():
                    diff_text = "No differences in spec files or sources detected."
            elif next_behind > 0:
                c_s = 's' if next_behind != 1 else ''
                comparison_desc = f"local Next vs local Factory  [Next behind by {next_behind} commit{c_s}]"
                res = sb.run_tracked(
                    ['git', '-C', repo_path, 'diff', 'origin/next...origin/factory'],
                    check=True, capture_output=True, text=True
                )
                diff_text = res.stdout
                if not diff_text.strip():
                    diff_text = "No differences in spec files or sources detected."
            else:
                comparison_desc = "Repository Sync Details"
                diff_text = "Package is fully in sync between Pool, Factory, and Next."
        except Exception as e:
            diff_text = f"Error performing git diff: {str(e)}"

        if not self.is_destroyed:
            GLib.idle_add(self.update_ui, comparison_desc, diff_text)

    def update_ui(self, desc, text):
        if not self.is_destroyed:
            self.title_label.set_markup(f"<span size='large' weight='bold'>{desc}</span>")
            self.buffer.set_text(text)



class EnvironmentSetupDialog(Adw.PreferencesDialog):
    def __init__(self, parent_window):
        super().__init__(title="Packaging Environment Setup")
        self.set_content_width(640)
        self.set_content_height(720)
        self.parent_window = parent_window

        import onboarding
        self.onboarding = onboarding
        self.readiness = self.onboarding.check_all_readiness(test_ssh=False)

        page = Adw.PreferencesPage()
        self.add(page)

        # 1. Git Identity Group
        grp_git = Adw.PreferencesGroup(title="Git Identity", description="Your name and email used in packaging commits")
        page.add(grp_git)

        git_st = self.readiness["git"]
        self.row_git_name = Adw.EntryRow(title="Full Name")
        if git_st.get("name"):
            self.row_git_name.set_text(git_st["name"])
        self.row_git_email = Adw.EntryRow(title="Packaging Email")
        if git_st.get("email"):
            self.row_git_email.set_text(git_st["email"])

        row_git_save = Adw.ActionRow(title="Save Identity")
        btn_git_save = Gtk.Button(label="Save")
        btn_git_save.add_css_class("suggested-action")
        btn_git_save.connect("clicked", self.on_save_git_identity)
        row_git_save.add_suffix(btn_git_save)

        grp_git.add(self.row_git_name)
        grp_git.add(self.row_git_email)
        grp_git.add(row_git_save)

        # 2. SSH Authentication Group
        grp_ssh = Adw.PreferencesGroup(title="SSH Authentication", description=f"Connection to {self.onboarding.GITEA_SSH_USER}@{self.onboarding.GITEA_SSH_HOST}")
        page.add(grp_ssh)

        ssh_st = self.readiness["ssh"]
        self.row_ssh_status = Adw.ActionRow(title="Status")
        if ssh_st.get("has_keys"):
            self.row_ssh_status.set_subtitle(f"🔍 Testing connection to {self.onboarding.GITEA_SSH_HOST}...")
        else:
            self.row_ssh_status.set_subtitle("❌ No SSH keys found")
        grp_ssh.add(self.row_ssh_status)

        self.row_ssh_key = Adw.ComboRow(title="SSH Public Key")
        self.btn_gen_key = Gtk.Button(label="Generate ed25519")
        self.btn_gen_key.add_css_class("suggested-action")
        self.btn_gen_key.connect("clicked", self.on_generate_ssh_key)

        self.btn_copy_key = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        self.btn_copy_key.set_tooltip_text("Copy Selected Public Key to Clipboard")
        self.btn_copy_key.connect("clicked", self.on_copy_public_key)

        self.row_ssh_key.add_suffix(self.btn_gen_key)
        self.row_ssh_key.add_suffix(self.btn_copy_key)
        self.update_ssh_key_row(ssh_st)
        grp_ssh.add(self.row_ssh_key)

        row_ssh_actions = Adw.ActionRow(title="Gitea Account Setup")
        btn_open_keys = Gtk.Button(label="Add Key on Web")
        btn_open_keys.connect("clicked", lambda b: self.open_uri(f"{self.onboarding.GITEA_WEB_URL}/user/settings/keys"))
        btn_test_ssh = Gtk.Button(label="Test Connection")
        btn_test_ssh.connect("clicked", self.on_test_ssh_connection)
        row_ssh_actions.add_suffix(btn_open_keys)
        row_ssh_actions.add_suffix(btn_test_ssh)
        grp_ssh.add(row_ssh_actions)

        # 3. Open Build Service (OBS) Group
        grp_obs = Adw.PreferencesGroup(title="Open Build Service", description="Credentials stored in ~/.config/osc/oscrc")
        page.add(grp_obs)

        obs_st = self.readiness["obs"]
        self.row_obs_status = Adw.ActionRow(title="Status")
        self.update_obs_status_row(obs_st)
        grp_obs.add(self.row_obs_status)

        self.exp_obs = Adw.ExpanderRow(title="Change Credentials" if obs_st["configured"] else "Configure Credentials")
        self.exp_obs.set_enable_expansion(True)
        self.exp_obs.set_expanded(not obs_st["configured"])

        self.row_obs_user = Adw.EntryRow(title="openSUSE Username")
        if obs_st.get("user"):
            self.row_obs_user.set_text(obs_st["user"])
        self.row_obs_pass = Adw.PasswordEntryRow(title="OBS Password / Token")

        row_obs_save = Adw.ActionRow(title="Save to ~/.config/osc/oscrc")
        btn_obs_save = Gtk.Button(label="Save")
        btn_obs_save.add_css_class("suggested-action")
        btn_obs_save.connect("clicked", self.on_save_obs_credentials)
        row_obs_save.add_suffix(btn_obs_save)

        self.exp_obs.add_row(self.row_obs_user)
        self.exp_obs.add_row(self.row_obs_pass)
        self.exp_obs.add_row(row_obs_save)
        grp_obs.add(self.exp_obs)

        # 4. Gitea API (tea) Group
        grp_tea = Adw.PreferencesGroup(title="Gitea API Token (tea)", description="API token stored in ~/.config/tea/config.yml")
        page.add(grp_tea)

        tea_st = self.readiness["tea"]
        self.row_tea_status = Adw.ActionRow(title="Status")
        self.update_tea_status_row(tea_st)
        grp_tea.add(self.row_tea_status)

        self.exp_tea = Adw.ExpanderRow(title="Change API Token" if tea_st["configured"] else "Configure API Token")
        self.exp_tea.set_enable_expansion(True)
        self.exp_tea.set_expanded(not tea_st["configured"])

        self.row_tea_token = Adw.PasswordEntryRow(title="Gitea API Token")
        row_tea_actions = Adw.ActionRow(title="Gitea Token Setup")
        btn_open_tea = Gtk.Button(label="Generate Token on Web")
        btn_open_tea.connect("clicked", lambda b: self.open_uri(f"{self.onboarding.GITEA_WEB_URL}/user/settings/applications"))
        btn_save_tea = Gtk.Button(label="Save Token")
        btn_save_tea.add_css_class("suggested-action")
        btn_save_tea.connect("clicked", self.on_save_gitea_token)
        row_tea_actions.add_suffix(btn_open_tea)
        row_tea_actions.add_suffix(btn_save_tea)

        self.exp_tea.add_row(self.row_tea_token)
        self.exp_tea.add_row(row_tea_actions)
        grp_tea.add(self.exp_tea)

        # 5. openSUSE Git Merge Drivers Group
        grp_drivers = Adw.PreferencesGroup(
            title="openSUSE Git Merge Drivers",
            description="Automated 3-way conflict resolution for .changes, .spec, and _service files"
        )
        page.add(grp_drivers)

        drivers_st = self.readiness.get("drivers", {})
        self.row_drivers_status = Adw.ActionRow(title="Status")
        self.btn_drivers_config = Gtk.Button(label="Configure Drivers" if not drivers_st.get("configured") else "Reconfigure")
        if not drivers_st.get("configured"):
            self.btn_drivers_config.add_css_class("suggested-action")
        self.btn_drivers_config.connect("clicked", self.on_configure_git_merge_drivers)
        self.row_drivers_status.add_suffix(self.btn_drivers_config)
        self.update_drivers_status_row(drivers_st)
        grp_drivers.add(self.row_drivers_status)

        # Asynchronously verify SSH connection in background without blocking dialog presentation
        if ssh_st.get("has_keys"):
            self.start_async_ssh_test()

    def open_uri(self, uri: str):
        if hasattr(Gtk, "UriLauncher"):
            try:
                launcher = Gtk.UriLauncher.new(uri)
                launcher.launch(self.parent_window, None, None, None)
                return
            except Exception:
                pass
        try:
            import webbrowser
            webbrowser.open(uri)
        except Exception:
            pass

    def start_async_ssh_test(self):
        def worker():
            ssh_st = self.onboarding.check_ssh_readiness(test_connection=True)
            def update():
                self.update_ssh_status_row(ssh_st)
            GLib.idle_add(update)
        import threading
        threading.Thread(target=worker, daemon=True).start()

    def update_ssh_status_row(self, ssh_st):
        if ssh_st["authenticated"]:
            user_lbl = f" as '{ssh_st['username']}'" if ssh_st['username'] else ""
            self.row_ssh_status.set_subtitle(f"✅ Connected to {self.onboarding.GITEA_SSH_HOST}{user_lbl}")
        elif ssh_st["has_keys"]:
            self.row_ssh_status.set_subtitle(f"⚠️ Keys present, but not authenticated on {self.onboarding.GITEA_SSH_HOST}")
        else:
            self.row_ssh_status.set_subtitle("❌ No SSH keys found")

    def update_ssh_key_row(self, ssh_st):
        keys = ssh_st.get("keys", [])
        if keys:
            # Sort keys prioritizing modern secure algorithms: ed25519 > ecdsa > rsa > others
            def key_priority(k):
                kl = k.lower()
                if "ed25519" in kl: return 0
                if "ecdsa" in kl: return 1
                if "rsa" in kl: return 2
                return 3
            sorted_keys = sorted(keys, key=lambda k: (key_priority(k), k))
            model = Gtk.StringList.new(sorted_keys)
            self.row_ssh_key.set_model(model)
            self.row_ssh_key.set_selected(0)
            self.row_ssh_key.set_subtitle("Select which public key to copy for src.opensuse.org")
            self.btn_gen_key.set_visible(False)
            self.btn_copy_key.set_visible(True)
        else:
            self.row_ssh_key.set_model(None)
            self.row_ssh_key.set_subtitle("No SSH keys found in ~/.ssh/")
            self.btn_gen_key.set_visible(True)
            self.btn_copy_key.set_visible(False)

    def update_drivers_status_row(self, drivers_st):
        if drivers_st.get("configured"):
            self.row_drivers_status.set_subtitle("✅ Configured (.changes, .spec, keep-ours in ~/.gitconfig)")
            self.btn_drivers_config.set_label("Reconfigure")
            self.btn_drivers_config.remove_css_class("suggested-action")
        else:
            self.row_drivers_status.set_subtitle("⚠️ Not configured (~/.gitconfig or ~/.config/git/attributes missing)")
            self.btn_drivers_config.set_label("Configure Drivers")
            self.btn_drivers_config.add_css_class("suggested-action")

    def on_configure_git_merge_drivers(self, btn):
        ok, msg = self.onboarding.configure_git_merge_drivers()
        if ok:
            drivers_st = self.onboarding.check_git_merge_drivers()
            self.update_drivers_status_row(drivers_st)
            if hasattr(self.parent_window, "toast_overlay"):
                self.parent_window.toast_overlay.add_toast(Adw.Toast.new("✅ Configured Git merge drivers"))
        else:
            if hasattr(self.parent_window, "toast_overlay"):
                self.parent_window.toast_overlay.add_toast(Adw.Toast.new(f"❌ {msg}"))

    def on_save_git_identity(self, btn):
        name = self.row_git_name.get_text().strip()
        email = self.row_git_email.get_text().strip()
        ok, msg = self.onboarding.configure_git_identity(name, email)
        if ok and hasattr(self.parent_window, "toast_overlay"):
            self.parent_window.toast_overlay.add_toast(Adw.Toast.new(f"✅ {msg}"))

    def on_generate_ssh_key(self, btn):
        email = self.row_git_email.get_text().strip() or None
        ok, pubkey, msg = self.onboarding.generate_ssh_key(comment=email)
        if ok:
            ssh_st = self.onboarding.check_ssh_readiness(test_connection=False)
            self.update_ssh_key_row(ssh_st)
            if hasattr(self.parent_window, "toast_overlay"):
                self.parent_window.toast_overlay.add_toast(Adw.Toast.new("✅ Generated ~/.ssh/id_ed25519"))

    def on_copy_public_key(self, btn):
        ssh_dir = os.path.expanduser("~/.ssh")
        selected_item = self.row_ssh_key.get_selected_item()
        key_name = selected_item.get_string() if selected_item else None
        if key_name:
            key_path = os.path.join(ssh_dir, key_name)
            if os.path.isfile(key_path):
                with open(key_path, "r", encoding="utf-8") as f:
                    content = f.read().strip()
                self.get_clipboard().set(content)
                if hasattr(self.parent_window, "toast_overlay"):
                    self.parent_window.toast_overlay.add_toast(Adw.Toast.new(f"📋 Copied {key_name} to clipboard"))

    def on_test_ssh_connection(self, btn):
        btn.set_sensitive(False)
        self.row_ssh_status.set_subtitle(f"🔍 Testing connection to {self.onboarding.GITEA_SSH_HOST}...")
        def run_test():
            ssh_st = self.onboarding.check_ssh_readiness(test_connection=True)
            def update_ui():
                self.update_ssh_status_row(ssh_st)
                btn.set_sensitive(True)
                if ssh_st["authenticated"] and hasattr(self.parent_window, "toast_overlay"):
                    self.parent_window.toast_overlay.add_toast(Adw.Toast.new(f"✅ SSH authenticated as '{ssh_st['username']}'"))
            from gi.repository import GLib
            GLib.idle_add(update_ui)
        import threading
        threading.Thread(target=run_test, daemon=True).start()

    def update_obs_status_row(self, obs_st):
        if obs_st["configured"]:
            self.row_obs_status.set_subtitle(f"✅ Configured as '{obs_st['user']}' ({obs_st['apiurl']})")
        else:
            self.row_obs_status.set_subtitle("❌ Missing credentials in ~/.config/osc/oscrc")

    def update_tea_status_row(self, tea_st):
        if tea_st["configured"]:
            user_lbl = f" as '{tea_st['user']}'" if tea_st.get("user") else ""
            self.row_tea_status.set_subtitle(f"✅ Configured for {tea_st.get('url') or 'https://src.opensuse.org'}{user_lbl}")
        else:
            self.row_tea_status.set_subtitle("❌ Not configured in ~/.config/tea/config.yml")

    def on_save_obs_credentials(self, btn):
        user = self.row_obs_user.get_text().strip()
        pwd = self.row_obs_pass.get_text().strip()
        if user and pwd:
            ok, msg = self.onboarding.configure_osc_credentials(user, pwd)
            if ok:
                obs_st = self.onboarding.check_obs_credentials()
                self.update_obs_status_row(obs_st)
                self.row_obs_pass.set_text("")
                self.exp_obs.set_title("Change Credentials")
                self.exp_obs.set_expanded(False)
                if hasattr(self.parent_window, "toast_overlay"):
                    self.parent_window.toast_overlay.add_toast(Adw.Toast.new(f"✅ Saved OBS credentials for '{user}'"))

    def on_save_gitea_token(self, btn):
        token = self.row_tea_token.get_text().strip()
        if token:
            ok, msg = self.onboarding.configure_gitea_login(token)
            if ok:
                tea_st = self.onboarding.check_gitea_tea()
                self.update_tea_status_row(tea_st)
                self.row_tea_token.set_text("")
                self.exp_tea.set_title("Change API Token")
                self.exp_tea.set_expanded(False)
                if hasattr(self.parent_window, "toast_overlay"):
                    self.parent_window.toast_overlay.add_toast(Adw.Toast.new("✅ Saved Gitea API configuration"))


class WorkspaceManagerDialog(Gtk.Window):
    def __init__(self, parent_window, config, callback_on_save):
        super().__init__(transient_for=parent_window, modal=True, title="Workspace Manager Settings")
        self.set_default_size(600, 680)
        self.config = config
        self.parent_window = parent_window
        self.callback_on_save = callback_on_save
        self.ws_names = sorted(self.config.workspaces.keys())

        # State tracking for editing existing profile vs creating a new one
        self.is_adding_new = False
        self.editing_ws_name = self.config.active_workspace if self.config.active_workspace in self.ws_names else (self.ws_names[0] if self.ws_names else None)
        self.updating_combo = False

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        main_box.set_margin_start(18)
        main_box.set_margin_end(18)
        main_box.set_margin_top(18)
        main_box.set_margin_bottom(18)

        title_lbl = Gtk.Label(halign=Gtk.Align.START)
        title_lbl.set_markup("<span size='large' weight='bold'>Manage Workspace Profiles</span>")
        main_box.append(title_lbl)

        selector_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lbl_sel = Gtk.Label(label="Selected Profile:", halign=Gtk.Align.START)
        selector_box.append(lbl_sel)

        # DropDown for profiles list
        self.profile_model = Gtk.StringList.new(self.ws_names)
        self.profile_combo = Gtk.DropDown.new(self.profile_model, None)
        if self.config.active_workspace in self.ws_names:
            idx = self.ws_names.index(self.config.active_workspace)
            self.profile_combo.set_selected(idx)
        self.profile_combo.connect("notify::selected", self.on_profile_selection_changed)
        selector_box.append(self.profile_combo)

        add_btn = Gtk.Button(label="➕ Add New")
        add_btn.connect("clicked", self.on_add_profile_clicked)
        selector_box.append(add_btn)

        self.del_btn = Gtk.Button(label="🗑️ Delete")
        self.del_btn.connect("clicked", self.on_delete_profile_clicked)
        selector_box.append(self.del_btn)

        main_box.append(selector_box)
        main_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        self.grid = Gtk.Grid(column_spacing=18, row_spacing=12)
        self.grid.set_margin_top(6)
        self.grid.set_margin_bottom(6)

        lbl_name = Gtk.Label(label="Profile Name:", halign=Gtk.Align.START)
        self.name_entry = Gtk.Entry()
        self.grid.attach(lbl_name, 0, 0, 1, 1)
        self.grid.attach(self.name_entry, 1, 0, 2, 1)

        lbl_stable_path = Gtk.Label(label="Stable Path:", halign=Gtk.Align.START)
        self.stable_path_entry = Gtk.Entry()
        self.stable_path_entry.set_hexpand(True)
        btn_browse_stable = Gtk.Button(label="📁 Browse")
        btn_browse_stable.connect("clicked", self.on_browse_clicked, self.stable_path_entry, True)
        self.grid.attach(lbl_stable_path, 0, 1, 1, 1)
        self.grid.attach(self.stable_path_entry, 1, 1, 1, 1)
        self.grid.attach(btn_browse_stable, 2, 1, 1, 1)

        lbl_stable_br = Gtk.Label(label="Default Branch:", halign=Gtk.Align.START)
        self.stable_br_entry = Gtk.Entry()
        self.stable_br_entry.set_placeholder_text("Auto-detect (factory / master / main)")
        self.grid.attach(lbl_stable_br, 0, 2, 1, 1)
        self.grid.attach(self.stable_br_entry, 1, 2, 2, 1)

        lbl_unstable_path = Gtk.Label(label="Unstable Path (Opt):", halign=Gtk.Align.START)
        self.unstable_path_entry = Gtk.Entry()
        self.unstable_path_entry.set_hexpand(True)
        btn_browse_unstable = Gtk.Button(label="📁 Browse")
        btn_browse_unstable.connect("clicked", self.on_browse_clicked, self.unstable_path_entry, False)
        self.grid.attach(lbl_unstable_path, 0, 3, 1, 1)
        self.grid.attach(self.unstable_path_entry, 1, 3, 1, 1)
        self.grid.attach(btn_browse_unstable, 2, 3, 1, 1)

        lbl_unstable_br = Gtk.Label(label="Unstable Branch:", halign=Gtk.Align.START)
        self.unstable_br_entry = Gtk.Entry()
        self.grid.attach(lbl_unstable_br, 0, 4, 1, 1)
        self.grid.attach(self.unstable_br_entry, 1, 4, 2, 1)

        self.btn_browse_unstable = btn_browse_unstable

        self.is_scratch_check = Gtk.CheckButton(label="Scratchpad Workspace (ad-hoc branched packages)")
        self.is_scratch_check.connect("toggled", self.on_is_scratch_toggled)
        self.grid.attach(self.is_scratch_check, 1, 5, 2, 1)

        lbl_concurrency = Gtk.Label(label="Background Concurrency:", halign=Gtk.Align.START)
        adj = Gtk.Adjustment.new(self.config.max_workers, 4, 20, 2, 4, 0)
        self.concurrency_spin = Gtk.SpinButton(adjustment=adj, numeric=True)
        self.grid.attach(lbl_concurrency, 0, 6, 1, 1)
        self.grid.attach(self.concurrency_spin, 1, 6, 2, 1)

        main_box.append(self.grid)

        # Section: Ignored Versions Preferences Sub-Panel
        ignored_header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ignored_header_box.set_margin_top(8)
        ignored_header_box.set_margin_bottom(4)

        self.ignored_title_lbl = Gtk.Label(halign=Gtk.Align.START)
        self.ignored_title_lbl.set_markup("<span weight='bold'>Ignored Package Versions</span>")
        ignored_header_box.append(self.ignored_title_lbl)

        self.ignored_count_badge = Gtk.Label(label="0")
        self.ignored_count_badge.add_css_class("pill")
        ignored_header_box.append(self.ignored_count_badge)

        main_box.append(ignored_header_box)

        # Scrolled window containing the list of ignored versions
        self.ignored_scroll = Gtk.ScrolledWindow()
        self.ignored_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.ignored_scroll.set_min_content_height(140)
        self.ignored_scroll.set_max_content_height(190)
        self.ignored_scroll.set_vexpand(True)
        self.ignored_scroll.add_css_class("card")

        self.ignored_list_box = Gtk.ListBox()
        self.ignored_list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.ignored_list_box.add_css_class("boxed-list")
        self.ignored_scroll.set_child(self.ignored_list_box)
        main_box.append(self.ignored_scroll)

        # Inline add bar: Package Entry, Version Entry, Add Button
        add_ignore_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        add_ignore_box.set_margin_top(6)
        add_ignore_box.set_margin_bottom(6)

        self.add_ignore_pkg_entry = Gtk.Entry(placeholder_text="Package name (e.g. vala)")
        self.add_ignore_pkg_entry.set_hexpand(True)
        self.add_ignore_ver_entry = Gtk.Entry(placeholder_text="Version (e.g. 0.57.0)")
        self.add_ignore_ver_entry.set_hexpand(True)

        btn_add_ignore = Gtk.Button(label="➕ Add")
        btn_add_ignore.set_tooltip_text("Add version to profile ignore list")
        btn_add_ignore.connect("clicked", self.on_add_ignore_entry_clicked)

        add_ignore_box.append(self.add_ignore_pkg_entry)
        add_ignore_box.append(self.add_ignore_ver_entry)
        add_ignore_box.append(btn_add_ignore)
        main_box.append(add_ignore_box)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        footer.set_halign(Gtk.Align.END)

        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda btn: self.destroy())
        footer.append(cancel_btn)

        save_btn = Gtk.Button(label="💾 Save Profile")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self.on_save_clicked)
        footer.append(save_btn)

        main_box.append(footer)
        self.set_child(main_box)

        self.load_profile_to_fields(self.config.active_workspace)

    def update_ignored_list_ui(self):
        while True:
            row = self.ignored_list_box.get_row_at_index(0)
            if not row:
                break
            self.ignored_list_box.remove(row)

        count = len(self.current_ignored_versions)
        self.ignored_count_badge.set_text(str(count))

        if not self.current_ignored_versions:
            empty_row = Gtk.ListBoxRow()
            empty_lbl = Gtk.Label(label="No versions currently ignored in this profile.", halign=Gtk.Align.CENTER)
            empty_lbl.add_css_class("dim-label")
            empty_lbl.set_margin_top(14)
            empty_lbl.set_margin_bottom(14)
            empty_row.set_child(empty_lbl)
            self.ignored_list_box.append(empty_row)
            return

        for pkg, ver in sorted(self.current_ignored_versions.items()):
            row = Gtk.ListBoxRow()
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_start(12)
            box.set_margin_end(8)
            box.set_margin_top(6)
            box.set_margin_bottom(6)

            pkg_lbl = Gtk.Label(halign=Gtk.Align.START)
            pkg_lbl.set_markup(f"<span weight='bold'>{pkg}</span>")
            box.append(pkg_lbl)

            ver_badge = Gtk.Label(label=ver)
            ver_badge.add_css_class("pill")
            ver_badge.set_markup(f"<span foreground='#e66100' weight='bold'>{ver}</span>")
            box.append(ver_badge)

            spacer = Gtk.Label()
            spacer.set_hexpand(True)
            box.append(spacer)

            del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.add_css_class("circular")
            del_btn.set_tooltip_text(f"Unignore version {ver} for {pkg}")
            del_btn.connect("clicked", lambda b, p=pkg: self.on_remove_ignored_version(p))
            box.append(del_btn)

            row.set_child(box)
            self.ignored_list_box.append(row)

    def on_remove_ignored_version(self, pkg_name):
        if pkg_name in self.current_ignored_versions:
            del self.current_ignored_versions[pkg_name]
            self.update_ignored_list_ui()

    def on_add_ignore_entry_clicked(self, btn):
        pkg = self.add_ignore_pkg_entry.get_text().strip()
        ver = self.add_ignore_ver_entry.get_text().strip()
        if pkg and ver:
            self.current_ignored_versions[pkg] = ver
            self.add_ignore_pkg_entry.set_text("")
            self.add_ignore_ver_entry.set_text("")
            self.update_ignored_list_ui()

    def on_is_scratch_toggled(self, btn=None):
        is_sc = self.is_scratch_check.get_active()
        self.unstable_path_entry.set_sensitive(not is_sc)
        self.unstable_br_entry.set_sensitive(not is_sc)
        if hasattr(self, "btn_browse_unstable"):
            self.btn_browse_unstable.set_sensitive(not is_sc)

    def load_profile_to_fields(self, ws_name):
        prof = self.config.workspaces.get(ws_name, {})
        self.is_adding_new = False
        self.editing_ws_name = ws_name
        self.name_entry.set_text(ws_name)
        self.stable_path_entry.set_text(prof.get("stable_path", "") or "")
        self.stable_br_entry.set_text(prof.get("stable_branch", "factory") or "factory")
        self.unstable_path_entry.set_text(prof.get("unstable_path", "") or "")
        self.unstable_br_entry.set_text(prof.get("unstable_branch", "next") or "next")
        self.is_scratch_check.set_active(bool(prof.get("is_scratch", False)))
        self.on_is_scratch_toggled()
        self.del_btn.set_sensitive(len(self.config.workspaces) > 1)
        self.current_ignored_versions = dict(prof.get("ignored_versions") or prof.get("ignored_unstable_versions", {}))
        self.update_ignored_list_ui()

    def on_profile_selection_changed(self, dropdown, pspec):
        if self.updating_combo:
            return
        active_idx = dropdown.get_selected()
        if 0 <= active_idx < len(self.ws_names):
            ws_name = self.ws_names[active_idx]
            self.is_adding_new = False
            self.editing_ws_name = ws_name

            # If temporary "+ New Profile" item exists in model, cleanly remove it
            if self.profile_model.get_n_items() > len(self.ws_names):
                self.updating_combo = True
                self.profile_model.remove(len(self.ws_names))
                self.profile_combo.set_selected(active_idx)
                self.updating_combo = False

            self.load_profile_to_fields(ws_name)

    def on_browse_clicked(self, btn, entry, is_stable=True):
        dialog = Gtk.FileChooserNative(
            title="Select Workspace Folder",
            transient_for=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER
        )
        def on_response(native_dialog, response_id):
            if response_id == Gtk.ResponseType.ACCEPT:
                import warnings
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", category=DeprecationWarning)
                    path = native_dialog.get_file().get_path()
                entry.set_text(path)

                # Auto-detect git branch
                guessed_br = detect_git_branch(path)
                if guessed_br:
                    if is_stable:
                        self.stable_br_entry.set_text(guessed_br)
                    else:
                        self.unstable_br_entry.set_text(guessed_br)

                # Pre-populate profile name if stable path was picked and profile name is empty or default
                if is_stable:
                    curr_name = self.name_entry.get_text().strip()
                    if not curr_name or curr_name in ("New Workspace", "New Profile"):
                        folder_name = os.path.basename(path)
                        self.name_entry.set_text(folder_name)

                    # Auto-detect linked git worktree for the unstable path if exactly one active worktree exists!
                    try:
                        git_dir = os.path.join(path, '.git')
                        if os.path.isfile(git_dir):
                            with open(git_dir, 'r') as f:
                                line = f.read().strip()
                            if line.startswith('gitdir:'):
                                real_git_dir = line.split(':', 1)[1].strip()
                                git_dir = os.path.dirname(os.path.dirname(real_git_dir))
                                if not os.path.isabs(git_dir):
                                    git_dir = os.path.abspath(os.path.join(path, git_dir))

                        worktrees_dir = os.path.join(git_dir, 'worktrees')
                        if os.path.exists(worktrees_dir) and os.path.isdir(worktrees_dir):
                            valid_worktrees = []
                            for wt_name in os.listdir(worktrees_dir):
                                wt_path = os.path.join(worktrees_dir, wt_name)
                                gitdir_file = os.path.join(wt_path, 'gitdir')
                                head_file = os.path.join(wt_path, 'HEAD')

                                if os.path.exists(gitdir_file) and os.path.exists(head_file):
                                    with open(gitdir_file, 'r', encoding='utf-8') as f:
                                        wt_gitdir = f.read().strip()

                                    wt_target_dir = os.path.dirname(wt_gitdir)
                                    if os.path.exists(wt_target_dir) and os.path.isdir(wt_target_dir):
                                        with open(head_file, 'r', encoding='utf-8') as f:
                                            wt_head = f.read().strip()
                                        wt_branch = None
                                        if wt_head.startswith('ref:'):
                                            wt_branch = wt_head.split('ref:', 1)[1].strip().split('/')[-1]
                                        elif len(wt_head) == 40:
                                            wt_branch = wt_head[:7]

                                        valid_worktrees.append((wt_target_dir, wt_branch))

                            if len(valid_worktrees) == 1:
                                wt_dir, wt_br = valid_worktrees[0]
                                self.unstable_path_entry.set_text(wt_dir)
                                if wt_br:
                                    self.unstable_br_entry.set_text(wt_br)

                                # Present a gorgeous floating toast notification
                                toast = Adw.Toast.new("💡 Linked Git worktree detected! Unstable path and branches auto-filled.")
                                self.parent_window.toast_overlay.add_toast(toast)
                    except Exception:
                        pass

            native_dialog.destroy()
        dialog.connect("response", on_response)
        dialog.show()

    def on_add_profile_clicked(self, btn):
        if self.is_adding_new:
            self.name_entry.grab_focus()
            self.name_entry.select_region(0, -1)
            return

        self.is_adding_new = True
        self.editing_ws_name = None

        # Add temporary "+ New Profile" item to combo and select it
        self.updating_combo = True
        if self.profile_model.get_n_items() == len(self.ws_names):
            self.profile_model.append("➕ New Profile")
        self.profile_combo.set_selected(len(self.ws_names))
        self.updating_combo = False

        self.name_entry.set_text("New Profile")
        self.stable_path_entry.set_text("")
        self.stable_br_entry.set_text("factory")
        self.unstable_path_entry.set_text("")
        self.unstable_br_entry.set_text("")
        self.is_scratch_check.set_active(False)
        self.on_is_scratch_toggled()
        self.current_ignored_versions = {}
        self.update_ignored_list_ui()
        self.del_btn.set_sensitive(False)

        self.name_entry.grab_focus()
        self.name_entry.select_region(0, -1)

    def on_delete_profile_clicked(self, btn):
        if self.is_adding_new:
            return
        active_idx = self.profile_combo.get_selected()
        if 0 <= active_idx < len(self.ws_names):
            ws_name = self.ws_names[active_idx]
            if len(self.config.workspaces) > 1:
                del self.config.workspaces[ws_name]
                self.ws_names = sorted(self.config.workspaces.keys())
                self.config.active_workspace = self.ws_names[0]
                self.config.save()

                # Rebuild dropdown model
                self.updating_combo = True
                self.profile_model = Gtk.StringList.new(self.ws_names)
                self.profile_combo.set_model(self.profile_model)
                if self.config.active_workspace in self.ws_names:
                    idx = self.ws_names.index(self.config.active_workspace)
                    self.profile_combo.set_selected(idx)
                self.updating_combo = False

                self.load_profile_to_fields(self.config.active_workspace)

    def on_save_clicked(self, btn):
        ws_name = self.name_entry.get_text().strip()
        stable_p = self.stable_path_entry.get_text().strip()
        stable_b = self.stable_br_entry.get_text().strip() or "factory"
        unstable_p = self.unstable_path_entry.get_text().strip() or None
        unstable_b = self.unstable_br_entry.get_text().strip() or None

        if not ws_name:
            if hasattr(self.parent_window, "toast_overlay") and self.parent_window.toast_overlay:
                toast = Adw.Toast.new("Profile Name cannot be empty.")
                self.parent_window.toast_overlay.add_toast(toast)
            return
        if not stable_p or not os.path.exists(stable_p):
            if hasattr(self.parent_window, "toast_overlay") and self.parent_window.toast_overlay:
                toast = Adw.Toast.new("Stable Path cannot be empty and must exist on disk.")
                self.parent_window.toast_overlay.add_toast(toast)
            return

        if not unstable_p:
            unstable_p = None
            unstable_b = None

        if self.is_adding_new:
            # We are creating a NEW profile: ensure no duplicate name collision
            if ws_name in self.config.workspaces:
                if hasattr(self.parent_window, "toast_overlay") and self.parent_window.toast_overlay:
                    toast = Adw.Toast.new(f"A profile named '{ws_name}' already exists.")
                    self.parent_window.toast_overlay.add_toast(toast)
                return
        else:
            # We are editing/renaming an existing profile
            if self.editing_ws_name and ws_name != self.editing_ws_name:
                if ws_name in self.config.workspaces:
                    if hasattr(self.parent_window, "toast_overlay") and self.parent_window.toast_overlay:
                        toast = Adw.Toast.new(f"A profile named '{ws_name}' already exists.")
                        self.parent_window.toast_overlay.add_toast(toast)
                    return
                # Clean up old profile name if renamed
                if self.editing_ws_name in self.config.workspaces:
                    del self.config.workspaces[self.editing_ws_name]

        existing_filters = {}
        if not self.is_adding_new and self.editing_ws_name and self.editing_ws_name in self.config.workspaces:
            existing_filters = self.config.workspaces[self.editing_ws_name].get("filters", {})

        is_scratch = self.is_scratch_check.get_active()
        if is_scratch:
            unstable_p = None
            unstable_b = None

        self.config.workspaces[ws_name] = {
            "stable_path": stable_p,
            "stable_branch": stable_b,
            "unstable_path": unstable_p,
            "unstable_branch": unstable_b,
            "is_scratch": is_scratch,
            "ignored_unstable_versions": dict(getattr(self, "current_ignored_versions", {})),
            "ignored_versions": dict(getattr(self, "current_ignored_versions", {})),
            "filters": existing_filters or {"needs_action": True, "pool": False, "stable": False, "unstable": False, "forwarding": False}
        }

        self.config.active_workspace = ws_name
        self.config.max_workers = int(self.concurrency_spin.get_value())
        self.config.save()
        self.destroy()
        self.callback_on_save()



class ForkPackageDialog(Gtk.Window):
    def __init__(self, parent_window, config, callback_on_success=None):
        super().__init__(transient_for=parent_window, modal=True, title="Branch Package for Contribution")
        self.set_default_size(520, 360)
        self.parent_window = parent_window
        self.config = config
        self.callback_on_success = callback_on_success

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        main_box.set_margin_start(20)
        main_box.set_margin_end(20)
        main_box.set_margin_top(20)
        main_box.set_margin_bottom(20)

        title_lbl = Gtk.Label(halign=Gtk.Align.START)
        title_lbl.set_markup("<span size='large' weight='bold'>Branch Package for Contribution</span>")
        main_box.append(title_lbl)

        desc_lbl = Gtk.Label(
            label="Branches or forks an upstream openSUSE package into your scratch workspace for fly-by packaging and testing.",
            halign=Gtk.Align.START,
            wrap=True
        )
        desc_lbl.add_css_class("dim-label")
        main_box.append(desc_lbl)

        grid = Gtk.Grid(column_spacing=14, row_spacing=12)
        grid.set_margin_top(8)

        lbl_pkg = Gtk.Label(label="Package Name:", halign=Gtk.Align.START)
        self.pkg_entry = Gtk.Entry(placeholder_text="e.g. ibus, mutter, fwupd, vlc")
        self.pkg_entry.set_hexpand(True)
        self.pkg_entry.connect("activate", lambda e: self.on_fork_clicked(None))
        grid.attach(lbl_pkg, 0, 0, 1, 1)
        grid.attach(self.pkg_entry, 1, 0, 1, 1)

        lbl_stream = Gtk.Label(label="Release Stream:", halign=Gtk.Align.START)
        self.stream_model = Gtk.StringList.new([
            "Factory (Devel Project / OBS)",
            "openSUSE Leap 16.1 (Central Pool)",
            "openSUSE Leap 16.0 (Central Pool)",
        ])
        self.stream_combo = Gtk.DropDown.new(self.stream_model, None)
        self.stream_combo.set_selected(0)
        grid.attach(lbl_stream, 0, 1, 1, 1)
        grid.attach(self.stream_combo, 1, 1, 1, 1)

        # Target OBS project default from config
        default_target_prj = ""
        try:
            cfg_data = getattr(self.config, "data", {}) or {}
            default_target_prj = cfg_data.get("default_target_project", "")
        except Exception:
            pass
        if not default_target_prj:
            default_target_prj = "home:dimstar:Factory"

        lbl_target_prj = Gtk.Label(label="Target OBS Project:", halign=Gtk.Align.START)
        self.target_prj_entry = Gtk.Entry(text=default_target_prj)
        self.target_prj_entry.set_placeholder_text("home:<user>:Factory")
        grid.attach(lbl_target_prj, 0, 2, 1, 1)
        grid.attach(self.target_prj_entry, 1, 2, 1, 1)

        self.build_check = Gtk.CheckButton(label="Enable OBS Cloud Build (<scmsync> bridge)")
        self.build_check.set_active(True)
        grid.attach(self.build_check, 1, 3, 1, 1)

        main_box.append(grid)

        spacer = Gtk.Label()
        spacer.set_vexpand(True)
        main_box.append(spacer)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        footer.set_halign(Gtk.Align.END)

        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda b: self.destroy())
        footer.append(cancel_btn)

        self.fork_btn = Gtk.Button(label="➕ Branch Package")
        self.fork_btn.add_css_class("suggested-action")
        self.fork_btn.connect("clicked", self.on_fork_clicked)
        footer.append(self.fork_btn)

        main_box.append(footer)
        self.set_child(main_box)

    def on_fork_clicked(self, btn):
        pkg_name = self.pkg_entry.get_text().strip()
        if not pkg_name:
            if hasattr(self.parent_window, "toast_overlay"):
                self.parent_window.toast_overlay.add_toast(Adw.Toast.new("Package name cannot be empty."))
            return

        stream_idx = self.stream_combo.get_selected()
        stream_map = {0: "factory", 1: "leap-16.1", 2: "leap-16.0"}
        stream_val = stream_map.get(stream_idx, "factory")
        target_prj = self.target_prj_entry.get_text().strip() or None
        no_build = not self.build_check.get_active()

        # Destination in active scratch workspace
        active_prof = self.config.get_active_profile()
        stable_p = active_prof.get("stable_path")
        dest_dir = os.path.join(stable_p, pkg_name) if stable_p else None

        self.destroy()

        if hasattr(self.parent_window, "toast_overlay"):
            self.parent_window.toast_overlay.add_toast(Adw.Toast.new(f"Branching '{pkg_name}' ({stream_val})..."))

        def worker():
            try:
                import fork_helper
            except ImportError:
                from helpers import fork_helper
            ok, msg, path = fork_helper.fork_package(
                package_name=pkg_name,
                stream=stream_val,
                target_project=target_prj,
                dest_dir=dest_dir,
                no_build=no_build
            )
            GLib.idle_add(self._on_fork_completed, ok, msg, pkg_name, path)

        threading.Thread(target=worker, daemon=True).start()

    def _on_fork_completed(self, ok, msg, pkg_name, path):
        if hasattr(self.parent_window, "toast_overlay"):
            if ok:
                self.parent_window.toast_overlay.add_toast(Adw.Toast.new(f"✅ Successfully branched '{pkg_name}'!"))
            else:
                self.parent_window.toast_overlay.add_toast(Adw.Toast.new(f"✗ Failed to branch '{pkg_name}': {msg}"))

        if ok and hasattr(self.parent_window, "reload_workspace"):
            self.parent_window.reload_workspace()
            if hasattr(self.parent_window, "select_package_by_name"):
                self.parent_window.select_package_by_name(pkg_name)
        return False


