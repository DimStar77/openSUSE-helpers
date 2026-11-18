#!/usr/bin/env python3
"""
Base package upgrade helper interface and data models.
Supports extensible strategies for various packaging patterns (OBS SCM, PyPI, Cargo, etc.).
"""

import abc
import os
import re
import shlex
import subprocess
import tempfile
import urllib.parse
from typing import Optional, Dict, Any, Callable, Set, List, Tuple

_rpm_devnull = None

def _silence_rpm_logging():
    global _rpm_devnull
    try:
        import rpm
        if _rpm_devnull is None or _rpm_devnull.closed:
            _rpm_devnull = open(os.devnull, "w", encoding="utf-8")
        rpm.setLogFile(_rpm_devnull)
    except Exception:
        pass



try:
    from sync_backend import _pure_rpmvercmp
except ImportError:
    try:
        from ..sync_backend import _pure_rpmvercmp
    except ImportError:
        def _pure_rpmvercmp(a, b):
            if a == b: return 0
            i, j = 0, 0
            len_a, len_b = len(a), len(b)
            while i < len_a or j < len_b:
                while (i < len_a and a[i] == "~") or (j < len_b and b[j] == "~"):
                    if i < len_a and a[i] == "~" and (j >= len_b or b[j] != "~"): return -1
                    if j < len_b and b[j] == "~" and (i >= len_a or a[i] != "~"): return 1
                    i += 1; j += 1
                while (i < len_a and a[i] == "^") or (j < len_b and b[j] == "^"):
                    if i < len_a and a[i] == "^" and (j >= len_b or b[j] != "^"): return 1 if j >= len_b else -1
                    if j < len_b and b[j] == "^" and (i >= len_a or a[i] != "^"): return -1 if i >= len_a else 1
                    i += 1; j += 1
                while i < len_a and not a[i].isalnum() and a[i] not in "~^": i += 1
                while j < len_b and not b[j].isalnum() and b[j] not in "~^": j += 1
                if i >= len_a and j >= len_b: return 0
                if i >= len_a: return -1 if b[j] != "~" else 1
                if j >= len_b: return 1 if a[i] != "~" else -1
                if a[i].isdigit():
                    seg_a_start = i
                    while i < len_a and a[i].isdigit(): i += 1
                    seg_a = a[seg_a_start:i]; is_num_a = True
                else:
                    seg_a_start = i
                    while i < len_a and a[i].isalpha(): i += 1
                    seg_a = a[seg_a_start:i]; is_num_a = False
                if b[j].isdigit():
                    seg_b_start = j
                    while j < len_b and b[j].isdigit(): j += 1
                    seg_b = b[seg_b_start:j]; is_num_b = True
                else:
                    seg_b_start = j
                    while j < len_b and b[j].isalpha(): j += 1
                    seg_b = b[seg_b_start:j]; is_num_b = False
                if is_num_a and not is_num_b: return 1
                if not is_num_a and is_num_b: return -1
                if is_num_a:
                    val_a = int(seg_a); val_b = int(seg_b)
                    if val_a != val_b: return 1 if val_a > val_b else -1
                else:
                    if seg_a != seg_b: return 1 if seg_a > seg_b else -1
            return 0


def _format_macro_version(val: str, target_ver: str) -> str:
    """
    Formats the target version to match the macro's existing formatting style
    (e.g. preserving leading 'v', preserving '-' before the last component, or '_' separators).
    """
    prefix = val[0] if val.startswith(("v", "V")) else ""
    val_body = val[1:] if val.startswith(("v", "V")) else val
    targ_clean_v = re.sub(r"^[vV](?=\d)", "", target_ver)

    if "-" in targ_clean_v:
        return f"{prefix}{targ_clean_v}"

    if "-" in val_body and "." in targ_clean_v:
        parts = targ_clean_v.rsplit(".", 1)
        return f"{prefix}{parts[0]}-{parts[1]}"

    if "_" in val_body and "." in targ_clean_v and "." not in val_body:
        return f"{prefix}{targ_clean_v.replace('.', '_')}"

    return f"{prefix}{targ_clean_v}"

def update_spec_version_content(
    spec_content: str,
    target_version: str,
    current_version: Optional[str] = None
) -> Tuple[str, List[str]]:
    """
    Updates the Version: declaration, any matching Source/Source<N> URL directory path segments,
    and any version-related macros (%define / %global) in spec_content.
    Returns (new_spec_content, list_of_change_descriptions).
    """
    if not current_version:
        vm = re.search(r"^Version:\s*(\S+)", spec_content, re.MULTILINE | re.IGNORECASE)
        if not vm:
            return spec_content, []
        current_version = vm.group(1).strip()

    # Clean version strings (strip leading v, strip release/snapshot suffixes for component extraction)
    curr_clean = re.sub(r"^v(?=\d)", "", current_version.strip())
    targ_clean = re.sub(r"^v(?=\d)", "", target_version.strip())

    curr_base = re.split(r"[+~^]", curr_clean)[0]
    targ_base = re.split(r"[+~^]", targ_clean)[0]

    curr_parts = curr_base.split(".")
    curr_major = curr_parts[0] if curr_parts else ""
    curr_minor = curr_parts[1] if len(curr_parts) > 1 else ""
    curr_major_minor = f"{curr_major}.{curr_minor}" if curr_minor else ""

    targ_parts = targ_base.split(".")
    targ_major = targ_parts[0] if targ_parts else ""
    targ_minor = targ_parts[1] if len(targ_parts) > 1 else ""
    targ_major_minor = f"{targ_major}.{targ_minor}" if targ_minor else ""

    changes: List[str] = []

    # 1. Update Version: tag
    # In RPM, the Version: tag cannot contain hyphens ('-') as '-' is reserved as the delimiter
    # between Version and Release (e.g. name-version-release.rpm).
    # Translate any hyphen in target_version to a dot for RPM Version.
    target_rpm_version = target_version.replace("-", ".")

    def _repl_ver(m):
        return f"{m.group(1)}{target_rpm_version}"

    new_content, count = re.subn(
        r"^(Version:\s*)\S+",
        _repl_ver,
        spec_content,
        count=1,
        flags=re.MULTILINE | re.IGNORECASE
    )
    if count:
        changes.append(f"Version: {current_version} ➔ {target_rpm_version}")

    lines = new_content.splitlines()
    new_lines = []

    # Identify macros referenced in Source lines
    source_lines = [l for l in lines if re.match(r"^Source\d*:\s*", l, re.IGNORECASE)]
    source_macros = set()
    for sl in source_lines:
        for m in re.finditer(r"%\{?([a-zA-Z0-9_]+)\}?", sl):
            source_macros.add(m.group(1))

    # Helper to determine target replacement for a version segment
    def _get_target_dir_segment(seg: str) -> Optional[str]:
        has_v = seg.startswith("v") and len(seg) > 1 and seg[1].isdigit()
        raw_seg = seg[1:] if has_v else seg

        if curr_major_minor and raw_seg == curr_major_minor:
            # Check GNOME 40+ transition (e.g. 3.38 -> 40)
            if targ_major.isdigit() and int(targ_major) >= 40 and (not curr_major.isdigit() or int(curr_major) < 40):
                rep = targ_major
            else:
                rep = targ_major_minor
            if rep and rep != raw_seg:
                return f"v{rep}" if has_v else rep

        if curr_major.isdigit() and int(curr_major) >= 40 and raw_seg == curr_major:
            if targ_major and targ_major != raw_seg:
                return f"v{targ_major}" if has_v else targ_major

        return None

    for line in lines:
        # Check Source / Source<N> lines
        sm = re.match(r"^(Source\d*:\s*)(\S+)(.*)$", line, re.IGNORECASE)
        if sm:
            tag, url, trailing = sm.group(1), sm.group(2), sm.group(3)
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme and parsed.netloc:
                segs = parsed.path.split("/")
                dir_segs = segs[:-1]
                updated = False
                new_dir_segs = list(dir_segs)
                for idx, seg in enumerate(dir_segs):
                    target_seg = _get_target_dir_segment(seg)
                    if target_seg:
                        new_dir_segs[idx] = target_seg
                        updated = True
                        tag_name = tag.split(":")[0].strip()
                        changes.append(f"{tag_name} URL path segment: {seg} ➔ {target_seg}")
                if updated:
                    new_path = "/".join(new_dir_segs + [segs[-1]])
                    new_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, new_path, parsed.query, parsed.fragment))
                    line = f"{tag}{new_url}{trailing}"

        # Check macro definitions (%define / %global)
        dm = re.match(r"^(%(?:define|global)\s+([a-zA-Z0-9_]+)\s+)(\S+)(.*)$", line)
        if dm:
            prefix, var_name, val, trailing = dm.group(1), dm.group(2), dm.group(3), dm.group(4)
            # Never touch ABI/soname macros
            if not any(sub in var_name.lower() for sub in ("sover", "soname", "so_major", "somajor", "abi")):
                val_clean = re.sub(r"^[vV](?=\d)", "", val.strip())
                curr_clean_val = re.sub(r"^[vV](?=\d)", "", current_version.strip())

                if var_name in source_macros:
                    # Check if macro represents the full version (e.g. %define srcver 1.4.4-5 for Version: 1.4.4.5)
                    norm_val = re.sub(r"[-_]", ".", val_clean)
                    norm_curr = re.sub(r"[-_]", ".", curr_clean_val)
                    is_full_ver_macro = (norm_val == norm_curr)
                    if not is_full_ver_macro:
                        try:
                            is_full_ver_macro = (
                                _pure_rpmvercmp(val_clean, curr_clean_val) == 0
                                and len(norm_val.split(".")) == len(norm_curr.split("."))
                            )
                        except Exception:
                            pass

                    if is_full_ver_macro:
                        rep = _format_macro_version(val, target_version)
                        if rep and rep != val:
                            changes.append(f"Macro %{var_name}: {val} ➔ {rep}")
                            line = f"{prefix}{rep}{trailing}"
                    else:
                        rep = _get_target_dir_segment(val)
                        if rep and rep != val:
                            changes.append(f"Macro %{var_name}: {val} ➔ {rep}")
                            line = f"{prefix}{rep}{trailing}"
                elif var_name.lower() in ("base_ver", "basever", "base_version", "_version"):
                    rep = _get_target_dir_segment(val)
                    if rep and rep != val:
                        changes.append(f"Macro %{var_name}: {val} ➔ {rep}")
                        line = f"{prefix}{rep}{trailing}"

        new_lines.append(line)

    final_content = "\n".join(new_lines)
    if spec_content.endswith("\n"):
        final_content += "\n"

    return final_content, changes

class UpgradeResult:
    """Encapsulates the outcome of a package upgrade operation."""
    def __init__(
        self,
        success: bool,
        message: str,
        package_name: str = "",
        old_version: Optional[str] = None,
        new_version: Optional[str] = None,
        old_revision: Optional[str] = None,
        new_revision: Optional[str] = None,
        diff_files: Optional[Dict[str, str]] = None,
        has_retrospective_news: bool = False,
        has_obscpio_warning: bool = False,
        removed_files: Optional[List[str]] = None,
        fixed_meson_drifts: Optional[List[Dict]] = None
    ):
        self.success = success
        self.message = message
        self.package_name = package_name
        self.old_version = old_version
        self.new_version = new_version
        self.old_revision = old_revision
        self.new_revision = new_revision
        self.diff_files = diff_files or {}
        self.has_retrospective_news = has_retrospective_news
        self.has_obscpio_warning = has_obscpio_warning
        self.removed_files = removed_files or []
        self.fixed_meson_drifts = fixed_meson_drifts or []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "message": self.message,
            "package_name": self.package_name,
            "old_version": self.old_version,
            "new_version": self.new_version,
            "old_revision": self.old_revision,
            "new_revision": self.new_revision,
            "diff_files": self.diff_files,
            "has_retrospective_news": self.has_retrospective_news,
            "has_obscpio_warning": self.has_obscpio_warning,
            "removed_files": self.removed_files
        }

class BaseUpgradeHelper(abc.ABC):
    """
    Abstract Base Class for package upgrade engines in openSUSE/Geckopit.
    Subclasses handle different packaging patterns (e.g. OBS SCM service, PyPI, Cargo, Git tag).
    """
    name: str = "base"
    description: str = "Base package upgrade helper"

    def __init__(self, package_dir: str):
        self.package_dir = os.path.abspath(package_dir)

    @classmethod
    @abc.abstractmethod
    def can_handle(cls, package_dir: str) -> bool:
        """Determines if this upgrade helper is suitable for the package at package_dir."""
        pass

    @classmethod
    @abc.abstractmethod
    def get_current_revision(cls, package_dir: str) -> Optional[str]:
        """Extracts the active revision or version string declared in the package."""
        pass

    @abc.abstractmethod
    def execute_upgrade(
        self,
        target_revision: Optional[str] = None,
        dry_run: bool = False,
        on_log: Optional[Callable[[str], None]] = None
    ) -> UpgradeResult:
        """
        Executes the upgrade pipeline for this package.
        """
        pass

    def ensure_gitignore_pattern(self, pattern: str = "osc-collab.*") -> bool:
        """Ensures a pattern (e.g. osc-collab.*) is present in .gitignore so review files are ignored."""
        gitignore_path = os.path.join(self.package_dir, ".gitignore")
        if os.path.isfile(gitignore_path):
            try:
                with open(gitignore_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
                regex = r"^\s*" + re.escape(pattern).replace(r"\*", r".*") + r"\s*$"
                if not re.search(regex, content, re.MULTILINE):
                    with open(gitignore_path, "a", encoding="utf-8") as f:
                        if content and not content.endswith("\n"):
                            f.write("\n")
                        f.write(f"{pattern}\n")
                    return True
            except OSError:
                pass
        return False

    @classmethod
    def update_spec_version_content(
        cls,
        spec_content: str,
        target_version: str,
        current_version: Optional[str] = None
    ) -> Tuple[str, List[str]]:
        """Updates Version tag, matching Source URL directory path segments, and version macros."""
        return update_spec_version_content(spec_content, target_version, current_version)

    @classmethod
    def get_command_line(cls, target_revision: Optional[str] = None) -> str:
        """Returns the CLI command line string to run this helper in a terminal."""
        if target_revision:
            return f"geckopit-upgrade {shlex.quote(target_revision)}"
        return "geckopit-upgrade"

    @classmethod
    def get_referenced_files(
        cls,
        spec_path: Optional[str] = None,
        spec_content: Optional[str] = None
    ) -> Set[str]:
        """
        Extracts the set of source and patch filenames referenced by a .spec file.
        Uses librpm (ts.parseSpec) if available, falling back to regex and macro expansion.
        """
        referenced: Set[str] = set()

        temp_spec = None
        target_path = spec_path
        if not target_path and spec_content:
            try:
                tf = tempfile.NamedTemporaryFile("w", suffix=".spec", delete=False, encoding="utf-8")
                tf.write(spec_content)
                tf.close()
                temp_spec = tf.name
                target_path = temp_spec
            except Exception:
                pass

        if target_path and os.path.isfile(target_path):
            try:
                import rpm
                _silence_rpm_logging()
                ts = rpm.TransactionSet()
                parsed_spec = ts.parseSpec(target_path)
                for item in parsed_spec.sources:
                    url_or_path = item[0]
                    parsed = urllib.parse.urlparse(url_or_path)
                    frag = parsed.fragment.lstrip("/")
                    if frag and not frag.startswith("%"):
                        fname = os.path.basename(frag)
                    else:
                        fname = os.path.basename(parsed.path) if parsed.path else os.path.basename(url_or_path)
                    if fname and not fname.startswith("%"):
                        referenced.add(fname)
            except Exception:
                pass
            finally:
                if temp_spec and os.path.isfile(temp_spec):
                    try:
                        os.remove(temp_spec)
                    except OSError:
                        pass

        if referenced:
            return referenced

        # Fallback to regex and macro expansion
        content = spec_content
        if content is None and spec_path and os.path.isfile(spec_path):
            try:
                with open(spec_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
            except OSError:
                return referenced

        if content:
            referenced = cls._extract_referenced_files_fallback(content)

        return referenced

    @classmethod
    def _extract_referenced_files_fallback(cls, content: str) -> Set[str]:
        macros: Dict[str, str] = {}
        for line in content.splitlines():
            line = line.strip()
            if line.startswith("#"):
                continue
            m_def = re.match(r"^%(?:define|global)\s+([a-zA-Z0-9_]+)(?:\([^\)]*\))?\s+(.*)$", line)
            if m_def:
                macros[m_def.group(1)] = m_def.group(2).strip()
                continue
            m_tag = re.match(r"^(Name|Version|Release):\s*(.*)$", line, re.IGNORECASE)
            if m_tag:
                macros[m_tag.group(1).lower()] = m_tag.group(2).strip()

        # Expand macros against each other
        for _ in range(5):
            changed = False
            for k in list(macros.keys()):
                val = macros[k]
                for ok, ov in macros.items():
                    if k == ok:
                        continue
                    pattern = r"%\{?" + re.escape(ok) + r"\}?"
                    new_val = re.sub(pattern, lambda m, repl=ov: repl, val, flags=re.IGNORECASE)
                    if new_val != val:
                        macros[k] = new_val
                        val = new_val
                        changed = True
            if not changed:
                break

        files: Set[str] = set()
        for line in content.splitlines():
            line = line.strip()
            if line.startswith("#"):
                continue
            m_src = re.match(r"^(?:Source\d*|Patch\d*)\s*:\s*(\S+)", line, re.IGNORECASE)
            if m_src:
                raw = m_src.group(1).strip()
                val = raw
                for _ in range(5):
                    ch = False
                    for k, v in macros.items():
                        pat = r"%\{?" + re.escape(k) + r"\}?"
                        nv = re.sub(pat, lambda m, repl=v: repl, val, flags=re.IGNORECASE)
                        if nv != val:
                            val = nv
                            ch = True
                    if not ch:
                        break
                parsed = urllib.parse.urlparse(val)
                frag = parsed.fragment.lstrip("/")
                if frag and not frag.startswith("%"):
                    fname = os.path.basename(frag)
                else:
                    fname = os.path.basename(parsed.path) if parsed.path else os.path.basename(val)
                if fname and not fname.startswith("%"):
                    files.add(fname)

        return files

    def clean_obsolete_files(
        self,
        obsolete_files: Any,
        on_log: Optional[Callable[[str], None]] = None
    ) -> List[str]:
        """
        Cleans obsolete files no longer referenced by the package.
        Safely removes them from disk and informs osc if within an osc checkout.
        Guards against deleting packaging metadata (.spec, .changes, _service) and hidden files.
        Enforces strict path confinement to prevent directory traversal or absolute path deletion.
        """
        log = on_log or (lambda msg: None)
        removed = []
        is_osc = os.path.isdir(os.path.join(self.package_dir, ".osc"))
        norm_pkg_dir = os.path.normpath(self.package_dir)

        for fname in sorted(obsolete_files):
            # Guard against directory traversal, absolute paths, or non-string input
            if not isinstance(fname, str) or not fname:
                continue
            if os.path.basename(fname) != fname or "/" in fname or "\\" in fname:
                continue
            if fname.startswith(".") or fname.endswith((".spec", ".changes", "_service")) or fname == "_constraints":
                continue

            full_path = os.path.normpath(os.path.join(self.package_dir, fname))
            if os.path.dirname(full_path) != norm_pkg_dir:
                continue

            if not os.path.isfile(full_path) and not os.path.islink(full_path):
                continue

            if is_osc:
                try:
                    subprocess.run(
                        ["osc", "rm", "-f", fname],
                        cwd=self.package_dir,
                        capture_output=True,
                        check=False
                    )
                except Exception:
                    pass

            if os.path.isfile(full_path):
                try:
                    os.remove(full_path)
                    removed.append(fname)
                    log(f"Removed obsolete file: {fname}")
                except OSError as e:
                    log(f"Warning: Could not remove obsolete file {fname}: {e}")
            elif fname not in removed:
                removed.append(fname)
                log(f"Removed obsolete file: {fname}")

        return removed
