#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Blockly v2 純粋ドメイン層（`pokecon.domain.blockly`）の単体テスト。"""

from __future__ import annotations

import ast
from typing import Any

from pokecon.domain.blockly import (
    CORE_CATEGORIES,
    FORMAT_VERSION,
    V1_REJECT_MESSAGE,
    BlocklyDocument,
    BlocklyMeta,
    ExtensionBlockDef,
    FieldSpec,
    PatchOp,
    ScopeSpec,
    apply_patch,
    build_core_catalog,
    document_to_dict,
    export_catalog_json,
    generate_python,
    parse_crop,
    parse_document,
    parse_stick_pad,
    validate_document,
    validate_generated_code,
    validate_stem,
)


def _make_doc(
    do_block: dict[str, Any] | None = None,
    *,
    stem: str = "MyV2Cmd",
    name: str = "テストコマンド",
    tags: tuple[str, ...] = ("blockly",),
    inputs: tuple[dict[str, Any], ...] = (),
    extra_tops: list[dict[str, Any]] | None = None,
    scope: ScopeSpec | None = None,
) -> BlocklyDocument:
    """テスト用の最小 BlocklyDocument（format: 2）を組み立てる。"""
    prog: dict[str, Any] = {
        "type": "pokecon_program",
        "id": "prog_root",
        "fields": {"NAME": name},
    }
    if do_block is not None:
        prog["inputs"] = {"DO": {"block": do_block}}
    tops = [prog, *(extra_tops or [])]
    return BlocklyDocument(
        meta=BlocklyMeta(
            stem=stem,
            name=name,
            tags=tags,
            scope=scope or ScopeSpec(),
        ),
        inputs=inputs,
        workspace={"blocks": {"languageVersion": 0, "blocks": tops}, "variables": []},
    )


def test_parse_document_rejects_v1_and_missing_format() -> None:
    # Given: format 欠如と format: 1 の旧ワークスペース辞書
    v1_missing: dict[str, Any] = {"workspace": {"blocks": {"blocks": []}}}
    v1_old: dict[str, Any] = {"format": 1, "meta": {"stem": "Old"}, "workspace": {}}

    # When: parse_document で読み込む
    doc1, diags1 = parse_document(v1_missing)
    doc2, diags2 = parse_document(v1_old)

    # Then: どちらも安全に拒否され、案内メッセージが返る
    assert doc1 is None
    assert diags1[0].code == "unsupported_format"
    assert diags1[0].message == V1_REJECT_MESSAGE
    assert doc2 is None
    assert diags2[0].code == "unsupported_format"


def test_parse_document_rejects_excessive_nesting_depth() -> None:
    # Given: 上限（128）を超える深いネスト構造
    cur: dict[str, Any] = {"leaf": True}
    for _ in range(140):
        cur = {"child": cur}
    raw = {
        "format": FORMAT_VERSION,
        "meta": {"stem": "Deep", "name": "深"},
        "workspace": cur,
    }

    # When: parse_document を呼ぶ
    doc, diags = parse_document(raw)

    # Then: workspace_too_deep エラーで拒否される
    assert doc is None
    assert any(d.code == "workspace_too_deep" for d in diags)


def test_parse_document_round_trips_format_2_pack_scope() -> None:
    # Given: format: 2 の Pack スコープ付きドキュメント
    orig = _make_doc(
        do_block={"type": "pokecon_wait", "id": "b1", "fields": {"SEC": 0.5}},
        stem="SwshEgg",
        scope=ScopeSpec(kind="pack", pack="swsh-core"),
    )
    raw = document_to_dict(orig)

    # When: parse_document で復元する
    parsed, diags = parse_document(raw)

    # Then: エラーゼロで元データと一致する
    assert diags == []
    assert parsed is not None
    assert parsed.format == 2
    assert parsed.meta.scope == ScopeSpec(kind="pack", pack="swsh-core")
    assert document_to_dict(parsed) == raw


def test_core_catalog_has_6_categories_and_separates_value_and_label() -> None:
    # Given: コアカタログと JSON エクスポート
    catalog = build_core_catalog()
    exported = export_catalog_json()

    # Then: 6 カテゴリ固定で Button.A の表示ラベルが日本語に分離されている
    assert len(CORE_CATEGORIES) == 6
    assert [c["id"] for c in exported["categories"]] == [
        "cat_operate",
        "cat_observe",
        "cat_flow",
        "cat_data",
        "cat_parts",
        "cat_ext",
    ]
    assert exported["labels"]["targets"]["Button.A"] == "Aボタン"
    assert exported["labels"]["sticks"]["LEFT"] == "左スティック"
    assert "pokecon_press" in catalog
    assert "pokecon_stick" in catalog
    assert "pokecon_screen_ocr" in catalog
    assert "pokecon_unknown_block" in catalog


def test_parse_stick_pad_and_crop_validate_ranges() -> None:
    # Given/When/Then: 正常値・負角正規化・範囲外拒否
    assert parse_stick_pad("45,50") == (45, 50)
    assert parse_stick_pad("-90, 100") == (270, 100)
    assert parse_stick_pad("0,0") == (0, 0)
    assert parse_stick_pad("90,101") is None
    assert parse_stick_pad("bad") is None

    assert parse_crop("10,20,300,200") == (10, 20, 300, 200)
    assert parse_crop("300,20,10,200") is None
    assert parse_crop("0,0,0,10") is None
    assert parse_crop("") is None


def test_codegen_auto_imports_and_handles_stick_pad_and_audio_base() -> None:
    # Given: ボタン・スティック（50% / 0%）・音声・経過秒・整数乱数を含むブロック列
    chain: dict[str, Any] = {
        "type": "pokecon_press",
        "id": "b1",
        "fields": {"TARGET": "Button.A", "DURATION": 0.1, "WAIT": 0.2},
        "next": {
            "block": {
                "type": "pokecon_press",
                "id": "b2",
                "fields": {"TARGET": "Hat.TOP", "DURATION": 0.1, "WAIT": 0.1},
                "next": {
                    "block": {
                        "type": "pokecon_stick",
                        "id": "b3",
                        "fields": {
                            "STICK": "LEFT",
                            "PAD": "45,50",
                            "DURATION": 1.5,
                            "WAIT": 0.1,
                        },
                        "next": {
                            "block": {
                                "type": "pokecon_stick",
                                "id": "b4",
                                "fields": {
                                    "STICK": "RIGHT",
                                    "PAD": "90,0",
                                    "DURATION": 0.1,
                                    "WAIT": 0.0,
                                },
                                "next": {
                                    "block": {
                                        "type": "pokecon_stick",
                                        "id": "b5",
                                        "fields": {
                                            "STICK": "BOTH",
                                            "PAD": "0,0",
                                            "DURATION": 0.1,
                                            "WAIT": 0.0,
                                        },
                                        "next": {
                                            "block": {
                                                "type": "pokecon_audio_wait_tone",
                                                "id": "b6",
                                                "fields": {
                                                    "LO": 3000,
                                                    "HI": 3200,
                                                    "THRESH": 1000000,
                                                    "TIMEOUT": 5,
                                                },
                                                "next": {
                                                    "block": {
                                                        "type": "pokecon_print",
                                                        "id": "b7",
                                                        "inputs": {
                                                            "TEXT": {
                                                                "block": {
                                                                    "type": "math_random_int",
                                                                    "id": "b8",
                                                                    "inputs": {
                                                                        "FROM": {
                                                                            "block": {
                                                                                "type": "pokecon_elapsed",
                                                                                "id": "b9",
                                                                            }
                                                                        },
                                                                        "TO": {
                                                                            "block": {
                                                                                "type": "math_number",
                                                                                "id": "b10",
                                                                                "fields": {
                                                                                    "NUM": 10
                                                                                },
                                                                            }
                                                                        },
                                                                    },
                                                                }
                                                            }
                                                        },
                                                    }
                                                },
                                            }
                                        },
                                    }
                                },
                            }
                        },
                    }
                },
            }
        },
    }
    doc = _make_doc(do_block=chain)

    # When: Python コードを生成し、保存用バリデータを実行する
    result = generate_python(doc)
    val_diags = validate_generated_code(result.code)

    # Then: 必要シンボルがすべて自動 import され、音声基底クラスになり、AST 検査に合格する
    assert result.diagnostics == []
    assert val_diags == []
    assert result.base_class == "ImageProcAudioPythonCommand"
    assert "import random" in result.code
    assert "import time" in result.code
    assert "from Commands.Keys import Button, Direction, Hat, Stick" in result.code
    assert "Direction(Stick.LEFT, 45, 0.5)" in result.code
    assert "self.stick_release(Stick.RIGHT)" in result.code
    assert "self.stick_release_both()" in result.code
    assert "self._blockly_t0 = time.time()" in result.code
    ast.parse(result.code)


def test_codegen_assigns_distinct_nested_loop_variables() -> None:
    # Given: 3 重ネストされた controls_repeat_ext
    inner = {
        "type": "controls_repeat_ext",
        "id": "loop3",
        "inputs": {
            "TIMES": {
                "block": {"type": "math_number", "id": "n3", "fields": {"NUM": 2}}
            },
            "DO": {
                "block": {"type": "pokecon_wait", "id": "w1", "fields": {"SEC": 0.1}}
            },
        },
    }
    mid = {
        "type": "controls_repeat_ext",
        "id": "loop2",
        "inputs": {
            "TIMES": {
                "block": {"type": "math_number", "id": "n2", "fields": {"NUM": 3}}
            },
            "DO": {"block": inner},
        },
    }
    outer = {
        "type": "controls_repeat_ext",
        "id": "loop1",
        "inputs": {
            "TIMES": {
                "block": {"type": "math_number", "id": "n1", "fields": {"NUM": 4}}
            },
            "DO": {"block": mid},
        },
    }
    doc = _make_doc(do_block=outer)

    # When: コード生成する
    result = generate_python(doc)

    # Then: _loop_1 / _loop_2 / _loop_3 がすべて衝突せず採番される
    assert "for _loop_1 in range(int(4)):" in result.code
    assert "for _loop_2 in range(int(3)):" in result.code
    assert "for _loop_3 in range(int(2)):" in result.code
    assert validate_generated_code(result.code) == []


def test_codegen_emits_new_runtime_blocks_and_debug_steps_with_code_map() -> None:
    # Given: POKECON_INPUTS・call_command・ScreenHandle（OCR/scene/recognize/watch）
    inputs = (
        {
            "key": "max_rounds",
            "kind": "int",
            "min": 1,
            "max": 100,
            "default": 30,
            "allow_unlimited": True,
        },
    )
    chain: dict[str, Any] = {
        "type": "pokecon_screen_watch",
        "id": "blk_watch",
        "fields": {"RULE": "comm_error_recover"},
        "next": {
            "block": {
                "type": "controls_repeat_ext",
                "id": "blk_loop",
                "inputs": {
                    "TIMES": {
                        "block": {
                            "type": "pokecon_input_get",
                            "id": "blk_in",
                            "fields": {"KEY": "max_rounds"},
                        }
                    },
                    "DO": {
                        "block": {
                            "type": "controls_if",
                            "id": "blk_if",
                            "inputs": {
                                "IF0": {
                                    "block": {
                                        "type": "pokecon_screen_ocr",
                                        "id": "blk_ocr",
                                        "fields": {
                                            "REGION": "dialog_box",
                                            "EXPECT": "うまれそうだ",
                                        },
                                    }
                                },
                                "DO0": {
                                    "block": {
                                        "type": "pokecon_screen_scene_wait",
                                        "id": "blk_scene",
                                        "fields": {
                                            "SCENE": "hatch_anim",
                                            "TIMEOUT": 20,
                                        },
                                        "next": {
                                            "block": {
                                                "type": "pokecon_call_command",
                                                "id": "blk_call",
                                                "fields": {
                                                    "COMMAND": "SwshStoreBox",
                                                    "POLICY": "fail",
                                                },
                                            }
                                        },
                                    }
                                },
                            },
                        }
                    },
                },
            }
        },
    }
    doc = _make_doc(do_block=chain, inputs=inputs)

    # When: 通常生成と debug=True 生成を両方行う
    prod = generate_python(doc, debug=False)
    dbg = generate_python(doc, debug=True)

    # Then: 通常版に _pokecon_step は含まれず、debug 版には含まれ、code_map が対応する
    assert "_pokecon_step" not in prod.code
    assert validate_generated_code(prod.code, allow_debug_step=False) == []
    assert "self.screen.check_watch('comm_error_recover')" in prod.code
    assert "self.input_value('max_rounds')" in prod.code
    assert "'うまれそうだ' in self.screen.ocr('dialog_box')" in prod.code
    assert "self.screen.wait_until(scene='hatch_anim', timeout=20)" in prod.code
    assert "self.call_command('SwshStoreBox', input_policy='fail')" in prod.code
    assert "blk_call" in prod.code_map.values()

    assert "self._pokecon_step('blk_watch')" in dbg.code
    assert validate_generated_code(dbg.code, allow_debug_step=False)
    assert validate_generated_code(dbg.code, allow_debug_step=True) == []

    # 非リテラル _pokecon_step は allow_debug_step=True でも拒否する
    bad_dbg = dbg.code.replace(
        "self._pokecon_step('blk_watch')", "self._pokecon_step(x)"
    )
    assert any(
        d.code == "invalid_debug_step_arg"
        for d in validate_generated_code(bad_dbg, allow_debug_step=True)
    )


def test_extension_blocks_and_forbidden_import_guard() -> None:
    # Given: Packs 宣言的拡張とプラグイン emitter 拡張
    pack_ext = ExtensionBlockDef(
        id="pack_swsh_goto",
        category_label="swsh-core",
        label="ワイルドエリアへ移動",
        kind="statement",
        fields=(FieldSpec("WAIT_AFTER", "number", default=1.0),),
        emit={
            "type": "call_command",
            "command": "SwshGotoWildArea",
            "inputs": {"wait_after": "$WAIT_AFTER"},
        },
        source="pack",
        source_name="swsh-core",
    )
    plugin_ext = ExtensionBlockDef(
        id="ext_gemini_decide",
        category_label="AI 拡張",
        label="AI で画面を判定",
        kind="value",
        output="String",
        emitter=lambda blk,
        _ctx: f"self.ai.decide({blk.get('fields', {}).get('PROMPT', '')!r})",
        source="plugin",
        source_name="gemini_decision",
    )
    exts = {pack_ext.id: pack_ext, plugin_ext.id: plugin_ext}

    chain = {
        "type": "pack_swsh_goto",
        "id": "e1",
        "fields": {"WAIT_AFTER": 2.0},
        "next": {
            "block": {
                "type": "pokecon_print",
                "id": "e2",
                "inputs": {
                    "TEXT": {
                        "block": {
                            "type": "ext_gemini_decide",
                            "id": "e3",
                            "fields": {"PROMPT": "色違い？"},
                        }
                    }
                },
            }
        },
    }
    doc = _make_doc(do_block=chain)

    # When: 拡張付きで生成・検証する
    res = generate_python(doc, extensions=exts)
    assert res.diagnostics == []
    assert (
        "self.call_command('SwshGotoWildArea', inputs={'wait_after': 2.0})" in res.code
    )
    assert "self.ai.decide('色違い？')" in res.code
    assert validate_generated_code(res.code) == []

    # When: 拡張なしで生成・検証すると未導入エラーになるがクラッシュしない
    res_missing = generate_python(doc, extensions={})
    assert any(d.code == "unknown_extension_block" for d in res_missing.diagnostics)
    val_missing = validate_document(doc, extensions={})
    assert any(d.code == "unknown_extension_block" for d in val_missing)

    # コントロール: 禁止 import を吐く悪性コードは必ず拒否される
    bad_code = (
        "from pokecon.runtime import control_server\n"
        "class Bad:\n"
        "    NAME = 'bad'\n"
        "    def do(self):\n"
        "        pass\n"
    )
    bad_diags = validate_generated_code(bad_code)
    assert any(d.code == "forbidden_import" for d in bad_diags)


def test_validator_catches_subroutine_orphan_input_and_stem_issues() -> None:
    # Given: 未接続ブロック・未定義設定参照・引数不一致サブルーチン
    sub_def = {
        "type": "pokecon_sub_def",
        "id": "s1",
        "fields": {"NAME": "helper", "ARGS": "a, b"},
    }
    orphan = {"type": "pokecon_wait", "id": "o1", "fields": {"SEC": 1}}
    chain = {
        "type": "pokecon_sub_call",
        "id": "c1",
        "fields": {"NAME": "helper"},
        "inputs": {
            "ARG0": {
                "block": {
                    "type": "pokecon_input_get",
                    "id": "i1",
                    "fields": {"KEY": "missing_key"},
                }
            }
        },
    }
    doc = _make_doc(do_block=chain, extra_tops=[sub_def, orphan])

    # When: validate_document / validate_stem を呼ぶ
    diags = validate_document(doc)
    codes = {d.code for d in diags}

    # Then: 期待した error / warn がすべて返る
    assert "orphan_block" in codes
    assert "undefined_input_key" in codes
    assert "sub_arg_mismatch" in codes
    assert any(d.code == "invalid_stem" for d in validate_stem("bad/name"))
    assert validate_stem("GoodName_1") == []


def test_apply_patch_supports_inverse_round_trip_and_atomic_rollback() -> None:
    # Given: Aボタン押下を持つドキュメント
    doc = _make_doc(
        do_block={
            "type": "pokecon_press",
            "id": "b1",
            "fields": {"TARGET": "Button.A", "DURATION": 0.1, "WAIT": 0.3},
        }
    )

    # When: set_field + set_comment + insert_after を適用して逆パッチで戻す
    ops = [
        PatchOp(op="set_field", block_id="b1", field="WAIT", value=0.6),
        PatchOp(op="set_comment", block_id="b1", value="AI 調整済み"),
        PatchOp(
            op="insert_after",
            block_id="b1",
            block={"type": "pokecon_wait", "id": "b_new", "fields": {"SEC": 1.0}},
        ),
    ]
    res = apply_patch(doc, ops)
    assert res.ok and res.document is not None

    # 適用後の確認（元 doc は無変更）
    assert (
        doc.workspace["blocks"]["blocks"][0]["inputs"]["DO"]["block"]["fields"]["WAIT"]
        == 0.3
    )
    after_b1 = res.document.workspace["blocks"]["blocks"][0]["inputs"]["DO"]["block"]
    assert after_b1["fields"]["WAIT"] == 0.6
    assert after_b1["comment"] == "AI 調整済み"
    assert after_b1["next"]["block"]["id"] == "b_new"

    # 逆パッチで完全復元
    reverted = apply_patch(res.document, res.inverse_ops)
    assert reverted.ok and reverted.document is not None
    rev_b1 = reverted.document.workspace["blocks"]["blocks"][0]["inputs"]["DO"]["block"]
    assert rev_b1["fields"]["WAIT"] == 0.3
    assert "comment" not in rev_b1
    assert "next" not in rev_b1

    # 失敗時は原子的にロールバックされる（document=None）
    bad_res = apply_patch(
        doc,
        [
            PatchOp(op="set_field", block_id="b1", field="WAIT", value=9.9),
            PatchOp(op="set_field", block_id="nonexistent", field="WAIT", value=1.0),
        ],
    )
    assert not bad_res.ok
    assert bad_res.document is None
    assert any(d.code == "block_not_found" for d in bad_res.diagnostics)


def test_controls_if_requires_matching_extra_state() -> None:
    """Given controls_if の ELSE / IF1・DO1 入力、When extraState の有無を検証すると、Then 欠落時のみエラーになる。"""
    # ELSE あり・extraState なし -> error
    doc_missing_else = _make_doc(
        {
            "type": "controls_if",
            "id": "if_missing_else",
            "inputs": {
                "IF0": {
                    "block": {
                        "type": "logic_boolean",
                        "id": "b0",
                        "fields": {"BOOL": "TRUE"},
                    }
                },
                "DO0": {
                    "block": {
                        "type": "pokecon_wait",
                        "id": "w0",
                        "fields": {"SEC": 0.1},
                    }
                },
                "ELSE": {
                    "block": {
                        "type": "pokecon_wait",
                        "id": "w1",
                        "fields": {"SEC": 0.2},
                    }
                },
            },
        }
    )
    diags_else = validate_document(doc_missing_else)
    assert any(
        d.level == "error"
        and d.code == "controls_if_missing_extra_state"
        and d.block_id == "if_missing_else"
        for d in diags_else
    )

    # IF1/DO1 あり・extraState.elseIfCount 欠落 -> error
    doc_missing_elseif = _make_doc(
        {
            "type": "controls_if",
            "id": "if_missing_elseif",
            "extraState": {"hasElse": False},
            "inputs": {
                "IF0": {
                    "block": {
                        "type": "logic_boolean",
                        "id": "b0",
                        "fields": {"BOOL": "TRUE"},
                    }
                },
                "DO0": {
                    "block": {
                        "type": "pokecon_wait",
                        "id": "w0",
                        "fields": {"SEC": 0.1},
                    }
                },
                "IF1": {
                    "block": {
                        "type": "logic_boolean",
                        "id": "b1",
                        "fields": {"BOOL": "FALSE"},
                    }
                },
                "DO1": {
                    "block": {
                        "type": "pokecon_wait",
                        "id": "w1",
                        "fields": {"SEC": 0.2},
                    }
                },
            },
        }
    )
    diags_elseif = validate_document(doc_missing_elseif)
    assert any(
        d.level == "error"
        and d.code == "controls_if_missing_extra_state"
        and d.block_id == "if_missing_elseif"
        for d in diags_elseif
    )

    # 正しい extraState -> error 0
    doc_valid = _make_doc(
        {
            "type": "controls_if",
            "id": "if_valid",
            "extraState": {"elseIfCount": 1, "hasElse": True},
            "inputs": {
                "IF0": {
                    "block": {
                        "type": "logic_boolean",
                        "id": "b0",
                        "fields": {"BOOL": "TRUE"},
                    }
                },
                "DO0": {
                    "block": {
                        "type": "pokecon_wait",
                        "id": "w0",
                        "fields": {"SEC": 0.1},
                    }
                },
                "IF1": {
                    "block": {
                        "type": "logic_boolean",
                        "id": "b1",
                        "fields": {"BOOL": "FALSE"},
                    }
                },
                "DO1": {
                    "block": {
                        "type": "pokecon_wait",
                        "id": "w1",
                        "fields": {"SEC": 0.2},
                    }
                },
                "ELSE": {
                    "block": {
                        "type": "pokecon_wait",
                        "id": "w2",
                        "fields": {"SEC": 0.3},
                    }
                },
            },
        }
    )
    diags_valid = validate_document(doc_valid)
    assert not [d for d in diags_valid if d.level == "error"]


def test_comment_only_suites_emit_pass_and_valid_python() -> None:
    """Given コメントブロックのみを本体に持つ各構造、When Python を生成すると、Then pass を補い構文エラー 0 になる。"""

    def _cmt(cid: str) -> dict[str, Any]:
        return {"type": "pokecon_comment", "id": cid, "fields": {"TEXT": "メモ"}}

    # 1. do(self) 本体がコメントのみ
    doc_root = _make_doc(_cmt("c_root"))
    gen_root = generate_python(doc_root)
    ast.parse(gen_root.code)
    assert not [d for d in validate_generated_code(gen_root.code) if d.level == "error"]

    # 2. if / else / repeat / repeat_ext / while / for / サブルーチン本体がコメントのみ
    chain = {
        "type": "controls_if",
        "id": "if_cmt",
        "extraState": {"hasElse": True},
        "inputs": {
            "IF0": {
                "block": {
                    "type": "logic_boolean",
                    "id": "b_t",
                    "fields": {"BOOL": "TRUE"},
                }
            },
            "DO0": {"block": _cmt("c_do0")},
            "ELSE": {"block": _cmt("c_else")},
        },
        "next": {
            "block": {
                "type": "controls_repeat",
                "id": "rep_cmt",
                "fields": {"TIMES": 2},
                "inputs": {"DO": {"block": _cmt("c_rep")}},
                "next": {
                    "block": {
                        "type": "controls_repeat_ext",
                        "id": "rep_ext_cmt",
                        "inputs": {
                            "TIMES": {
                                "block": {
                                    "type": "math_number",
                                    "id": "n_2",
                                    "fields": {"NUM": 2},
                                }
                            },
                            "DO": {"block": _cmt("c_rep_ext")},
                        },
                        "next": {
                            "block": {
                                "type": "controls_whileUntil",
                                "id": "while_cmt",
                                "fields": {"MODE": "WHILE"},
                                "inputs": {
                                    "BOOL": {
                                        "block": {
                                            "type": "logic_boolean",
                                            "id": "b_f",
                                            "fields": {"BOOL": "FALSE"},
                                        }
                                    },
                                    "DO": {"block": _cmt("c_while")},
                                },
                                "next": {
                                    "block": {
                                        "type": "controls_for",
                                        "id": "for_cmt",
                                        "fields": {"VAR": "i"},
                                        "inputs": {"DO": {"block": _cmt("c_for")}},
                                    }
                                },
                            }
                        },
                    }
                },
            }
        },
    }
    sub_def = {
        "type": "pokecon_sub_def",
        "id": "sub_cmt",
        "fields": {"NAME": "only_comment", "ARGS": ""},
        "inputs": {"DO": {"block": _cmt("c_sub")}},
    }
    doc_nested = _make_doc(chain, extra_tops=[sub_def])
    gen_nested = generate_python(doc_nested)
    ast.parse(gen_nested.code)
    assert not [
        d for d in validate_generated_code(gen_nested.code) if d.level == "error"
    ]


def test_all_core_catalog_blocks_generate_parseable_python() -> None:
    """Given コアカタログ全ブロック型、When 最小配置で生成すると、Then 全型で Python 構文エラーが 0 件になる。"""
    catalog = build_core_catalog()
    assert len(catalog) >= 60
    failures: list[str] = []
    for btype, bdef in sorted(catalog.items()):
        if bdef.kind == "hat":
            continue
        fields = {f.name: f.default for f in bdef.fields if f.default is not None}
        node: dict[str, Any] = {
            "type": btype,
            "id": f"all_{btype}",
            "fields": fields,
        }
        if bdef.kind == "statement":
            doc = _make_doc(node)
        else:
            doc = _make_doc(
                {
                    "type": "pokecon_print",
                    "id": f"wrap_{btype}",
                    "fields": {"KIND": "print"},
                    "inputs": {"TEXT": {"block": node}},
                }
            )
        gen = generate_python(doc)
        try:
            ast.parse(gen.code)
        except SyntaxError as exc:
            failures.append(f"{btype}: {exc}")
    assert not failures, "\n".join(failures)
