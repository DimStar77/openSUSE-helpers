"""CLI package upgrade engine handler."""

import os
import sys
import re
import json
from typing import Optional, Tuple

import sync_backend as sb
from upgrade import get_upgrade_helper, list_upgrade_helpers


def resolve_auto_upgrade_revision(pkg_dir, helper):
    """
    Automatically detects the target upstream release version and formats the target revision
    matching the Geckopit GUI one-click upgrade behavior.
    Returns: (guessed_revision, upstream_version, error_message)
    """
    pkg_name = sb.get_package_name_from_dir(pkg_dir)
    wt = sb.check_worktree_status(pkg_dir)
    head = wt.get("head") or "unknown"
    prof = sb.load_geckopit_profile_config()
    st_branch = prof.get("stable_branch", "factory") or "factory"
    unst_branch = prof.get("unstable_branch", "next") or "next"

    ver_info = None
    try:
        prof_info = sb.get_workspace_profile_for_path(pkg_dir)
        if prof_info:
            prof_name, _, _ = prof_info
            cache_path = sb.get_profile_cache_path(prof_name)
            if cache_path.exists():
                with open(cache_path, "r", encoding="utf-8") as f:
                    cache_data = json.load(f)
                    pkg_entry = (
                        cache_data.get("package_data", {}).get(pkg_name)
                        or next((v for k, v in cache_data.get("package_data", {}).items() if k == pkg_name or k.endswith(f"/{pkg_name}")), {})
                    )
                    ver_info = pkg_entry.get("version")
    except Exception:
        pass

    if not ver_info or ver_info.get("status") != "success":
        try:
            parent_dir = os.path.dirname(pkg_dir)
            ignored = prof.get("ignored_versions") or prof.get("ignored_unstable_versions", {})
            _, ver_info = sb.check_repo_version(pkg_name, None, st_branch, unst_branch, parent_dir, ignored, skip_fetch=True)
        except Exception:
            pass

    if ver_info:
        u_latest = ver_info.get("upstream_latest")
        u_stable = ver_info.get("upstream_stable")
        if head == unst_branch or head == "next":
            target_v = u_latest if (u_latest and u_latest not in ("—", "N/A")) else u_stable
        else:
            target_v = u_stable if (u_stable and u_stable not in ("—", "N/A")) else u_latest

        if target_v and target_v not in ("—", "N/A"):
            if helper and helper.name == "tarball":
                clean_v = re.sub(r"^v(?=\d)", "", target_v.strip())
                return clean_v, target_v, None
            elif helper and helper.name == "obs_scm":
                cur_rev = helper.get_current_revision(pkg_dir)
                guessed, err = sb.guess_update_revision(cur_rev, target_v)
                if guessed and not err:
                    return guessed, target_v, None
                else:
                    return target_v, target_v, err
            return target_v, target_v, None

    return None, None, "No upstream release version found in release-monitoring"


def run_package_upgrade(pkg_dir=".", revision=None, dry_run=False):
    pkg_dir = os.path.abspath(pkg_dir)
    helper = get_upgrade_helper(pkg_dir)
    if not helper:
        print(f"\033[1;31m[Error]\033[0m No compatible upgrade helper detected for directory: {pkg_dir}", file=sys.stderr)
        print("Available engines:")
        for h in list_upgrade_helpers():
            print(f"  • {h.name} - {h.description}")
        return 1

    pkg_name = sb.get_package_name_from_dir(pkg_dir)
    auto_detected = False
    source_ver = None

    if not revision or revision.strip() == "@PARENT_TAG@":
        guessed_rev, target_v, err = resolve_auto_upgrade_revision(pkg_dir, helper)
        if guessed_rev:
            revision = guessed_rev
            auto_detected = True
            source_ver = target_v
        elif not revision:
            if helper.name == "obs_scm":
                revision = "@PARENT_TAG@"
            else:
                print(f"\033[1;31m[Error]\033[0m Could not determine upstream version for {pkg_name}: {err}", file=sys.stderr)
                print("Please provide a target version: geckopit-cli --upgrade <version>", file=sys.stderr)
                return 1
    elif helper.name == "obs_scm":
        cur_rev = helper.get_current_revision(pkg_dir)
        guessed, err = sb.guess_update_revision(cur_rev, revision)
        if guessed and not err and guessed != revision:
            revision = guessed

    if helper.name == "tarball":
        target_label = "Target Version:"
        if auto_detected:
            rev_display = f"{revision} (auto-detected from upstream release {source_ver})"
        else:
            rev_display = revision if revision else "latest upstream release"
    else:
        target_label = "Target Revision:"
        if auto_detected:
            rev_display = f"{revision} (auto-detected from upstream release {source_ver})"
        else:
            rev_display = revision if revision else "@PARENT_TAG@ (default)"

    print(f"\033[1;34m=>\033[0m \033[1mGeckopit Package Upgrade\033[0m: \033[1;37m{pkg_name}\033[0m")
    print(f"\033[1;34m=>\033[0m Engine: \033[1;32m{helper.name}\033[0m ({helper.description})")
    print(f"\033[1;34m=>\033[0m {target_label} \033[1;33m{rev_display}\033[0m")
    if dry_run:
        print("\033[1;33m=> Mode: DRY-RUN (no files will be modified)\033[0m")

    result = helper.execute_upgrade(
        target_revision=revision,
        dry_run=dry_run,
        on_log=lambda m: print(f"   \033[0;37m{m}\033[0m")
    )

    print()
    if result.success:
        print(f"\033[1;32m=> Upgrade Succeeded:\033[0m {result.message}")
        if getattr(result, "removed_files", None):
            print("   \033[1mCleaned obsolete files:\033[0m")
            for rf in result.removed_files:
                print(f"     • {rf}")
        if getattr(result, "fixed_meson_drifts", None):
            build_systems = {d.get("build_system") for d in result.fixed_meson_drifts if d.get("build_system")}
            if len(build_systems) == 1:
                bs = list(build_systems)[0]
                sys_label = "CMake" if bs == "cmake" else ("Autotools" if bs == "autotools" else ("Python" if bs == "python" else "Meson"))
            else:
                sys_label = "build"
            print("   \033[1mSynced " + sys_label + " dependencies:\033[0m")
            for fd in result.fixed_meson_drifts:
                decl = fd.get("fixed_declaration") or f"{fd['package']} >= {fd['upstream_version']}"
                print(f"     • {decl}")
        if result.diff_files:
            print("   \033[1mReview files generated:\033[0m")
            for df in result.diff_files.keys():
                print(f"     • {df}")
        if result.has_retrospective_news:
            print("   \033[1;33m⚠️  Notice:\033[0m Upstream NEWS diff contains additions to older release sections. Please inspect 'osc-collab.NEWS' if past .changes entries should be annotated.")
        if getattr(result, "has_obscpio_warning", False):
            print("   \033[1;33m⚠️  Notice:\033[0m Package uses buildtime obscpio in a git-managed repository. Storing .obscpio in Git LFS is discouraged; migrating away from obscpio (e.g. via migrate_service.sh to manual tar.xz) is highly recommended.")

        # Summary badge
        summary_parts = []
        if getattr(result, "old_version", None) and getattr(result, "new_version", None):
            summary_parts.append(f"version {result.old_version} ➔ {result.new_version}")
        elif getattr(result, "new_version", None):
            summary_parts.append(f"version {result.new_version}")

        num_removed = len(getattr(result, "removed_files", []) or [])
        if num_removed > 0:
            summary_parts.append(f"{num_removed} obsolete file{'s' if num_removed != 1 else ''} cleaned")

        num_diffs = len(result.diff_files or {})
        if num_diffs > 0:
            summary_parts.append(f"{num_diffs} review diff{'s' if num_diffs != 1 else ''} generated")
        num_meson_fixed = len(getattr(result, "fixed_meson_drifts", []) or [])
        if num_meson_fixed > 0:
            build_systems = {d.get("build_system") for d in result.fixed_meson_drifts if d.get("build_system")}
            if len(build_systems) == 1:
                bs = list(build_systems)[0]
                sys_label = "CMake" if bs == "cmake" else ("Autotools" if bs == "autotools" else ("Python" if bs == "python" else "Meson"))
            else:
                sys_label = "build"
            summary_parts.append(f"{num_meson_fixed} {sys_label} dep{'s' if num_meson_fixed != 1 else ''} synced")

        if summary_parts:
            print(f"   \033[1;36m✨ Summary:\033[0m {', '.join(summary_parts)}")

        try:
            sb.update_profile_cache_for_package(pkg_dir)
        except Exception:
            pass
        return 0
    else:
        print(f"\033[1;31m=> Upgrade Failed:\033[0m {result.message}", file=sys.stderr)
        return 1


