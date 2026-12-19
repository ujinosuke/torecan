"""グループのエクスポート・インポートの画面と、「グループ編集」ボタン(ウォッチリスト・銘柄比較で共通)。

ウォッチリスト(fina_watchlist.py)と銘柄比較(fina_compare.py)の「グループ編集」ボタンのメニュー:
    編集…                           グループ編集の画面(gui_groupedit.py)
    選択中のグループをエクスポート…  CSV に書き出す(固定のグループは書き出さない)
    全グループをエクスポート…        固定のグループを除く全グループを CSV に
    インポート…                      CSV・テキストのコードを取り込む(取り込む前に確認を出す)
CSV の形と読み方は core_watchlist_io.py。

使い方(他のプログラムから):
    group_edit_button(bar, on_edit=..., on_export=lambda all_groups: ..., on_import=...).pack(side="right")
    message = export_groups(parent, "fina_compare", groups, marks, names, all_groups=False)
    result = import_groups(parent, "fina_compare", listed, saved_groups, marks, default_group, status)
"""

import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import pandas as pd

from core_gather import GatherBusy, GatherCancelled, price_path_for, gather
from core_listup_us import apply_user_symbols
from core_markets import display_code
from core_stocks import load_listed
from core_user_symbols import append_user_symbols, lookup_us_ticker
from core_watchlist import RESERVED_NAMES, WATCHLIST_PATH
from core_watchlist_io import (
    ImportPlan, apply_import, code_resolver, parse_import, plan_import, read_import_text, unknown_tickers, write_export,
)
from gui_theme import PAD


def group_edit_button(parent, on_edit: Callable[[], None], on_export: Callable[[bool], None],
                      on_import: Callable[[], None]) -> ttk.Menubutton:
    """「グループ編集」ボタン(メニュー: 編集・エクスポート・インポート)。置くのは呼び出し側。"""
    button = ttk.Menubutton(parent, text="グループ編集")
    menu = tk.Menu(button, tearoff=False)
    menu.add_command(label="編集…", command=on_edit)
    menu.add_separator()
    menu.add_command(label="選択中のグループをエクスポート…", command=lambda: on_export(False))
    menu.add_command(label="全グループをエクスポート…", command=lambda: on_export(True))
    menu.add_separator()
    menu.add_command(label="インポート…", command=on_import)
    button.configure(menu=menu)
    return button


def safe_file_name(name: str) -> str:
    """グループの名前を、ファイル名に使える形にする(使えない文字は _ に)。"""
    return "".join("_" if c in '\\/:*?"<>|' else c for c in name).strip() or "group"


# ---- エクスポート ----

def export_groups(parent, app_name: str, groups: list[dict], marks: dict[str, set[str]],
                  names: Callable[[str], str], all_groups: bool) -> str:
    """グループを CSV に書き出す(書き出す先は尋ねる)。結果の案内を返す(取り消したときは空文字)。

    groups は書き出すグループ(固定のグループは呼び出し側で除く)。all_groups はファイル名の既定に使う。
    """
    stem = "watchlist_all" if all_groups or not groups else f"watchlist_{safe_file_name(groups[0]['name'])}"
    path = filedialog.asksaveasfilename(
        parent=parent, title="グループのエクスポート", initialfile=f"{stem}_{date.today():%Y%m%d}.csv",
        defaultextension=".csv", filetypes=[("CSV ファイル", "*.csv")],
    )
    if not path:
        return ""
    try:
        count = write_export(Path(path), groups, marks, names)
    except OSError as e:  # Excel で開いたままのファイルに上書きしようとした、など
        messagebox.showerror(app_name, f"保存できません。\n{e}", parent=parent)
        return ""
    return f"{Path(path).name} に {len(groups)} グループ・{count} 銘柄をエクスポートしました。"


# ---- インポート ----

@dataclass
class ImportResult:
    """インポートの結果。"""
    plan: ImportPlan
    groups: list[dict]                        # 取り込んだあとのふつうのグループ
    registered: list[str] = field(default_factory=list)  # 米国の追加銘柄に登録した銘柄キー
    listed: pd.DataFrame | None = None        # 追加銘柄を登録して読み直した銘柄一覧(登録しなければ None)

    @property
    def target(self) -> str | None:
        """取り込んだ先のグループ(最初のもの)。"""
        return next(iter(self.plan.additions), None)

    def message(self) -> str:
        plan = self.plan
        skipped = f"、取り込めない行 {len(plan.problems)}" if plan.problems else ""
        added = (f"追加銘柄に {' '.join(display_code(c) for c in self.registered)} を登録し、"
                 if self.registered else "")
        return (f"{added}{plan.added} 銘柄を取り込みました(新しいグループ {len(plan.new_groups)}、"
                f"印 {len(plan.marks)}、登録済み {plan.duplicates}{skipped})。")


def import_groups(parent, app_name: str, listed: pd.DataFrame, saved: list[dict], marks: dict[str, set[str]],
                  default: str, on_status: Callable[[str], None]) -> ImportResult | None:
    """CSV・テキストのコードを、ウォッチリスト(watchlist.json)のグループに取り込む。

    取り込むファイルを尋ね、確認の画面を出してから取り込む。取り込まなかったときは None
    (案内は on_status に渡す)。saved はふつうのグループ、default はグループの列がない行の取り込み先の既定。
    """
    path = filedialog.askopenfilename(
        parent=parent, title="グループのインポート",
        filetypes=[("CSV・テキスト", "*.csv *.txt"), ("すべてのファイル", "*.*")],
    )
    if not path:
        return None
    try:
        items, problems = parse_import(read_import_text(Path(path)))
    except (OSError, UnicodeDecodeError) as e:
        messagebox.showerror(app_name, f"ファイルを読めません。\n{e}", parent=parent)
        return None
    if not items and not problems:
        on_status(f"{Path(path).name} に銘柄のコードがありません。")
        return None
    resolver = [code_resolver(set(listed.index), lambda code: price_path_for(code).exists())]

    def plan_for(group: str):
        return plan_import(items, problems, saved, marks, group, resolver[0])

    unknown = unknown_tickers(plan_for(default))
    dialog = ImportDialog(parent, Path(path).name, [g["name"] for g in saved], default, plan_for,
                          needs_group=any(item.group is None for item in items), unknown=unknown)
    plan = dialog.result
    if plan is None:
        return None
    registered: list[str] = []
    new_listed = None
    if dialog.register:
        registered, new_listed = register_user_symbols(parent, app_name, unknown, on_status)
        if registered:  # 一覧が増えたので、コードを解釈し直して予定を作り直す
            resolver[0] = code_resolver(set(new_listed.index), lambda code: price_path_for(code).exists())
            plan = plan_for(dialog.group)
    if plan.empty:
        on_status("取り込む銘柄はありませんでした(見つからないティッカーは、Yahoo にもありませんでした)。")
        return None
    try:
        groups = apply_import(plan)
    except (OSError, ValueError) as e:
        messagebox.showerror(app_name, f"{WATCHLIST_PATH.name} に保存できません。\n{e}", parent=parent)
        return None
    return ImportResult(plan, groups, registered, new_listed)


def register_user_symbols(parent, app_name: str, codes: list[str],
                          on_status: Callable[[str], None]) -> tuple[list[str], pd.DataFrame | None]:
    """米国のティッカーを Yahoo で調べ、あれば追加銘柄のファイルに足して米国の銘柄一覧に反映し、株価も取る。

    (登録した銘柄キー, 読み直した銘柄一覧) を返す(登録しなければ ([], None))。株価を取れなかったとき
    (別の画面でデータ更新中など)は、次のデータ更新で取る。
    """
    top = parent.winfo_toplevel()
    top.configure(cursor="watch")
    try:
        found = []
        for i, code in enumerate(codes, start=1):
            on_status(f"Yahoo で調べています… {i}/{len(codes)} {display_code(code)}")
            parent.update()
            symbol = lookup_us_ticker(code)
            if symbol is not None:
                found.append(symbol)
        if not found:
            return [], None
        try:
            append_user_symbols(found)
            apply_user_symbols()
        except (OSError, KeyError, ValueError) as e:  # FileNotFoundError(米国の一覧がない)も OSError
            messagebox.showerror(app_name, f"追加銘柄を登録できません。\n{e}", parent=parent)
            return [], None
        codes = [s.code for s in found]
        on_status(f"株価を取得しています… {' '.join(display_code(c) for c in codes)}")
        parent.update()
        try:
            gather(codes, on_progress=lambda done, total: None)
        except (GatherBusy, GatherCancelled):
            pass  # 次のデータ更新で取る
        return codes, load_listed(us=True, rates=True, fx=True, commodities=True, crypto=True)
    finally:
        top.configure(cursor="")


class ImportDialog(tk.Toplevel):
    """インポートの確認。グループの列がない行の取り込み先を選び、追加されるグループと銘柄数を見てから取り込む。

    result は取り込むときの予定(core_watchlist_io.ImportPlan)。取り消したときは None。
    group は取り込み先に選んだグループ。register は、見つからない米国のティッカー(unknown)を
    追加銘柄として登録してから取り込むか(チェックを入れたとき True)。
    """

    def __init__(self, parent, file_name: str, group_names: list[str], default: str, plan_for,
                 needs_group: bool, unknown: list[str] | None = None):
        super().__init__(parent)
        self.title("グループのインポート")
        self.transient(parent.winfo_toplevel())
        self.resizable(False, False)
        self.plan_for = plan_for
        self.result = None
        self.group = default
        self.unknown = unknown or []
        self.register_var = tk.BooleanVar(value=False)
        frame = ttk.Frame(self, padding=PAD * 2)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"{file_name} を取り込みます。", justify="left").pack(side="top", anchor="w")
        self.group_var = tk.StringVar(value=default)
        if needs_group:
            row = ttk.Frame(frame)
            row.pack(side="top", fill="x", pady=(PAD, 0))
            ttk.Label(row, text="グループの指定がない銘柄の取り込み先(新しい名前を入力すると作ります)").pack(
                side="top", anchor="w")
            box = ttk.Combobox(row, textvariable=self.group_var, values=group_names, width=30)
            box.pack(side="top", anchor="w", pady=(4, 0))
            box.bind("<<ComboboxSelected>>", lambda e: self._update())
            box.bind("<KeyRelease>", lambda e: self._update())
        self.summary_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.summary_var, justify="left", wraplength=520).pack(
            side="top", anchor="w", pady=(PAD, PAD))
        if self.unknown:  # 見つからない米国のティッカーは、Yahoo で調べて追加銘柄に登録できる
            names = " ".join(code.removeprefix("U_") for code in self.unknown[:10])
            more = f" ほか {len(self.unknown) - 10}" if len(self.unknown) > 10 else ""
            ttk.Checkbutton(
                frame, variable=self.register_var, command=self._update,
                text=f"見つからない米国のティッカー {len(self.unknown)} 件({names}{more})を Yahoo で調べ、\n"
                     "あれば米国の追加銘柄(listed_stocks/user_symbols.csv)に登録して取り込む",
            ).pack(side="top", anchor="w", pady=(0, PAD))
        buttons = ttk.Frame(frame)
        buttons.pack(side="top", anchor="e")
        self.ok_button = ttk.Button(buttons, text="取り込む", style="Accent.TButton", command=self._accept)
        self.ok_button.pack(side="left")
        ttk.Button(buttons, text="取消", command=self.destroy).pack(side="left", padx=(4, 0))
        self.bind("<Escape>", lambda e: self.destroy())
        self.plan = None
        self._update()
        self.grab_set()
        self.wait_window()

    def _update(self) -> None:
        """取り込み先に合わせて、予定を作り直して出す。"""
        name = self.group_var.get().strip()
        if name in RESERVED_NAMES or not name:
            self.plan = None
            self.summary_var.set("取り込み先のグループを選んでください(固定のグループには取り込めません)。")
            self.ok_button.state(["disabled"])
            return
        self.plan = self.plan_for(name)
        self.summary_var.set(self.plan.summary())
        self.ok_button.state(["!disabled"] if self._acceptable() else ["disabled"])

    def _acceptable(self) -> bool:
        """取り込めることがあるか(予定に変化がある、または追加銘柄の登録を選んだ)。"""
        return self.plan is not None and (not self.plan.empty or (bool(self.unknown) and self.register_var.get()))

    def _accept(self) -> None:
        if self._acceptable():
            self.result = self.plan
            self.group = self.group_var.get().strip()
            self.destroy()

    @property
    def register(self) -> bool:
        return bool(self.unknown) and self.register_var.get()
