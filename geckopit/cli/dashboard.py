"""CLI package dashboard and forwarding status display handlers."""

import os
import sys
from typing import Dict, Any, Optional

import sync_backend as sb
import pool_submit
import meson_drift
from upgrade import get_upgrade_helper


def render_single_package_dashboard(data):
    repo = data['repo_name']
    wt = data['worktree']
    sync = data['sync']
    ver = data['version']
    pr = data['pr']
    branch = data['active_branch']
    st_branch = data.get('stable_branch', 'factory') or 'factory'
    unst_branch = data.get('unstable_branch', 'next') or 'next'

    print(f"{sb.BOLD}{'='*72}{sb.RESET}")
    print(f"📦 {sb.BOLD}GECKOPIT PACKAGE DASHBOARD: {sb.CYAN}{repo}{sb.RESET}")
    print(f"{sb.BOLD}{'='*72}{sb.RESET}")
    print(f"  Directory:     {data['pkg_dir']}")
    is_osc = os.path.isdir(os.path.join(data['pkg_dir'], ".osc")) and not os.path.exists(os.path.join(data['pkg_dir'], ".git"))
    if is_osc:
        print(f"  VCS:           {sb.CYAN}OSC Checkout (.osc){sb.RESET}")
    else:
        upstream_ref = wt.get('upstream') or f"origin/{branch}"
        print(f"  Checked Out:   {sb.BOLD}{branch}{sb.RESET} (tracking {upstream_ref})")
    is_metadata = bool(ver.get('is_metadata', False))
    if not is_metadata:
        project = ver.get('project', repo)
        print(f"  Upstream URL:  https://release-monitoring.org/project/{project}/")
    else:
        print(f"  Package Type:  {sb.CYAN}Pure Metadata Package (No .spec file){sb.RESET}")
    print()

    # Section 1: Local Worktree Status
    print(f"── {sb.BOLD}💻 Local Worktree Status{sb.RESET} {'─'*45}")
    if is_osc:
        print(f"  Working Tree:  {sb.CYAN}OSC checkout (use 'osc status' for local changes){sb.RESET}")
        print()
    else:
        ahead = wt.get('ahead', 0)
        behind = wt.get('behind', 0)
        dirty = wt.get('dirty', False)
        untracked = wt.get('untracked', False)

        if behind > 0 and ahead > 0:
            align_str = f"{sb.RED}❌ Diverged from {upstream_ref} (Behind {behind}, Ahead {ahead}){sb.RESET}"
        elif behind > 0:
            align_str = f"{sb.YELLOW}⚠️ Behind {upstream_ref} by {behind} commit{'s' if behind > 1 else ''} (Pull needed){sb.RESET}"
        elif ahead > 0:
            align_str = f"{sb.CYAN}📤 Ahead of {upstream_ref} by {ahead} commit{'s' if ahead > 1 else ''} (Unpushed){sb.RESET}"
        else:
            align_str = f"{sb.GREEN}✅ Up-to-date with {upstream_ref}{sb.RESET}"
        print(f"  Alignment:     {align_str}")

        if wt.get("has_conflict"):
            tree_str = f"{sb.RED}{sb.BOLD}⚠️  Merge Conflict (unresolved index entries){sb.RESET}"
        elif dirty and untracked:
            tree_str = f"{sb.YELLOW}⚠️ Dirty (uncommitted modifications + untracked files){sb.RESET}"
        elif dirty:
            tree_str = f"{sb.YELLOW}⚠️ Dirty (uncommitted modifications){sb.RESET}"
        elif untracked:
            tree_str = f"{sb.YELLOW}⚠️ Untracked files present{sb.RESET}"
        else:
            tree_str = f"{sb.GREEN}✅ Clean working directory{sb.RESET}"
        print(f"  Working Tree:  {tree_str}")
        print()

    # Section 2: Downstream SCM Sync (Gitea & Pool / OBS & Pool)
    if is_osc:
        print(f"── {sb.BOLD}🔄 OBS Submission & Pool Sync{sb.RESET} {'─'*41}")
        osc_prj = sync.get('osc_project') or 'OBS'
        pool_sub = sync.get('pool_sr')
        if not pool_sub:
            pool_sub = pool_submit.get_package_pool_submission_status(
                repo,
                target_project=None,
                source_project=osc_prj,
                pkg_dir=data.get('pkg_dir'),
                stable_branch=data.get('stable_branch', 'factory')
            )
        if pool_sub and pool_sub.get("status") == "pending_outdated":
            req = pool_sub["request"]
            tgt = req.get("target_project", "Factory")
            pool_str = f"{sb.CYAN}📤 Pending SR #{req['id']} Outdated (Newer changes in {req.get('source_project')}; supersede ready for {tgt}){sb.RESET}"
        elif pool_sub and pool_sub.get("status") == "pending":
            req = pool_sub["request"]
            tgt = req.get("target_project", "Factory")
            creator = req.get("creator") or "contributor"
            src = req.get("source_project", "")
            if pool_submit.is_incoming_contributor_request(req, local_source_project=osc_prj):
                pool_str = f"{sb.YELLOW}📥 Pending Contributor SR #{req['id']} ({req['state']} from {creator} ➔ {tgt}){sb.RESET}"
            else:
                pool_str = f"{sb.YELLOW}⏳ Pending SR #{req['id']} ({req['state']} ➔ {tgt}){sb.RESET}"
        elif pool_sub and pool_sub.get("status") == "accepted_pending_sync":
            req = pool_sub["request"]
            tgt = req.get("target_project", "Factory")
            sync_tgt = "central pool" if tgt == "openSUSE:Factory" else tgt
            pool_str = f"{sb.GREEN}⏳ SR #{req['id']} accepted in {tgt} (awaiting sync to {sync_tgt}){sb.RESET}"
        else:
            pool_str = f"{sb.CYAN}📦 OSC Managed [{osc_prj}]{sb.RESET}"
        print(f"  Submit Status: {pool_str}")
        print()
    else:
        print(f"── {sb.BOLD}🔄 Downstream SCM Sync (Gitea & Pool){sb.RESET} {'─'*32}")
        st_branch = data.get('stable_branch', 'factory')
        unst_branch = data.get('unstable_branch', 'next')
        head = wt.get('head') or branch
        next_ahead = sync.get('next_ahead', 0)
        next_behind = sync.get('next_behind', 0)
        next_status = sync.get('next_status', 'unknown')

        if head not in (st_branch, unst_branch):
            stream_info = pool_submit.check_pool_stream_sync(data.get('pkg_dir', '.'), branch=head, pkg_name=repo)
            if stream_info.get("exists"):
                s_ahead = stream_info.get("ahead", 0)
                s_behind = stream_info.get("behind", 0)
                if s_ahead > 0 and s_behind > 0:
                    b_s = 's' if s_behind != 1 else ''
                    a_s = 's' if s_ahead != 1 else ''
                    pool_str = f"{sb.RED}❌ Diverged from central pool ({head}) (Behind {s_behind}{b_s}, Ahead {s_ahead}{a_s}){sb.RESET}"
                elif s_behind > 0:
                    b_s = 's' if s_behind != 1 else ''
                    pool_str = f"{sb.YELLOW}📥 Behind central pool ({head}) by {s_behind} commit{b_s} (Pull needed){sb.RESET}"
                elif s_ahead > 0:
                    a_s = 's' if s_ahead != 1 else ''
                    matching_pr = next((p for p in pr.get('prs', []) if p.get('base') == head), None)
                    if matching_pr:
                        pool_str = f"{sb.CYAN}📤 Ahead of central pool ({head}) by {s_ahead} commit{a_s} [PR #{matching_pr['number']} pending]{sb.RESET}"
                    else:
                        pool_str = f"{sb.CYAN}📤 Ahead of central pool ({head}) by {s_ahead} commit{a_s} (PR needed){sb.RESET}"
                else:
                    pool_str = f"{sb.GREEN}✅ In Sync with central pool ({head}){sb.RESET}"
                print(f"  Gitea Pool:    {pool_str}")
                print(f"  Branch Sync:   — (Tracking release stream '{head}')")
                print()
            else:
                cand_prj = pool_submit.get_git_obs_meta_project(data.get('pkg_dir'), branch=head)
                if not cand_prj:
                    if head.startswith("for-"):
                        pool_str = f"{sb.CYAN}🌱 Contributor topic branch '{head}' (ready to submit via geckopit-cli --submit){sb.RESET}"
                    else:
                        pool_str = f"{sb.YELLOW}⚠️ Checked out on '{head}' (not tracked in central pool){sb.RESET}"
                else:
                    pool_str = f"{sb.CYAN}📦 Git Devel [{cand_prj}]{sb.RESET}"
                print(f"  Gitea Pool:    {pool_str}")
                print(f"  Branch Sync:   — (Central pool tracks '{st_branch}')")
                print()
        else:
            pool_behind = sync.get('pool_behind', 0)
            pool_ahead = sync.get('pool_ahead', 0)
            pool_status = sync.get('pool_status', 'unknown')

            pool_sub = sync.get('pool_sr')
            if not pool_sub and pool_ahead > 0:
                pool_sub = pool_submit.get_package_pool_submission_status(
                    repo,
                    target_project="openSUSE:Factory",
                    pkg_dir=data.get('pkg_dir'),
                    stable_branch=data.get('stable_branch', 'factory')
                )

            if pool_sub and pool_sub.get("status") == "pending_outdated":
                req = pool_sub["request"]
                tgt = req.get("target_project", "openSUSE:Factory")
                pool_str = f"{sb.CYAN}📤 Pending SR #{req['id']} is outdated (Newer changes in {req.get('source_project')}; supersede ready for {tgt}){sb.RESET}"
            elif pool_sub and pool_sub.get("status") == "pending":
                req = pool_sub["request"]
                tgt = req.get("target_project", "openSUSE:Factory")
                tgt_suffix = f" ➔ {tgt}" if tgt and tgt != "openSUSE:Factory" else ""
                pool_str = f"{sb.YELLOW}⏳ Pending SR #{req['id']} ({req['state']} from {req.get('source_project')}{tgt_suffix}){sb.RESET}"
            elif pool_sub and pool_sub.get("status") == "accepted_pending_sync":
                req = pool_sub["request"]
                tgt = req.get("target_project", "openSUSE:Factory")
                pool_str = f"{sb.GREEN}⏳ SR #{req['id']} accepted in {tgt} (awaiting sync to central pool){sb.RESET}"
            elif pool_behind > 0 and pool_ahead > 0:
                b_s = 's' if pool_behind != 1 else ''
                a_s = 's' if pool_ahead != 1 else ''
                pool_str = f"{sb.RED}❌ Diverged (Behind {pool_behind} commit{b_s}, Ahead {pool_ahead} commit{a_s}){sb.RESET}"
            elif pool_behind > 0:
                b_s = 's' if pool_behind != 1 else ''
                pool_str = f"{sb.YELLOW}📥 Behind central pool by {pool_behind} commit{b_s} (Pull needed){sb.RESET}"
            elif pool_ahead > 0:
                a_s = 's' if pool_ahead != 1 else ''
                pool_str = f"{sb.CYAN}📤 Ahead of central pool by {pool_ahead} commit{a_s} (Submit needed){sb.RESET}"
            elif pool_status == 'OSC Managed':
                osc_prj = sync.get('osc_project') or 'OBS'
                pool_sub = sync.get('pool_sr')
                if not pool_sub:
                    pool_sub = pool_submit.get_package_pool_submission_status(
                        repo,
                        target_project=None,
                        source_project=osc_prj,
                        pkg_dir=data.get('pkg_dir'),
                        stable_branch=data.get('stable_branch', 'factory')
                    )
                if pool_sub and pool_sub.get("status") == "pending_outdated":
                    req = pool_sub["request"]
                    tgt = req.get("target_project", "Factory")
                    pool_str = f"{sb.CYAN}📤 Pending SR #{req['id']} Outdated (Newer changes in {req.get('source_project')}; supersede ready for {tgt}){sb.RESET}"
                elif pool_sub and pool_sub.get("status") == "pending":
                    req = pool_sub["request"]
                    tgt = req.get("target_project", "Factory")
                    creator = req.get("creator") or "contributor"
                    src = req.get("source_project", "")
                    obs_user = pool_submit.get_obs_user()
                    if creator != obs_user and src != osc_prj:
                        pool_str = f"{sb.YELLOW}📥 Pending Contributor SR #{req['id']} ({req['state']} from {creator} ➔ {tgt}){sb.RESET}"
                    else:
                        pool_str = f"{sb.YELLOW}⏳ Pending SR #{req['id']} ({req['state']} ➔ {tgt}){sb.RESET}"
                elif pool_sub and pool_sub.get("status") == "accepted_pending_sync":
                    req = pool_sub["request"]
                    tgt = req.get("target_project", "Factory")
                    sync_tgt = "central pool" if tgt == "openSUSE:Factory" else tgt
                    pool_str = f"{sb.GREEN}⏳ SR #{req['id']} accepted in {tgt} (awaiting sync to {sync_tgt}){sb.RESET}"
                else:
                    pool_str = f"{sb.CYAN}📦 OSC Managed [{osc_prj}]{sb.RESET}"
            elif pool_status == 'Not in Pool':
                pool_str = f"{sb.YELLOW}❓ Not in Pool{sb.RESET}"
            elif pool_status in ('Fetch failed', 'Error', 'unknown'):
                pool_str = f"{sb.RED}⚠️ Failed to fetch pool ({pool_status}){sb.RESET}"
            elif pool_status == 'In Sync':
                pool_str = f"{sb.GREEN}✅ In Sync with pool{sb.RESET}"
            else:
                pool_str = f"{sb.YELLOW}❓ {pool_status}{sb.RESET}"
            print(f"  Gitea Pool:    {pool_str}")

            next_ahead = sync.get('next_ahead', 0)
            next_behind = sync.get('next_behind', 0)
            next_status = sync.get('next_status', 'unknown')
            if next_status == 'No next branch':
                fwd_str = '— (No unstable branch configured)'
            elif next_status in ('Comparison failed', 'Error', 'unknown'):
                fwd_str = f"{sb.RED}⚠️ Branch comparison failed ({next_status}){sb.RESET}"
            elif next_behind > 0 and next_ahead > 0:
                b_s = 's' if next_behind != 1 else ''
                a_s = 's' if next_ahead != 1 else ''
                fwd_str = f"{sb.RED}❌ Diverged ({unst_branch} behind {next_behind} commit{b_s}, ahead {next_ahead} commit{a_s}){sb.RESET}"
            elif next_behind > 0:
                b_s = 's' if next_behind != 1 else ''
                fwd_str = f"{sb.YELLOW}⚠️ {unst_branch} behind {st_branch} by {next_behind} commit{b_s} (Catch-up merge needed){sb.RESET}"
            elif next_ahead > 0:
                a_s = 's' if next_ahead != 1 else ''
                if pr.get('has_forward_pr'):
                    fwd_num = pr.get('number')
                    pr_ref = f"PR #{fwd_num} pending" if fwd_num else "PR pending"
                    fwd_str = f"{sb.GREEN}🔀 {unst_branch} ahead of {st_branch} by {next_ahead} commit{a_s} ({pr_ref}){sb.RESET}"
                else:
                    fwd_str = f"{sb.GREEN}🔀 {unst_branch} ahead of {st_branch} by {next_ahead} commit{a_s} (Ready for PR){sb.RESET}"
            elif ahead > 0:
                fwd_str = f"{sb.GREEN}✅ In Sync on remote{sb.RESET} {sb.CYAN}(local branch carries {ahead} unpushed commit{'s' if ahead > 1 else ''}){sb.RESET}"
            elif next_status in ('In Sync', 'Ahead (ok)'):
                fwd_str = f"{sb.GREEN}✅ In Sync{sb.RESET}"
            else:
                fwd_str = f"{sb.YELLOW}❓ {next_status}{sb.RESET}"
            print(f"  Branch Sync:   {fwd_str}")
            print()

        if pr.get('has_pr', False):
            prs = pr.get('prs', [])
            count = pr.get('count', len(prs)) or len(prs) or 1
            if count == 1:
                p = prs[0] if prs else {
                    'number': pr.get('number'),
                    'title': pr.get('title') or 'Pull Request',
                    'url': pr.get('url'),
                    'author': 'contributor',
                    'base': st_branch,
                    'is_forward': pr.get('has_forward_pr', False)
                }
                fwd_tag = f" {sb.GREEN}[Forward]{sb.RESET}" if p.get('is_forward') else ""
                p_title = p.get('title', '')
                p_author = p.get('author', 'unknown')
                p_base = p.get('base', st_branch)
                p_num = p.get('number') or pr.get('number')
                p_url = p.get('url') or pr.get('url')
                print(f"  Active PR:     {sb.GREEN}🟢 PR #{p_num}{sb.RESET} by @{p_author}: \"{p_title}\" (➔ {p_base}){fwd_tag}")
                if p_url:
                    print(f"                    {p_url}")
            else:
                print(f"  Active PR:     {sb.GREEN}🟢 {count} Active PRs:{sb.RESET}")
                for p in prs:
                    fwd_tag = f" {sb.GREEN}[Forward]{sb.RESET}" if p.get('is_forward') else ""
                    p_title = p.get('title', '')
                    p_url = p.get('url', '')
                    print(f"                 • PR #{p['number']} by @{p['author']}: \"{p_title}\" (➔ {p['base']}){fwd_tag}")
                    if p_url:
                        print(f"                   {p_url}")
        print()

    # Section 3: Upstream Release Versions
    print(f"── {sb.BOLD}📦 Upstream Release Versions{sb.RESET} {'─'*41}")
    if is_metadata:
        print(f"  Release:       {sb.GREEN}ℹ️  Metadata Package (No .spec / Upstream tracking N/A){sb.RESET}")
        print()
    else:
        f_ver = ver.get('factory_ver', 'N/A')
        u_stable = ver.get('upstream_stable', 'N/A')
        n_ver = ver.get('next_ver', '—')
        u_latest = ver.get('upstream_latest', '—')

        is_ignored_stable = ver.get('is_ignored_stable', False)
        is_ignored_unstable = ver.get('is_ignored_unstable', False)

        head = wt.get('head') or branch
        if head not in (st_branch, unst_branch):
            lbl = f"Release ({head}):"
            if sb.is_version_newer(u_stable, f_ver, repo):
                if is_ignored_stable:
                    status = f"{sb.DIM}⏸️  Ignored: {f_ver} ➔ {u_stable}{sb.RESET}"
                else:
                    matching_pr = next((p for p in pr.get('prs', []) if p.get('base') == head), None)
                    if matching_pr:
                        pr_annot = f" {sb.CYAN}[PR #{matching_pr['number']} pending]{sb.RESET}"
                    elif is_osc and pool_sub and pool_sub.get("status") in ("pending", "accepted_pending_sync"):
                        sr_id = pool_sub.get("request_id") or (pool_sub.get("request") or {}).get("id")
                        pr_annot = f" {sb.CYAN}[SR #{sr_id} pending]{sb.RESET}" if sr_id else ""
                    else:
                        pr_annot = ""
                    status = f"{sb.YELLOW}🔺 Update available: {f_ver} ➔ {u_stable}{sb.RESET}{pr_annot}"
            else:
                status = f"{sb.GREEN}✅ Up-to-date ({f_ver}){sb.RESET}"
            print(f"  {lbl:<15} {status}")
        else:
            if sb.is_version_newer(u_stable, f_ver, repo):
                if is_ignored_stable:
                    f_status = f"{sb.DIM}⏸️  Ignored: {f_ver} ➔ {u_stable}{sb.RESET}"
                else:
                    matching_pr = next((p for p in pr.get('prs', []) if p.get('base') == st_branch), None)
                    if matching_pr:
                        pr_annot = f" {sb.CYAN}[PR #{matching_pr['number']} pending]{sb.RESET}"
                    elif pool_sub and pool_sub.get("status") in ("pending", "accepted_pending_sync"):
                        sr_id = pool_sub.get("request_id") or (pool_sub.get("request") or {}).get("id")
                        pr_annot = f" {sb.CYAN}[SR #{sr_id} pending]{sb.RESET}" if sr_id else ""
                    else:
                        pr_annot = ""
                    f_status = f"{sb.YELLOW}🔺 Update available: {f_ver} ➔ {u_stable}{sb.RESET}{pr_annot}"
            else:
                f_status = f"{sb.GREEN}✅ Up-to-date ({f_ver}){sb.RESET}"
            print(f"  Stable:        {f_status}")

        if n_ver != '—':
            if sb.is_version_newer(u_latest, n_ver, repo):
                if is_ignored_unstable:
                    n_status = f"{sb.DIM}⏸️  Ignored: {n_ver} ➔ {u_latest}{sb.RESET}"
                else:
                    n_status = f"{sb.YELLOW}🔺 Update available: {n_ver} ➔ {u_latest}{sb.RESET}"
            else:
                n_status = f"{sb.GREEN}✅ Up-to-date ({n_ver}){sb.RESET}"
            print(f"  Unstable:      {n_status}")
        print()

    # Section 4: Recommended Actions
    actions = []
    if is_osc:
        sr = sync.get("pool_sr")
        if not sr or sr.get("status") == "unsubmitted":
            sr = pool_submit.get_package_pool_submission_status(
                repo,
                target_project=None,
                source_project=sync.get('osc_project'),
                pkg_dir=data.get('pkg_dir')
            )
        req = (sr.get("request") or {}) if sr else {}
        creator = req.get("creator")
        obs_user = pool_submit.get_obs_user()
        src_prj = req.get("source_project", "")
        osc_prj = sync.get('osc_project') or 'OBS'
        is_contributor_sr = bool(sr and sr.get("status") == "pending" and pool_submit.is_incoming_contributor_request(req, local_source_project=osc_prj))

        if is_contributor_sr:
            req_id = req.get("id") or sr.get("request_id")
            actions.append(f"📥 Review Contributor SR #{req_id} from {creator}: {sb.BOLD}osc rq show {req_id}{sb.RESET}")
        elif ver.get('needs_update'):
            target_v = u_stable
            p_dir = data.get('pkg_dir', '.')
            h_cand = get_upgrade_helper(p_dir)
            if h_cand and h_cand.name == "obs_scm":
                cur_rev = h_cand.get_current_revision(p_dir)
                guessed, err = sb.guess_update_revision(cur_rev, target_v)
                if guessed and not err:
                    target_v = guessed
            actions.append(f"⚙️  Run package upgrade: {sb.BOLD}geckopit-cli --upgrade {target_v}{sb.RESET}")

        if sr and sr.get("status") == "pending_outdated":
            tgt = req.get("target_project", "OBS")
            actions.append(f"📤 Supersede outdated SR #{req.get('id')} with latest sources: {sb.BOLD}osc sr{sb.RESET}")
        elif sr and sr.get("status") in ("pending", "accepted_pending_sync"):
            pass
        else:
            wt_dirty = wt.get("dirty", False) or wt.get("untracked", False)
            if wt_dirty:
                actions.append(f"📦 Check OSC status: {sb.BOLD}osc status{sb.RESET}")
                actions.append(f"💾 Submit changes: {sb.BOLD}osc ci{sb.RESET}")
    else:
        if behind > 0:
            actions.append(f"📥 Pull remote commits: {sb.BOLD}git pull --ff-only{sb.RESET}")
        if ahead > 0:
            actions.append(f"📤 Push local commits to remote: {sb.BOLD}git push origin {branch}{sb.RESET}")
        if dirty:
            actions.append(f"💾 Commit package changes: {sb.BOLD}geckopit-cli --commit{sb.RESET}")
        if wt.get("has_conflict"):
            actions.append(f"⚠️  Resolve merge conflicts in working tree: {sb.BOLD}git status / git mergetool{sb.RESET}")
        elif behind > 0:
            actions.append(f"🔄 Fast-forward from remote: {sb.BOLD}geckopit-cli --sync{sb.RESET}")
        head = wt.get('head') or branch
        if head not in (st_branch, unst_branch):
            stream_info = pool_submit.check_pool_stream_sync(data.get('pkg_dir', '.'), branch=head, pkg_name=repo)
            if stream_info.get("exists"):
                s_ahead = stream_info.get("ahead", 0)
                s_behind = stream_info.get("behind", 0)
                if s_behind > 0:
                    actions.append(f"📥 Pull upstream changes from central pool ({head}): {sb.BOLD}git pull https://src.opensuse.org/pool/{repo}.git {head}{sb.RESET}")
                if s_ahead > 0:
                    matching_pr = next((p for p in pr.get('prs', []) if p.get('base') == head), None)
                    if not matching_pr:
                        actions.append(f"📤 Create Gitea Pull Request to central pool ({head}): {sb.BOLD}https://src.opensuse.org/pool/{repo}/pulls{sb.RESET}")
            else:
                cand_prj = pool_submit.get_git_obs_meta_project(data.get('pkg_dir'), branch=head)
                if not cand_prj:
                    if head.startswith("for-"):
                        actions.append(f"📤 Submit changes back to upstream maintainer: {sb.BOLD}geckopit-cli --submit{sb.RESET}")
                    else:
                        actions.append(f"ℹ️  Current branch '{head}' has no OBS submission target. Switch to '{st_branch}' to submit to openSUSE:Factory: {sb.BOLD}git checkout {st_branch}{sb.RESET}")
        else:
            # Central pool submission / catch-up actions only apply when on stable branch or single-branch workspace
            if head == st_branch or not unst_branch:
                if pool_behind > 0:
                    actions.append(f"📥 Pull upstream changes from Pool: {sb.BOLD}git fetch https://src.opensuse.org/pool/{repo}.git {st_branch} && git merge FETCH_HEAD{sb.RESET}")
                if pool_ahead > 0:
                    pool_sub = pool_submit.get_package_pool_submission_status(
                        repo,
                        target_project="openSUSE:Factory",
                        pkg_dir=data.get('pkg_dir'),
                        stable_branch=data.get('stable_branch', 'factory')
                    )
                    if pool_sub["status"] == "pending_outdated":
                        req = pool_sub["request"]
                        actions.append(f"📤 Supersede pending SR #{req['id']} with latest sources: {sb.BOLD}geckopit-cli --submit{sb.RESET}")
                    elif pool_sub["status"] in ("pending", "accepted_pending_sync"):
                        pass
                    else:
                        actions.append(f"📤 Submit changes to central pool (openSUSE:Factory): {sb.BOLD}geckopit-cli --submit{sb.RESET}")
        if head == unst_branch:
            if next_behind > 0:
                actions.append(f"🔀 Catch-up merge from {st_branch}: {sb.BOLD}git merge origin/{st_branch}{sb.RESET}")
            # Only recommend PR if commits are actually on remote (ahead == 0) and not in active PR
            if ahead == 0 and next_ahead > 0 and not pr.get('has_forward_pr'):
                actions.append(f"📤 Create Gitea Pull Request from {unst_branch} to {st_branch}: {sb.BOLD}geckopit-cli --submit{sb.RESET}")
        elif head == st_branch and unst_branch:
            if next_ahead > 0 and not pr.get('has_forward_pr'):
                actions.append(f"🔀 Unstable branch '{unst_branch}' has {next_ahead} unforwarded commit{'s' if next_ahead != 1 else ''} ready to forward.")
        # Check for incoming contributor submit request
        git_sr = sync.get("pool_sr")
        if not git_sr or git_sr.get("status") == "unsubmitted":
            git_sr = pool_submit.get_package_pool_submission_status(
                repo,
                target_project="openSUSE:Factory",
                pkg_dir=data.get('pkg_dir'),
                stable_branch=data.get('stable_branch', 'factory')
            )
        git_req = (git_sr.get("request") or {}) if git_sr else {}
        git_creator = git_req.get("creator")
        local_src_prj = pool_submit.resolve_source_obs_project(data.get('pkg_dir'), default="")
        is_git_contributor_sr = bool(git_sr and git_sr.get("status") == "pending" and pool_submit.is_incoming_contributor_request(git_req, local_source_project=local_src_prj))

        if is_git_contributor_sr:
            req_id = git_req.get("id") or git_sr.get("request_id")
            actions.append(f"📥 Review Contributor SR #{req_id} from {git_creator}: {sb.BOLD}osc rq show {req_id}{sb.RESET}")
        elif ver.get('needs_update'):
            target_v = u_latest if branch == 'next' and u_latest != '—' else u_stable
            p_dir = data.get('pkg_dir', '.')
            h_cand = get_upgrade_helper(p_dir)
            if h_cand and h_cand.name == "obs_scm":
                cur_rev = h_cand.get_current_revision(p_dir)
                guessed, err = sb.guess_update_revision(cur_rev, target_v)
                if guessed and not err:
                    target_v = guessed
            # Highlight existing PRs from contributors for this upgrade
            if pr.get('has_pr'):
                matching_prs = [p for p in pr.get('prs', []) if not p.get('is_forward') and p.get('base') == head]
                if matching_prs:
                    for p in matching_prs:
                        p_title = p.get("title", "")
                        actions.append(f"📥 Merge contributor PR #{p['number']} by @{p['author']}: {sb.BOLD}geckopit-cli --merge-pr {p['number']}{sb.RESET} (\"{p_title}\")")
            actions.append(f"⚙️  Run package upgrade: {sb.BOLD}geckopit-cli --upgrade {target_v}{sb.RESET}")
        try:
            p_dir = data.get('pkg_dir', '.')
            h_cand = get_upgrade_helper(p_dir)
            if h_cand and getattr(h_cand, "uses_obscpio", None) and h_cand.uses_obscpio():
                actions.append(f"⚠️  Migrate away from .obscpio (storing .obscpio in Git LFS is discouraged; migration to manual tar.xz highly recommended)")
        except Exception:
            pass

        try:
            p_dir = data.get('pkg_dir', '.')
            drifts = meson_drift.audit_meson_drift(p_dir)
            if drifts:
                d_summary = meson_drift.format_drift_short_summary(drifts)
                actions.append(f"{sb.YELLOW}{d_summary}{sb.RESET} (run {sb.BOLD}geckopit-cli --audit-deps{sb.RESET} for details)")
        except Exception:
            pass

    print(f"── {sb.BOLD}💡 Recommended Actions{sb.RESET} {'─'*46}")
    if actions:
        for a in actions:
            print(f"  • {a}")
    else:
        # Check if an in-flight SR or PR is in progress
        pool_sub = sync.get("pool_sr")
        if not pool_sub or pool_sub.get("status") == "unsubmitted":
            pool_sub = pool_submit.get_package_pool_submission_status(
                repo,
                target_project=None if is_osc else "openSUSE:Factory",
                source_project=sync.get('osc_project'),
                pkg_dir=data.get('pkg_dir'),
                stable_branch=data.get('stable_branch', 'factory')
            )
        matching_pr = next((p for p in pr.get('prs', []) if p.get('base') == (wt.get('head') or branch)), None)
        head = wt.get('head') or branch
        if head not in (st_branch, unst_branch) and matching_pr:
            tgt_repo = matching_pr.get("target_repo") or f"pool/{repo}"
            print(f"  {sb.GREEN}✅ Package is in sync. No action needed (PR #{matching_pr['number']} in-flight to {tgt_repo}).{sb.RESET}")
        elif pool_sub and pool_sub.get("status") == "accepted_pending_sync":
            req_id = pool_sub.get("request_id") or (pool_sub.get("request") or {}).get("id")
            tgt = pool_sub.get("target_project") or (pool_sub.get("request") or {}).get("target_project") or "openSUSE:Factory"
            sync_tgt = "central pool" if tgt == "openSUSE:Factory" else tgt
            print(f"  {sb.GREEN}✅ Package is in sync. No action needed (SR #{req_id} accepted in {tgt}, awaiting mirror sync to {sync_tgt}).{sb.RESET}")
        elif pool_sub and pool_sub.get("status") == "pending":
            req_id = pool_sub.get("request_id") or (pool_sub.get("request") or {}).get("id")
            tgt = pool_sub.get("target_project") or (pool_sub.get("request") or {}).get("target_project") or "openSUSE:Factory"
            st = pool_sub.get("state") or (pool_sub.get("request") or {}).get("state", "review")
            req = pool_sub.get("request") or {}
            creator = req.get("creator")
            obs_user = pool_submit.get_obs_user()
            if creator and creator != obs_user:
                print(f"  {sb.YELLOW}📥 Incoming Contributor SR #{req_id} ({st} from {creator} ➔ {tgt}) awaiting review.{sb.RESET}")
            else:
                print(f"  {sb.GREEN}✅ Package is in sync. No action needed (SR #{req_id} in {st} in {tgt}).{sb.RESET}")
        elif matching_pr:
            tgt_repo = matching_pr.get("target_repo") or f"pool/{repo}"
            print(f"  {sb.GREEN}✅ Package is in sync. No action needed (PR #{matching_pr['number']} in-flight to {tgt_repo}).{sb.RESET}")
        elif pr.get("has_forward_pr"):
            f_num = pr.get("forward_pr_id") or (pr.get("prs", [{}])[0].get("number") if pr.get("prs") else "")
            f_s = f" #{f_num}" if f_num else ""
            print(f"  {sb.GREEN}✅ Package is in sync. No action needed (Forward PR{f_s} in-flight).{sb.RESET}")
        else:
            print(f"  {sb.GREEN}✅ Package is fully in sync and up-to-date. No action needed!{sb.RESET}")
    print(f"{sb.BOLD}{'='*72}{sb.RESET}")


def run_single_package_dashboard(pkg_dir="."):
    pkg_name = sb.get_package_name_from_dir(pkg_dir)
    print(f"Inspecting package '{pkg_name}'...", file=sys.stderr)
    data = sb.check_single_package_full(pkg_dir)
    render_single_package_dashboard(data)
    try:
        sb.update_profile_cache_for_package(pkg_dir, data)
    except Exception:
        pass


def run_single_package_version(pkg_dir=".", branch=None):
    pkg_name = sb.get_package_name_from_dir(pkg_dir)
    print(f"Checking upstream versions for '{pkg_name}'...", file=sys.stderr)
    parent_dir = os.path.dirname(os.path.abspath(pkg_dir))
    prof = sb.load_geckopit_profile_config()
    st_b = prof.get("stable_branch", "factory") or "factory"
    unst_b = prof.get("unstable_branch", "next") or "next"
    ignored = prof.get("ignored_versions") or prof.get("ignored_unstable_versions", {})

    _, data = sb.check_repo_version(pkg_name, branch, st_b, unst_b, parent_dir, ignored)
    sr = pool_submit.get_package_pool_submission_status(pkg_name, target_project=None, pkg_dir=pkg_dir)
    sr_annot = ""
    if sr and sr.get("status") in ("pending", "accepted_pending_sync"):
        sr_id = sr.get("request_id") or (sr.get("request") or {}).get("id")
        if sr_id:
            sr_annot = f" {sb.CYAN}[SR #{sr_id} pending]{sb.RESET}"

    print(f"\n📦 {sb.BOLD}Package Upstream Version: {sb.CYAN}{pkg_name}{sb.RESET}")
    print(f"{sb.BOLD}{'='*60}{sb.RESET}")
    f_ver = data.get("factory_ver", "N/A")
    u_stable = data.get("upstream_stable", "N/A")
    n_ver = data.get("next_ver", "—")
    u_latest = data.get("upstream_latest", "—")

    if not branch or branch == "factory":
        if sb.is_version_newer(u_stable, f_ver, pkg_name):
            status = f"{sb.YELLOW}🔺 Update available: {f_ver} ➔ {u_stable}{sb.RESET}{sr_annot}"
        else:
            status = f"{sb.GREEN}✅ Up-to-date ({f_ver}){sb.RESET}"
        print(f"  Stable:        {status}")

    if not branch or branch == unst_b:
        if n_ver != "—":
            if sb.is_version_newer(u_latest, n_ver, pkg_name):
                status = f"{sb.YELLOW}🔺 Update available: {n_ver} ➔ {u_latest}{sb.RESET}"
            else:
                status = f"{sb.GREEN}✅ Up-to-date ({n_ver}){sb.RESET}"
            print(f"  Unstable:      {status}")
    print(f"{sb.BOLD}{'='*60}{sb.RESET}")


def run_single_package_forward(pkg_dir=".", show_pr=False, only_no_pr=False):
    pkg_name = sb.get_package_name_from_dir(pkg_dir)
    print(f"Checking forwarding status for '{pkg_name}'...", file=sys.stderr)
    parent_dir = os.path.dirname(os.path.abspath(pkg_dir))
    prof = sb.load_geckopit_profile_config()
    st_b = prof.get("stable_branch", "factory") or "factory"
    unst_b = prof.get("unstable_branch", "next") or "next"

    _, sync = sb.check_repo_sync(pkg_name, st_b, unst_b, parent_dir)
    _, pr = sb.check_repo_pr(pkg_name, st_b, unst_b, parent_dir)

    print(f"\n🔀 {sb.BOLD}Package Forwarding State: {sb.CYAN}{pkg_name}{sb.RESET}")
    print(f"{sb.BOLD}{'='*60}{sb.RESET}")
    next_ahead = sync.get("next_ahead", 0)
    next_behind = sync.get("next_behind", 0)

    print(f"  Commits Ahead (on next):    {sb.GREEN}{next_ahead}{sb.RESET}")
    print(f"  Commits Behind (factory):   {sb.RED if next_behind > 0 else sb.GREEN}{next_behind}{sb.RESET}")

    if next_behind > 0:
        b_s = 's' if next_behind != 1 else ''
        fwd = f"{sb.YELLOW}⚠️ Needs Catch-up Merge first ({next_behind} commit{b_s} behind){sb.RESET}"
    elif next_ahead > 0:
        a_s = 's' if next_ahead != 1 else ''
        if pr.get('has_forward_pr'):
            fwd_num = pr.get('number')
            pr_ref = f"PR #{fwd_num} pending" if fwd_num else "PR pending"
            fwd = f"{sb.GREEN}🔀 Ahead of {st_b} by {next_ahead} commit{a_s} ({pr_ref}){sb.RESET}"
        else:
            fwd = f"{sb.GREEN}✅ Ready to Forward (Clean, {next_ahead} commit{a_s} ahead){sb.RESET}"
    else:
        fwd = f"{sb.GREEN}✅ In Sync{sb.RESET}"
    print(f"  Forward Status:             {fwd}")

    if pr.get('has_pr'):
        prs = pr.get('prs', [])
        count = pr.get('count', len(prs)) or len(prs) or 1
        if count == 1:
            p = prs[0] if prs else {
                'number': pr.get('number'),
                'title': pr.get('title') or 'Pull Request',
                'url': pr.get('url'),
                'author': 'contributor',
                'base': 'factory',
                'is_forward': pr.get('has_forward_pr', False)
            }
            fwd_tag = f" {sb.GREEN}[Forward]{sb.RESET}" if p.get('is_forward') else ""
            p_title = p.get('title', '')
            p_author = p.get('author', 'unknown')
            p_base = p.get('base', 'factory')
            p_num = p.get('number') or pr.get('number')
            p_url = p.get('url') or pr.get('url') or ''
            print(f"  PR Pending:                 {sb.GREEN}Yes: PR #{p_num}{sb.RESET} by @{p_author}: \"{p_title}\" (➔ {p_base}){fwd_tag}")
            if p_url:
                print(f"                                   {p_url}")
        else:
            print(f"  PR Pending:                 {sb.GREEN}Yes ({count} Active PRs){sb.RESET}")
            for p in prs:
                fwd_tag = f" {sb.GREEN}[Forward]{sb.RESET}" if p.get('is_forward') else ""
                p_title = p.get('title', '')
                p_url = p.get('url', '')
                print(f"                              • PR #{p['number']} by @{p['author']}: \"{p_title}\" (➔ {p['base']}){fwd_tag}")
                if p_url:
                    print(f"                                {p_url}")
    else:
        print(f"  PR Pending:                 {sb.RED}No{sb.RESET}")
    print(f"{sb.BOLD}{'='*60}{sb.RESET}")


