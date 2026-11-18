#!/usr/bin/env python3
"""
openSUSE Package Changelog Formatter Library.
Provides strict 79-column multi-level bullet wrapping, strategy-based upstream
NEWS/ChangeLog parsing, and contributor/CVE sanitization.
Shared across all Geckopit upgrade engines and standalone packaging tools.
"""

import re
import textwrap
from abc import ABC, abstractmethod
from html.parser import HTMLParser
from typing import Optional, List, Tuple

CHANGELOG_WRAP_WIDTH = 79
APPSTREAM_XML_REGEX = re.compile(r'(metainfo|appdata)\.xml(?:\.in)*$', re.IGNORECASE)

CHANGELOG_CANDIDATES = [
    "NEWS",
    "NEWS.md",
    "NEWS.rst",
    "NEWS.txt",
    "RELEASES.md",
    "RELEASE_NOTES.md",
    "releasenotes.txt",
    "CHANGELOG.md",
    "CHANGELOG.rst",
    "CHANGELOG",
    "ChangeLog",
    "HISTORY.md",
    "HISTORY.rst",
    "HISTORY.txt",
    "HISTORY",
]

RE_DOC_TITLE = re.compile(
    r"^#*\s*(history(?:\s+of\s+versions?)?|changelog|news|release\s*notes|releases|what'?s\s+new|what'?s\s+changed)\s*#*$",
    re.IGNORECASE
)

# Pre-compiled regular expressions for detecting release section headers in NEWS/ChangeLog files
RE_RELEASE_HEADER = re.compile(
    r"^(news|new|what'?s\s+new|changes|overview\s+of\s+changes)\s+(in|leading\s+to)\s+.*|^release\s+(in|of|\d+).*",
    re.IGNORECASE
)
RE_VER_HEADER = re.compile(
    r'^([a-zA-Z0-9_\-]+\s+)?(version\s+|release\s+)?v?\d+[\d._rcbetalpha+-]*'
    r'(?:'
    r'\s*[:]\s*(?:["\'][^"\']+["\'])?\s*|'
    r'\s*\([^)]+\)\s*|'
    r'\s*[-–—]\s*.*|'
    r'\s+\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s*'
    r')?$',
    re.IGNORECASE
)
_MONTHS = r'(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)'
_DAYS = r'(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun)'
_DATE_PREFIX = r'(?:released\s*(?:on\s+)?|release\s*date\s*|date\s*)[:\-–]?'
_TIME_TZ = r'(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:UTC|GMT|Z|[+-]\d{2,4}))?)?'

RE_DATE_HEADER = re.compile(
    rf'^(?:'
    rf'{_DATE_PREFIX}\s*.*|'
    rf'{_DAYS}[,\s]+(?:{_MONTHS}[.\s]+(?:the\s+)?\d{{1,2}}(?:st|nd|rd|th)?|\d{{1,2}}(?:st|nd|rd|th)?[-.\s]+(?:of\s+)?{_MONTHS})[-,\s]+\d{{4}}[:.]?|'
    rf'{_DAYS}\s+{_MONTHS}\s+\d{{1,2}}\s+\d{{1,2}}:\d{{2}}:\d{{2}}(?:\s+[A-Z0-9+-]+)?\s+\d{{4}}|'
    rf'(?:{_MONTHS}[.\s]+(?:the\s+)?\d{{1,2}}(?:st|nd|rd|th)?[-,\s]+|\d{{1,2}}(?:st|nd|rd|th)?[-.\s]+(?:of\s+)?{_MONTHS}[-,\s]+)\d{{4}}[:.]?|'
    rf'{_MONTHS}[,\s]+\d{{4}}[:.]?|'
    rf'\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}{_TIME_TZ}[:.]?|'
    rf'\d{{1,2}}[-/.]\d{{1,2}}[-/.]\d{{4}}{_TIME_TZ}[:.]?|'
    rf'\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}\s+.*<[^>]+>'
    rf')$',
    re.IGNORECASE
)
RE_UNDERLINE = re.compile(r'^[=\-~_]{2,}$')
_DATE_SPEC = (
    rf"(?:"
    rf"(?:{_DAYS}[,\s]+)?"
    rf"(?:"
    rf"{_MONTHS}[.\s]+\d{{1,2}}(?:st|nd|rd|th)?[-,\s]+\d{{4}}|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?[-.\s]+(?:of\s+)?{_MONTHS}[-,\s]+\d{{4}}|"
    rf"{_MONTHS}[,\s]+\d{{4}}|"
    rf"\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|"
    rf"\d{{1,2}}[-/.]\d{{1,2}}[-/.]\d{{4}}"
    rf")"
    rf")"
)

RE_DATE_VER_HEADER = re.compile(
    rf"^{_DATE_SPEC}\s*[:\-–—]\s*([a-zA-Z0-9_\-]+\s+)?(version\s+|release\s+)?v?\d+[\d._rcbetalpha+-]*\s*$",
    re.IGNORECASE
)

RE_BULLET = re.compile(r'^(\s*)([*•\-+o])\s+(.*)')


def is_date_line(line_content: str, stripped_text: str) -> bool:
    """Detects whether a line in an upstream NEWS diff represents a release date header."""
    if not stripped_text or RE_BULLET.match(line_content):
        return False
    clean = stripped_text.strip("()[]~- ")
    return bool(RE_DATE_HEADER.match(clean))


def is_release_header_line(line_content: str, stripped_text: str) -> bool:
    """
    Detects whether a line in an upstream NEWS/ChangeLog/HISTORY diff represents a release section header.
    Conservative fallback implementation used when no specialized strategy is active.
    """
    if not stripped_text:
        return False
    if RE_DOC_TITLE.match(stripped_text):
        return False
    if re.search(r'\b(?:CVE|GHSA)-\d+', stripped_text, re.IGNORECASE):
        return False

    m = RE_BULLET.match(line_content)
    if not m:
        clean_markdown = stripped_text.lstrip("#").strip()
        clean_bracket = re.sub(r"^\[([^\]]+)\]", r"\g<1>", clean_markdown)
        return bool(
            RE_RELEASE_HEADER.match(clean_markdown)
            or RE_VER_HEADER.match(clean_markdown)
            or RE_VER_HEADER.match(clean_bracket)
            or RE_DATE_VER_HEADER.match(clean_markdown)
            or RE_DATE_VER_HEADER.match(clean_bracket)
        )

    # Indented bullets are sub-items, never release section headers
    if len(m.group(1)) > 0:
        return False

    text = m.group(3).strip()
    if not text or text.startswith(('#', '!', 'gh#', 'glgo#', 'bgo#')):
        return False

    clean_bracket = re.sub(r"^\[([^\]]+)\]", r"\g<1>", text)
    return bool(
        RE_RELEASE_HEADER.match(text)
        or RE_VER_HEADER.match(text)
        or RE_VER_HEADER.match(clean_bracket)
        or RE_DATE_VER_HEADER.match(text)
        or RE_DATE_VER_HEADER.match(clean_bracket)
    )


def wrap_bullet(text: str, level: int = 1, width: int = CHANGELOG_WRAP_WIDTH) -> str:
    """
    Wraps bullet point text strictly at width characters with level-specific prefixes:
      Level 0: '- '       (continuation: '  ')
      Level 1: '  * '     (continuation: '    ')
      Level 2: '    + '   (continuation: '      ')
      Level 3: '      - ' (continuation: '        ')
    """
    if level == 0:
        prefix = "- "
        cont = "  "
    elif level == 1:
        prefix = "  * "
        cont = "    "
    elif level == 2:
        prefix = "    + "
        cont = "      "
    else:
        prefix = "      - "
        cont = "        "

    wrapper = textwrap.TextWrapper(
        width=width,
        initial_indent=prefix,
        subsequent_indent=cont,
        break_long_words=False,
        break_on_hyphens=False
    )
    return wrapper.fill(text)


def clean_trailing_issue_ref(text: str) -> str:
    """
    Strips parenthesized issue tracker references like (#6705, #6678) or (#6710) (#6715),
    while preserving CVE identifiers like (CVE-2026-87766).
    """
    pattern = r'\s*\((?:(?:[#!]|gh#|glgo#|bgo#)?\s*\d+[\s,]*)+\)'
    cleaned = re.sub(pattern, '', text)
    cleaned = re.sub(pattern, '', cleaned)
    return cleaned.strip()


def is_contributor_attribution(s: str) -> bool:
    """
    Detects whether a parenthesized suffix represents a contributor attribution or author name.
    Preserves technical explanations, options, acronyms, and CVEs.
    """
    s = s.strip()
    if not s:
        return False
    if re.search(r'\b(?:CVE|GHSA|bsc|boo|bgo|glgo|gh|fdo|fate)\b', s, re.IGNORECASE) or '#' in s:
        return False
    if ',' in s:
        return False

    # Explicit attribution prefixes: (Thanks to ...), (by ...), (patch by ...)
    if re.match(r'^(?:thanks\s+to|courtesy\s+of|patch\s+by|authored\s+by|contributed\s+by|pr\s+by|by)\s+[A-Za-z]', s, re.IGNORECASE):
        return True

    # Explicit @handle
    if re.match(r'^@[a-zA-Z0-9_\-.]+$', s):
        return True

    # Multi-word proper name (2 to 5 words)
    particles = {'de', 'del', 'van', 'von', 'der', 'da', 'di', 'la', 'le', 'du', 'des', 'den', 'ter'}
    words = s.split()
    if 2 <= len(words) <= 5:
        for w in words:
            w_clean = w.strip('.,')
            if w_clean.lower() in particles:
                continue
            parts = w_clean.split('-')
            if not all(p and p[0].isupper() and p.isalpha() for p in parts):
                return False
        tech_words = {'Route', 'Routes', 'Month', 'Format', 'Notes', 'Fixes', 'Improvements', 'Feature', 'Features', 'Check', 'Plugin'}
        if any(w in tech_words for w in words):
            return False
        return True

    return False


def clean_leading_issue_ref(text: str) -> str:
    """
    Strips leading bug, issue, pull request, or merge request references from bullet text.
    E.g. '#2961 WebApp...' -> 'WebApp...', '!2202 Do not focus...' -> 'Do not focus...'
    Preserves CVE identifiers like '(CVE-2026-118598) ...'.
    """
    pattern = r'^(?:(?:issue|bug|mr|pr)\s+)?(?:[\[(])?(?:[#!]|gh#|glgo#|bgo#)\d+(?:[\])])?[\s:–-]*'
    return re.sub(pattern, '', text, flags=re.IGNORECASE).strip()


def normalize_leading_cve(text: str) -> str:
    """
    If a CVE number is at the beginning of a bullet, strips outer parentheses and ensures
    it is followed by a colon. Leaves trailing parenthesized CVEs intact.
    E.g. '(CVE-2026-118598) Allowing...' -> 'CVE-2026-118598: Allowing...'
         'CVE-2026-118598 Allowing...' -> 'CVE-2026-118598: Allowing...'
    """
    m_paren = re.match(r'^\(((?:CVE-\d{4}-\d+[\s,]*)+)\)[\s:–-]*', text, re.IGNORECASE)
    if m_paren:
        cve_part = m_paren.group(1).strip()
        rest = text[m_paren.end():].strip()
        if rest and rest[0].islower():
            rest = rest[0].upper() + rest[1:]
        return f"{cve_part}: {rest}" if rest else cve_part

    m_bare = re.match(r'^((?:CVE-\d{4}-\d+[\s,]*)+)(?!:)[\s–-]+', text, re.IGNORECASE)
    if m_bare:
        cve_part = m_bare.group(1).strip()
        rest = text[m_bare.end():].strip()
        if rest and rest[0].islower():
            rest = rest[0].upper() + rest[1:]
        return f"{cve_part}: {rest}" if rest else cve_part

    return text


def clean_bullet_text(text: str) -> str:
    """
    Sanitizes bullet point text for openSUSE .changes files:
      1. Strips trailing contributor names and attributions.
      2. Strips trailing issue tracker references.
      3. Strips leading issue/MR/PR numbers.
      4. Normalizes leading CVE numbers (unparenthesized with trailing colon).
      5. Ensures consistent sentence casing.
    """
    m = re.search(r'\s*\(([^)]+)\)\s*$', text)
    if m and is_contributor_attribution(m.group(1)):
        text = text[:m.start()].strip()

    text = clean_trailing_issue_ref(text)
    text = clean_leading_issue_ref(text)
    text = normalize_leading_cve(text)

    if text and text[0].islower() and not text.startswith(('-', '%', '$', '.')):
        text = text[0].upper() + text[1:]

    return text


def build_changelog_from_items(
    items: List[Tuple[int, str]],
    target_version: str,
    dropped_patches: Optional[List[str]] = None,
    has_translations: bool = False,
    meson_deps_updated: bool = False,
    width: int = CHANGELOG_WRAP_WIDTH
) -> str:
    """
    Formats a structured list of (level, text) items into a standardized openSUSE changelog entry.
    Useful for any upgrade engine (OBS SCM, PyPI, Cargo, Git release notes).
    """
    entries = []
    has_changelog = bool(items) or has_translations
    if has_changelog:
        entries.append(wrap_bullet(f"Update to version {target_version}:", level=0, width=width))
    else:
        entries.append(wrap_bullet(f"Update to version {target_version}: No changelog found.", level=0, width=width))

    for level, text in items:
        if text.strip():
            entries.append(wrap_bullet(text.strip(), level=level, width=width))

    if has_translations:
        entries.append(wrap_bullet("Updated translations.", level=1, width=width))

    if meson_deps_updated:
        entries.append(wrap_bullet("Update version dependencies according to meson.build.", level=0, width=width))

    if dropped_patches:
        for p in dropped_patches:
            entries.append(wrap_bullet(f"Drop {p}: fixed upstream.", level=0, width=width))

    return "\n".join(entries)


# ==============================================================================
# Strategy Pattern: Modular Format-Specific Upstream Changelog Parsers
# ==============================================================================

class BaseChangelogStrategy(ABC):
    """Abstract base strategy for parsing upstream release notes into structured sections."""

    name: str = "base"

    @abstractmethod
    def can_handle(self, text: str) -> bool:
        """Returns True if this strategy can confidently handle the given text format."""
        pass

    @abstractmethod
    def is_release_header(self, line_content: str, stripped_text: str) -> bool:
        """Determines if a line represents a release section boundary in this format."""
        pass

    def slice_target_release(self, diff_text: str) -> List[str]:
        """
        Extracts the lines belonging to the newest/primary release from a diff or raw text.
        Halts once the boundary of an older release is reached.
        """
        raw_lines = []
        seen_header = False
        has_diff_markers = any(
            l.startswith(('+++', '---', '@@')) or (l.startswith('+') and not l.startswith('+++'))
            for l in diff_text.splitlines()[:15]
        )

        for line in diff_text.splitlines():
            if line.startswith('+++') or line.startswith('---') or line.startswith('@@'):
                continue
            line_content = (line[1:] if len(line) > 1 else '') if has_diff_markers else line
            s = line_content.strip()
            line_indicator = line[0] if (has_diff_markers and line) else '+'
            if (line_indicator in (' ', '+')) and self.is_release_header(line_content, s):
                if seen_header:
                    break
                seen_header = True
            if not has_diff_markers or line.startswith('+'):
                raw_lines.append(line_content)

        return raw_lines

    def parse_sections(
        self, raw_lines: List[str]
    ) -> Tuple[List[Tuple[Optional[str], List[Tuple[int, str]]]], bool]:
        """
        Parses extracted release lines into structured sections:
          returns (sections, has_translations)
          where sections is a list of (category_header, [(sub_level, bullet_text), ...])
        """
        re_bullet = RE_BULLET

        filtered_lines = []
        in_translations = False
        has_translations = False

        for line in raw_lines:
            s = line.strip()
            if not s:
                in_translations = False
                continue
            if self.is_release_header(line, s) or is_date_line(line, s) or RE_UNDERLINE.match(s) or RE_DOC_TITLE.match(s):
                continue

            clean_cat = s.lstrip('*•-+ #').strip()
            if re.match(r'^(translation\s+updates?|translations?):?$', clean_cat, re.IGNORECASE) or clean_cat.lower().endswith("translation:"):
                has_translations = True
                in_translations = True
                continue

            if in_translations:
                if (clean_cat.endswith(":") and not re.match(r'^(translation\s+updates?|translations?):?$', clean_cat, re.IGNORECASE)) or self.is_release_header(line, s):
                    in_translations = False
                else:
                    continue

            if re.match(r'^[A-Z][a-zA-Z\s.-]+<[^>]+>:$', s):
                continue

            filtered_lines.append(line)

        sections: List[Tuple[Optional[str], List[Tuple[int, str]]]] = []
        current_header: Optional[str] = None
        current_bullets: List[Tuple[int, str]] = []
        current_parent_bullet: Optional[str] = None

        i = 0
        n = len(filtered_lines)
        while i < n:
            line = filtered_lines[i]
            s = line.strip()
            m = re_bullet.match(line)

            if not m:
                is_header = False
                header_name = None
                m_bracket = re.match(r'^\[([a-zA-Z0-9_\s/\-]+)\]:?$', s)
                if m_bracket:
                    is_header = True
                    header_name = m_bracket.group(1).strip()
                elif s.endswith(":"):
                    is_header = True
                    header_name = s.rstrip(':').strip()
                elif s.startswith('#'):
                    # Markdown category heading like '### Added' or '### Fixed'
                    is_header = True
                    header_name = s.strip('# ').rstrip(':').strip()
                elif i + 1 < n and re_bullet.match(filtered_lines[i + 1]):
                    is_header = True
                    header_name = s.strip('# ').rstrip(':').strip()

                if is_header:
                    if current_bullets or current_header:
                        sections.append((current_header, current_bullets))
                        current_bullets = []
                    current_header = header_name
                    current_parent_bullet = None
                    i += 1
                    continue
                else:
                    if current_header:
                        if (
                            re.match(r'^(translation\s+updates?|translations?):?', s, re.IGNORECASE)
                            or re.search(r'updated?\s+.*translations?', s, re.IGNORECASE)
                            or re.match(r"^updates?\s+(?:the\s+)?(?:all\s+)?(?:po|translations?)\b", s, re.IGNORECASE)
                        ):
                            has_translations = True
                            i += 1
                            continue
                        if current_bullets and (line.startswith((' ', '	')) or (len(line) - len(line.lstrip()) >= 2)):
                            sub_lvl, prev_txt = current_bullets[-1]
                            current_bullets[-1] = (sub_lvl, prev_txt + ' ' + s)
                        else:
                            bullet_text = clean_bullet_text(s)
                            if bullet_text:
                                current_bullets.append((1, bullet_text))
                    elif current_bullets:
                        sub_lvl, prev_txt = current_bullets[-1]
                        current_bullets[-1] = (sub_lvl, prev_txt + ' ' + s)
                    i += 1
                    continue
            else:
                indent_spaces = len(m.group(1))
                bullet_char = m.group(2)
                bullet_text = m.group(3).strip()

                i += 1
                while i < n:
                    next_line = filtered_lines[i]
                    next_s = next_line.strip()
                    if re_bullet.match(next_line):
                        break
                    if (next_s.endswith(':') and not re_bullet.match(next_line)) or (
                        i + 1 < n and re_bullet.match(filtered_lines[i + 1]) and not re_bullet.match(next_line)
                    ):
                        if len(next_line) - len(next_line.lstrip()) > indent_spaces:
                            bullet_text += ' ' + next_s
                            i += 1
                            continue
                        break
                    bullet_text += ' ' + next_s
                    i += 1

                if re.match(r'^(translation\s+updates?|translations?):?', bullet_text, re.IGNORECASE) or re.search(r'updated?\s+.*translations?', bullet_text, re.IGNORECASE):
                    has_translations = True
                    continue

                bullet_text = clean_bullet_text(bullet_text)

                sub_level = 1
                if current_header:
                    if indent_spaces >= 2 and current_parent_bullet:
                        sub_level = 2
                    elif bullet_text.endswith(':'):
                        sub_level = 1
                        current_parent_bullet = bullet_text
                    else:
                        sub_level = 1
                        current_parent_bullet = None
                else:
                    if bullet_text.endswith(':'):
                        current_parent_bullet = bullet_text
                    elif indent_spaces >= 2 and current_parent_bullet:
                        sub_level = 2

                current_bullets.append((sub_level, bullet_text))

        if current_header or current_bullets:
            sections.append((current_header, current_bullets))

        return sections, has_translations


class GnomeNewsStrategy(BaseChangelogStrategy):
    """
    Strategy for traditional GNOME, GNU, and plaintext NEWS / ChangeLog files.
    Identifies releases by version headers and underlines (=== or ---).
    In traditional NEWS, release headers are NEVER bullet points.
    """

    name = "gnome_news"

    def can_handle(self, text: str) -> bool:
        if re.search(r'^\+{3}\s+(?:[ab]/)?.*(?:NEWS|ChangeLog)\b', text, re.MULTILINE | re.IGNORECASE):
            return True
        if re.search(r'^\+?(?:Overview\s+of\s+changes|News\s+in|New\s+in|Changes\s+in)\b', text, re.MULTILINE | re.IGNORECASE):
            return True
        if re.search(r'^\+?[=\-~_]{2,}$', text, re.MULTILINE):
            return True
        return False

    def is_release_header(self, line_content: str, stripped_text: str) -> bool:
        if not stripped_text:
            return False
        # In traditional GNOME NEWS, release headers are NEVER bullet points
        if RE_BULLET.match(line_content):
            return False
        if RE_DOC_TITLE.match(stripped_text):
            return False
        if re.search(r'\b(?:CVE|GHSA)-\d+', stripped_text, re.IGNORECASE):
            return False
        return bool(
            RE_RELEASE_HEADER.match(stripped_text)
            or RE_VER_HEADER.match(stripped_text)
            or RE_DATE_VER_HEADER.match(stripped_text)
        )


class MarkdownChangelogStrategy(BaseChangelogStrategy):
    """
    Strategy for Markdown-based changelogs (Keep-a-Changelog, GitHub releases, HISTORY.md).
    Recognizes ATX headings ('## [1.2.0]') and top-level version bullets ('* Version 51.0').
    """

    name = "markdown"

    def can_handle(self, text: str) -> bool:
        if re.search(r'^\+{3}\s+[ab]/(?:.*)\.(?:md|rst)\b', text, re.MULTILINE | re.IGNORECASE):
            return True
        if re.search(r'^\+?#{1,4}\s+(?:\[?[vV]?\d+|\b(?:Changelog|History|Releases)\b)', text, re.MULTILINE | re.IGNORECASE):
            return True
        if re.search(r'^\+?[*•\-+]\s+(?:Version|Release|\[[vV]?\d+\])\s+\d+', text, re.MULTILINE | re.IGNORECASE):
            return True
        return False

    def is_release_header(self, line_content: str, stripped_text: str) -> bool:
        if not stripped_text:
            return False
        if RE_DOC_TITLE.match(stripped_text):
            return False
        if re.search(r'\b(?:CVE|GHSA)-\d+', stripped_text, re.IGNORECASE):
            return False

        # ATX Markdown headings (e.g. '## [1.2.0] - 2026-10-20', '## 1.2.0')
        m_heading = re.match(r'^#{1,4}\s+(.*)', stripped_text)
        if m_heading:
            clean = m_heading.group(1).strip()
            clean_bracket = re.sub(r'^\[([^\]]+)\]', r'\g<1>', clean)
            return bool(
                RE_RELEASE_HEADER.match(clean)
                or RE_VER_HEADER.match(clean)
                or RE_VER_HEADER.match(clean_bracket)
                or RE_DATE_VER_HEADER.match(clean)
                or RE_DATE_VER_HEADER.match(clean_bracket)
            )

        # Top-level Markdown bulleted headers (e.g. '* Version 51.0.9 (2026-10-11)', '* [1.2.0] - 2026-10-20')
        m_bullet = RE_BULLET.match(line_content)
        if m_bullet and len(m_bullet.group(1)) == 0:
            text = m_bullet.group(3).strip()
            if text.startswith(('#', '!', 'gh#', 'glgo#', 'bgo#')):
                return False
            clean_bracket = re.sub(r'^\[([^\]]+)\]', r'\g<1>', text)
            return bool(
                RE_RELEASE_HEADER.match(text)
                or RE_VER_HEADER.match(text)
                or RE_VER_HEADER.match(clean_bracket)
                or RE_DATE_VER_HEADER.match(text)
                or RE_DATE_VER_HEADER.match(clean_bracket)
            )

        return False


class FallbackChangelogStrategy(BaseChangelogStrategy):
    """Conservative fallback strategy for unclassified or ambiguous upstream changelog formats."""

    name = "fallback"

    def can_handle(self, text: str) -> bool:
        return True

    def is_release_header(self, line_content: str, stripped_text: str) -> bool:
        return is_release_header_line(line_content, stripped_text)


ALL_STRATEGIES: List[BaseChangelogStrategy] = [
    MarkdownChangelogStrategy(),
    GnomeNewsStrategy(),
    FallbackChangelogStrategy(),
]


def detect_strategy(text: str) -> BaseChangelogStrategy:
    """Inspects diff or release text and returns the most appropriate changelog strategy."""
    for s in ALL_STRATEGIES:
        if s.can_handle(text):
            return s
    return ALL_STRATEGIES[-1]


def format_changelog_entry(
    diff_text: str,
    target_version: str,
    dropped_patches: Optional[List[str]] = None,
    meson_deps_updated: bool = False,
    width: int = CHANGELOG_WRAP_WIDTH,
    strategy: Optional[BaseChangelogStrategy] = None,
    remote_url: Optional[str] = None,
    package_dir: Optional[str] = None
) -> str:
    """
    Parses an upstream NEWS/ChangeLog diff and produces openSUSE-compliant
    changelog formatting wrapped strictly at width characters with multi-level hierarchy.
    If diff_text is empty, attempts remote release notes extraction via remote_url or package_dir.
    """
    if not diff_text or not diff_text.strip():
        # 1. Check authoritative in-spec changelog directive first (# Upstream-Changelog: <URL>)
        authoritative_url = find_spec_upstream_changelog_url(package_dir, target_version) if package_dir else None
        if authoritative_url:
            notes = fetch_url_content(authoritative_url, target_version)
            if notes:
                diff_text = notes

        # 2. Automated remote release notes fallback (GitHub/GitLab)
        if not diff_text or not diff_text.strip():
            url = remote_url or (discover_upstream_repo_url(package_dir) if package_dir else None)
            if url:
                remote_notes = fetch_remote_release_notes(url, target_version)
                if remote_notes:
                    diff_text = remote_notes
                    if strategy is None:
                        strategy = MarkdownChangelogStrategy()

    if not diff_text or not diff_text.strip():
        return build_changelog_from_items(
            [],
            target_version=target_version,
            dropped_patches=dropped_patches,
            has_translations=False,
            meson_deps_updated=meson_deps_updated,
            width=width
        )

    if strategy is None:
        strategy = detect_strategy(diff_text)

    raw_lines = strategy.slice_target_release(diff_text)
    sections, has_translations = strategy.parse_sections(raw_lines)

    structured_items: List[Tuple[int, str]] = []
    for header, bullets in sections:
        if header and len(bullets) == 1 and bullets[0][0] == 1:
            _, b_txt = bullets[0]
            if b_txt:
                b_txt = b_txt[0].upper() + b_txt[1:]
            header_cap = header[0].upper() + header[1:] if header else ''
            structured_items.append((1, f"{header_cap}: {b_txt}"))
        elif header and bullets:
            header_cap = header[0].upper() + header[1:] if header else ''
            structured_items.append((1, f"{header_cap}:"))
            for sub_lvl, b_txt in bullets:
                lvl = 3 if sub_lvl == 2 else 2
                if lvl != 3 and b_txt:
                    b_txt = b_txt[0].upper() + b_txt[1:]
                structured_items.append((lvl, b_txt))
        elif header and not bullets:
            if len(sections) == 1:
                header_clean = header.rstrip(':').strip()
                if header_clean:
                    header_cap = header_clean[0].upper() + header_clean[1:]
                    structured_items.append((1, header_cap))
        else:
            for sub_lvl, b_txt in bullets:
                lvl = 2 if sub_lvl == 2 else 1
                if lvl != 3 and b_txt:
                    b_txt = b_txt[0].upper() + b_txt[1:]
                structured_items.append((lvl, b_txt))

    return build_changelog_from_items(
        structured_items,
        target_version=target_version,
        dropped_patches=dropped_patches,
        has_translations=has_translations,
        meson_deps_updated=meson_deps_updated,
        width=width
    )


def check_retrospective_news_changes(
    diff_text: str,
    strategy: Optional[BaseChangelogStrategy] = None
) -> bool:
    """
    Returns True if the upstream NEWS diff contains additions to older release sections
    beyond the primary/first release section.
    """
    if strategy is None:
        strategy = detect_strategy(diff_text)

    seen_first = False
    past_first = False
    for line in diff_text.splitlines():
        if line.startswith('+++') or line.startswith('---') or line.startswith('@@'):
            continue
        line_content = line[1:] if len(line) > 1 else ''
        s = line_content.strip()
        if RE_DOC_TITLE.match(s):
            continue
        if (line.startswith(' ') or line.startswith('+')) and strategy.is_release_header(line_content, s):
            if seen_first:
                past_first = True
            else:
                seen_first = True
        if past_first and line.startswith('+') and s:
            return True
    return False


class ReleaseNotesHtmlParser(HTMLParser):
    """
    Lightweight HTML parser converting web release notes (e.g. Mozilla, KDE, Apache)
    into markdown headings and bullet points. Ignores navigation, scripts, and footers.
    """
    def __init__(self):
        super().__init__()
        self.lines: List[str] = []
        self.ignore_tags = {'script', 'style', 'nav', 'header', 'footer', 'noscript', 'svg', 'button', 'form'}
        self.ignore_depth = 0
        self.in_heading = False
        self.in_list_item = False
        self.heading_buffer: List[str] = []
        self.li_buffer: List[str] = []
        self.p_buffer: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]):
        if tag in self.ignore_tags:
            self.ignore_depth += 1
            return
        if self.ignore_depth > 0:
            return

        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.in_heading = True
            self.heading_buffer = []
        elif tag == 'li':
            self.in_list_item = True
            self.li_buffer = []
        elif tag == 'p' and not self.in_list_item:
            self.p_buffer = []

    def handle_endtag(self, tag: str):
        if tag in self.ignore_tags:
            self.ignore_depth = max(0, self.ignore_depth - 1)
            return
        if self.ignore_depth > 0:
            return

        if self.in_heading and tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.in_heading = False
            text = ' '.join(''.join(self.heading_buffer).split())
            if text and not re.match(r'^(release\s+notes|firefox\s+release|download|need\s+help|get\s+involved|\d+[\d.]*\s+firefox\s+release)\b', text, re.IGNORECASE):
                self.lines.append(f'\n### {text}')
            self.heading_buffer = []
        elif self.in_list_item and tag == 'li':
            self.in_list_item = False
            text = ' '.join(''.join(self.li_buffer).split())
            if text and not text.startswith(('Previous', 'Next', 'Developer Information')):
                self.lines.append(f'* {text}')
            self.li_buffer = []
        elif tag == 'p' and not self.in_list_item:
            text = ' '.join(''.join(self.p_buffer).split())
            if text and not re.match(r'^(release\s+notes\s+tell\s+you|version\s+\d+|download\s+firefox|did\s+you\s+know)\b', text, re.IGNORECASE):
                self.lines.append(f'* {text}')
            self.p_buffer = []

    def handle_data(self, data: str):
        if self.ignore_depth == 0:
            if self.in_heading:
                self.heading_buffer.append(data)
            elif self.in_list_item:
                self.li_buffer.append(data)
            else:
                self.p_buffer.append(data)

    def get_markdown(self) -> str:
        return '\n'.join(self.lines).strip()


def expand_spec_macros(template: str, spec_content: str, target_version: str) -> str:
    """
    Expands RPM macros (%{version}, %{name}, and %define / %global macros)
    within a template string using definitions from spec_content.
    """
    macros = {
        "version": target_version,
        "name": "",
    }
    m_name = re.search(r'^\s*Name:\s*(\S+)', spec_content, re.MULTILINE | re.IGNORECASE)
    if m_name:
        macros["name"] = m_name.group(1).strip()

    for m in re.finditer(r'^\s*%(?:define|global)\s+([a-zA-Z0-9_]+)\s+(.+)$', spec_content, re.MULTILINE):
        macro_name, macro_val = m.group(1).strip(), m.group(2).strip()
        macro_val = re.sub(r'\s*#.*$', '', macro_val).strip()
        macros[macro_name] = macro_val

    result = template
    for _ in range(3):
        changed = False
        for k, v in macros.items():
            pat = rf'%\{{{k}\}}|%{k}\b'
            if re.search(pat, result):
                result = re.sub(pat, v, result)
                changed = True
        if not changed:
            break
    return result


def find_spec_upstream_changelog_url(package_dir: str, target_version: str) -> Optional[str]:
    """
    Checks *.spec files in package_dir for an authoritative '# Upstream-Changelog: <URL>' directive.
    Expands %{version}, %{name}, and spec %define macros.
    """
    import os
    if not os.path.isdir(package_dir):
        return None

    for fname in sorted(os.listdir(package_dir)):
        if fname.endswith(".spec"):
            spec_path = os.path.join(package_dir, fname)
            try:
                with open(spec_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()

                m = re.search(r'^\s*#\s*Upstream-Changelog:\s*(\S+)', content, re.MULTILINE | re.IGNORECASE)
                if m:
                    raw_url = m.group(1).strip()
                    return expand_spec_macros(raw_url, content, target_version)
            except Exception:
                pass
    return None


def fetch_url_content(url: str, target_version: str, timeout: float = 4.0) -> Optional[str]:
    """
    Fetches release content from an authoritative URL:
      - If GitHub/GitLab/Gitea repo: delegates to fetch_remote_release_notes.
      - If HTML page: converts semantic tags to markdown via ReleaseNotesHtmlParser.
      - If Plaintext (.txt, .md, text/plain): returns raw decoded text for strategy parsing.
    Returns None on failure/404/offline.
    """
    coords = parse_repo_coordinates(url)
    if coords:
        return fetch_remote_release_notes(url, target_version, timeout=timeout)

    import urllib.request

    headers = {
        "User-Agent": "Geckopit/1.0",
        "Accept": "text/plain, text/markdown, text/html, */*",
    }

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            content_type = resp.headers.get("Content-Type", "").lower()
            raw_bytes = resp.read()
            text = raw_bytes.decode("utf-8", errors="replace")

            if "text/html" in content_type or url.endswith(("/", ".html", ".htm")):
                parser = ReleaseNotesHtmlParser()
                parser.feed(text)
                md = parser.get_markdown()
                return md if md.strip() else None

            return text.strip() if text.strip() else None
    except Exception:
        return None


def parse_repo_coordinates(repo_url: str) -> Optional[Tuple[str, str, str]]:
    """
    Parses a repository URL and returns (forge_type, host, path_or_owner_repo).
    Supports GitHub, GitLab, and Codeberg/Gitea.
    """
    if not repo_url:
        return None
    clean_url = re.sub(r'\.git/?$', '', repo_url.strip())
    # Handle SSH git@host:owner/repo
    m_ssh = re.match(r'^git@([^:]+):(.+)$', clean_url)
    if m_ssh:
        host, path = m_ssh.group(1), m_ssh.group(2).strip('/')
    else:
        m_http = re.match(r'^https?://([^/]+)/(.+)$', clean_url)
        if not m_http:
            return None
        host, path = m_http.group(1), m_http.group(2).strip('/')

    host_lower = host.lower()
    if 'github.com' in host_lower:
        parts = path.split('/')
        if len(parts) >= 2:
            return ('github', host, f"{parts[0]}/{parts[1]}")
    elif any(gl in host_lower for gl in ('gitlab.', 'gnome.org', 'freedesktop.org')):
        return ('gitlab', host, path)
    elif any(gt in host_lower for gt in ('codeberg.org', 'src.opensuse.org', 'gitea.')):
        parts = path.split('/')
        if len(parts) >= 2:
            return ('gitea', host, f"{parts[0]}/{parts[1]}")

    return None


def discover_upstream_repo_url(package_dir: str) -> Optional[str]:
    """
    Interrogates package metadata (_service and *.spec) to discover upstream
    repository hosting URL (GitHub, GitLab, Gitea, etc.).
    """
    import os
    if not os.path.isdir(package_dir):
        return None

    # 1. Check _service
    service_file = os.path.join(package_dir, "_service")
    if os.path.isfile(service_file):
        try:
            with open(service_file, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            m_svc = re.search(r"""<param\s+name=["\']url["\']>([^<]+)</param>""", content, re.IGNORECASE)
            if m_svc:
                u = m_svc.group(1).strip()
                if not u.endswith(".gitmodule"):
                    return u
        except Exception:
            pass

    # 2. Check .spec files
    for fname in sorted(os.listdir(package_dir)):
        if fname.endswith(".spec"):
            spec_path = os.path.join(package_dir, fname)
            try:
                with open(spec_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()

                # A. URL: tag
                m_url = re.search(r'^\s*URL:\s*(\S+)', content, re.MULTILINE | re.IGNORECASE)
                if m_url:
                    u = m_url.group(1).strip()
                    if parse_repo_coordinates(u):
                        return u

                # B. Source / Source0 tags pointing to GitHub/GitLab
                m_src = re.search(r'^\s*Source\d*:\s*(\S+)', content, re.MULTILINE | re.IGNORECASE)
                if m_src:
                    u = m_src.group(1).strip()
                    m_forge = re.match(r'(https?://(?:github\.com|codeberg\.org|gitlab\.[a-z0-9.\-]+)/[^/]+/[^/]+)', u)
                    if m_forge:
                        return m_forge.group(1)
            except Exception:
                pass

    return None


def clean_remote_release_markdown(text: str) -> str:
    """
    Sanitizes remote release markdown (e.g. from GitHub/GitLab releases) by dropping
    generic bot sections, full changelog links, and contributor attributions.
    """
    lines = []
    in_new_contributors = False

    for line in text.splitlines():
        s = line.strip()

        # Drop "New Contributors" section
        if re.match(r'^#{1,4}\s+New\s+Contributors\b', s, re.IGNORECASE):
            in_new_contributors = True
            continue
        if in_new_contributors:
            if re.match(r'^#{1,4}\s+', s):
                in_new_contributors = False
            else:
                continue

        # Drop Full Changelog link lines
        if re.match(r'^\*{0,2}Full\s+Changelog\*{0,2}:?\s*https?://', s, re.IGNORECASE):
            continue

        # Clean trailing "by @user in #123" or "by @user in https://..."
        line_clean = re.sub(r'\s+by\s+@[\w\-.]+(?:\s+in\s+\S+)?\s*$', '', line)
        lines.append(line_clean)

    return "\n".join(lines).strip()


def fetch_remote_release_notes(
    repo_url: str,
    target_version: str,
    timeout: float = 3.0
) -> Optional[str]:
    """
    Fetches release notes for target_version from remote repository hosting APIs
    (GitHub, GitLab, Codeberg/Gitea). Returns cleaned markdown, or None on failure/404.
    """
    import os
    import json
    import urllib.request
    import urllib.parse

    coords = parse_repo_coordinates(repo_url)
    if not coords:
        return None

    forge_type, host, path = coords
    clean_v = target_version.lstrip("vV")
    candidate_bases = [clean_v]
    if "." in clean_v:
        parts = clean_v.rsplit(".", 1)
        candidate_bases.append(f"{parts[0]}-{parts[1]}")
        candidate_bases.append(clean_v.replace(".", "-"))
        candidate_bases.append(clean_v.replace(".", "_"))
    if "-" in clean_v:
        candidate_bases.append(clean_v.replace("-", "."))
        candidate_bases.append(clean_v.replace("-", "_"))
    if "_" in clean_v:
        candidate_bases.append(clean_v.replace("_", "."))
        candidate_bases.append(clean_v.replace("_", "-"))

    tags = []
    for b in candidate_bases:
        for t in (f"v{b}", f"V{b}", b):
            if t not in tags:
                tags.append(t)

    raw_body = None

    if forge_type == "github":
        headers = {
            "User-Agent": "Geckopit/1.0",
            "Accept": "application/vnd.github.v3+json",
        }
        gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if gh_token:
            headers["Authorization"] = f"Bearer {gh_token}"

        # 1. Try direct tag lookups
        for tag in tags:
            url = f"https://api.github.com/repos/{path}/releases/tags/{tag}"
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        body = data.get("body", "")
                        if body and body.strip():
                            raw_body = body
                            break
            except Exception:
                pass

        # 2. Try listing recent releases if direct tag misses
        if not raw_body:
            try:
                url = f"https://api.github.com/repos/{path}/releases?per_page=5"
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if resp.status == 200:
                        releases = json.loads(resp.read().decode("utf-8"))
                        for rel in releases:
                            t = rel.get("tag_name", "").lstrip("vV")
                            name = rel.get("name", "")
                            if any(t == cb for cb in candidate_bases) or any(cb in name for cb in candidate_bases):
                                body = rel.get("body", "")
                                if body and body.strip():
                                    raw_body = body
                                    break
            except Exception:
                pass

    elif forge_type == "gitlab":
        headers = {"User-Agent": "Geckopit/1.0"}
        encoded_proj = urllib.parse.quote(path, safe="")
        for tag in tags:
            url = f"https://{host}/api/v4/projects/{encoded_proj}/releases/{tag}"
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        desc = data.get("description", "")
                        if desc and desc.strip():
                            raw_body = desc
                            break
            except Exception:
                pass

    elif forge_type == "gitea":
        headers = {"User-Agent": "Geckopit/1.0"}
        for tag in tags:
            url = f"https://{host}/api/v1/repos/{path}/releases/tags/{tag}"
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        body = data.get("body") or data.get("note") or ""
                        if body and body.strip():
                            raw_body = body
                            break
            except Exception:
                pass

    if raw_body and raw_body.strip():
        return clean_remote_release_markdown(raw_body)

    return None

def extract_appstream_notes(xml_path: str, version: Optional[str] = None) -> Optional[str]:
    """
    Parses an AppStream metainfo/appdata XML file and extracts release notes
    for the specified version (or the newest release entry if version is omitted).
    Returns formatted text suitable for changelog generation, or None if no description found.
    """
    import xml.etree.ElementTree as ET

    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
    except Exception:
        return None

    v_clean = re.sub(r"^v", "", version) if version else ""
    target_rels = [version, v_clean, f"v{v_clean}"] if version else []

    matched_rel = None
    releases = root.findall(".//release")
    for rel in releases:
        rel_ver = rel.get("version", "").strip()
        if target_rels and rel_ver in target_rels:
            matched_rel = rel
            break

    if matched_rel is None and releases:
        matched_rel = releases[0]

    if matched_rel is None:
        return None

    desc = matched_rel.find("description")
    if desc is None:
        return None

    rel_name = matched_rel.get("version") or version or ""
    lines = [f"Version {rel_name}\n"]
    desc_children = list(desc)
    for idx, child in enumerate(desc_children):
        if child.tag == "p":
            txt = "".join(child.itertext()).strip()
            if not txt:
                continue
            # Check if this paragraph is followed by a bullet list (i.e. acts as a section header)
            is_header = False
            for next_child in desc_children[idx + 1:]:
                if next_child.tag == "ul":
                    is_header = True
                    break
                elif next_child.tag == "p" and "".join(next_child.itertext()).strip():
                    break

            if is_header:
                txt = txt.rstrip(":") + ":"
                lines.append(f"\n{txt}")
            else:
                # Standalone paragraph (not introducing a list).
                # Skip conversational sign-offs (e.g. "Happy reading", "Enjoy!", "Cheers")
                if re.match(r'^(happy\s+reading|enjoy|cheers|thanks|thank\s+you)\b', txt, re.IGNORECASE):
                    continue
                lines.append(f"* {txt}")
        elif child.tag == "ul":
            for li in child.findall("li"):
                li_txt = "".join(li.itertext()).strip()
                if li_txt:
                    lines.append(f"* {li_txt}")

    res = "\n".join(lines).strip()
    return res if len(lines) > 1 else None


def remove_patch_from_spec(spec_content: str, patch_name: str) -> str:
    """Removes a dropped patch declaration and its preceding comments from spec file content."""
    lines = spec_content.splitlines(keepends=True)
    new_lines = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if re.search(r'^\s*Patch\d*:\s*.*' + re.escape(patch_name), line, re.IGNORECASE):
            while new_lines and (
                re.match(r'^\s*#\s*(PATCH|GLGO|BGO|FIX|FEATURE|\bhttps?://)', new_lines[-1], re.IGNORECASE)
                or new_lines[-1].strip() == ""
            ):
                if new_lines[-1].strip() == "" and len(new_lines) > 1 and not re.match(r'^\s*#', new_lines[-2]):
                    break
                new_lines.pop()
            i += 1
            continue
        new_lines.append(line)
        i += 1
    return "".join(new_lines)
