#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Poke-Controller-Modified-Extension 互換 API の差分・スクリプト診断ツール.

Phase 0 の調査・進捗トラッキング用プローブ（実機不要・ヘッドレス実行可）。
外部リポジトリの実装コードは参照せず、公開仕様テーブル（クリーンルーム契約）と
現行 Re: の公開シグネチャ、および任意のユーザースクリプトの AST を照合する。

使い方:
  # 現行 Re: の互換ステータスを Phase 別に集計表示
  uv run --frozen python tools/probes/ext_compat_audit.py status

  # JSON 形式で出力
  uv run --frozen python tools/probes/ext_compat_audit.py status --json

  # 任意の ext 版スクリプト群をスキャンし、Re: で落ちる箇所を一覧・集計
  uv run --frozen python tools/probes/ext_compat_audit.py scan path/to/script.py [dir ...]
"""

from __future__ import annotations

import argparse
import ast
import inspect
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CONTROLLER_DIR = ROOT / "SerialController"
if str(CONTROLLER_DIR) not in sys.path:
    sys.path.insert(0, str(CONTROLLER_DIR))


@dataclass(frozen=True)
class ApiSpec:
    """ext 版の公開 API 仕様（クリーンルーム契約）."""

    name: str
    target_class: str  # "PythonCommand" | "ImageProcPythonCommand" | "Module"
    phase: int
    category: str
    required_params: tuple[str, ...] = ()
    note: str = ""


# 公開ドキュメント（command-guide.md / scripting.md）ベースの互換仕様契約一覧
EXT_API_SPECS: tuple[ApiSpec, ...] = (
    # Phase 1: 画像認識・画像 I/O・パス
    ApiSpec(
        name="isContainTemplate",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="vision",
        required_params=(
            "template_path",
            "threshold",
            "use_gray",
            "show_value",
            "show_position",
            "show_only_true_rect",
            "ms",
            "crop_fmt",
            "crop",
            "mask_path",
            "BGR_range",
            "threshold_binary",
            "crop_template",
            "color",
            "show_image",
        ),
        note="crop_fmt / BGR_range / threshold_binary / crop_template / color / show_image 互換",
    ),
    ApiSpec(
        name="isContainTemplate_max",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="vision",
        required_params=(
            "template_path_list",
            "threshold",
            "use_gray",
            "show_value",
            "show_position",
            "show_only_true_rect",
            "ms",
            "crop_fmt",
            "crop",
            "mask_path",
            "BGR_range",
            "threshold_binary",
            "color",
            "show_image",
        ),
        note="複数テンプレート照合への ext 引数互換",
    ),
    ApiSpec(
        name="isContainTemplateGPU",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="vision",
        required_params=(
            "template_path",
            "threshold",
            "use_gray",
            "show_value",
            "not_show_false",
            "crop_fmt",
            "crop",
            "show_image",
        ),
        note="GPU テンプレート照合の引数互換",
    ),
    ApiSpec(
        name="getCameraImage",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="vision",
        required_params=("crop_fmt", "crop"),
        note="最新カメラフレーム（BGR）取得・任意切り抜き",
    ),
    ApiSpec(
        name="getInterframeDiff",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="vision",
        required_params=("frame1", "frame2", "frame3", "threshold"),
        note="フレーム間差分（実装済み）",
    ),
    ApiSpec(
        name="setTemplateDir",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="image_io",
        required_params=("path",),
        note="テンプレート探索ディレクトリ切替",
    ),
    ApiSpec(
        name="get_filespec",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="image_io",
        required_params=("filename", "mode"),
        note="Template('t') / Captures('c') 相対パス解決",
    ),
    ApiSpec(
        name="openImage",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="image_io",
        required_params=("filename", "mode"),
        note="画像ファイル読込（日本語パス対応）",
    ),
    ApiSpec(
        name="saveCapture",
        target_class="ImageProcPythonCommand",
        phase=1,
        category="image_io",
        required_params=("filename", "crop_fmt", "crop", "mode"),
        note="Captures フォルダへの保存",
    ),
    # Phase 2: 操作・出力・ダイアログ・通知
    ApiSpec(
        name="holdChange",
        target_class="PythonCommand",
        phase=2,
        category="operate",
        required_params=("buttons", "wait"),
        note="ホールド中のボタン／スティック入力の差し替え",
    ),
    ApiSpec(
        name="print_t1",
        target_class="PythonCommand",
        phase=2,
        category="output",
        note="Output#1（標準ログ）へ出力",
    ),
    ApiSpec(
        name="print_t2",
        target_class="PythonCommand",
        phase=2,
        category="output",
        note="Output#2（副ログ）へ出力",
    ),
    ApiSpec(
        name="print_t",
        target_class="PythonCommand",
        phase=2,
        category="output",
        note="非 Stdout 側（副ログ）へ出力",
    ),
    ApiSpec(
        name="print_s",
        target_class="PythonCommand",
        phase=2,
        category="output",
        note="Stdout 側（標準ログ）へ出力",
    ),
    ApiSpec(
        name="print_ts",
        target_class="PythonCommand",
        phase=2,
        category="output",
        note="Stdout 選択側へ出力",
    ),
    ApiSpec(
        name="print_t1b",
        target_class="PythonCommand",
        phase=2,
        category="output",
        required_params=("mode",),
        note="Output#1 モード指定出力（w/a/d）",
    ),
    ApiSpec(
        name="print_t2b",
        target_class="PythonCommand",
        phase=2,
        category="output",
        required_params=("mode",),
        note="Output#2 モード指定出力（w/a/d）",
    ),
    ApiSpec(
        name="print_tb",
        target_class="PythonCommand",
        phase=2,
        category="output",
        required_params=("mode",),
        note="非 Stdout 側モード指定出力（w/a/d）",
    ),
    ApiSpec(
        name="print_tbs",
        target_class="PythonCommand",
        phase=2,
        category="output",
        required_params=("mode",),
        note="Stdout 側モード指定出力（w/a/d）",
    ),
    ApiSpec(
        name="dialogue",
        target_class="PythonCommand",
        phase=2,
        category="dialog",
        required_params=("title", "message", "desc", "need"),
        note="desc 引数追加（位置引数 type 自動互換付き）",
    ),
    ApiSpec(
        name="dialogue6widget",
        target_class="PythonCommand",
        phase=2,
        category="dialog",
        required_params=("title", "dialogue_list", "desc", "need"),
        note="desc 引数追加（位置引数 type 自動互換付き）",
    ),
    ApiSpec(
        name="discord_text",
        target_class="PythonCommand",
        phase=2,
        category="notify",
        required_params=("content", "index", "keys", "name"),
        note="keys 引数互換",
    ),
    ApiSpec(
        name="discord_image",
        target_class="ImageProcPythonCommand",
        phase=2,
        category="notify",
        required_params=("content", "index", "crop_fmt", "crop", "keys", "name"),
        note="crop_fmt / crop / keys 引数互換",
    ),
    ApiSpec(
        name="LINE_text",
        target_class="PythonCommand",
        phase=2,
        category="notify",
        required_params=("txt", "token"),
        note="LINE Notify 終了済みのため非破壊互換スタブ",
    ),
    ApiSpec(
        name="LINE_image",
        target_class="ImageProcPythonCommand",
        phase=2,
        category="notify",
        required_params=("txt", "crop_fmt", "crop", "token"),
        note="LINE Notify 終了済みのため非破壊互換スタブ",
    ),
    # Phase 3: プレビュー描画・ポップアップ・Switch キーボード
    ApiSpec(
        name="displayRectangle",
        target_class="ImageProcPythonCommand",
        phase=3,
        category="preview",
        required_params=("max_loc", "width", "height", "tag", "ms", "color"),
        note="3 面レンダラ対応のタグ付き矩形オーバーレイ",
    ),
    ApiSpec(
        name="displayText",
        target_class="ImageProcPythonCommand",
        phase=3,
        category="preview",
        required_params=("position", "txt", "tag", "ms", "font", "fontsize", "color"),
        note="3 面レンダラ対応のタグ付きテキストオーバーレイ",
    ),
    ApiSpec(
        name="popupImage",
        target_class="ImageProcPythonCommand",
        phase=3,
        category="preview",
        required_params=("crop_fmt", "crop", "title"),
        note="GUI スレッド委譲の別窓カメラ画像表示",
    ),
    ApiSpec(
        name="Commands.SwitchKeyboard",
        target_class="Module",
        phase=3,
        category="keyboard",
        note="KEY 定数モジュール + api_surface / allowlist 登録",
    ),
    ApiSpec(
        name="KeyBoard_Init",
        target_class="PythonCommand",
        phase=3,
        category="keyboard",
        note="キーボード送信初期化",
    ),
    ApiSpec(
        name="TypeString",
        target_class="PythonCommand",
        phase=3,
        category="keyboard",
        required_params=("text",),
        note="文字列送信",
    ),
    ApiSpec(
        name="TypeStringln",
        target_class="PythonCommand",
        phase=3,
        category="keyboard",
        required_params=("text",),
        note="文字列送信 + Enter",
    ),
    ApiSpec(
        name="TypeKey",
        target_class="PythonCommand",
        phase=3,
        category="keyboard",
        required_params=("key", "show_value"),
        note="単発キー入力",
    ),
    ApiSpec(
        name="PressKey",
        target_class="PythonCommand",
        phase=3,
        category="keyboard",
        required_params=("key",),
        note="キー押しっぱなし",
    ),
    ApiSpec(
        name="ReleaseKey",
        target_class="PythonCommand",
        phase=3,
        category="keyboard",
        required_params=("key",),
        note="キー解放",
    ),
    # Phase 4: Socket / MQTT 通信
    ApiSpec(
        name="socket_connect",
        target_class="PythonCommand",
        phase=4,
        category="comm",
        note="Socket 接続",
    ),
    ApiSpec(
        name="socket_disconnect",
        target_class="PythonCommand",
        phase=4,
        category="comm",
        note="Socket 切断",
    ),
    ApiSpec(
        name="socket_transmit_message",
        target_class="PythonCommand",
        phase=4,
        category="comm",
        required_params=("message",),
        note="Socket 文字列送信",
    ),
    ApiSpec(
        name="socket_receive_message",
        target_class="PythonCommand",
        phase=4,
        category="comm",
        required_params=("header",),
        note="Socket 文字列受信",
    ),
    ApiSpec(
        name="mqtt_transmit_message",
        target_class="PythonCommand",
        phase=4,
        category="comm",
        required_params=("roomid", "message"),
        note="MQTT 文字列送信",
    ),
    ApiSpec(
        name="mqtt_receive_message",
        target_class="PythonCommand",
        phase=4,
        category="comm",
        required_params=("roomid",),
        note="MQTT 文字列受信",
    ),
    # Phase 5: ext サンプル精査で発見した追加互換 API
    ApiSpec(
        name="isContainedImage",
        target_class="ImageProcPythonCommand",
        phase=5,
        category="vision",
        required_params=(
            "image_path",
            "threshold",
            "use_gray",
            "show_value",
            "show_position",
            "show_only_true_rect",
            "ms",
            "crop_fmt",
            "crop",
            "mask_path",
            "BGR_range",
            "threshold_binary",
            "crop_template",
            "color",
            "show_image",
        ),
        note="事前画像に対してカメラ画像をテンプレート照合する逆方向マッチング",
    ),
)


@dataclass
class AuditItem:
    """1 API 項目の監査結果."""

    name: str
    target_class: str
    phase: int
    category: str
    status: str  # "OK" | "MISSING_ARGS" | "MISSING"
    missing_params: list[str]
    current_signature: str | None
    note: str


@dataclass
class ScriptIssue:
    """ユーザースクリプト AST スキャンで検出された非互換箇所."""

    file: str
    line: int
    kind: str  # "IMPORT" | "MISSING_METHOD" | "UNKNOWN_KWARG" | "TOO_MANY_ARGS"
    symbol: str
    detail: str


def _load_re_classes() -> dict[str, type[Any]]:
    from Commands.PythonCommandBase import (
        AudioPythonCommand,
        ImageProcAudioPythonCommand,
        ImageProcPythonCommand,
        PythonCommand,
    )

    return {
        "PythonCommand": PythonCommand,
        "ImageProcPythonCommand": ImageProcPythonCommand,
        "AudioPythonCommand": AudioPythonCommand,
        "ImageProcAudioPythonCommand": ImageProcAudioPythonCommand,
    }


def _module_exists(module_name: str) -> bool:
    rel_py = CONTROLLER_DIR / (module_name.replace(".", "/") + ".py")
    rel_pkg = CONTROLLER_DIR / module_name.replace(".", "/") / "__init__.py"
    return rel_py.is_file() or rel_pkg.is_file()


def audit_re_surface() -> list[AuditItem]:
    """現行 Re: と EXT_API_SPECS を突合して監査結果を返す."""
    classes = _load_re_classes()
    results: list[AuditItem] = []

    for spec in EXT_API_SPECS:
        if spec.target_class == "Module":
            exists = _module_exists(spec.name)
            results.append(
                AuditItem(
                    name=spec.name,
                    target_class=spec.target_class,
                    phase=spec.phase,
                    category=spec.category,
                    status="OK" if exists else "MISSING",
                    missing_params=[],
                    current_signature="module" if exists else None,
                    note=spec.note,
                )
            )
            continue

        cls = classes[spec.target_class]
        attr = getattr(cls, spec.name, None)
        if not callable(attr):
            results.append(
                AuditItem(
                    name=spec.name,
                    target_class=spec.target_class,
                    phase=spec.phase,
                    category=spec.category,
                    status="MISSING",
                    missing_params=list(spec.required_params),
                    current_signature=None,
                    note=spec.note,
                )
            )
            continue

        sig = inspect.signature(attr)
        param_names = set(sig.parameters)
        has_varkw = any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        missing = (
            []
            if has_varkw
            else [p for p in spec.required_params if p not in param_names]
        )
        status = "OK" if not missing else "MISSING_ARGS"
        results.append(
            AuditItem(
                name=spec.name,
                target_class=spec.target_class,
                phase=spec.phase,
                category=spec.category,
                status=status,
                missing_params=missing,
                current_signature=str(sig),
                note=spec.note,
            )
        )

    return results


def _collect_py_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_file() and p.suffix == ".py":
            files.append(p)
        elif p.is_dir():
            files.extend(sorted(p.rglob("*.py")))
    return files


def _class_method_signatures(cls: type[Any]) -> dict[str, inspect.Signature]:
    sigs: dict[str, inspect.Signature] = {}
    for name in dir(cls):
        if name.startswith("_"):
            continue
        obj = getattr(cls, name, None)
        if callable(obj):
            try:
                sigs[name] = inspect.signature(obj)
            except (TypeError, ValueError):
                pass
    return sigs


def _defined_methods_in_class(cls_node: ast.ClassDef) -> set[str]:
    names: set[str] = set()
    for stmt in cls_node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(stmt.name)
    return names


def _resolved_local_methods(
    cls_node: ast.ClassDef, class_defs: dict[str, ast.ClassDef]
) -> set[str]:
    """自クラスおよび同一ファイル内の親クラス群で定義されたメソッド名をすべて集める."""
    methods: set[str] = set()
    visited: set[str] = set()
    stack: list[ast.ClassDef] = [cls_node]
    while stack:
        current = stack.pop()
        if current.name in visited:
            continue
        visited.add(current.name)
        methods.update(_defined_methods_in_class(current))
        for base in current.bases:
            if isinstance(base, ast.Name):
                parent = class_defs.get(base.id)
                if parent is not None and parent.name not in visited:
                    stack.append(parent)
    return methods


def scan_scripts(paths: list[str]) -> tuple[int, list[ScriptIssue]]:
    """指定されたスクリプト群を AST 解析し、Re: との非互換箇所を抽出する."""
    from pokecon.domain.user_api_allowlist import ALLOWED_COMMANDS_SUBS, THIRD_PARTY

    classes = _load_re_classes()
    # ImageProcAudioPythonCommand は PythonCommand + Vision + Audio 全包含
    all_re_sigs = _class_method_signatures(classes["ImageProcAudioPythonCommand"])
    allowed_top = set(sys.stdlib_module_names) | set(THIRD_PARTY) | {"Commands"}

    files = _collect_py_files(paths)
    issues: list[ScriptIssue] = []

    for file_path in files:
        try:
            source = file_path.read_text(encoding="utf-8-sig")
            tree = ast.parse(source, filename=str(file_path))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            issues.append(
                ScriptIssue(
                    file=str(file_path),
                    line=1,
                    kind="PARSE_ERROR",
                    symbol=file_path.name,
                    detail=str(exc),
                )
            )
            continue

        # 1. import チェック
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top == "Commands":
                        parts = alias.name.split(".")
                        sub = parts[1] if len(parts) > 1 else ""
                        if sub not in ALLOWED_COMMANDS_SUBS:
                            issues.append(
                                ScriptIssue(
                                    file=str(file_path),
                                    line=node.lineno,
                                    kind="IMPORT",
                                    symbol=f"Commands.{sub}",
                                    detail=f"未登録の Commands モジュール: import {alias.name}",
                                )
                            )
                    elif top not in allowed_top:
                        issues.append(
                            ScriptIssue(
                                file=str(file_path),
                                line=node.lineno,
                                kind="IMPORT",
                                symbol=top,
                                detail=f"許可一覧外の外部 import: import {alias.name}",
                            )
                        )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top == "Commands":
                    parts = node.module.split(".")
                    sub = parts[1] if len(parts) > 1 else ""
                    if sub not in ALLOWED_COMMANDS_SUBS:
                        issues.append(
                            ScriptIssue(
                                file=str(file_path),
                                line=node.lineno,
                                kind="IMPORT",
                                symbol=f"Commands.{sub}",
                                detail=f"未登録の Commands モジュール: from {node.module} import ...",
                            )
                        )
                elif top not in allowed_top:
                    issues.append(
                        ScriptIssue(
                            file=str(file_path),
                            line=node.lineno,
                            kind="IMPORT",
                            symbol=top,
                            detail=f"許可一覧外の外部 import: from {node.module} import ...",
                        )
                    )

        # 2. クラス内の self.<method>(...) 呼び出しチェック
        top_classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
        class_defs = {cls.name: cls for cls in top_classes}
        for cls_node in top_classes:
            local_methods = _resolved_local_methods(cls_node, class_defs)
            for node in ast.walk(cls_node):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if not (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "self"
                ):
                    continue
                method = func.attr
                if method.startswith("_") or method in local_methods:
                    continue
                sig = all_re_sigs.get(method)
                if sig is None:
                    issues.append(
                        ScriptIssue(
                            file=str(file_path),
                            line=node.lineno,
                            kind="MISSING_METHOD",
                            symbol=f"self.{method}",
                            detail="Re: のコマンド基底クラスに未実装のメソッド",
                        )
                    )
                    continue

                params = [p for name, p in sig.parameters.items() if name != "self"]
                has_varpos = any(
                    p.kind is inspect.Parameter.VAR_POSITIONAL for p in params
                )
                has_varkw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
                max_pos = sum(
                    1
                    for p in params
                    if p.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                )
                has_starred = any(isinstance(a, ast.Starred) for a in node.args)
                if not has_varpos and not has_starred and len(node.args) > max_pos:
                    issues.append(
                        ScriptIssue(
                            file=str(file_path),
                            line=node.lineno,
                            kind="TOO_MANY_ARGS",
                            symbol=f"self.{method}",
                            detail=(
                                f"位置引数過多: 呼び出し {len(node.args)} 個 > Re: 上限 {max_pos} 個"
                            ),
                        )
                    )

                allowed_kw = {
                    p.name
                    for p in params
                    if p.kind
                    in (
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        inspect.Parameter.KEYWORD_ONLY,
                    )
                }
                if not has_varkw:
                    for kw in node.keywords:
                        if kw.arg is not None and kw.arg not in allowed_kw:
                            issues.append(
                                ScriptIssue(
                                    file=str(file_path),
                                    line=node.lineno,
                                    kind="UNKNOWN_KWARG",
                                    symbol=f"self.{method}({kw.arg}=...)",
                                    detail=f"Re: 未対応のキーワード引数 '{kw.arg}'",
                                )
                            )

    return len(files), issues


def _print_status(items: list[AuditItem], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps([asdict(x) for x in items], ensure_ascii=False, indent=2))
        return

    counts = Counter(item.status for item in items)
    total = len(items)
    print(
        f"ext 互換 API 監査サマリ: 全 {total} 件 "
        f"(OK={counts['OK']}, 引数不足={counts['MISSING_ARGS']}, 未実装={counts['MISSING']})"
    )
    for phase in sorted({item.phase for item in items}):
        p_items = [i for i in items if i.phase == phase]
        p_ok = sum(1 for i in p_items if i.status == "OK")
        print(f"\n--- Phase {phase} ({p_ok}/{len(p_items)} OK) ---")
        for item in p_items:
            mark = {
                "OK": "[OK]  ",
                "MISSING_ARGS": "[ARG] ",
                "MISSING": "[MISS]",
            }[item.status]
            extra = (
                f" 不足引数: {', '.join(item.missing_params)}"
                if item.missing_params
                else ""
            )
            print(f"  {mark} {item.target_class}.{item.name}{extra}")


def _print_scan(file_count: int, issues: list[ScriptIssue], *, as_json: bool) -> None:
    if as_json:
        payload = {
            "files_scanned": file_count,
            "issue_count": len(issues),
            "top_blockers": Counter(
                f"{i.kind}: {i.symbol}" for i in issues
            ).most_common(30),
            "issues": [asdict(i) for i in issues],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    print(f"スキャン完了: {file_count} ファイル / 検出 {len(issues)} 件")
    if not issues:
        print("非互換箇所は見つかりませんでした。")
        return

    print("\n--- 頻出ブロッカー上位 ---")
    for key, cnt in Counter(f"{i.kind}: {i.symbol}" for i in issues).most_common(20):
        print(f"  {cnt:4d}x  {key}")

    print("\n--- 検出一覧 ---")
    for issue in issues:
        print(
            f"  {issue.file}:{issue.line} [{issue.kind}] {issue.symbol} — {issue.detail}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Poke-Controller-Modified-Extension 互換 API 監査ツール"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="Re: の現行互換ステータスを表示")
    p_status.add_argument("--json", action="store_true", help="JSON で出力")

    p_scan = sub.add_parser("scan", help="任意スクリプト群の非互換箇所を AST 診断")
    p_scan.add_argument("paths", nargs="+", help="調査対象の .py またはディレクトリ")
    p_scan.add_argument("--json", action="store_true", help="JSON で出力")

    args = parser.parse_args(argv)
    if args.cmd == "status":
        items = audit_re_surface()
        _print_status(items, as_json=bool(args.json))
        return 0

    file_count, issues = scan_scripts(list(args.paths))
    _print_scan(file_count, issues, as_json=bool(args.json))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
