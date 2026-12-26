#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pack_url.py - 配布パックの HTTPS URL 検証・GitHub Release 解決・一時取得（GUI非依存）。

安全の考え方:
  - 取得元は `https://` のみ許可し、非 `https` へのリダイレクトや認証情報埋め込みを拒否する。
  - 上限サイズとタイムアウトを強制し、先頭マジックバイトで ZIP 形式を確認する。
  - 取得した zip の中身は `pack_zip` / `script_pack` の既存検証に必ず通す。
"""

from __future__ import annotations

import json
import os
import ssl
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT_SEC = 30.0
DEFAULT_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024
_ZIP_MAGICS: tuple[bytes, ...] = (b"PK\x03\x04", b"PK\x05\x06")
_USER_AGENT = "Poke-Controller-Re-PackFetcher/1.0"


class PackUrlError(RuntimeError):
    """URL 検証・解決・取得の失敗理由。利用者にそのまま見せられる文面にする。"""


@dataclass(frozen=True, slots=True)
class DownloadCandidate:
    """ダウンロード候補 1 件。"""

    name: str
    url: str
    is_zipball: bool = False


@dataclass(frozen=True, slots=True)
class ResolvedDownload:
    """URL 解決結果。`candidates` が複数ある場合は利用者に選択させる。"""

    source_host: str
    candidates: list[DownloadCandidate] = field(default_factory=list)


def validate_https_url(url: str) -> tuple[str, str]:
    """URL が安全な `https://` であることを検査し `(正規化URL, ホスト名)` を返す。"""
    cleaned = str(url or "").strip()
    if not cleaned:
        raise PackUrlError("URL を入力してください。")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        raise PackUrlError("安全のため https:// の URL のみ指定できます。")
    if not parsed.hostname:
        raise PackUrlError("URL にホスト名が含まれていません。")
    if parsed.username is not None or parsed.password is not None:
        raise PackUrlError("認証情報を含む URL は許可されていません。")
    return cleaned, parsed.hostname.lower()


def parse_github_repo_url(url: str) -> tuple[str, str] | None:
    """`github.com/<owner>/<repo>` 形式なら `(owner, repo)` を返す。直リンク等は None。"""
    cleaned, host = validate_https_url(url)
    if host not in ("github.com", "www.github.com"):
        return None
    parts = [p for p in urllib.parse.urlsplit(cleaned).path.split("/") if p]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    rest = [p.lower() for p in parts[2:]]
    if not rest or rest == ["releases"] or rest == ["releases", "latest"]:
        return owner, repo
    return None


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """非 https:// や認証情報付き URL へのリダイレクトを拒否するハンドラ。"""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        validate_https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_https_opener() -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ctx),
        _HttpsOnlyRedirectHandler(),
    )


def _fetch_github_latest_release(
    owner: str, repo: str, *, timeout: float
) -> dict[str, Any] | None:
    api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": _USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise PackUrlError(
            f"GitHub Release 情報の取得に失敗しました (HTTP {exc.code})。"
        ) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise PackUrlError(f"GitHub へ接続できませんでした: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackUrlError("GitHub API の応答を解析できませんでした。") from exc
    return data if isinstance(data, dict) else None


def resolve_pack_url(
    url: str, *, timeout: float = DEFAULT_TIMEOUT_SEC
) -> ResolvedDownload:
    """直リンクまたは GitHub リポジトリ URL から取得候補を解決する。"""
    cleaned, host = validate_https_url(url)
    repo_info = parse_github_repo_url(cleaned)
    if repo_info is None:
        name = Path(urllib.parse.urlsplit(cleaned).path).name or "pack.zip"
        return ResolvedDownload(
            source_host=host,
            candidates=[DownloadCandidate(name=name, url=cleaned, is_zipball=False)],
        )

    owner, repo = repo_info
    release = _fetch_github_latest_release(owner, repo, timeout=timeout)
    if release is not None:
        assets = release.get("assets")
        zip_candidates: list[DownloadCandidate] = []
        if isinstance(assets, list):
            for asset in assets:
                if not isinstance(asset, dict):
                    continue
                a_name = str(asset.get("name", "")).strip()
                a_url = str(asset.get("browser_download_url", "")).strip()
                if not a_name.lower().endswith(".zip") or not a_url:
                    continue
                try:
                    valid_url, _ = validate_https_url(a_url)
                except PackUrlError:
                    continue
                zip_candidates.append(
                    DownloadCandidate(name=a_name, url=valid_url, is_zipball=False)
                )
        if zip_candidates:
            return ResolvedDownload(source_host=host, candidates=zip_candidates)

        zipball_raw = str(release.get("zipball_url", "")).strip()
        if zipball_raw:
            valid_zb, _ = validate_https_url(zipball_raw)
            return ResolvedDownload(
                source_host=host,
                candidates=[
                    DownloadCandidate(
                        name=f"{repo}-release.zip",
                        url=valid_zb,
                        is_zipball=True,
                    )
                ],
            )

    fallback_url = f"https://api.github.com/repos/{owner}/{repo}/zipball"
    return ResolvedDownload(
        source_host=host,
        candidates=[
            DownloadCandidate(
                name=f"{repo}-source.zip",
                url=fallback_url,
                is_zipball=True,
            )
        ],
    )


def download_zip_to_temp(
    url: str,
    dest_dir: Path,
    *,
    max_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> tuple[Path, str]:
    """HTTPS URL から ZIP を一時ファイルへ保存し、`(ファイルパス, 最終ホスト名)` を返す。"""
    cleaned, initial_host = validate_https_url(url)
    dest_dir.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(cleaned, headers={"User-Agent": _USER_AGENT})
    opener = _build_https_opener()
    fd, tmp_name = tempfile.mkstemp(dir=str(dest_dir), prefix="pack_dl_", suffix=".zip")
    tmp_path = Path(tmp_name)
    total = 0
    header = b""
    final_host = initial_host
    try:
        with opener.open(req, timeout=timeout) as resp, os.fdopen(fd, "wb") as out:
            final_url = resp.geturl() or cleaned
            _, final_host = validate_https_url(final_url)
            while True:
                chunk = resp.read(_CHUNK_BYTES)
                if not chunk:
                    break
                if len(header) < 4:
                    header += chunk[: 4 - len(header)]
                total += len(chunk)
                if total > max_bytes:
                    raise PackUrlError(
                        f"ダウンロードサイズが上限（{max_bytes // (1024 * 1024)} MiB）を超えました。"
                    )
                out.write(chunk)
    except PackUrlError:
        tmp_path.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        tmp_path.unlink(missing_ok=True)
        raise PackUrlError(f"ダウンロードに失敗しました: {exc}") from exc

    if total < 4 or header not in _ZIP_MAGICS:
        tmp_path.unlink(missing_ok=True)
        raise PackUrlError("取得したファイルは有効な ZIP 形式ではありません。")
    return tmp_path, final_host
