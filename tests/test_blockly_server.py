#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Blockly v2 単一オリジン HTTP+SSE サーバおよび v2 お手本 4 種のテスト。"""

from __future__ import annotations

import json
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from pokecon.domain.blockly import (
    generate_python,
    parse_document,
    validate_document,
    validate_generated_code,
)
from pokecon.ui.blockly import BlocklyServer

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CTRL_DIR = _REPO_ROOT / "SerialController"


def _copy_static_assets(app_dir: Path) -> None:
    """テスト用 app_dir へ最小静的アセットをコピーする。"""
    shutil.copytree(_CTRL_DIR / "assets" / "blockly", app_dir / "assets" / "blockly")
    dst_fonts = app_dir / "assets" / "fonts"
    dst_fonts.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        _CTRL_DIR / "assets" / "fonts" / "UDEVGothic-Regular.ttf",
        dst_fonts / "UDEVGothic-Regular.ttf",
    )
    dst_plugins = app_dir / "plugins" / "blockly_blocks"
    dst_plugins.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        _CTRL_DIR / "plugins" / "blockly_blocks" / "gemini_decision.py",
        dst_plugins / "gemini_decision.py",
    )


def _http_req(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if body is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return (
                int(resp.status),
                {k.lower(): v for k, v in resp.headers.items()},
                resp.read(),
            )
    except urllib.error.HTTPError as exc:
        return (
            int(exc.code),
            {k.lower(): v for k, v in exc.headers.items()},
            exc.read(),
        )


def test_bundled_v2_templates_pass_all_domain_checks() -> None:
    # Given: assets/blockly/templates/*.blockly.json の全 4 ファイル
    tdir = _CTRL_DIR / "assets" / "blockly" / "templates"
    files = sorted(tdir.glob("*.blockly.json"))
    assert len(files) == 4

    # When/Then: 全ファイルが format:2 パース・検証・生成・AST 検査をエラー 0 で通る
    for fp in files:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        doc, parse_diags = parse_document(raw)
        assert doc is not None, f"{fp.name}: {parse_diags}"
        assert not [d for d in parse_diags if d.level == "error"], fp.name

        v_diags = validate_document(doc)
        assert not [d for d in v_diags if d.level == "error"], f"{fp.name}: {v_diags}"

        gen = generate_python(doc)
        assert not [d for d in gen.diagnostics if d.level == "error"], (
            f"{fp.name}: {gen.diagnostics}"
        )
        ast_diags = validate_generated_code(gen.code)
        assert not ast_diags, f"{fp.name}: {ast_diags}"


def test_server_security_static_assets_and_api_sse_roundtrip(tmp_path: Path) -> None:
    # Given: 静的アセットと Gemini プラグインを配置した BlocklyServer を起動
    app_dir = tmp_path / "app"
    _copy_static_assets(app_dir)
    changed_calls: list[int] = []
    srv = BlocklyServer(
        app_dir,
        preferred_port=0,
        on_commands_changed=lambda: changed_calls.append(1),
    )
    url = srv.start()
    auth = {"X-PokeCon-Token": srv.token}
    try:
        # 静的配信 + トークン注入確認
        st, hdrs, body = _http_req(url)
        assert st == 200
        assert "text/html" in hdrs["content-type"]
        assert srv.token in body.decode("utf-8")
        assert hdrs.get("cache-control") == "no-store"

        st, hdrs, _ = _http_req(url + "app/main.mjs")
        assert st == 200 and "javascript" in hdrs["content-type"]

        st, hdrs, _ = _http_req(url + "icons/observe_wait.png")
        assert st == 200 and hdrs["content-type"] == "image/png"

        st, hdrs, _ = _http_req(url + "vendor/fonts/UDEVGothic-Regular.ttf")
        assert st == 200 and "font/ttf" in hdrs["content-type"]

        st, _, _ = _http_req(url + "vendor/blockly/blockly_compressed.js")
        assert st == 200

        # セキュリティ境界: トークン無し・不正 Origin・トラバーサル
        st, _, _ = _http_req(url + "api/catalog")
        assert st == 403

        st, _, _ = _http_req(
            url + "api/catalog",
            headers={**auth, "Origin": "https://evil.example"},
        )
        assert st == 403

        st, _, _ = _http_req(url + "styles/../index.html")
        assert st in (403, 404)

        # カタログ・お手本 4 件
        st, _, raw_cat = _http_req(url + "api/catalog", headers=auth)
        assert st == 200
        cat = json.loads(raw_cat.decode("utf-8"))
        assert len(cat["categories"]) == 6
        assert any(e["type"] == "gemini_decide_yes_no" for e in cat["extensions"])

        st, _, raw_tpl = _http_req(url + "api/templates", headers=auth)
        assert st == 200
        tpls = json.loads(raw_tpl.decode("utf-8"))["templates"]
        assert len(tpls) == 4

        # 保存 -> 一覧 -> 読込 -> 外部 .py 編集 -> 409 -> force 上書き
        doc = {
            "format": 2,
            "meta": {
                "stem": "SrvTestCmd",
                "name": "サーバ検証",
                "tags": ["blockly"],
                "scope": {"kind": "standalone", "pack": ""},
                "updatedBy": "human",
            },
            "inputs": [],
            "workspace": {
                "blocks": {
                    "languageVersion": 0,
                    "blocks": [
                        {
                            "type": "pokecon_program",
                            "id": "p1",
                            "fields": {"NAME": "サーバ検証"},
                            "inputs": {
                                "DO": {
                                    "block": {
                                        "type": "pokecon_wait",
                                        "id": "w1",
                                        "fields": {"SEC": 1.0},
                                    }
                                }
                            },
                        }
                    ],
                }
            },
        }
        st, _, raw_saved = _http_req(
            url + "api/workspace/save",
            method="POST",
            headers=auth,
            body={"document": doc},
        )
        assert st == 200, raw_saved
        saved = json.loads(raw_saved.decode("utf-8"))
        assert saved["pyWritten"] is True
        assert len(changed_calls) == 1

        st, _, raw_list = _http_req(url + "api/workspaces", headers=auth)
        assert st == 200
        assert any(
            w["stem"] == "SrvTestCmd"
            for w in json.loads(raw_list.decode("utf-8"))["workspaces"]
        )

        py_path = Path(saved["pyPath"])
        py_path.write_text("# external hand edit\n", encoding="utf-8")

        st, _, raw_loaded = _http_req(
            url + "api/workspace?scope=standalone&stem=SrvTestCmd&preferSession=0",
            headers=auth,
        )
        assert st == 200
        loaded = json.loads(raw_loaded.decode("utf-8"))
        assert loaded["externalPyModified"] is True

        st, _, raw_conflict = _http_req(
            url + "api/workspace/save",
            method="POST",
            headers=auth,
            body={"document": loaded["document"]},
        )
        assert st == 409
        assert (
            json.loads(raw_conflict.decode("utf-8"))["code"] == "external_py_modified"
        )

        st, _, _ = _http_req(
            url + "api/workspace/save",
            method="POST",
            headers=auth,
            body={"document": loaded["document"], "forceOverwriteExternal": True},
        )
        assert st == 200

        # SSE 購読中に session/sync -> patch -> patch_applied 受信 & 409 revision_conflict
        received_events: list[str] = []
        ready_ev = threading.Event()
        got_patch_ev = threading.Event()

        def _read_sse() -> None:
            sse_url = f"{url}api/events?token={srv.token}"
            with urllib.request.urlopen(sse_url, timeout=10) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8").strip()
                    if line.startswith("event: "):
                        ev_name = line[7:].strip()
                        received_events.append(ev_name)
                        if ev_name == "ready":
                            ready_ev.set()
                        elif ev_name == "patch_applied":
                            got_patch_ev.set()
                            break

        thr = threading.Thread(target=_read_sse, daemon=True)
        thr.start()
        assert ready_ev.wait(timeout=3.0)

        st, _, raw_sync = _http_req(
            url + "api/session/sync",
            method="POST",
            headers=auth,
            body={"document": loaded["document"]},
        )
        assert st == 200
        rev = json.loads(raw_sync.decode("utf-8"))["revision"]

        st, _, raw_rev_err = _http_req(
            url + "api/workspace/patch",
            method="POST",
            headers=auth,
            body={
                "scope": "standalone",
                "stem": "SrvTestCmd",
                "baseRevision": rev + 99,
                "ops": [
                    {"op": "set_field", "blockId": "w1", "field": "SEC", "value": 2.0}
                ],
            },
        )
        assert st == 409
        assert json.loads(raw_rev_err.decode("utf-8"))["code"] == "revision_conflict"

        st, _, _ = _http_req(
            url + "api/workspace/patch",
            method="POST",
            headers=auth,
            body={
                "scope": "standalone",
                "stem": "SrvTestCmd",
                "baseRevision": rev,
                "summary": "2秒に変更",
                "ops": [
                    {"op": "set_field", "blockId": "w1", "field": "SEC", "value": 2.0}
                ],
            },
        )
        assert st == 200
        assert got_patch_ev.wait(timeout=3.0)
        assert "patch_applied" in received_events
        thr.join(timeout=2.0)

        # 削除
        st, _, _ = _http_req(
            url + "api/workspace/delete",
            method="POST",
            headers=auth,
            body={"scope": "standalone", "stem": "SrvTestCmd"},
        )
        assert st == 200
        assert not py_path.exists()
        assert len(changed_calls) == 3
    finally:
        srv.stop()


def test_sse_rejects_missing_token(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    _copy_static_assets(app_dir)
    srv = BlocklyServer(app_dir, preferred_port=0)
    url = srv.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(url + "api/events", timeout=3)
        assert exc_info.value.code == 403
    finally:
        srv.stop()


def test_server_phase35_security_headers_rename_focus_and_sse_cap(
    tmp_path: Path,
) -> None:
    import socket

    app_dir = tmp_path / "app"
    _copy_static_assets(app_dir)
    srv = BlocklyServer(app_dir, preferred_port=0)
    url = srv.start()
    auth = {"X-PokeCon-Token": srv.token}
    try:
        # セキュリティヘッダ確認
        st, hdrs, _ = _http_req(url)
        assert st == 200
        assert "content-security-policy" in hdrs
        assert hdrs.get("x-frame-options") == "DENY"
        assert hdrs.get("referrer-policy") == "no-referrer"

        # Sec-Fetch-Site: cross-site 拒否
        st, _, _ = _http_req(
            url + "api/health", headers={**auth, "Sec-Fetch-Site": "cross-site"}
        )
        assert st == 403

        # 空 Host 拒否（生の HTTP/1.0 リクエストで送信）
        with socket.create_connection(("127.0.0.1", srv.port), timeout=3) as sock:
            sock.sendall(b"GET /api/health HTTP/1.0\r\n\r\n")
            raw_resp = sock.recv(1024).decode("utf-8", errors="ignore")
        assert "403" in raw_resp

        # focus & scoped catalog
        sub_id, _ = srv.service.live_hub.subscribe()
        try:
            st, _, raw_focus = _http_req(
                url + "api/session/focus",
                method="POST",
                headers=auth,
                body={"subId": sub_id, "scope": "standalone", "stem": "FooCmd"},
            )
            assert (
                st == 200 and json.loads(raw_focus.decode("utf-8"))["updated"] is True
            )
        finally:
            srv.service.live_hub.unsubscribe(sub_id)

        st, _, _ = _http_req(url + "api/catalog?scope=standalone", headers=auth)
        assert st == 200

        # SSE 上限（16）超過時は 429
        subs: list[str] = []
        try:
            for _ in range(16):
                sid, _ = srv.service.live_hub.subscribe()
                subs.append(sid)
            st, _, _ = _http_req(f"{url}api/events?token={srv.token}")
            assert st == 429
        finally:
            for sid in subs:
                srv.service.live_hub.unsubscribe(sid)

        # rename API
        doc = {
            "format": 2,
            "meta": {
                "stem": "BeforeRename",
                "name": "変更前",
                "tags": ["blockly"],
                "scope": {"kind": "standalone", "pack": ""},
                "updatedBy": "human",
            },
            "inputs": [],
            "workspace": {
                "blocks": {
                    "languageVersion": 0,
                    "blocks": [
                        {
                            "type": "pokecon_program",
                            "id": "p1",
                            "fields": {"NAME": "変更前"},
                        }
                    ],
                }
            },
        }
        st, _, _ = _http_req(
            url + "api/workspace/save",
            method="POST",
            headers=auth,
            body={"document": doc},
        )
        assert st == 200
        st, _, raw_rn = _http_req(
            url + "api/workspace/rename",
            method="POST",
            headers=auth,
            body={
                "oldScope": "standalone",
                "oldStem": "BeforeRename",
                "newScope": "standalone",
                "newStem": "AfterRename",
                "newName": "変更後",
            },
        )
        assert st == 200
        assert json.loads(raw_rn.decode("utf-8"))["stem"] == "AfterRename"
        assert not (
            app_dir / "Commands" / "PythonCommands" / "BeforeRename.py"
        ).exists()
        assert (app_dir / "Commands" / "PythonCommands" / "AfterRename.py").is_file()
    finally:
        srv.stop()


def test_template_image_endpoint_serves_png_and_rejects_bad_paths(
    tmp_path: Path,
) -> None:
    """Given Template/blockly 配下の PNG、When /api/assets/template-image を呼ぶと、Then 画像取得・404・トラバーサル拒否が機能する。"""
    app_dir = tmp_path / "app"
    _copy_static_assets(app_dir)
    tpl_dir = app_dir / "Template" / "blockly"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    # 1x1 PNG バイト列
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    (tpl_dir / "sample.png").write_bytes(png_bytes)

    srv = BlocklyServer(app_dir, preferred_port=0)
    url = srv.start()
    try:
        st, hdrs, body = _http_req(
            f"{url}api/assets/template-image?token={srv.token}&path=blockly/sample.png"
        )
        assert st == 200
        assert hdrs.get("content-type") == "image/png"
        assert body == png_bytes

        # 未存在は 404
        st_nf, _, _ = _http_req(
            f"{url}api/assets/template-image?token={srv.token}&path=blockly/missing.png"
        )
        assert st_nf == 404

        # トラバーサル拒否は 400
        st_bad, _, _ = _http_req(
            f"{url}api/assets/template-image?token={srv.token}&path=../../etc/passwd"
        )
        assert st_bad in (400, 403)

        # トークンなしは 403/401
        st_no_tok, _, _ = _http_req(
            f"{url}api/assets/template-image?path=blockly/sample.png"
        )
        assert st_no_tok in (401, 403)
    finally:
        srv.stop()
