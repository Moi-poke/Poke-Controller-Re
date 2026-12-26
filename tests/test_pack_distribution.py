"""パック配布・管理（逆依存・まとめ zip・zipball・URL 導入・CLI・管理画面）のテスト."""

from __future__ import annotations

import io
import json
import os
import shutil
import tkinter as tk
import urllib.error
import urllib.request
import zipfile
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from pokecon.app import ScriptPackTool
from pokecon.domain import pack_zip
from pokecon.runtime import script_pack
from pokecon.ui import script_pack_dialogs

_CLEAN_CMD = (
    "from Commands.Keys import Button\n"
    "from Commands.PythonCommandBase import PythonCommand\n"
)


def _create_pack_dir(
    parent: Path,
    name: str,
    *,
    version: str = "1.0.0",
    kind: str = "task",
    requires: list[str] | None = None,
    with_skill: bool = True,
    with_template: bool = False,
    command_src: str = _CLEAN_CMD,
    author: str = "tester",
    description: str = "検証用パック",
) -> Path:
    pdir = parent / name
    (pdir / "commands").mkdir(parents=True, exist_ok=True)
    cmd_name = f"{name.replace('-', '_').title().replace('_', '')}.py"
    (pdir / "commands" / cmd_name).write_text(command_src, encoding="utf-8")
    templates: list[str] = []
    if with_template:
        (pdir / "templates").mkdir(parents=True, exist_ok=True)
        (pdir / "templates" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        templates.append("a.png")
    skill = ""
    if with_skill:
        (pdir / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
        skill = "SKILL.md"
    manifest: dict[str, Any] = {
        "format": 1,
        "name": name,
        "version": version,
        "author": author,
        "description": description,
        "minAppVersion": "0.1.0",
        "kind": kind,
        "requires": list(requires or []),
        "commands": [cmd_name],
        "templates": templates,
    }
    if skill:
        manifest["skill"] = skill
    (pdir / "pokecon.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return pdir


def _install_dir_as_zip(app: Path, src_dir: Path, tmp_path: Path) -> None:
    out_zip = tmp_path / f"{src_dir.name}-{id(src_dir)}.zip"
    pack_zip.create_pack(src_dir, out_zip)
    res = script_pack.install_zip(app, out_zip, allow_overwrite=True)
    assert res.status == "installed", res.message


def _make_zipball(src_dirs: list[Path], wrapper: str, out_zip: Path) -> Path:
    """GitHub zipball 形式（外側フォルダ 1 段付き）の zip を生成する."""
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        if len(src_dirs) == 1:
            base = src_dirs[0]
            for fp in base.rglob("*"):
                if fp.is_file():
                    arc = f"{wrapper}/{fp.relative_to(base).as_posix()}"
                    zf.write(fp, arc)
        else:
            for base in src_dirs:
                for fp in base.rglob("*"):
                    if fp.is_file():
                        arc = f"{wrapper}/{base.name}/{fp.relative_to(base).as_posix()}"
                        zf.write(fp, arc)
    return out_zip


def _create_hidden_tk_root() -> tk.Tk:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.fail(f"Tk の初期化に失敗しました: {exc}")
    root.withdraw()
    return root


# ---------------------------------------------------------------------------
# 1. 逆依存・依存不足検知
# ---------------------------------------------------------------------------


def test_reverse_dependencies_warn_on_uninstall_and_mark_broken(
    tmp_path: Path,
) -> None:
    """Given swsh-reboot が swsh-core に依存している、When swsh-core を削除すると、Then 既定では確認停止し、強制削除後は依存不足を返す。"""
    app = tmp_path / "app"
    core = _create_pack_dir(tmp_path / "src", "swsh-core", kind="core")
    reboot = _create_pack_dir(
        tmp_path / "src",
        "swsh-reboot",
        kind="task",
        requires=["swsh-core>=1.0.0"],
    )
    _install_dir_as_zip(app, core, tmp_path)
    _install_dir_as_zip(app, reboot, tmp_path)

    assert script_pack.find_dependents(app, "swsh-core") == ["swsh-reboot"]
    blocked = script_pack.uninstall_package(app, "swsh-core")
    assert blocked.status == "confirm-dependents"
    assert blocked.dependents == ["swsh-reboot"]
    assert (app / "Packs" / "swsh-core").is_dir()

    removed = script_pack.uninstall_package(
        app, "swsh-core", allow_break_dependents=True
    )
    assert removed.status == "removed"
    assert not (app / "Packs" / "swsh-core").is_dir()

    reboot_rec = script_pack.read_record(app, "swsh-reboot")
    assert reboot_rec is not None
    issues = script_pack.pack_dependency_issues(app, reboot_rec)
    assert issues
    assert "swsh-core" in issues[0]


# ---------------------------------------------------------------------------
# 2. まとめ zip・zipball・ロールバック
# ---------------------------------------------------------------------------


def test_bundle_pack_create_discover_and_install_in_dependency_order(
    tmp_path: Path,
) -> None:
    """Given core と task の 2 パック、When まとめ zip を生成・導入すると、Then 依存順で一括導入される。"""
    src = tmp_path / "src"
    core = _create_pack_dir(src, "swsh-core", version="1.2.0", kind="core")
    task = _create_pack_dir(
        src, "swsh-task", version="0.5.0", kind="task", requires=["swsh-core>=1.0.0"]
    )
    bundle = tmp_path / "bundle.zip"
    # あえて逆順（task 先）で梱包しても導入側が依存順へ並べること
    names = pack_zip.create_bundle_pack([task, core], bundle)
    assert any(n.startswith("swsh-core/") for n in names)
    assert any(n.startswith("swsh-task/") for n in names)

    staged = tmp_path / "staged"
    pack_zip.safe_extract(bundle, staged)
    found = pack_zip.discover_staged_packs(staged)
    assert [p.name for p in found] == ["swsh-core", "swsh-task"]

    app = tmp_path / "app"
    res = script_pack.install_zip(app, bundle)
    assert res.status == "installed", res.message
    assert res.installed_packs == ["swsh-core", "swsh-task"]
    assert (app / "Packs" / "swsh-core" / "pokecon.json").is_file()
    assert (app / "Packs" / "swsh-task" / "pokecon.json").is_file()


def test_zipball_strips_outer_wrapper_for_single_and_bundle(tmp_path: Path) -> None:
    """Given GitHub zipball 形式（外側フォルダ付き）、When 導入すると、Then 単体もまとめも外側を剥がして導入できる。"""
    src = tmp_path / "src"
    core = _create_pack_dir(src, "swsh-core", kind="core")
    task = _create_pack_dir(src, "swsh-task", kind="task", requires=["swsh-core"])

    single_zb = _make_zipball([core], "owner-swsh-abc1234", tmp_path / "single_zb.zip")
    app1 = tmp_path / "app1"
    r1 = script_pack.install_zip(app1, single_zb)
    assert r1.status == "installed", r1.message
    assert (app1 / "Packs" / "swsh-core" / "pokecon.json").is_file()

    bundle_zb = _make_zipball(
        [core, task], "owner-swsh-abc1234", tmp_path / "bundle_zb.zip"
    )
    app2 = tmp_path / "app2"
    r2 = script_pack.install_zip(app2, bundle_zb)
    assert r2.status == "installed", r2.message
    assert (app2 / "Packs" / "swsh-core" / "pokecon.json").is_file()
    assert (app2 / "Packs" / "swsh-task" / "pokecon.json").is_file()


def test_bundle_skips_same_or_newer_and_confirms_upgrade(tmp_path: Path) -> None:
    """Given 導入済みが同版・新版・旧版、When まとめ zip を導入すると、Then 同版/新版はスキップし旧版は上書き確認後に更新される。"""
    app = tmp_path / "app"
    old_src = tmp_path / "old"
    _install_dir_as_zip(
        app,
        _create_pack_dir(old_src, "swsh-core", version="2.0.0", kind="core"),
        tmp_path,
    )
    _install_dir_as_zip(
        app,
        _create_pack_dir(old_src, "swsh-task", version="1.0.0", kind="task"),
        tmp_path,
    )

    new_src = tmp_path / "new"
    core_older = _create_pack_dir(new_src, "swsh-core", version="1.0.0", kind="core")
    task_newer = _create_pack_dir(
        new_src,
        "swsh-task",
        version="1.5.0",
        kind="task",
        requires=["swsh-core>=1.0.0"],
    )
    fresh = _create_pack_dir(new_src, "swsh-fresh", version="0.1.0", kind="task")
    bundle = tmp_path / "upgrade.zip"
    pack_zip.create_bundle_pack([core_older, task_newer, fresh], bundle)

    confirm = script_pack.install_zip(app, bundle)
    assert confirm.status == "confirm-overwrite"
    assert not (app / "Packs" / "swsh-fresh").exists()

    done = script_pack.install_zip(app, bundle, allow_overwrite=True)
    assert done.status == "installed", done.message
    assert "swsh-core" in done.skipped_packs
    assert "swsh-task" in done.installed_packs
    assert "swsh-fresh" in done.installed_packs
    assert script_pack.read_record(app, "swsh-core").version == "2.0.0"
    assert script_pack.read_record(app, "swsh-task").version == "1.5.0"


def test_bundle_validation_failure_writes_nothing(tmp_path: Path) -> None:
    """Given まとめ zip 内に不正パックが 1 つ含まれる、When 導入すると、Then 何も書き込まず failed を返す。"""
    src = tmp_path / "src"
    good = _create_pack_dir(src, "swsh-core", kind="core")
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as zf:
        for fp in good.rglob("*"):
            if fp.is_file():
                zf.write(fp, f"swsh-core/{fp.relative_to(good).as_posix()}")
        zf.writestr("broken-pack/pokecon.json", "{not valid json")

    app = tmp_path / "app"
    res = script_pack.install_zip(app, bad)
    assert res.status == "failed"
    assert not (app / "Packs" / "swsh-core").exists()


def test_bundle_rollback_restores_all_on_mid_install_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given 1 個目（更新）成功後に 2 個目（新規）で OSError が発生、When まとめ zip を導入すると、Then 全パックが導入前に戻る。"""
    app = tmp_path / "app"
    v1_src = tmp_path / "v1"
    _install_dir_as_zip(
        app,
        _create_pack_dir(v1_src, "swsh-core", version="1.0.0", kind="core"),
        tmp_path,
    )

    v2_src = tmp_path / "v2"
    core_v2 = _create_pack_dir(v2_src, "swsh-core", version="2.0.0", kind="core")
    task_new = _create_pack_dir(
        v2_src, "swsh-task", version="1.0.0", kind="task", requires=["swsh-core>=2.0.0"]
    )
    bundle = tmp_path / "rb.zip"
    pack_zip.create_bundle_pack([core_v2, task_new], bundle)

    real_replace = os.replace
    target_task_dir = (app / "Packs" / "swsh-task").resolve()

    def flaky_replace(src_p: Any, dst_p: Any) -> None:
        if Path(dst_p).resolve() == target_task_dir:
            raise OSError("disk full simulated")
        real_replace(src_p, dst_p)

    monkeypatch.setattr(script_pack.os, "replace", flaky_replace)

    res = script_pack.install_zip(app, bundle, allow_overwrite=True)
    assert res.status == "failed"
    assert not (app / "Packs" / "swsh-task").exists()
    core_rec = script_pack.read_record(app, "swsh-core")
    assert core_rec is not None
    assert core_rec.version == "1.0.0"


# ---------------------------------------------------------------------------
# 3. URL 導入（pack_url.py）
# ---------------------------------------------------------------------------


def test_pack_url_validation_and_github_repo_parsing() -> None:
    """Given 各種 URL、When 検証・GitHub 判定すると、Then https のみ許可しリポジトリ URL だけ抽出する。"""
    from pokecon.runtime import pack_url

    url, host = pack_url.validate_https_url("https://github.com/owner/repo")
    assert url == "https://github.com/owner/repo"
    assert host == "github.com"

    for bad in (
        "http://example.com/a.zip",
        "file:///C:/a.zip",
        "https://user:pass@example.com/a.zip",
        "not-a-url",
    ):
        with pytest.raises(pack_url.PackUrlError):
            pack_url.validate_https_url(bad)

    assert pack_url.parse_github_repo_url("https://github.com/owner/repo") == (
        "owner",
        "repo",
    )
    assert pack_url.parse_github_repo_url(
        "https://github.com/owner/repo/releases/latest/"
    ) == ("owner", "repo")
    assert (
        pack_url.parse_github_repo_url(
            "https://github.com/owner/repo/releases/download/v1/pack.zip"
        )
        is None
    )
    assert pack_url.parse_github_repo_url("https://example.com/pack.zip") is None


def test_pack_url_resolve_release_assets_and_zipball_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given GitHub API 応答、When resolve_pack_url() を呼ぶと、Then .zip 添付／複数候補／zipball フォールバックを切り分ける。"""
    from pokecon.runtime import pack_url

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._buf = io.BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    # 1. 添付 .zip 1 件
    def _one_asset(req: Any, timeout: float = 30.0) -> _FakeResp:
        payload = {
            "assets": [
                {
                    "name": "swsh-pack-1.0.0.zip",
                    "browser_download_url": "https://github.com/o/r/releases/download/v1/swsh-pack-1.0.0.zip",
                }
            ],
            "zipball_url": "https://api.github.com/repos/o/r/zipball/v1",
        }
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(pack_url.urllib.request, "urlopen", _one_asset)
    r1 = pack_url.resolve_pack_url("https://github.com/o/r")
    assert len(r1.candidates) == 1
    assert r1.candidates[0].is_zipball is False
    assert r1.candidates[0].name == "swsh-pack-1.0.0.zip"

    # 2. 添付 .zip 複数件
    def _multi_asset(req: Any, timeout: float = 30.0) -> _FakeResp:
        payload = {
            "assets": [
                {
                    "name": "a.zip",
                    "browser_download_url": "https://github.com/o/r/releases/download/v1/a.zip",
                },
                {
                    "name": "b.zip",
                    "browser_download_url": "https://github.com/o/r/releases/download/v1/b.zip",
                },
            ]
        }
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(pack_url.urllib.request, "urlopen", _multi_asset)
    r2 = pack_url.resolve_pack_url("https://github.com/o/r")
    assert [c.name for c in r2.candidates] == ["a.zip", "b.zip"]

    # 3. 添付 .zip なし -> zipball_url フォールバック
    def _no_asset(req: Any, timeout: float = 30.0) -> _FakeResp:
        payload = {
            "assets": [
                {
                    "name": "README.txt",
                    "browser_download_url": "https://example.com/r.txt",
                }
            ],
            "zipball_url": "https://api.github.com/repos/o/r/zipball/v1",
        }
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(pack_url.urllib.request, "urlopen", _no_asset)
    r3 = pack_url.resolve_pack_url("https://github.com/o/r")
    assert len(r3.candidates) == 1
    assert r3.candidates[0].is_zipball is True
    assert "zipball" in r3.candidates[0].url

    # 4. Release 404 -> デフォルトブランチ zipball
    def _not_found(req: Any, timeout: float = 30.0) -> _FakeResp:
        raise urllib.error.HTTPError(
            req.full_url, 404, "Not Found", hdrs=Message(), fp=None
        )

    monkeypatch.setattr(pack_url.urllib.request, "urlopen", _not_found)
    r4 = pack_url.resolve_pack_url("https://github.com/o/r")
    assert len(r4.candidates) == 1
    assert r4.candidates[0].is_zipball is True
    assert r4.candidates[0].url == "https://api.github.com/repos/o/r/zipball"


def test_pack_url_download_rejects_oversize_non_zip_and_http_redirect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given 異常なダウンロード応答、When download_zip_to_temp() を呼ぶと、Then サイズ超過・非 ZIP・http リダイレクトを拒否する。"""
    from pokecon.runtime import pack_url

    class _FakeOpener:
        def __init__(self, body: bytes, final_url: str) -> None:
            self._body = body
            self._final_url = final_url

        def open(self, req: Any, timeout: float = 30.0) -> Any:
            buf = io.BytesIO(self._body)

            class _Resp:
                def read(self, n: int = -1) -> bytes:
                    return buf.read(n)

                def geturl(self) -> str:
                    return self_outer._final_url

                def __enter__(self) -> _Resp:
                    return self

                def __exit__(self, *_a: Any) -> None:
                    return None

            self_outer = self
            return _Resp()

    # サイズ超過
    monkeypatch.setattr(
        pack_url,
        "_build_https_opener",
        lambda: _FakeOpener(b"PK\x03\x04" + b"x" * 100, "https://example.com/a.zip"),
    )
    with pytest.raises(pack_url.PackUrlError, match="上限"):
        pack_url.download_zip_to_temp(
            "https://example.com/a.zip", tmp_path, max_bytes=20
        )

    # 非 ZIP
    monkeypatch.setattr(
        pack_url,
        "_build_https_opener",
        lambda: _FakeOpener(b"<html>not zip</html>", "https://example.com/a.zip"),
    )
    with pytest.raises(pack_url.PackUrlError, match="ZIP"):
        pack_url.download_zip_to_temp("https://example.com/a.zip", tmp_path)

    # 非 HTTPS リダイレクトハンドラが拒否すること
    handler = pack_url._HttpsOnlyRedirectHandler()
    with pytest.raises(pack_url.PackUrlError, match="https"):
        handler.redirect_request(
            urllib.request.Request("https://example.com/a.zip"),
            None,
            302,
            "Found",
            {},
            "http://evil.example.com/a.zip",
        )


# ---------------------------------------------------------------------------
# 4. CLI（ScriptPackTool.py）
# ---------------------------------------------------------------------------


def test_cli_pack_with_deps_list_and_uninstall_dependents(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Given 依存関係のある 2 パック、When CLI の pack --with-deps / uninstall / list を実行すると、Then 期待どおり動作する。"""
    app = tmp_path / "app"
    src = tmp_path / "src"
    core = _create_pack_dir(src, "swsh-core", kind="core")
    task = _create_pack_dir(
        src, "swsh-task", kind="task", requires=["swsh-core>=1.0.0"]
    )
    _install_dir_as_zip(app, core, tmp_path)
    _install_dir_as_zip(app, task, tmp_path)

    out_zip = tmp_path / "with_deps.zip"
    assert (
        ScriptPackTool.main(
            [
                "pack",
                str(app / "Packs" / "swsh-task"),
                str(out_zip),
                "--with-deps",
                "--app-dir",
                str(app),
            ]
        )
        == 0
    )
    with zipfile.ZipFile(out_zip) as zf:
        arc_names = zf.namelist()
    assert any(n.startswith("swsh-core/") for n in arc_names)
    assert any(n.startswith("swsh-task/") for n in arc_names)

    # uninstall: 被依存ありの場合は --yes 必須＆影響パック名表示
    assert ScriptPackTool.main(["uninstall", "swsh-core", "--app-dir", str(app)]) == 1
    # 強行削除後は list に [依存不足] が出る
    assert (
        ScriptPackTool.main(["uninstall", "swsh-core", "--app-dir", str(app), "--yes"])
        == 0
    )
    assert ScriptPackTool.main(["list", "--app-dir", str(app)]) == 0
    out = capsys.readouterr().out
    assert "swsh-task" in out
    assert "依存不足" in out


# ---------------------------------------------------------------------------
# 5. GUI パック管理画面（PackManagerDialog）
# ---------------------------------------------------------------------------


def test_pack_manager_dialog_lists_details_warns_delete_and_exports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given 依存関係のある 2 パックと実 Tk、When PackManagerDialog を操作すると、Then 一覧・詳細・被依存警告・依存込み書き出し・依存不足表示が動く。"""
    app = tmp_path / "app"
    src = tmp_path / "src"
    core = _create_pack_dir(src, "swsh-core", kind="core", with_skill=True)
    task = _create_pack_dir(
        src,
        "swsh-task",
        kind="task",
        requires=["swsh-core>=1.0.0"],
        with_skill=False,
        with_template=True,
    )
    _install_dir_as_zip(app, core, tmp_path)
    _install_dir_as_zip(app, task, tmp_path)

    reloaded = {"count": 0}
    root = _create_hidden_tk_root()
    try:
        dlg = script_pack_dialogs.PackManagerDialog(
            root,
            str(app),
            is_busy=lambda: False,
            reload_commands=lambda: reloaded.__setitem__(
                "count", reloaded["count"] + 1
            ),
        )
        assert dlg.tree.exists("swsh-core")
        assert dlg.tree.exists("swsh-task")
        assert dlg.tree.set("swsh-core", "state") == "正常"

        # swsh-core 選択時: 被依存 swsh-task と SKILL.md ボタン有効
        dlg.tree.selection_set("swsh-core")
        dlg.on_select()
        assert "swsh-task" in str(dlg.detail_vars["dependents"].get())
        assert str(dlg.open_skill_btn.cget("state")) == "normal"

        # swsh-task 選択時: 依存先 swsh-core・画像 1 件・SKILL.md ボタン無効
        dlg.tree.selection_set("swsh-task")
        dlg.on_select()
        assert "swsh-core" in str(dlg.detail_vars["requires"].get())
        assert "1" in str(dlg.detail_vars["templates"].get())
        assert str(dlg.open_skill_btn.cget("state")) == "disabled"

        # 書き出し: requires ありのため既定 ON のまとめ zip オプションで書き出す
        out_zip = tmp_path / "exported.zip"
        monkeypatch.setattr(dlg, "_ask_export_include_deps", lambda _rec: True)
        monkeypatch.setattr(
            script_pack_dialogs.filedialog,
            "asksaveasfilename",
            lambda **_kw: str(out_zip),
        )
        monkeypatch.setattr(
            script_pack_dialogs.tkmsg, "showinfo", lambda *_a, **_k: None
        )
        dlg.on_export()
        assert out_zip.is_file()
        with zipfile.ZipFile(out_zip) as zf:
            names = zf.namelist()
        assert any(n.startswith("swsh-core/") for n in names)
        assert any(n.startswith("swsh-task/") for n in names)

        # 削除: 被依存警告を出し、OK なら削除されて swsh-task が依存不足表示になる
        prompts: list[tuple[str, str]] = []

        def fake_askyesno(title: str, body: str, parent: Any = None) -> bool:
            prompts.append((title, body))
            return True

        monkeypatch.setattr(script_pack_dialogs.tkmsg, "askyesno", fake_askyesno)
        dlg.tree.selection_set("swsh-core")
        dlg.on_select()
        dlg.on_delete()
        assert any("swsh-task" in body for _t, body in prompts)
        assert not (app / "Packs" / "swsh-core").exists()
        assert "依存不足" in dlg.tree.set("swsh-task", "state")
        assert reloaded["count"] == 1

        dlg.win.destroy()
    finally:
        root.destroy()
        shutil.rmtree(tmp_path / "src", ignore_errors=True)
