---
name: pokecon-release-workflow
description: End-to-end release, versioning, documentation, and GitHub Wiki sync workflow for Poke-Controller Re: (Moi-poke/Poke-Controller-Re). Use whenever bumping the app version, updating README.md, docs/, or the GitHub Wiki (Poke-Controller-Re.wiki.git), running pre-release CI gates (ruff, mypy, bounds, userapi, api, docs, pytest), committing and pushing to main, or creating/publishing GitHub (draft) releases via gh.
---

# pokecon-release-workflow

Run a consistent, verifiable release pipeline for Poke-Controller Re: covering version bumps, repository documentation, GitHub Wiki synchronization, CI gates, git commit/push, and GitHub (draft) release creation.

## When to Use

- Bumping the Poke-Controller Re: version (`patch`, `minor`, or `major`) and preparing a release
- Syncing [`README.md`](../../../README.md), `docs/`, and the GitHub Wiki (`Poke-Controller-Re.wiki.git`) with current `main`
- Running all pre-release gates (`task ci`), pushing commits to `origin/main`, verifying GitHub Actions CI, and creating or updating a GitHub draft release
- Updating only the GitHub Wiki or documentation as part of a release cycle

## Steps

### 1. Preflight and Scope Confirmation

1. Confirm the repository root, current branch (`main`), current version ([`pyproject.toml`](../../../pyproject.toml) and [`SerialController/pokecon/__init__.py`](../../../SerialController/pokecon/__init__.py)), and `git status -sb`.
2. Inspect commits since the latest tag or release (`git tag -l --sort=-creatordate`, `gh release list --limit 5`, `git log <last-tag>..HEAD --oneline`) to inventory user-visible changes.
3. Determine the target scope before editing:
   - **Version bump**: Ask or infer `patch` / `minor` / `major` (or skip if the request is docs-only or Wiki-only).
   - **Release mode**: Default to `--draft`. Only publish (`--draft=false`) when the user explicitly asks to publish.
   - **Scratch isolation**: Never stage untracked local scratch files (such as local test scripts, `Template/blockly/`, `pokecon_imu_mesh_cache/`, `settings.*.ini`, or `pokecon*.lock`).

### 2. Bump Version (When Releasing a New Version)

Update the version source-of-truth files in sync so packaging, runtime, and lockfile never drift:

1. [`pyproject.toml`](../../../pyproject.toml): update `version = "X.Y.Z"`.
2. [`SerialController/pokecon/__init__.py`](../../../SerialController/pokecon/__init__.py): update `__version__ = "X.Y.Z"`.
3. Run `uv lock` to update the package entry in [`uv.lock`](../../../uv.lock).
4. Leave `min_app_version` / `minAppVersion` (`SerialController/pokecon/plugins/transports.py`, `docs/BCON_TRANSPORT.md`, `docs/pack_sample/pokecon.json`, and related tests) unchanged unless a breaking plugin or script-pack floor bump is intentionally required.
5. Verify consistency with `git grep -n "<old-version>" -- pyproject.toml SerialController README.md docs` to catch stale version mentions.

### 3. Update Repository Docs (`README.md` and `docs/`)

1. Update [`README.md`](../../../README.md):
   - Refresh the current version banner and feature tables if new user-facing capabilities were added.
   - Add or finalize the `### verX.Y.Z` section under `## 変更点` with accurate, concise Japanese bullet points.
2. Update affected `docs/*.md` files when behavior, UI labels, CLI flags, or public APIs changed. Keep [`AGENTS.md`](../../../AGENTS.md) concise and link-valid.
3. Verify all documentation references with `task docs` (or directly via Python):

```powershell
$env:PYTHONUTF8 = '1'
uv run --frozen python tools/gates/check_docs.py
```

### 4. Run Pre-Release Quality Gates

Run the full CI-equivalent gate suite (`task ci`) before committing (`PYTHONUTF8=1` is required on Windows so Japanese gate messages do not raise `UnicodeEncodeError`):

```powershell
$env:PYTHONUTF8 = '1'
uv run --frozen ruff check SerialController tools tests
uv run --frozen ruff format --check SerialController tools tests
uv run --frozen mypy SerialController tools tests
uv run --frozen python tools/gates/check_core.py
uv run --frozen python tools/gates/check_user_api.py
uv run --frozen python tools/gates/check_api_surface.py
uv run --frozen python tools/gates/check_docs.py
uv run --frozen pytest tests -q -n 4
```

- If preview or Window teardown code/tests changed, also run `tests/test_preview_fps_e2e.py` with `TEMP`, `TMP`, and `TMPDIR` pointed to a temporary directory outside the repository, because `test_preview_fps_e2e.py` skips all 35 tests when `tempfile.gettempdir()` resolves inside the repo.
- Never report a check or hardware/GUI verification as passed if it was not executed; state clearly what was not run and why.

### 5. Commit, Push, and Verify CI

1. Stage only the intended files explicitly (`git add -- <paths>`). Never use `git add -A`.
2. Verify no uncommitted formatting diff is masking a CI failure on committed files.
3. Commit with Conventional Commits (for example `chore(release): bump version to X.Y.Z` or `docs(readme): ...`) and push to `origin main`.
4. Confirm GitHub Actions CI passes on the pushed SHA:

```powershell
gh run list --limit 5 --json databaseId,headSha,status,conclusion,url
gh run view <run-id> --json status,conclusion,jobs
```

### 6. Sync GitHub Wiki (`Poke-Controller-Re.wiki.git`)

1. Derive the wiki remote URL from `git remote get-url origin` (replacing `.git` with `.wiki.git`) and clone it into a temporary directory outside the repo (for example `../_wiki_work`). Confirm the default branch (`master`).
2. Read `Wikiの編集方針.md` first and follow its role split, style rules, and change-trigger table:
   - **Role split**: `README.md` = overview/install/compat table/changelog; Wiki = task-oriented user guides (capabilities, migration caveats, preflight commands); `docs/` = specs and contracts; GitHub Releases = version summary and caveats. Do not duplicate large API tables into Wiki pages.
   - **Verify real UI and API names in code** before writing: check `SerialController/pokecon/ui/shell/chrome.py`, `clean_cards.py`, `Menubar.py`, `transport_names.py`, `SerialController/pokecon/domain/transport/registry.py`, and `api_surface.py` so labels match actual v0.1.0+ UI (`ツール ▾`, `▶ コマンド`, `🎮 操作`, `🔌 接続`, `⚙ 機器`, `出力ログ` / `問題・重要` / `入力ログ`, `legacy_text` / `switch-bcon`).
   - **Line endings**: Preserve CRLF (`\r\n`) on all edited Wiki `.md` files to match the repository's existing files and avoid noisy line-ending diffs.
   - **Link stability**: Use relative page names for Wiki-internal links. For repository references, prefer file-level links (`blob/main/README.md` or `tree/main/...`) over heading anchors so heading edits do not break Wiki links. Only use `#anchor` links when pointing to a stable, verified section heading, and avoid Japanese `#anchor` URLs when a file-level link is sufficient.
3. Update affected pages per the change-trigger table, and update `Home.md`, `_Sidebar.md`, and `文書一覧.md` whenever pages are added, renamed, or restructured.
4. Run an automated validation script via stdin (`uv run --frozen python -`) against the local `main` checkout before committing:
   - Confirm every `blob/main/` and `tree/main/` path exists on `main`, and any `#anchor` matches the GitHub heading slug in the target file.
   - Confirm every Wiki-internal link resolves to an existing `<page>.md` (and heading anchor if present).
   - Run a stale-phrase scan across all pages (excluding `Wikiの編集方針.md`) for obsolete UI names (such as old tab names or menu bar phrases), removed `Commands.*` submodules, and deprecated `README.md` anchors.
5. Commit focused changes in the wiki clone, push to `origin master`, verify `git status -sb`, and remove the temporary wiki clone directory when done.
6. In the final summary, distinguish verified checks (links, anchors, stale-phrase scan, push) from unverified checks (GitHub Web UI visual check, physical hardware walkthrough).

### 7. Create or Update GitHub Release

1. Check existing releases and tags (`gh release list --limit 10`, `git tag -l`).
2. Draft release notes summarizing changes since the previous release, migration caveats, and verification commands.
3. Write the release notes to a temporary UTF-8 file (no BOM) and pass `--notes-file` to avoid PowerShell encoding corruption:

```powershell
gh release create vX.Y.Z --draft --target <full-sha> --title "Poke-Controller Re: vX.Y.Z" --notes-file <tmp-md-path>
```

- If a draft for `vX.Y.Z` already exists, update it with `gh release edit vX.Y.Z --target <full-sha> --notes-file <tmp-md-path>`.
- Publish (`--draft=false`) only when explicitly requested by the user.

4. Verify metadata and UTF-8 body rendering with `gh release view vX.Y.Z --json tagName,name,isDraft,targetCommitish,url,body`, then delete the temporary notes file.

## Gotchas

- **PowerShell stderr behavior**: Under `$ErrorActionPreference = 'Stop'`, `git clone` and `git push` progress messages on stderr can abort a script in Windows PowerShell 5.1. Use `--quiet` or check `$LASTEXITCODE` directly.
- **PowerShell inline Python quoting**: For multi-line Wiki link/anchor validation scripts, pass the script via stdin (`uv run --frozen python -`) instead of inline `-c "..."` to avoid quote-escaping errors.
- **Windows encoding**: Always set `$env:PYTHONUTF8 = '1'` for gates/pytest and write release notes with `[System.IO.UTF8Encoding]::new($false)` before calling `gh release create --notes-file`.
- **Wiki default branch and line endings**: GitHub Wiki uses `master` with CRLF `.md` files, while the main repository uses `main`. Always check `git branch --show-current` and keep CRLF when editing Wiki pages.
- **No direct URL hardcoding in filtered shells**: Derive the wiki remote from `git remote get-url origin` instead of hardcoding full GitHub URLs in shell commands, and prefer file-level links over non-ASCII `#anchor` URLs when editing Markdown through automated tools.
- **Lock and settings files**: Never commit or manually delete `SerialController/pokecon*.lock` or personal `SerialController/settings*.ini` files.
