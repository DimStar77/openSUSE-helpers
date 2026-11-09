#!/usr/bin/env python3
"""
Geckopit Package Upgrade Helpers Package.
Provides registry, strategy dispatch, and changelog formatting for packaging pipelines.
"""

from typing import Optional, List, Type
from .base import BaseUpgradeHelper, UpgradeResult, update_spec_version_content
from .obs_scm import ObsScmUpgradeHelper, get_service_mode
from .tarball import TarballUpgradeHelper
from .changelog import (
    CHANGELOG_WRAP_WIDTH,
    wrap_bullet,
    format_changelog_entry,
    build_changelog_from_items,
    remove_patch_from_spec,
    check_retrospective_news_changes,
    extract_appstream_notes,
    APPSTREAM_XML_REGEX,
    is_date_line,
    is_release_header_line,
    BaseChangelogStrategy,
    GnomeNewsStrategy,
    MarkdownChangelogStrategy,
    FallbackChangelogStrategy,
    detect_strategy,
    discover_upstream_repo_url,
    fetch_remote_release_notes,
    find_spec_upstream_changelog_url,
    fetch_url_content,
    expand_spec_macros,
    clean_remote_release_markdown,
    parse_repo_coordinates,
)

# Registry of upgrade helpers in order of evaluation
_REGISTERED_HELPERS: List[Type[BaseUpgradeHelper]] = [
    ObsScmUpgradeHelper,
    TarballUpgradeHelper,
]

def register_upgrade_helper(helper_cls: Type[BaseUpgradeHelper]):
    """Registers an upgrade helper class in the engine registry."""
    if helper_cls not in _REGISTERED_HELPERS:
        _REGISTERED_HELPERS.append(helper_cls)

def list_upgrade_helpers() -> List[Type[BaseUpgradeHelper]]:
    """Returns a list of all registered upgrade helper classes."""
    return list(_REGISTERED_HELPERS)

def get_upgrade_helper(package_dir: str, helper_name: Optional[str] = None) -> Optional[BaseUpgradeHelper]:
    """
    Detects and returns an instantiated upgrade helper for the given package directory.
    If helper_name is specified, selects that helper class explicitly.
    """
    for helper_cls in _REGISTERED_HELPERS:
        if helper_name and helper_cls.name != helper_name:
            continue
        if helper_name or helper_cls.can_handle(package_dir):
            return helper_cls(package_dir)
    return None

__all__ = [
    "BaseUpgradeHelper",
    "UpgradeResult",
    "update_spec_version_content",
    "ObsScmUpgradeHelper",
    "get_service_mode",
    "TarballUpgradeHelper",
    "register_upgrade_helper",
    "list_upgrade_helpers",
    "get_upgrade_helper",
    "CHANGELOG_WRAP_WIDTH",
    "wrap_bullet",
    "format_changelog_entry",
    "build_changelog_from_items",
    "remove_patch_from_spec",
    "check_retrospective_news_changes",
    "extract_appstream_notes",
    "APPSTREAM_XML_REGEX",
    "is_date_line",
    "is_release_header_line",
    "BaseChangelogStrategy",
    "GnomeNewsStrategy",
    "MarkdownChangelogStrategy",
    "FallbackChangelogStrategy",
    "detect_strategy",
    "discover_upstream_repo_url",
    "fetch_remote_release_notes",
    "find_spec_upstream_changelog_url",
    "fetch_url_content",
    "expand_spec_macros",
    "clean_remote_release_markdown",
    "parse_repo_coordinates",
]
