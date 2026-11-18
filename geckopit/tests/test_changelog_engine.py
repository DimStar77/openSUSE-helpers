import json
#!/usr/bin/env python3
import os
import sys
import tempfile
import unittest

import os
import sys

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
GECKOPIT_DIR = os.path.dirname(TESTS_DIR)
HELPERS_DIR = os.path.join(GECKOPIT_DIR, "helpers")

for p in [GECKOPIT_DIR, HELPERS_DIR]:
    if p not in sys.path:
        sys.path.insert(0, p)

from unittest.mock import patch, MagicMock
from upgrade.changelog import (
    BaseChangelogStrategy,
    GnomeNewsStrategy,
    MarkdownChangelogStrategy,
    FallbackChangelogStrategy,
    detect_strategy,
    parse_repo_coordinates,
    discover_upstream_repo_url,
    clean_remote_release_markdown,
    fetch_remote_release_notes,
    expand_spec_macros,
    find_spec_upstream_changelog_url,
    ReleaseNotesHtmlParser,
    fetch_url_content,
    clean_trailing_issue_ref,
    clean_leading_issue_ref,
    normalize_leading_cve,
    is_contributor_attribution,
    clean_bullet_text,
    build_changelog_from_items,
    wrap_bullet,
    format_changelog_entry,
    check_retrospective_news_changes,
    extract_appstream_notes,
    APPSTREAM_XML_REGEX,
    is_date_line,
)

class TestChangelogEngine(unittest.TestCase):
    def test_clean_trailing_issue_ref(self):
        from upgrade.changelog import clean_trailing_issue_ref
        self.assertEqual(clean_trailing_issue_ref('Fix bug (#6705, #6678, #6677)'), 'Fix bug')
        self.assertEqual(clean_trailing_issue_ref('Fix bug (#6710) (#6715)'), 'Fix bug')
        self.assertEqual(clean_trailing_issue_ref('Fix bug (bgo#123456)'), 'Fix bug')
        # Preserve CVE identifiers
        self.assertEqual(clean_trailing_issue_ref('bubblewrap 0.12.0 (CVE-2026-87766)'), 'bubblewrap 0.12.0 (CVE-2026-87766)')

    def test_build_changelog_from_items(self):
        items = [
            (1, "Add support for GNOME 47"),
            (1, "Fix memory leak on shutdown")
        ]
        result = build_changelog_from_items(items, "47.0", dropped_patches=["fix.patch"], has_translations=True)
        lines = result.splitlines()
        self.assertEqual(lines[0], "- Update to version 47.0:")
        self.assertEqual(lines[1], "  * Add support for GNOME 47")
        self.assertEqual(lines[2], "  * Fix memory leak on shutdown")
        self.assertEqual(lines[3], "  * Updated translations.")
        self.assertEqual(lines[4], "- Drop fix.patch: fixed upstream.")

    def test_wrap_bullet_levels(self):
        # Level 0
        l0 = wrap_bullet("Update to version 51.0:", level=0)
        self.assertTrue(l0.startswith("- Update to version 51.0:"))

        # Level 1
        l1 = wrap_bullet("Don't duplicate locale keyboard layout", level=1)
        self.assertTrue(l1.startswith("  * Don't duplicate locale keyboard layout"))

        # Level 2 with wrap at 79 chars (default CHANGELOG_WRAP_WIDTH)
        long_txt = "Fix several issues related to presentation of ARIA tree and treegrid in web engine."
        l2 = wrap_bullet(long_txt, level=2)
        lines = l2.splitlines()
        self.assertTrue(lines[0].startswith("    + Fix several issues related to presentation of ARIA tree and treegrid in"))
        self.assertTrue(lines[1].startswith("      web engine."))
        for line in lines:
            self.assertLessEqual(len(line), 79)

        # Level 3
        l3 = wrap_bullet("Detailed sub-sub item", level=3)
        self.assertTrue(l3.startswith("      - Detailed sub-sub item"))

    def test_format_changelog_entry_flat_list_and_dropped_patch(self):
        sample_diff = '''
+++ b/NEWS
+51.0
+====
+* Don't duplicate locale keyboard layout
+* Fix activating network items in quick settings
+* Improve lock/login screen styling
+* Cancel mount password dialogs when locking screen
+* Validate serilized image data before creating pixbuf
+* Fixed crash
+* Plugged leaks
+* Misc. bug fixes and cleanups
+
+Translations:
+* Bulgarian (Shopov)
+* Spanish (Mustieles)
'''
        result = format_changelog_entry(sample_diff, "51.0", dropped_patches=["e5c2018d.patch"])
        expected = """- Update to version 51.0:
  * Don't duplicate locale keyboard layout
  * Fix activating network items in quick settings
  * Improve lock/login screen styling
  * Cancel mount password dialogs when locking screen
  * Validate serilized image data before creating pixbuf
  * Fixed crash
  * Plugged leaks
  * Misc. bug fixes and cleanups
  * Updated translations.
- Drop e5c2018d.patch: fixed upstream."""
        self.assertEqual(result.strip(), expected.strip())

    def test_format_changelog_entry_nested_categories(self):
        sample_diff = '''
+51.0
+====
+
+Web:
+ * Fix combining lines incorrectly due to Gecko scaling bug.
+ * Fix missing "leaving blockquote" announcement.
+
+General:
+ * Fix on-the-fly changes related to the non-global voice set.
+ * Fix not speaking a newly-shown terminal line after scrolling.
+
+Translations:
+ * Bulgarian
'''
        result = format_changelog_entry(sample_diff, "51.0")
        lines = result.splitlines()
        self.assertEqual(lines[0], "- Update to version 51.0:")
        self.assertEqual(lines[1], "  * Web:")
        self.assertEqual(lines[2], "    + Fix combining lines incorrectly due to Gecko scaling bug.")
        self.assertEqual(lines[3], '    + Fix missing "leaving blockquote" announcement.')
        self.assertEqual(lines[4], "  * General:")
        self.assertEqual(lines[5], "    + Fix on-the-fly changes related to the non-global voice set.")
        self.assertEqual(lines[6], "    + Fix not speaking a newly-shown terminal line after scrolling.")
        self.assertEqual(lines[7], "  * Updated translations.")

    def test_format_changelog_entry_news_in_header(self):
        sample_diff = """
+++ b/NEWS
+News in 299.8.0, 2026-10-15
+---------------------------
+* Translation updates.
+
+News in 299.8.alpha, 2026-08-22
+-------------------------------
+* GtkSourceFileLoader: code refactorings.
"""
        result = format_changelog_entry(sample_diff, "299.8.0")
        expected = """- Update to version 299.8.0:
  * Updated translations."""
        self.assertEqual(result.strip(), expected.strip())
        self.assertNotIn("News in 299.8.0", result)

    def test_format_changelog_entry_various_release_headers(self):
        # 1. New in <version>
        diff1 = """
+++ b/NEWS
+New in 51.1 - 6 October 2026
+----------------------------
+* Fixed race condition in worker
"""
        res1 = format_changelog_entry(diff1, "51.1")
        self.assertNotIn("New in 51.1", res1)
        self.assertIn("* Fixed race condition in worker", res1)

        # 2. PackageName <version>
        diff2 = """
+++ b/NEWS
+Evolution 3.62.1 2026-10-09
+---------------------------
+* Address book sync improvements
"""
        res2 = format_changelog_entry(diff2, "3.62.1")
        self.assertNotIn("Evolution 3.62.1", res2)
        self.assertIn("* Address book sync improvements", res2)

    def test_format_changelog_entry_markdown_history_header(self):
        diff = """--- a/HISTORY.md
+++ b/HISTORY.md
@@ -1,3 +1,14 @@
+# History of versions #
+
+* Version 51.0.9 (2026-10-11)
+  * Updated french translation
+  * Updated Occitan translation
+  * Drop dead X11 code (Thanks to Marco Trevisan)
+  * Added CI checks
+  * Added new open/close emblems to stacks
+  * Don't show for a brief moment a window icon in Dash (Marco Trevisan)
+  * Use org.freedesktop.FileManager1 interface to open folders
+  * Use sandboxing by default in .appimage files
+
 * Version 51.0.8 (2026-09-09)
"""
        res = format_changelog_entry(diff, "51.0.9")
        self.assertIn("- Update to version 51.0.9:", res)
        self.assertNotIn("History of versions", res)
        self.assertNotIn("Version 51.0.9", res)
        self.assertNotIn("Version 51.0.8", res)
        self.assertIn("  * Drop dead X11 code", res)
        self.assertNotIn("Thanks to Marco Trevisan", res)
        self.assertNotIn("(Marco Trevisan)", res)
        self.assertIn("  * Added CI checks", res)
        self.assertIn("  * Updated translations.", res)
        self.assertNotIn("Updated french translation", res)

    def test_format_changelog_entry_keep_a_changelog_markdown(self):
        diff = """--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -1,5 +1,12 @@
 # Changelog

+## [1.2.0] - 2026-10-20
+### Added
+- New user onboarding flow
+- Support for dark mode
+
 ## [1.1.0] - 2026-08-15
"""
        res = format_changelog_entry(diff, "1.2.0")
        self.assertIn("- Update to version 1.2.0:", res)
        self.assertNotIn("Changelog", res)
        self.assertIn("  * Added:", res)
        self.assertIn("    + New user onboarding flow", res)
        self.assertIn("    + Support for dark mode", res)

    def test_check_retrospective_news_changes(self):
        from upgrade.changelog import check_retrospective_news_changes
        diff_no_retro = '--- NEWS.old\n+++ NEWS.new\n@@ -1,5 +1,10 @@\n+Changes in 1.1\n+==============\n+* Feature A\n+\n Changes in 1.0\n'
        self.assertFalse(check_retrospective_news_changes(diff_no_retro))

        diff_with_retro = '--- NEWS.old\n+++ NEWS.new\n@@ -1,15 +1,20 @@\n+Changes in 1.1\n+==============\n+* Feature A\n+\n Changes in 1.0\n ==============\n * Bug fix\n+* (CVE-2026-1234)\n'
        self.assertTrue(check_retrospective_news_changes(diff_with_retro))

    def test_format_changelog_entry_empty_diff(self):
        res = format_changelog_entry("", "2.1.8")
        self.assertEqual(res.strip(), "- Update to version 2.1.8: No changelog found.")

    def test_format_changelog_entry_empty_diff_with_dropped_patches(self):
        res = format_changelog_entry("", "2.1.8", dropped_patches=["fix.patch"])
        expected = """- Update to version 2.1.8: No changelog found.
- Drop fix.patch: fixed upstream."""
        self.assertEqual(res.strip(), expected)

    def test_extract_appstream_notes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            xml_path = os.path.join(tmpdir, "test.metainfo.xml")
            with open(xml_path, "w") as f:
                f.write("""<?xml version="1.0" encoding="UTF-8"?>
<component>
  <releases>
    <release version="2.0">
      <description>
        <p>New features:</p>
        <ul>
          <li>First cool feature</li>
          <li>Second cool feature</li>
        </ul>
      </description>
    </release>
  </releases>
</component>""")
            notes = extract_appstream_notes(xml_path, version="2.0")
            self.assertIsNotNone(notes)
            self.assertIn("New features:", notes)
            self.assertIn("* First cool feature", notes)

            # Test formatting
            diff_lines = ["--- a/test.xml", "+++ b/test.xml", "@@ -0,0 +1,5 @@"]
            diff_lines += ["+" + l for l in notes.splitlines()]
            formatted = format_changelog_entry("\n".join(diff_lines), "2.0")
            self.assertIn("- Update to version 2.0:", formatted)
            self.assertIn("* New features:", formatted)
            self.assertIn("+ First cool feature", formatted)

    def test_appstream_xml_regex(self):
        """Tests that APPSTREAM_XML_REGEX matches .xml, .xml.in, and .xml.in.in variants."""
        valid_filenames = [
            "org.gnome.Baobab.metainfo.xml",
            "org.gnome.Baobab.appdata.xml",
            "info.febvre.Komikku.metainfo.xml.in",
            "info.febvre.Komikku.metainfo.xml.in.in",
            "data/info.febvre.Komikku.metainfo.xml.in.in",
            "data/org.example.App.appdata.xml.in.in",
            "metainfo.xml",
            "appdata.xml.in",
        ]
        for f in valid_filenames:
            self.assertTrue(bool(APPSTREAM_XML_REGEX.search(f)), f"Failed to match valid: {f}")

        invalid_filenames = [
            "info.febvre.Komikku.metainfo.xml.bak",
            "info.febvre.Komikku.metainfo.xml.patch",
            "info.febvre.Komikku.metainfo.xml.in.orig",
            "NEWS",
            "meson.build",
            "metainfo.xml.txt",
        ]
        for f in invalid_filenames:
            self.assertFalse(bool(APPSTREAM_XML_REGEX.search(f)), f"Incorrectly matched invalid: {f}")

    def test_extract_appstream_notes_double_in_and_fluff(self):
        """Tests extraction from metainfo.xml.in.in with trailing fluff paragraph and translation lines."""
        with tempfile.TemporaryDirectory() as tmpdir:
            xml_path = os.path.join(tmpdir, "info.febvre.Komikku.metainfo.xml.in.in")
            with open(xml_path, "w", encoding="utf-8") as f:
                f.write("""<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <releases>
    <release version="51.1.0" date="2026-10-03">
      <description translate="no">
        <ul>
          <li>[Card] Tracking: Added warning message when sync fails</li>
          <li>[Reader] Fixed selection coordinate calculation</li>
          <li>[L10n] Updated French, Indonesian and Korean translations</li>
        </ul>
        <p>Happy reading.</p>
      </description>
    </release>
  </releases>
</component>""")
            notes = extract_appstream_notes(xml_path, version="51.1.0")
            self.assertIsNotNone(notes)
            self.assertIn("* [Card] Tracking:", notes)
            self.assertNotIn("Happy reading", notes)

            # Test changelog formatting
            diff_lines = ["--- a/test.xml", "+++ b/test.xml", "@@ -0,0 +5 @@"]
            diff_lines += ["+" + l for l in notes.splitlines()]
            formatted = format_changelog_entry("\n".join(diff_lines), "51.1.0")
            self.assertIn("- Update to version 51.1.0:", formatted)
            self.assertIn("[Card] Tracking: Added warning message when sync fails", formatted)
            self.assertIn("[Reader] Fixed selection coordinate calculation", formatted)
            self.assertIn("Updated translations.", formatted)
            self.assertNotIn("Happy reading", formatted)


    def test_is_date_line(self):
        valid_dates = [
            "Thursday, October 22, 2026",
            "Monday, October 5, 2026",
            "Thursday, October 26th, 2017",
            "Monday, October 23nd, 2017",
            "Friday, October the 13th, 2017",
            "Tuesday, Sep 03, 2012",
            "Released October 2026",
            "Released February 2026",
            "Released: 2026-10-22",
            "Released on October 22, 2026",
            "Release date: October 22, 2026",
            "Date: 2026-10-22",
            "October 22, 2026",
            "22 October 2026",
            "22nd October 2026",
            "22-Oct-2026",
            "2026-10-22",
            "22.10.2026",
            "10/22/2026",
            "(2026-10-22)",
            "[October 22, 2026]",
            "Thu Oct 22 06:45:47 UTC 2026",
            "2026-10-22 14:30:00",
            "2026-10-22T14:30:00Z",
            "2026-09-29  Lars Windolf <lars.windolf@gmx.de>",
        ]
        for d in valid_dates:
            self.assertTrue(is_date_line(d, d.strip()), f"Failed to match date: {d}")

        invalid_dates = [
            "Web:",
            "General:",
            "Support for the new tables and formats",
            "* Thursday, October 22, 2026",
            "- 2026-10-22: Release notes",
            "Fixed bug in October 2026 where something broke",
        ]
        for inv in invalid_dates:
            self.assertFalse(is_date_line(inv, inv.strip()), f"Incorrectly matched non-date: {inv}")

    def test_format_changelog_entry_harfbuzz_multiline_header(self):
        sample_diff = """
+++ b/NEWS
+Overview of changes leading to 15.0.0
+Thursday, October 22, 2026
+=====================================
+- Support for the new tables and formats in the ISO Open Font Format (OFF) 5th
+  edition is now enabled by default:
+  * New tables and formats for 24-bit glyph indices (a.k.a. beyond-64k): the
+    `GLYF`, `LOCA`, `GVAR`, `MAXP`, `HHEA`, `HMTX`, `VHEA`, and `VMTX` tables
+  * Cubic curves in `GLYF` outlines.
+  * The `DMAP` table, supported since 14.6.0.
+- Support instancing axes not referenced by retained `VARC` data.
+- Rewrite the number parser without Ragel, fixing various edge cases.

Overview of changes leading to 14.6.0
Monday, October 5, 2026
=====================================
- Fix shaping failures caused by out-of-range glyph IDs.
"""
        result = format_changelog_entry(sample_diff, "15.0.0")
        lines = result.splitlines()
        self.assertEqual(lines[0], "- Update to version 15.0.0:")
        # Date and release header must be completely stripped
        self.assertNotIn("Thursday, October 22, 2026", result)
        self.assertNotIn("Overview of changes", result)
        self.assertNotIn("Fix shaping failures", result)
        # Main bullets should start with level 1 indentation (* )
        self.assertEqual(lines[1], "  * Support for the new tables and formats in the ISO Open Font Format (OFF)")
        # Nested sub-bullets should be indented with (+ )
        self.assertTrue(any("    + New tables and formats for 24-bit glyph indices" in l for l in lines))
        self.assertTrue(any("    + Cubic curves in `GLYF` outlines." in l for l in lines))
        self.assertTrue(any("    + The `DMAP` table, supported since 14.6.0." in l for l in lines))
        # Sibling bullets should be level 1 (* )
        self.assertTrue(any("  * Support instancing axes not referenced by retained `VARC` data." in l for l in lines))
        self.assertTrue(any("  * Rewrite the number parser without Ragel, fixing various edge cases." in l for l in lines))

    def test_format_changelog_entry_released_month_year_header(self):
        sample_diff = """
+++ b/NEWS
+feedbackd 0.8.10
+----------------
+Released October 2026
+* Project moved to https://gitlab.freedesktop.org/feedbackd/
+* Allow Phosh to use the important hint (for e.g. cellbroadcasts)
+* Add pmi8998-haptics
+"""
        result = format_changelog_entry(sample_diff, "0.8.10")
        self.assertNotIn("feedbackd 0.8.10", result)
        self.assertNotIn("Released October 2026", result)
        lines = result.splitlines()
        self.assertEqual(lines[0], "- Update to version 0.8.10:")
        self.assertEqual(lines[1], "  * Project moved to https://gitlab.freedesktop.org/feedbackd/")
        self.assertEqual(lines[2], "  * Allow Phosh to use the important hint (for e.g. cellbroadcasts)")
        self.assertEqual(lines[3], "  * Add pmi8998-haptics")

    def test_clean_leading_issue_ref(self):
        self.assertEqual(clean_leading_issue_ref("#2961 WebApp bug"), "WebApp bug")
        self.assertEqual(clean_leading_issue_ref("#2961: WebApp bug"), "WebApp bug")
        self.assertEqual(clean_leading_issue_ref("#2961 - WebApp bug"), "WebApp bug")
        self.assertEqual(clean_leading_issue_ref("!2202 Do not focus"), "Do not focus")
        self.assertEqual(clean_leading_issue_ref("gh#123 Fixed issue"), "Fixed issue")
        self.assertEqual(clean_leading_issue_ref("[#456] Fixed issue"), "Fixed issue")
        self.assertEqual(clean_leading_issue_ref("Issue #789: Fixed issue"), "Fixed issue")
        # Keep CVE identifiers
        self.assertEqual(clean_leading_issue_ref("#2976 (CVE-2026-118598) Allowing foo"), "(CVE-2026-118598) Allowing foo")

    def test_normalize_leading_cve(self):
        # Leading CVE in parentheses stripped and followed by colon
        self.assertEqual(
            normalize_leading_cve("(CVE-2026-118598) Allowing a prompt"),
            "CVE-2026-118598: Allowing a prompt"
        )
        self.assertEqual(
            normalize_leading_cve("(CVE-2026-118598): Allowing a prompt"),
            "CVE-2026-118598: Allowing a prompt"
        )
        self.assertEqual(
            normalize_leading_cve("(CVE-2026-118598) - Allowing a prompt"),
            "CVE-2026-118598: Allowing a prompt"
        )
        self.assertEqual(
            normalize_leading_cve("CVE-2026-118598 Allowing a prompt"),
            "CVE-2026-118598: Allowing a prompt"
        )
        # Multiple leading CVEs
        self.assertEqual(
            normalize_leading_cve("(CVE-2026-1, CVE-2026-2) Multiple issues"),
            "CVE-2026-1, CVE-2026-2: Multiple issues"
        )
        # Trailing CVE preserved
        self.assertEqual(
            normalize_leading_cve("bubblewrap 0.12.0 (CVE-2026-87766)"),
            "bubblewrap 0.12.0 (CVE-2026-87766)"
        )

    def test_is_contributor_attribution(self):
        # Human names
        self.assertTrue(is_contributor_attribution("Michael Catanzaro"))
        self.assertTrue(is_contributor_attribution("Fernando Munoz"))
        self.assertTrue(is_contributor_attribution("John Cardullo"))
        self.assertTrue(is_contributor_attribution("Adrián Pérez de Castro"))
        self.assertTrue(is_contributor_attribution("Aidan Tuhoro-Bell"))
        self.assertTrue(is_contributor_attribution("Thanks to Marco Trevisan"))
        self.assertTrue(is_contributor_attribution("patch by Jane Doe"))
        self.assertTrue(is_contributor_attribution("@handle"))

        # Non-names (technical terms, acronyms, CVEs, issues)
        self.assertFalse(is_contributor_attribution("CVE-2026-1234"))
        self.assertFalse(is_contributor_attribution("#1234"))
        self.assertFalse(is_contributor_attribution("OFF"))
        self.assertFalse(is_contributor_attribution("Wayland"))
        self.assertFalse(is_contributor_attribution("regression"))
        self.assertFalse(is_contributor_attribution("optional"))
        self.assertFalse(is_contributor_attribution("default"))
        self.assertFalse(is_contributor_attribution("Classless Static Routes"))

    def test_clean_bullet_text(self):
        # Leading issue stripped, trailing author stripped
        self.assertEqual(
            clean_bullet_text("#2961 WebApp Epiphany Argument Injection with data URI (Michael Catanzaro)"),
            "WebApp Epiphany Argument Injection with data URI"
        )
        # Leading issue stripped, leading CVE normalized, trailing author stripped
        self.assertEqual(
            clean_bullet_text("#2976 (CVE-2026-118598) Allowing a Clipboard prompt (John Cardullo)"),
            "CVE-2026-118598: Allowing a Clipboard prompt"
        )
        # MR stripped and sentence capitalized
        self.assertEqual(
            clean_bullet_text("!2230 reader: Escape reading time (Michael Catanzaro)"),
            "Reader: Escape reading time"
        )

    def test_format_changelog_entry_epiphany_with_cves_and_authors(self):
        sample_diff = """--- a/NEWS
+++ b/NEWS
@@ -1,3 +1,34 @@
+51.2 - October 29, 2026
+=======================
+
+* Bugs fixed:
+  - #2961 WebApp Epiphany Argument Injection with data URI (Michael Catanzaro)
+  - #2966 Crash when restoring first pinned tab (grewal)
+  - #2969 Making a tag with an empty name and removing it crashes GNOME Web
+    (Arak)
+  - #2971 Unresponsive page dialog reappears even after page became responsive
+    again (Adrián Pérez de Castro)
+  - #2972 HTML injection in Epiphany Reader mode (Fernando Munoz)
+  - #2976 (CVE-2026-118598) Allowing a Clipboard or Website-Data-Access prompt
+    grants camera AND microphone access (John Cardullo)
+  - #2978 (CVE-2026-115683) TLS/SSL Error Page Bypass
+    window.webkit.messageHandlers.tlsErrorPage (Michael Catanzaro)
+  - #2981 Epiphany installs XPI extensions even when the Web Extensions feature
+    is disabled (Fernando Munoz)
+  - #2988 (CVE-2026-118599) XPI extraction allows hard-link targets -  TAR .xpi
+    overwrites an existing user file (Fernando Munoz)
+  - #2989 Epiphany loads installed WebExtensions when the feature is disabled
+    (Fernando Munoz)
+  - !2202 Do not focus location entry when opening web URIs (John Cardullo)
+  - !2230 reader: Escape reading time before inserting it into the page (Michael
+    Catanzaro)
+
+* Translation updates:
+  - Chinese (Taiwan) (Cheng-Chia Tseng)
+  - Greek, Modern (1453-) (Efstathios Iosifidis)
+  - Maori (Aidan Tuhoro-Bell)
+  - Norwegian Bokmål (Kjartan Maraas)
+
 51.1 - September 24, 2026
 =========================
"""
        self.assertFalse(check_retrospective_news_changes(sample_diff))
        result = format_changelog_entry(sample_diff, "51.2")
        lines = result.splitlines()
        self.assertEqual(lines[0], "- Update to version 51.2:")
        self.assertIn("  * Bugs fixed:", result)
        # Leading bug refs stripped
        self.assertIn("WebApp Epiphany Argument Injection with data URI", result)
        self.assertNotIn("#2961", result)
        self.assertIn("Do not focus location entry when opening web URIs", result)
        self.assertNotIn("!2202", result)
        self.assertIn("Reader: Escape reading time before inserting it into the page", result)
        self.assertNotIn("!2230", result)
        # Leading CVEs normalized without parentheses and with trailing colon
        self.assertIn("CVE-2026-118598: Allowing a Clipboard or Website-Data-Access prompt", result)
        self.assertNotIn("(CVE-2026-118598)", result)
        self.assertIn("CVE-2026-115683: TLS/SSL Error Page Bypass", result)
        self.assertNotIn("(CVE-2026-115683)", result)
        self.assertIn("CVE-2026-118599: XPI extraction allows hard-link targets", result)
        self.assertNotIn("(CVE-2026-118599)", result)
        # Author names stripped
        self.assertNotIn("Michael Catanzaro", result)
        self.assertNotIn("Fernando Munoz", result)
        self.assertNotIn("John Cardullo", result)
        self.assertNotIn("Adrián Pérez de Castro", result)
        # Translations condensed
        self.assertIn("  * Updated translations.", result)
        self.assertNotIn("Chinese (Taiwan)", result)
        self.assertNotIn("Greek, Modern", result)


    def test_strategy_detection(self):
        # GNOME NEWS
        strat_gnome = detect_strategy("+++ b/NEWS\n+51.0\n+====\n* Fixed crash")
        self.assertIsInstance(strat_gnome, GnomeNewsStrategy)

        # Markdown changelog
        strat_md = detect_strategy("--- a/CHANGELOG.md\n+++ b/CHANGELOG.md\n## [1.2.0] - 2026-10-20")
        self.assertIsInstance(strat_md, MarkdownChangelogStrategy)

        # Markdown history
        strat_hist = detect_strategy("--- a/HISTORY.md\n+++ b/HISTORY.md\n* Version 51.0.9 (2026-10-11)")
        self.assertIsInstance(strat_hist, MarkdownChangelogStrategy)

        # Fallback for plain unformatted text
        strat_fallback = detect_strategy("some random text with no headers")
        self.assertIsInstance(strat_fallback, FallbackChangelogStrategy)

    def test_gnome_news_strategy_bullet_immunity(self):
        strat = GnomeNewsStrategy()
        # In GNOME NEWS, bullets are NEVER release boundaries
        self.assertFalse(strat.is_release_header("  - #2976 (CVE-2026-118598) foo", "- #2976 (CVE-2026-118598) foo"))
        self.assertFalse(strat.is_release_header("* Version 51.0", "* Version 51.0"))
        self.assertFalse(strat.is_release_header("* Bugs fixed:", "* Bugs fixed:"))
        self.assertFalse(strat.is_release_header("  - !2202 Do not focus", "!2202 Do not focus"))

        # Non-bullets are release boundaries
        self.assertTrue(strat.is_release_header("51.2 - October 29, 2026", "51.2 - October 29, 2026"))
        self.assertTrue(strat.is_release_header("News in 299.8.0, 2026-10-15", "News in 299.8.0, 2026-10-15"))
        self.assertTrue(strat.is_release_header("Overview of changes leading to 15.0.0", "Overview of changes leading to 15.0.0"))

    def test_markdown_strategy_headings_and_bullets(self):
        strat = MarkdownChangelogStrategy()
        # ATX headings
        self.assertTrue(strat.is_release_header("## [1.2.0] - 2026-10-20", "## [1.2.0] - 2026-10-20"))
        self.assertTrue(strat.is_release_header("## 1.2.0", "## 1.2.0"))

        # Top-level version bullets
        self.assertTrue(strat.is_release_header("* Version 51.0.9 (2026-10-11)", "* Version 51.0.9 (2026-10-11)"))
        self.assertTrue(strat.is_release_header("* [1.2.0] - 2026-10-20", "* [1.2.0] - 2026-10-20"))

        # Indented bullets or issue bullets are NOT release headers
        self.assertFalse(strat.is_release_header("  * Drop dead X11 code", "Drop dead X11 code"))
        self.assertFalse(strat.is_release_header("* #1234 Fixed bug", "* #1234 Fixed bug"))
        self.assertFalse(strat.is_release_header("* Fixed crash", "* Fixed crash"))


    def test_parse_repo_coordinates(self):
        # GitHub HTTPS and SSH
        self.assertEqual(
            parse_repo_coordinates("https://github.com/FedoraQt/adwaita-qt.git"),
            ("github", "github.com", "FedoraQt/adwaita-qt")
        )
        self.assertEqual(
            parse_repo_coordinates("git@github.com:FedoraQt/adwaita-qt.git"),
            ("github", "github.com", "FedoraQt/adwaita-qt")
        )

        # GitLab HTTPS
        self.assertEqual(
            parse_repo_coordinates("https://gitlab.gnome.org/GNOME/epiphany.git"),
            ("gitlab", "gitlab.gnome.org", "GNOME/epiphany")
        )

        # Codeberg / Gitea
        self.assertEqual(
            parse_repo_coordinates("https://codeberg.org/user/repo"),
            ("gitea", "codeberg.org", "user/repo")
        )

        # Unsupported or invalid
        self.assertIsNone(parse_repo_coordinates("https://example.com/foo.tar.gz"))
        self.assertIsNone(parse_repo_coordinates(""))

    def test_discover_upstream_repo_url(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. From _service
            svc_file = os.path.join(tmpdir, "_service")
            with open(svc_file, "w") as f:
                f.write('<services><service name="obs_scm"><param name="url">https://github.com/foo/bar.git</param></service></services>')
            self.assertEqual(discover_upstream_repo_url(tmpdir), "https://github.com/foo/bar.git")

            # Remove _service
            os.remove(svc_file)

            # 2. From .spec URL: header
            spec_file = os.path.join(tmpdir, "pkg.spec")
            with open(spec_file, "w") as f:
                f.write("Name: pkg\nVersion: 1.0\nURL: https://github.com/foo/spec-repo\n")
            self.assertEqual(discover_upstream_repo_url(tmpdir), "https://github.com/foo/spec-repo")

            # 3. From .spec Source: header
            with open(spec_file, "w") as f:
                f.write("Name: pkg\nVersion: 1.0\nURL: https://example.com\nSource0: https://github.com/foo/source-repo/archive/v1.0.tar.gz\n")
            self.assertEqual(discover_upstream_repo_url(tmpdir), "https://github.com/foo/source-repo")

    def test_clean_remote_release_markdown(self):
        raw_markdown = """## What's Changed
* Add Qt6 support by @grulja in #10
* Fix tab bar crash by @alice in https://github.com/foo/bar/pull/12

## New Contributors
* @alice made their first contribution in https://github.com/foo/bar/pull/12

**Full Changelog**: https://github.com/foo/bar/compare/v1.0...v1.1"""

        cleaned = clean_remote_release_markdown(raw_markdown)
        self.assertIn("## What's Changed", cleaned)
        self.assertIn("* Add Qt6 support", cleaned)
        self.assertIn("* Fix tab bar crash", cleaned)
        self.assertNotIn("@grulja", cleaned)
        self.assertNotIn("@alice", cleaned)
        self.assertNotIn("New Contributors", cleaned)
        self.assertNotIn("Full Changelog", cleaned)

    @patch("urllib.request.urlopen")
    def test_fetch_remote_release_notes_github_mock(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps({"tag_name": "v1.4.2", "body": "#### Fixes\n- Fixed Qt6 plugin path\n- Fixed placeholder text color"}).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        notes = fetch_remote_release_notes("https://github.com/FedoraQt/adwaita-qt", "1.4.2")
        self.assertIsNotNone(notes)
        self.assertIn("#### Fixes", notes)
        self.assertIn("- Fixed Qt6 plugin path", notes)

    @patch("urllib.request.urlopen")
    def test_fetch_remote_release_notes_gitlab_mock(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps({"tag_name": "51.2", "description": "### Changes\n* Fix crash on pinned tab"}).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        notes = fetch_remote_release_notes("https://gitlab.gnome.org/GNOME/epiphany", "51.2")
        self.assertIsNotNone(notes)
        self.assertIn("### Changes", notes)
        self.assertIn("* Fix crash on pinned tab", notes)

    @patch("urllib.request.urlopen")
    def test_fetch_remote_release_notes_offline_404_fallback(self, mock_urlopen):
        # Simulate network failure / 404
        mock_urlopen.side_effect = Exception("Network unreachable")

        notes = fetch_remote_release_notes("https://github.com/FedoraQt/adwaita-qt", "99.99")
        self.assertIsNone(notes)

    @patch("upgrade.changelog.fetch_remote_release_notes")
    def test_format_changelog_entry_remote_url_fallback(self, mock_fetch):
        mock_fetch.return_value = "#### Fixes\n- Fixed Qt6 plugin path\n- Fixed placeholder text color"

        # When diff_text is empty and remote_url is provided, remote notes are fetched and formatted
        res = format_changelog_entry("", "1.4.2", remote_url="https://github.com/FedoraQt/adwaita-qt")
        self.assertEqual(res.splitlines()[0], "- Update to version 1.4.2:")
        self.assertIn("  * Fixes:", res)
        self.assertIn("    + Fixed Qt6 plugin path", res)
        self.assertIn("    + Fixed placeholder text color", res)
        mock_fetch.assert_called_once_with("https://github.com/FedoraQt/adwaita-qt", "1.4.2")


    def test_expand_spec_macros(self):
        spec_content = """%define major 140
%global rel_channel release
Name: mozjs140
Version: 140.1.0
"""
        # Expand %{version} and %version
        self.assertEqual(
            expand_spec_macros("https://www.firefox.com/en-US/firefox/%{version}/releasenotes/", spec_content, "140.17.0"),
            "https://www.firefox.com/en-US/firefox/140.17.0/releasenotes/"
        )
        self.assertEqual(
            expand_spec_macros("https://www.firefox.com/en-US/firefox/%version/releasenotes/", spec_content, "140.17.0"),
            "https://www.firefox.com/en-US/firefox/140.17.0/releasenotes/"
        )

        # Expand %{name} and custom %define / %global macros
        self.assertEqual(
            expand_spec_macros("https://example.com/%{name}/%{major}/%{rel_channel}/%{version}/", spec_content, "140.17.0"),
            "https://example.com/mozjs140/140/release/140.17.0/"
        )

    def test_find_spec_upstream_changelog_url(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            spec_file = os.path.join(tmpdir, "live555.spec")

            # 1. Static cumulative URL (live555 style)
            with open(spec_file, "w") as f:
                f.write("""# Upstream-Changelog: https://download.live555.com/changelog.txt
Name: live555
Version: 2026.10.24
""")
            self.assertEqual(
                find_spec_upstream_changelog_url(tmpdir, "2026.10.24"),
                "https://download.live555.com/changelog.txt"
            )

            # 2. Dynamic per-version URL with macro expansion (Mozilla / mozjs style)
            with open(spec_file, "w") as f:
                f.write("""# Upstream-Changelog: https://www.firefox.com/en-US/firefox/%{version}/releasenotes/
Name: mozjs140
Version: 140.1.0
""")
            self.assertEqual(
                find_spec_upstream_changelog_url(tmpdir, "140.17.0"),
                "https://www.firefox.com/en-US/firefox/140.17.0/releasenotes/"
            )

            # 3. No directive present
            with open(spec_file, "w") as f:
                f.write("Name: plainpkg\nVersion: 1.0\n")
            self.assertIsNone(find_spec_upstream_changelog_url(tmpdir, "1.0"))

    def test_release_notes_html_parser(self):
        sample_html = """<html>
<head><style>.ignore { color: red; }</style></head>
<body>
<nav><a href="/home">Home</a></nav>
<header><h1>Header to ignore</h1></header>
<section>
  <h3>New Features</h3>
  <ul>
    <li>Vertical Tabs: Keep more pinned tabs in view.</li>
    <li>Custom Search Engines: Add more search shortcuts.</li>
  </ul>
  <h3>Fixed</h3>
  <ul>
    <li>Fixed crash on restoring tabs.</li>
  </ul>
</section>
<footer><p>Footer to ignore</p></footer>
</body>
</html>"""
        parser = ReleaseNotesHtmlParser()
        parser.feed(sample_html)
        md = parser.get_markdown()
        self.assertIn("### New Features", md)
        self.assertIn("* Vertical Tabs: Keep more pinned tabs in view.", md)
        self.assertIn("### Fixed", md)
        self.assertIn("* Fixed crash on restoring tabs.", md)
        self.assertNotIn("Header to ignore", md)
        self.assertNotIn("Footer to ignore", md)
        self.assertNotIn("Home", md)

    @patch("urllib.request.urlopen")
    def test_fetch_url_content_plaintext(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.headers = {"Content-Type": "text/plain; charset=utf-8"}
        mock_resp.read.return_value = b"2026.10.24:\n- Fixed RTP socket address\n- Added overflow check\n"
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        content = fetch_url_content("https://download.live555.com/changelog.txt", "2026.10.24")
        self.assertIsNotNone(content)
        self.assertIn("2026.10.24:", content)
        self.assertIn("- Fixed RTP socket address", content)

    @patch("urllib.request.urlopen")
    def test_fetch_url_content_html(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        mock_resp.read.return_value = b"<html><body><h3>Fixes</h3><ul><li>Fixed memory leak</li></ul></body></html>"
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        content = fetch_url_content("https://example.com/notes.html", "1.0")
        self.assertIsNotNone(content)
        self.assertIn("### Fixes", content)
        self.assertIn("* Fixed memory leak", content)

    @patch("upgrade.changelog.fetch_url_content")
    def test_format_changelog_entry_authoritative_directive(self, mock_fetch):
        with tempfile.TemporaryDirectory() as tmpdir:
            spec_file = os.path.join(tmpdir, "live555.spec")
            with open(spec_file, "w") as f:
                f.write("""# Upstream-Changelog: https://download.live555.com/changelog.txt
Name: live555
Version: 2026.10.24
""")
            # Mock fetch_url_content returning live555 changelog
            mock_fetch.return_value = """2026.10.24:
- In "RTPInterface::handleRead()", call "getpeername()" to set our address.
- Added a check to "AC3AudioStreamParser" for a buffer overflow.
2026.10.23:
- Older release entry
"""
            # Call format_changelog_entry with empty diff_text but package_dir pointing to spec
            res = format_changelog_entry("", "2026.10.24", package_dir=tmpdir)
            self.assertEqual(res.splitlines()[0], "- Update to version 2026.10.24:")
            self.assertIn('  * In "RTPInterface::handleRead()", call "getpeername()" to set our', res)
            self.assertIn('  * Added a check to "AC3AudioStreamParser" for a buffer overflow.', res)
            self.assertNotIn("Older release entry", res)
            mock_fetch.assert_called_once_with("https://download.live555.com/changelog.txt", "2026.10.24")



    def test_format_changelog_entry_gtk_vnc_date_header_and_o_bullets(self):
        """Verifies NEWS diffs with date-first headers (Nov  5, 2026: Release 1.6.0) and 'o' bullets are parsed."""
        diff_text = """--- NEWS.old
+++ NEWS.new
@@ -1,5 +1,15 @@
     GTK VNC News
     ============
+
+Nov  5, 2026: Release 1.6.0
+===========================
+
+ o Set gmp min version to 6.2.0
+ o Avoid accidental build dep on glib 2.76
+ o Keep tight encoding available even when jpeg support
+   is not built.
+
 Feb  7, 2025: Release 1.5.0
 ===========================
"""
        res = format_changelog_entry(diff_text, "1.6.0")
        self.assertEqual(res.splitlines()[0], "- Update to version 1.6.0:")
        self.assertIn("  * Set gmp min version to 6.2.0", res)
        self.assertIn("  * Avoid accidental build dep on glib 2.76", res)
        self.assertIn("  * Keep tight encoding available even when jpeg support is not built.", res)
        self.assertNotIn("Release 1.5.0", res)
        self.assertNotIn("No changelog found", res)

    def test_date_first_release_headers(self):
        """Verifies is_release_header_line matches date-prefixed release headers."""
        from helpers.upgrade.changelog import is_release_header_line
        headers = [
            "Nov  5, 2026: Release 1.6.0",
            "Feb  7, 2025: Release 1.5.0",
            "2026-11-05: Release 1.6.0",
            "2026-11-05 - 1.6.0",
            "15 October 2026: Version 2.0",
        ]
        for h in headers:
            self.assertTrue(is_release_header_line(h, h), f"Failed to recognize header: {h}")

    def test_o_bullet_character(self):
        """Verifies RE_BULLET recognizes lowercase 'o' bullets."""
        from helpers.upgrade.changelog import RE_BULLET
        m1 = RE_BULLET.match(" o Some feature")
        self.assertIsNotNone(m1)
        self.assertEqual(m1.group(2), "o")
        self.assertEqual(m1.group(3), "Some feature")

        m2 = RE_BULLET.match("   o Indented feature")
        self.assertIsNotNone(m2)
        self.assertEqual(m2.group(2), "o")
        self.assertEqual(m2.group(3), "Indented feature")

    def test_bracketed_category_headings_and_unbulleted_items(self):
        """Verifies bracketed category headings like [Features] and unbulleted items are formatted properly."""
        from helpers.upgrade.changelog import format_changelog_entry, MarkdownChangelogStrategy

        body = """[Features]
Add physical-layout setting to choose ISO/ANSI key geometry (fixes #85)
[Fixes]
Fix live color updates for Pressed/Active/Locked/Scanned states
WaylandUtils: don't wipe other KWin rules on Plasma 6.8 (fixes #81)
[Other]
Add customizable theme colors
Update German and Polish translations
update po"""
        res = format_changelog_entry(body, "1.4.4-6", strategy=MarkdownChangelogStrategy())
        self.assertIn("- Update to version 1.4.4-6:", res)
        self.assertIn("Features: Add physical-layout setting to choose ISO/ANSI key geometry", res)
        self.assertIn("Fixes:", res)
        self.assertIn("Fix live color updates for Pressed/Active/Locked/Scanned states", res)
        self.assertIn("WaylandUtils: don't wipe other KWin rules on Plasma 6.8", res)
        self.assertIn("Other: Add customizable theme colors", res)
        self.assertIn("Updated translations.", res)
        self.assertNotIn("No changelog found", res)

    def test_fetch_remote_release_notes_tag_permutations(self):
        """Verifies fetch_remote_release_notes tests dot and hyphen tag permutations."""
        from helpers.upgrade.changelog import fetch_remote_release_notes
        from unittest.mock import patch, MagicMock
        import urllib.error
        import json

        def side_effect(req, timeout=3.0):
            url = req.full_url
            if "1.4.4-6" in url:
                mock_resp = MagicMock()
                mock_resp.status = 200
                mock_resp.read.return_value = json.dumps({"body": "[Fixes]\nFix issue"}).encode("utf-8")
                mock_resp.__enter__.return_value = mock_resp
                return mock_resp
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        with patch("urllib.request.urlopen", side_effect=side_effect) as mock_urlopen:
            notes = fetch_remote_release_notes("https://github.com/foo/bar", "1.4.4.6")
            self.assertIsNotNone(notes)
            self.assertIn("Fix issue", notes)
            calls = [c[0][0].full_url for c in mock_urlopen.call_args_list]
            self.assertTrue(any("v1.4.4-6" in u or "1.4.4-6" in u for u in calls))

if __name__ == '__main__':
    unittest.main()
