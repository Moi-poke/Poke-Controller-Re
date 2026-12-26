#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配布パックの管理画面（一覧・詳細・導入 zip/URL・書き出し・削除・SKILL/フォルダ）。

実ファイル操作は runtime.script_pack / runtime.pack_url / domain.pack_zip が持ち、
ここでは選ぶ・確かめる・知らせるだけにする。導入・削除後は呼び出し側の
reload_commands（既存の reloadCommands を渡す）で一覧を作り直す。
"""

from __future__ import annotations

import platform
import queue
import tempfile
import threading
import tkinter as tk
import tkinter.messagebox as tkmsg
import tkinter.simpledialog as tksimple
import tkinter.ttk as ttk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog
from typing import Any

from pokecon.domain import pack_manifest, pack_zip
from pokecon.runtime import pack_url, script_pack
from pokecon.ui import WindowUtils


def _summary_text(manifest: Any, warnings: list[str]) -> str:
    """確認ダイアログに出す要点。注意は最大5件まで出す。"""
    cmds = getattr(manifest, "commands", ()) or (
        (manifest.entry,) if getattr(manifest, "entry", "") else ()
    )
    cmd_label = ", ".join(cmds) if cmds else "（なし）"
    lines = [
        f"名前: {manifest.name}",
        f"版: {manifest.version}",
        f"作者: {manifest.author}",
        f"説明: {manifest.description}",
        f"コマンド: {cmd_label}",
        f"画像: {len(manifest.templates)}件",
    ]
    for warning in warnings[:5]:
        lines.append(f"注意: {warning}")
    if len(warnings) > 5:
        lines.append(f"注意: ほか {len(warnings) - 5} 件")
    return "\n".join(lines)


def _missing_text(missing: list[str]) -> str:
    """確認ダイアログに出す不足依存の一覧。5件まで出す。"""
    lines = [f"依存: {name}" for name in missing[:5]]
    if len(missing) > 5:
        lines.append(f"依存: ほか {len(missing) - 5} 件")
    return "\n".join(lines)


def _run_install_zip_flow(
    parent: tk.Misc,
    app_dir: str,
    zippath: str,
    *,
    reload_commands: Callable[[], None],
    source_host: str | None = None,
) -> bool:
    """zip 導入の検証・依存確認・上書き確認・反映を共通実行する。成功時 True。"""
    if source_host:
        ok = tkmsg.askyesno(
            "取得元の確認",
            f"取得元ホスト: {source_host}\nこの配布パックを検証して導入しますか。",
            parent=parent,
        )
        if not ok:
            print("導入を取り消しました")
            return False
    res = script_pack.install_zip(app_dir, zippath)
    if res.status == "failed" or res.manifest is None:
        print(f"導入できません: {res.message}")
        tkmsg.showerror("導入失敗", res.message, parent=parent)
        return False
    deps_approved = False
    if res.status == "confirm-install-deps":
        body = (
            f"{res.manifest.name} は追加の依存が必要です。\n"
            "このまま導入してよいですか。\n\n"
            + _summary_text(res.manifest, res.warnings)
            + "\n"
            + _missing_text(res.missing)
        )
        if not tkmsg.askyesno("依存確認", body, parent=parent):
            print("導入を取り消しました")
            return False
        deps_approved = True
        res = script_pack.install_zip(app_dir, zippath, allow_install_deps=True)
        if res.status == "failed" or res.manifest is None:
            print(f"導入できません: {res.message}")
            tkmsg.showerror("導入失敗", res.message, parent=parent)
            return False
    if res.status == "confirm-overwrite":
        body = (
            f"{res.manifest.name} は版 {res.current_version} が導入済みです。\n"
            f"版 {res.manifest.version} に更新します。上書きしてよいですか。\n\n"
            + _summary_text(res.manifest, res.warnings)
        )
        if not tkmsg.askyesno("上書き確認", body, parent=parent):
            print("導入を取り消しました")
            return False
        res = script_pack.install_zip(
            app_dir, zippath, allow_overwrite=True, allow_install_deps=deps_approved
        )
        if res.status != "installed" or res.manifest is None:
            print(f"導入できません: {res.message}")
            tkmsg.showerror("導入失敗", res.message, parent=parent)
            return False
    reload_commands()
    done = res.message
    if res.backup_rel is not None:
        done += f"\n上書き前の写し: {res.backup_rel}"
    for warning in res.warnings[:5]:
        done += f"\n注意: {warning}"
    if len(res.warnings) > 5:
        done += f"\n注意: ほか {len(res.warnings) - 5} 件"
    for dep in res.missing[:5]:
        done += f"\n依存: {dep}"
    if len(res.missing) > 5:
        done += f"\n依存: ほか {len(res.missing) - 5} 件"
    print(done)
    tkmsg.showinfo("導入完了", done, parent=parent)
    return True


def install_script_zip(
    root: tk.Misc,
    app_dir: str,
    *,
    is_busy: Callable[[], bool],
    reload_commands: Callable[[], None],
) -> None:
    """配布zipを選んで導入する。終わったら一覧を作り直す。"""
    if is_busy():
        print("実行中はスクリプトを導入できません")
        tkmsg.showwarning("導入", "実行中はスクリプトを導入できません", parent=root)
        return
    zippath = filedialog.askopenfilename(
        parent=root,
        title="配布zipを選ぶ",
        filetypes=[("PokeCon配布", "*.zip"), ("すべて", "*.*")],
    )
    if not zippath:
        return
    _run_install_zip_flow(root, app_dir, zippath, reload_commands=reload_commands)


def uninstall_script_dialog(
    root: tk.Misc,
    app_dir: str,
    *,
    is_busy: Callable[[], bool],
    reload_commands: Callable[[], None],
) -> None:
    """導入済みの一覧から選んで削除する小窓を開く。"""
    if is_busy():
        print("実行中はスクリプトを削除できません")
        tkmsg.showwarning("削除", "実行中はスクリプトを削除できません", parent=root)
        return
    if not script_pack.list_installed(app_dir):
        tkmsg.showinfo("削除", "導入済みパッケージはありません", parent=root)
        return
    win = tk.Toplevel(root)
    win.title("スクリプトの削除")
    win.transient(root)  # type: ignore[call-overload]  # CommandPalette.py と同じ理由（Misc 許容の stub 不整合）
    win.grab_set()
    win.resizable(False, False)
    records_box = tk.Listbox(win, width=48, height=10)
    records_box.pack(padx=10, pady=10)

    def refresh() -> None:
        records_box.delete(0, tk.END)
        for rec in script_pack.list_installed(app_dir):
            records_box.insert(tk.END, f"{rec.name} 版{rec.version}")

    def do_delete() -> None:
        selected = records_box.curselection()
        if not selected:
            return
        label = str(records_box.get(selected[0]))
        name = label.split(" ")[0]
        dependents = script_pack.find_dependents(app_dir, name)
        if dependents:
            body = (
                f"{label} を削除すると、以下のパックが使えなくなります。\n"
                f"  {', '.join(dependents)}\n\nそれでも削除しますか。"
            )
        else:
            body = f"{label} を削除します。よろしいですか。"
        if not tkmsg.askyesno("削除確認", body, parent=win):
            return
        res = script_pack.uninstall_package(
            app_dir, name, allow_break_dependents=bool(dependents)
        )
        if res.status != "removed":
            print(f"削除できません: {res.message}")
            tkmsg.showerror("削除失敗", res.message, parent=win)
            return
        print(res.message)
        reload_commands()
        refresh()

    buttons = ttk.Frame(win)
    buttons.pack(fill="x", padx=10, pady=(0, 10))
    ttk.Button(buttons, text="削除", command=do_delete).pack(side="left")
    ttk.Button(buttons, text="閉じる", command=win.destroy).pack(side="right")
    refresh()
    root.wait_window(win)


# ---------------------------------------------------------------------------
# 統合パック管理ダイアログ
# ---------------------------------------------------------------------------


def _resolve_skill_path(app_dir: str, rec: script_pack.InstalledRecord) -> Path | None:
    """パックの SKILL.md（manifest 指定または既定名）を解決する。"""
    pdir = Path(app_dir) / "Packs" / rec.name
    manifest_file = pdir / pack_manifest.MANIFEST_FILENAME
    rel = ""
    if manifest_file.is_file():
        try:
            rel = pack_manifest.load_manifest(manifest_file).skill
        except ValueError:
            rel = ""
    if rel:
        cand = (pdir / rel).resolve()
        try:
            cand.relative_to(pdir.resolve())
        except ValueError:
            return None
        if cand.is_file():
            return cand
    fallback = pdir / "SKILL.md"
    return fallback if fallback.is_file() else None


class PackManagerDialog:
    """導入済みパックの一覧・詳細・導入（zip/URL）・書き出し・削除を統合する画面."""

    COLUMNS = ("name", "version", "kind", "state")
    HEADINGS = {
        "name": "名前",
        "version": "版",
        "kind": "種類",
        "state": "状態",
    }
    WIDTHS = {"name": 160, "version": 72, "kind": 64, "state": 110}

    def __init__(
        self,
        root: tk.Misc,
        app_dir: str,
        *,
        is_busy: Callable[[], bool],
        reload_commands: Callable[[], None],
    ) -> None:
        self._root = root
        self._app_dir = app_dir
        self._is_busy = is_busy
        self._reload_commands = reload_commands
        self._records: dict[str, script_pack.InstalledRecord] = {}
        self._issues: dict[str, list[str]] = {}
        self._url_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._url_poll_id: str | None = None
        self._url_busy = False

        self.win = tk.Toplevel(root)
        self.win.title("パックの管理")
        self.win.minsize(820, 480)
        self.win.transient(root)  # type: ignore[call-overload]
        self.win.bind("<Escape>", lambda _e: self.win.destroy())
        self.win.protocol("WM_DELETE_WINDOW", self._on_close)

        self.detail_vars: dict[str, tk.StringVar] = {
            key: tk.StringVar(master=self.win, value="-")
            for key in (
                "title",
                "author",
                "description",
                "requires",
                "dependents",
                "commands",
                "templates",
                "skill",
            )
        }
        self._build_widgets()
        self.refresh()

    def _build_widgets(self) -> None:
        outer = ttk.Frame(self.win, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)

        panes = ttk.Panedwindow(outer, orient=tk.HORIZONTAL)
        panes.grid(row=0, column=0, sticky=tk.NSEW)

        # 左: パック一覧
        left = ttk.Frame(panes, padding=(0, 0, 8, 0))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            left, columns=self.COLUMNS, show="headings", selectmode="browse"
        )
        for key in self.COLUMNS:
            self.tree.heading(key, text=self.HEADINGS[key])
            anchor: Any = tk.W if key == "name" else tk.CENTER
            self.tree.column(key, width=self.WIDTHS[key], anchor=anchor)
        self.tree.grid(row=0, column=0, sticky=tk.NSEW)
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.grid(row=0, column=1, sticky=tk.NS)
        panes.add(left, weight=3)

        # 右: 詳細ペイン
        right = ttk.LabelFrame(panes, text="詳細", padding=12)
        right.columnconfigure(1, weight=1)
        rows = (
            ("title", "名前 / 版 / 種類"),
            ("author", "作者"),
            ("description", "説明"),
            ("requires", "依存先"),
            ("dependents", "被依存"),
            ("commands", "コマンド"),
            ("templates", "画像数"),
            ("skill", "SKILL.md"),
        )
        for idx, (key, label) in enumerate(rows):
            ttk.Label(right, text=f"{label}:").grid(
                row=idx, column=0, sticky=tk.NW, padx=(0, 8), pady=4
            )
            ttk.Label(
                right,
                textvariable=self.detail_vars[key],
                wraplength=320,
                justify=tk.LEFT,
            ).grid(row=idx, column=1, sticky=tk.NW, pady=4)
        panes.add(right, weight=2)

        # 下段: 操作ボタン
        bar = ttk.Frame(outer)
        bar.grid(row=1, column=0, sticky=tk.EW, pady=(8, 0))

        self.install_zip_btn = ttk.Button(
            bar, text="zip から導入...", command=self.on_install_zip
        )
        self.install_zip_btn.pack(side=tk.LEFT)
        self.install_url_btn = ttk.Button(
            bar, text="URL から導入...", command=self.on_install_url
        )
        self.install_url_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.export_btn = ttk.Button(bar, text="書き出し...", command=self.on_export)
        self.export_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.delete_btn = ttk.Button(bar, text="削除", command=self.on_delete)
        self.delete_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.open_skill_btn = ttk.Button(
            bar, text="SKILL.md を開く", command=self.on_open_skill
        )
        self.open_skill_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.open_dir_btn = ttk.Button(
            bar, text="フォルダを開く", command=self.on_open_folder
        )
        self.open_dir_btn.pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(bar, text="閉じる", command=self._on_close).pack(side=tk.RIGHT)

        self.status_var = tk.StringVar(master=self.win, value="")
        ttk.Label(outer, textvariable=self.status_var).grid(
            row=2, column=0, sticky=tk.W, pady=(8, 0)
        )

    def _on_close(self) -> None:
        if self._url_poll_id is not None:
            try:
                self.win.after_cancel(self._url_poll_id)
            except tk.TclError:
                pass
            self._url_poll_id = None
        self.win.destroy()

    def _selected_record(self) -> script_pack.InstalledRecord | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return self._records.get(sel[0])

    def refresh(self) -> None:
        """導入済みパックを再読込して一覧を更新する。"""
        prev = self.tree.selection()
        prev_name = prev[0] if prev else ""
        self.tree.delete(*self.tree.get_children())
        self._records.clear()
        self._issues.clear()

        for rec in script_pack.list_installed(self._app_dir):
            self._records[rec.name] = rec
            issues = script_pack.pack_dependency_issues(self._app_dir, rec)
            self._issues[rec.name] = issues
            state = "⚠ 依存不足" if issues else "正常"
            self.tree.insert(
                "",
                tk.END,
                iid=rec.name,
                values=(rec.name, rec.version, rec.kind, state),
            )

        children = self.tree.get_children()
        if prev_name in children:
            self.tree.selection_set(prev_name)
            self.tree.focus(prev_name)
        elif children:
            self.tree.selection_set(children[0])
            self.tree.focus(children[0])
        self.on_select()
        self.status_var.set(f"{len(children)} 件のパックがあります。")

    def on_select(self, event: Any = None) -> None:
        """選択中パックの詳細表示とボタン有効／無効を更新する。"""
        rec = self._selected_record()
        if rec is None:
            self.detail_vars["title"].set("パックを選択してください")
            for key in (
                "author",
                "description",
                "requires",
                "dependents",
                "commands",
                "templates",
                "skill",
            ):
                self.detail_vars[key].set("-")
            for btn in (
                self.export_btn,
                self.delete_btn,
                self.open_skill_btn,
                self.open_dir_btn,
            ):
                btn.configure(state="disabled")
            return

        issues = self._issues.get(rec.name, [])
        req_text = ", ".join(rec.requires) if rec.requires else "（なし）"
        if issues:
            req_text += f"\n⚠ 不足: {', '.join(issues)}"
        deps = script_pack.find_dependents(self._app_dir, rec.name)
        cmd_text = ", ".join(rec.commands) if rec.commands else "（なし）"
        skill_path = _resolve_skill_path(self._app_dir, rec)

        self.detail_vars["title"].set(f"{rec.name}  版{rec.version}  [{rec.kind}]")
        self.detail_vars["author"].set(rec.author or "-")
        self.detail_vars["description"].set(rec.description or "-")
        self.detail_vars["requires"].set(req_text)
        self.detail_vars["dependents"].set(", ".join(deps) if deps else "（なし）")
        self.detail_vars["commands"].set(cmd_text)
        self.detail_vars["templates"].set(f"{len(rec.templates)} 件")
        self.detail_vars["skill"].set(skill_path.name if skill_path else "（なし）")

        self.export_btn.configure(state="normal")
        self.delete_btn.configure(state="normal")
        self.open_dir_btn.configure(state="normal")
        self.open_skill_btn.configure(
            state="normal" if skill_path is not None else "disabled"
        )

    def _check_not_busy(self, action_label: str) -> bool:
        if self._is_busy():
            msg = f"実行中はパックを{action_label}できません"
            print(msg)
            tkmsg.showwarning("パックの管理", msg, parent=self.win)
            return False
        return True

    def on_install_zip(self) -> None:
        if not self._check_not_busy("導入"):
            return
        zippath = filedialog.askopenfilename(
            parent=self.win,
            title="配布zipを選ぶ",
            filetypes=[("PokeCon配布", "*.zip"), ("すべて", "*.*")],
        )
        if not zippath:
            return
        if _run_install_zip_flow(
            self.win,
            self._app_dir,
            zippath,
            reload_commands=self._reload_commands,
        ):
            self.refresh()

    def _set_url_busy(self, busy: bool, message: str = "") -> None:
        self._url_busy = busy
        state = "disabled" if busy else "normal"
        self.install_url_btn.configure(state=state)
        self.install_zip_btn.configure(state=state)
        if message:
            self.status_var.set(message)

    def on_install_url(self) -> None:
        if self._url_busy or not self._check_not_busy("導入"):
            return
        raw_url = tksimple.askstring(
            "URL から導入",
            "配布 zip または GitHub リポジトリの https:// URL を入力してください",
            parent=self.win,
        )
        if raw_url is None:
            return
        try:
            clean_url, host = pack_url.validate_https_url(raw_url)
        except pack_url.PackUrlError as exc:
            tkmsg.showerror("URL エラー", str(exc), parent=self.win)
            return

        self._set_url_busy(True, f"{host} から配布情報を取得しています...")

        def _worker() -> None:
            try:
                resolved = pack_url.resolve_pack_url(clean_url)
                self._url_queue.put(("resolved", resolved))
            except pack_url.PackUrlError as exc:
                self._url_queue.put(("error", str(exc)))

        threading.Thread(target=_worker, daemon=True).start()
        self._schedule_url_poll()

    def _schedule_url_poll(self) -> None:
        try:
            if not self.win.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            kind, payload = self._url_queue.get_nowait()
        except queue.Empty:
            self._url_poll_id = self.win.after(80, self._schedule_url_poll)
            return
        self._url_poll_id = None
        if kind == "error":
            self._set_url_busy(False, "URL からの取得に失敗しました。")
            tkmsg.showerror("取得失敗", str(payload), parent=self.win)
            return
        if kind == "resolved":
            self._handle_resolved_download(payload)
            return
        if kind == "downloaded":
            tmp_dir, dl_path, final_host = payload
            self._set_url_busy(False, f"{final_host} から取得しました。")
            try:
                if _run_install_zip_flow(
                    self.win,
                    self._app_dir,
                    str(dl_path),
                    reload_commands=self._reload_commands,
                    source_host=final_host,
                ):
                    self.refresh()
            finally:
                tmp_dir.cleanup()

    def _choose_candidate(
        self, candidates: list[pack_url.DownloadCandidate]
    ) -> pack_url.DownloadCandidate | None:
        """複数 .zip 添付があるときに 1 つを選ばせる小窓。"""
        picker = tk.Toplevel(self.win)
        picker.title("配布 zip の選択")
        picker.transient(self.win)
        picker.grab_set()
        picker.bind("<Escape>", lambda _e: picker.destroy())
        ttk.Label(picker, text="導入する配布 zip を選んでください:").pack(
            padx=12, pady=(12, 4), anchor=tk.W
        )
        lb = tk.Listbox(picker, width=56, height=min(8, max(3, len(candidates))))
        for cand in candidates:
            lb.insert(tk.END, cand.name)
        lb.selection_set(0)
        lb.pack(padx=12, pady=4, fill=tk.BOTH, expand=True)
        chosen: list[pack_url.DownloadCandidate] = []

        def _ok() -> None:
            sel = lb.curselection()
            if sel:
                chosen.append(candidates[int(sel[0])])
            picker.destroy()

        lb.bind("<Double-1>", lambda _e: _ok())
        btns = ttk.Frame(picker)
        btns.pack(fill=tk.X, padx=12, pady=(4, 12))
        ttk.Button(btns, text="選ぶ", command=_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="キャンセル", command=picker.destroy).pack(side=tk.RIGHT)
        self.win.wait_window(picker)
        return chosen[0] if chosen else None

    def _handle_resolved_download(self, resolved: pack_url.ResolvedDownload) -> None:
        if not resolved.candidates:
            self._set_url_busy(False, "配布 zip が見つかりませんでした。")
            tkmsg.showerror(
                "取得失敗", "配布 zip が見つかりませんでした。", parent=self.win
            )
            return
        if len(resolved.candidates) == 1:
            cand = resolved.candidates[0]
        else:
            picked = self._choose_candidate(resolved.candidates)
            if picked is None:
                self._set_url_busy(False, "取り消しました。")
                return
            cand = picked

        self._set_url_busy(True, f"{cand.name} をダウンロードしています...")
        tmp_dir = tempfile.TemporaryDirectory(prefix="pokecon_dl_")

        def _worker() -> None:
            try:
                dl_path, final_host = pack_url.download_zip_to_temp(
                    cand.url, Path(tmp_dir.name)
                )
                self._url_queue.put(("downloaded", (tmp_dir, dl_path, final_host)))
            except pack_url.PackUrlError as exc:
                tmp_dir.cleanup()
                self._url_queue.put(("error", str(exc)))

        threading.Thread(target=_worker, daemon=True).start()
        self._schedule_url_poll()

    def _ask_export_include_deps(self, rec: script_pack.InstalledRecord) -> bool | None:
        """`requires` を持つパックの書き出し時に依存同梱を確認する（既定 ON）。"""
        dlg = tk.Toplevel(self.win)
        dlg.title("書き出しオプション")
        dlg.transient(self.win)
        dlg.grab_set()
        dlg.resizable(False, False)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        var = tk.BooleanVar(master=dlg, value=True)
        ttk.Label(
            dlg,
            text=f"{rec.name} は依存パックを持っています: {', '.join(rec.requires)}",
            wraplength=420,
        ).pack(padx=12, pady=(12, 8), anchor=tk.W)
        ttk.Checkbutton(dlg, text="依存パックもまとめて書き出す", variable=var).pack(
            padx=12, pady=4, anchor=tk.W
        )
        result: list[bool] = []

        def _ok() -> None:
            result.append(bool(var.get()))
            dlg.destroy()

        btns = ttk.Frame(dlg)
        btns.pack(fill=tk.X, padx=12, pady=(8, 12))
        ttk.Button(btns, text="次へ", command=_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="キャンセル", command=dlg.destroy).pack(side=tk.RIGHT)
        self.win.wait_window(dlg)
        return result[0] if result else None

    def on_export(self) -> None:
        rec = self._selected_record()
        if rec is None:
            return
        include_deps = False
        if rec.requires:
            choice = self._ask_export_include_deps(rec)
            if choice is None:
                return
            include_deps = choice
        out_path = filedialog.asksaveasfilename(
            parent=self.win,
            title="配布zipの保存先",
            defaultextension=".zip",
            initialfile=f"{rec.name}-{rec.version}.zip",
            filetypes=[("PokeCon配布", "*.zip"), ("すべて", "*.*")],
        )
        if not out_path:
            return
        pdir = Path(self._app_dir) / "Packs" / rec.name
        try:
            if include_deps:
                dirs, missing = script_pack.collect_pack_closure(
                    self._app_dir, rec.name
                )
                if missing:
                    tkmsg.showerror(
                        "書き出し失敗",
                        f"依存パックが不足しています: {', '.join(missing)}",
                        parent=self.win,
                    )
                    return
                names = pack_zip.create_bundle_pack(dirs, out_path)
                msg = f"まとめて書き出しました: {out_path}（{len(dirs)}パック / {len(names)}件）"
            else:
                names = pack_zip.create_pack(pdir, out_path)
                msg = f"書き出しました: {out_path}（{len(names)}件）"
        except (pack_zip.PackError, OSError, ValueError) as exc:
            tkmsg.showerror("書き出し失敗", str(exc), parent=self.win)
            return
        self.status_var.set(msg)
        tkmsg.showinfo("書き出し完了", msg, parent=self.win)

    def on_delete(self) -> None:
        if not self._check_not_busy("削除"):
            return
        rec = self._selected_record()
        if rec is None:
            return
        dependents = script_pack.find_dependents(self._app_dir, rec.name)
        if dependents:
            body = (
                f"{rec.name} 版{rec.version} を削除すると、以下のパックが使えなくなります。\n"
                f"  {', '.join(dependents)}\n\nそれでも削除しますか。"
            )
        else:
            body = f"{rec.name} 版{rec.version} を削除します。よろしいですか。"
        if not tkmsg.askyesno("削除確認", body, parent=self.win):
            return
        res = script_pack.uninstall_package(
            self._app_dir, rec.name, allow_break_dependents=bool(dependents)
        )
        if res.status != "removed":
            print(f"削除できません: {res.message}")
            tkmsg.showerror("削除失敗", res.message, parent=self.win)
            return
        print(res.message)
        self._reload_commands()
        self.refresh()

    def on_open_skill(self) -> None:
        rec = self._selected_record()
        if rec is None:
            return
        skill_path = _resolve_skill_path(self._app_dir, rec)
        if skill_path is None:
            tkmsg.showinfo(
                "SKILL.md", "このパックに SKILL.md はありません。", parent=self.win
            )
            return
        WindowUtils.openFile(str(skill_path), platform.system())

    def on_open_folder(self) -> None:
        rec = self._selected_record()
        if rec is None:
            return
        pdir = Path(self._app_dir) / "Packs" / rec.name
        WindowUtils.openDirectory(str(pdir), platform.system())


def open_pack_manager(
    root: tk.Misc,
    app_dir: str,
    *,
    is_busy: Callable[[], bool],
    reload_commands: Callable[[], None],
) -> None:
    """パックの管理画面を開く。"""
    dlg = PackManagerDialog(
        root,
        app_dir,
        is_busy=is_busy,
        reload_commands=reload_commands,
    )
    dlg.win.grab_set()
    root.wait_window(dlg.win)
