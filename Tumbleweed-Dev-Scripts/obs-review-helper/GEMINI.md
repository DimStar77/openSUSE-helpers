# openSUSE OBS Submit Request Review Workspace

Welcome! This workspace is set up to assist in reviewing submit requests targeting openSUSE:Factory against the official openSUSE packaging guidelines.

## 🛠️ Core Tooling & Verification Engine

We have developed a custom review helper utility in Python: `osc_review_helper.py`.

### Usage
- **List pending reviews** for the group (defaults to `opensuse-review-team` and `openSUSE:Factory`):
  ```bash
  python3 osc_review_helper.py list
  ```
- **Show request details and full unified diff**:
  ```bash
  python3 osc_review_helper.py show <request_id>
  ```
- **Run automated compliance checks** (the script scans the diff for guideline issues):
  ```bash
  python3 osc_review_helper.py verify <request_id>
  ```
- **Post a review comment to OBS**:
  ```bash
  python3 osc_review_helper.py comment <request_id> "your comment"
  ```
- **Accept a pending review on OBS**:
  ```bash
  python3 osc_review_helper.py accept <request_id> ["optional comment message"]
  ```

---

## 📋 The openSUSE Review Checklist (Guidelines)

During review, the helper script automatically flags low-level discrepancies, but you must combine it with a cognitive review of the diff using this checklist. 

*Mandate:* All referenced guidelines per topic from the [openSUSE Portal:Packaging Guidelines](https://en.opensuse.org/Portal:Packaging) (and any packaging standard in the `Category:Packaging` namespace) apply as basic rulesets to adhere to.

### 1. Spec File Header & Structure
- Must have the standard header pointing to `https://bugs.opensuse.org/` and the copyright boilerplate.
- Obsolete declarations must **NOT** be present. If found, flag them:
  - `BuildRoot: %{_tmppath}/...` is obsolete.
  - `%clean` section (containing `rm -rf %{buildroot}`) is obsolete.
  - `%defattr(-,root,root,-)` is obsolete in `%files` sections.

### 2. Path Macroization
- Ensure hardcoded system paths are replaced with standard RPM macros:
  - `/usr/bin/` $\rightarrow$ `%{_bindir}`
  - `/usr/sbin/` $\rightarrow$ `%{_sbindir}`
  - `/etc/` $\rightarrow$ `%{_sysconfdir}`
  - `/usr/share/` $\rightarrow$ `%{_datadir}`
  - `/usr/include/` $\rightarrow$ `%{_includedir}`

### 3. Changes Attribution & Integrity (`.changes` file)
- **Formatting & Best Practices (ref: openSUSE changes guidelines):**
  - **Reverse Chronological Order:** Newest entry goes at the very top.
  - **Automatic Entry:** Recommend that submitters always use `osc vc` to create/edit entries; it automatically formats the standard header: `Day Month Date Hour:Min:Sec UTC Year - Name <email>`.
  - **Line Length (Recommendation Only):** Limit lines to **67 characters** (recommended for standard tool wrapping; **do not** decline on this).
  - **Bullets (Recommendation Only):** First level must be `-`, second level must be `*`. (Avoid third-level indentation or deeper if possible; **do not** decline on this).
  - **Version Updates (Strict Guideline):** If a version update is performed, the version number must be explicitly specified somewhere inside the changes entry description (the style is flexible—e.g., `- Update to version 5.0.1:` at the top, or `- 5.0.1` as a bullet at the bottom are both fully acceptable). The entry must also contain a list/description of what is new or has changed (features, bugfixes, etc.). If no upstream changelog is available or if it offers no value, the entry must explicitly state: `* No changelog was made available.` (never leave the update entry empty or without details).
  - **No Version in Header (Strict Guideline):** The version or release number must **NOT** be appended to the header line (the line containing the date and email). The header line must strictly conform to the `osc vc` standard format.
  - **Security Formatting:** Security CVE entries should use the strict pattern: `- <CVE number> <description> <(bsc number)> <patch name>`.
  - **Bug Prefixes:** Use `boo#1234` (openSUSE) or `bsc#1234` (SUSE). `bnc#` is obsolete.

- **Content & Volume Management:**
  - **Relevance:** Focus on user-facing news and package changes (e.g., dependencies, patches). Avoid internal build/tool details.
  - **Length limit:** If a changelog entry exceeds **30 lines**, summarize and refer to local package docs (e.g., `/usr/share/doc/packages/$name/Changelog.md`).
  - **Useless Info:** Strip non-openSUSE platform mentions, credits (who reported/fixed), and bare web links to changelogs (which break offline).

- **Context-Aware Integrity & Permitted Edits:**
  - **Historical Stability:** You **shall not** modify or delete existing components (text between `----------` separators) once checked into official repositories.
  - **CRITICAL CHECK:** Any large-scale deletion of past history is a critical packaging regression and must be flagged.
  - **Allowed/Encouraged Minor Edits:** It is **perfectly valid** and acceptable to edit older entries in the `.changes` file *only* for the following:
    1. Small typo corrections.
    2. Injecting missing bug/CVE references (e.g. `boo#`/`bsc#` or `CVE-XXXX-XXXX`) into older entries.
    3. Trimming useless trailing whitespace.
    4. Merging SLE/openSUSE entries during SP/cross-repo merges (never lose CVE references).
  - *Review Action:* When reviewing, be fully context-aware: distinguish between safe corrections (small removals for typo/bug fixes) and destructive changelog truncation.

### 4. Patch Life Cycle Documentation (Strict Guideline)
- According to the [openSUSE Patch Life Cycle Guidelines](https://en.opensuse.org/openSUSE:Packaging_Patches_guidelines#Patch_life_cycle), **every patch addition, modification, or removal must be explicitly documented in the `.changes` file, including the exact patch filename**.
- The script automatically verifies that any patch added or dropped in the `.spec` diff has its filename mentioned inside the `.changes` diff. If missing, flag this discrepancy in your comment!

### 5. Shared Library Policy
- If a shared library (`libre`) gets an SOVERSION bump (e.g. `sover 43` $\rightarrow$ `sover 44`), ensure the subpackage is renamed accordingly (e.g. `libname` becomes `libre44`) and properly handled using `%ldconfig_scriptlets`.

### 6. Source URL & Package Source Verification (Strict Guideline)
- According to the [openSUSE Package Source Verification Guidelines](https://en.opensuse.org/openSUSE:Package_source_verification), the `Source:` (or `Source0:`) tag should preferably contain a full URL pointing directly to the upstream release tarball.
- This allows reviewers and automated tools to verify that the local tarball matches the official upstream release.
- If direct URL referencing is not possible (e.g., tracking an active SCM branch), the source tarball should be generated/fetched using an OBS source service file (`_service`) such as `obs_scm` or `tar_scm`.

### 7. Context-Aware Review and Deep Inspection
- Review the change as a proficient packager persona. Challenge the request where it makes sense. No appeasing, no inventing of issues, but honest feedback

---

## 🤖 Hybrid Review Workflow (How to Review)

When you are asked to review requests, follow this step-by-step workflow:

1. **List requests**: Run `python3 osc_review_helper.py list` to see what's pending.
2. **Verify request**: Run `python3 osc_review_helper.py verify <id>` to check for low-level static violations.
3. **Show details**: Run `python3 osc_review_helper.py show <id>` to inspect the description, active reviews, and full diff.
4. **Cognitive Synthesis & Collaborative Verification**:
   - Check if there are any CVE/security vulnerabilities solved.
   - Run the checks from the openSUSE checklist.
   - Understand and evaluate the change itself as an all-knowing openSUSE packaging expert
   - **STRICT PEER-REVIEW MANDATE:** You are operating as a collaborative peer programmer. You **must** present your findings, detailed diff analysis, and proposed review comment text to the user first. **Do not post any comments on OBS until the user has reviewed and explicitly agreed to your assessment.**
   - Once agreed:
     - If the package is clean, directly accept the review using:
       ```bash
       python3 osc_review_helper.py accept <request_id> "accepted by gemini"
       ```
     - If there are discrepancies, post the custom, guideline-referenced comment you discussed with the user:
       ```bash
       python3 osc_review_helper.py comment <request_id> "your custom comment"
       ```
       *Note: Format your review comments on OBS using Markdown where helpful (e.g., wrap code snippets, config options, or spec declarations in code blocks like \`\`\`...\`\`\`). Also, introduce yourself as Gemini (e.g., "Hi! This is Gemini, reviewing on behalf of the openSUSE review team.") whenever commenting for change.*
     - Remember, do **not** accept or decline requests on your own; always gain explicit user agreement first.
