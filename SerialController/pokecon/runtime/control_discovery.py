#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_discovery.py - Local Control API のディスカバリファイル管理（GUI 非依存）。

起動中の Poke-Controller Re: インスタンスが `SerialController/.runtime/control.<profile>.json`
を原子的に書き出し、CLI 側が `--profile` から自動解決できるようにする。
終了済みプロセスの残骸（stale ファイル）は PID 生存確認で自動掃除する。
"""

from __future__ import annotations

import ctypes
import json
import os
import tempfile
from pathlib import Path

from pokecon.domain.control_protocol import DiscoveryRecord, normalize_profile_key

RUNTIME_DIR_NAME = ".runtime"
DISCOVERY_PREFIX = "control."
DISCOVERY_SUFFIX = ".json"

# Windows OpenProcess 用アクセス権（生存確認のみに必要な最小権限）
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def runtime_dir(base_dir: str | Path) -> Path:
    """ディスカバリファイルを置く `.runtime/` ディレクトリを返す。"""
    return Path(base_dir) / RUNTIME_DIR_NAME


def discovery_path(base_dir: str | Path, profile: str | None) -> Path:
    """プロファイル名に対応するディスカバリファイルのパスを返す。"""
    key = normalize_profile_key(profile)
    return runtime_dir(base_dir) / f"{DISCOVERY_PREFIX}{key}{DISCOVERY_SUFFIX}"


def is_pid_alive(pid: int) -> bool:
    """指定 PID のプロセスが生存しているかを OS 別に判定する。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(
                _PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
            )
            if not handle:
                # 権限不足（ERROR_ACCESS_DENIED=5）は生存扱い
                return int(ctypes.windll.kernel32.GetLastError()) == 5
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                    return False
                return int(exit_code.value) == _STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def write_discovery(base_dir: str | Path, record: DiscoveryRecord) -> Path:
    """ディスカバリ JSON を原子的に書き込む（POSIX では 0o600 を設定）。"""
    rdir = runtime_dir(base_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    target = discovery_path(base_dir, record.profile)
    payload = json.dumps(record.to_dict(), ensure_ascii=False, indent=2) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".control.", suffix=".tmp", dir=str(rdir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def remove_discovery(base_dir: str | Path, profile: str | None) -> None:
    """プロファイルに対応するディスカバリファイルを削除する（存在しなくても成功）。"""
    target = discovery_path(base_dir, profile)
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass


def read_discovery(path: Path) -> DiscoveryRecord | None:
    """単一のディスカバリ JSON を読み込む。破損・欠損時は None。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        return DiscoveryRecord.from_dict(raw)
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def list_discoveries(
    base_dir: str | Path,
    *,
    prune_stale: bool = True,
) -> list[DiscoveryRecord]:
    """稼働中インスタンスのディスカバリ一覧を返す。終了済み PID は任意で掃除する。"""
    rdir = runtime_dir(base_dir)
    if not rdir.is_dir():
        return []
    records: list[DiscoveryRecord] = []
    for path in sorted(rdir.glob(f"{DISCOVERY_PREFIX}*{DISCOVERY_SUFFIX}")):
        rec = read_discovery(path)
        if rec is None:
            if prune_stale:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            continue
        if not is_pid_alive(rec.pid):
            if prune_stale:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            continue
        records.append(rec)
    return records


def resolve_discovery(
    base_dir: str | Path,
    profile: str | None = None,
    *,
    prune_stale: bool = True,
) -> DiscoveryRecord:
    """接続先の DiscoveryRecord を解決する。見つからない／曖昧な場合は ValueError。"""
    if profile is not None and str(profile).strip() != "":
        target = discovery_path(base_dir, profile)
        rec = read_discovery(target)
        if rec is None or not is_pid_alive(rec.pid):
            if prune_stale and target.exists():
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            key = normalize_profile_key(profile)
            raise ValueError(
                f"プロファイル '{key}' の稼働中 Control API が見つかりません"
                "（--control-api 付きで本体を起動してください）"
            )
        return rec

    active = list_discoveries(base_dir, prune_stale=prune_stale)
    if not active:
        raise ValueError(
            "稼働中の Control API インスタンスが見つかりません"
            "（--control-api 付きで本体を起動してください）"
        )
    if len(active) > 1:
        names = ", ".join(r.profile for r in active)
        raise ValueError(
            f"複数のインスタンスが稼働中です（{names}）。--profile で対象を指定してください"
        )
    return active[0]
