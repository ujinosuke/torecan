"""グループ編集の画面(ウォッチリスト・銘柄比較で共通)。

ウォッチリスト(fina_watchlist.py)と銘柄比較(fina_compare.py)の「グループ編集」→「編集…」で開く。
左にグループの一覧、右に選んだグループの銘柄と印(♥・▲・▼)を出す。

    グループ    追加(新規)・名前変更・削除・場所の移動(↑↓)
    銘柄        追加(検索欄)・削除(ボタン・Delete キー)・場所の移動(↑↓。複数選んでもよい)
    印          ♥(お気に入り)・▲(上がる見立て)・▼(下がる見立て)の列をクリックで付け外し(▲と▼はどちらか 1 つ)。
                付いていない印は白抜き(♡・△・▽)、付いている印は塗りつぶし(♥・▲・▼)で出す

固定のグループ(保有一覧・注目銘柄)は一覧の先頭に出すが、銘柄の追加・削除・並べ替えはできない。
保有一覧は印も見るだけ。注目銘柄では印を付け外しでき、♥・▲・▼ を全部外した銘柄はすぐ注目銘柄から消える。
ふつうのグループは 1 つ MAX_CODES 銘柄まで。印は銘柄ごと(どのグループでも同じ)。
like の印は今は出さない(スクリーニングなどで使う予定)。

保存は core_watchlist.py の関数で、変えるたびに watchlist.json を読み直してから変えて保存する
(開いている他のプログラムの変更を消さない)。変えたら on_change を呼ぶ(呼び出し側が表示し直す)。
ほかのプログラムが watchlist.json を変えたら、この画面に戻ってきたときに読み直す。

使い方(他のプログラムから):
    dialog = open_group_editor(parent, listed, holdings=lambda: holding_codes, names=holding_names,
                               on_change=reload, select="半導体")
"""

import tkinter as tk
from collections.abc import Callable
from tkinter import messagebox, simpledialog, ttk

from core_markets import display_code
from core_stocks import stock_index
from core_watchlist import (
    FEATURED_LIST, FIXED_GROUPS, HOLDINGS_LIST, MAX_CODES, WATCHLIST_PATH, add_codes_counted, create_group,
    delete_group, featured_codes, load_groups, load_marks, move_codes, move_group, name_error, remove_codes,
    rename_group, set_marks, watchlist_mtime,
)
from gui_theme import PAD
from gui_thumbgrid import toggled
from gui_widgets import StockSearchBox

TITLE = "グループ編集"
EDIT_MARKS = ("heart", "up", "down")  # 編集できる印(like は出さない)
# 印の列に出す記号(付いていない、付いている)。付いていないときも白抜きで出し、押せる場所を分かるようにする
MARK_SYMBOLS = {"heart": ("♡", "♥"), "up": ("△", "▲"), "down": ("▽", "▼")}
FIXED_NOTES = {
    HOLDINGS_LIST: "保有一覧は、資産管理の保有から自動で作る固定のグループです(編集できません)。",
    FEATURED_LIST: "注目銘柄は、♥・▲・▼ の印を付けた銘柄を自動で集める固定のグループです(銘柄の追加・削除・"
                   "並べ替えはできません。印は付け外しでき、全部外すと注目銘柄から外れます)。",
}

_open_dialogs: dict[int, "GroupEditDialog"] = {}  # 呼び出し元のウィンドウ -> 開いている画面(1 つだけ開く)


def open_group_editor(parent, listed, holdings: Callable[[], list[str]], names: Callable[[str], str],
                      on_change: Callable[[], None], select: str | None = None) -> "GroupEditDialog":
    """グループ編集の画面を開く(開いていれば前に出す)。

    listed: 銘柄一覧(core_stocks.load_listed。検索欄に使う)。holdings: 保有一覧の銘柄を返す関数。
    names: コード -> 銘柄名。on_change: グループ・銘柄・印を変えたときに呼ぶ。select: 最初に選ぶグループ。
    """
    key = id(parent.winfo_toplevel())
    dialog = _open_dialogs.get(key)
    if dialog is not None and dialog.winfo_exists():
        dialog.lift()
        dialog.focus_force()
        if select:
            dialog.select_group(select)
        return dialog
    dialog = GroupEditDialog(parent, listed, holdings, names, on_change, select)
    _open_dialogs[key] = dialog
    return dialog


class GroupEditDialog(tk.Toplevel):
    """グループ編集の画面。"""

    def __init__(self, parent, listed, holdings: Callable[[], list[str]], names: Callable[[str], str],
                 on_change: Callable[[], None], select: str | None = None):
        super().__init__(parent)
        self.title(TITLE)
        self.transient(parent.winfo_toplevel())
        self.geometry("980x580")
        self.minsize(720, 420)
        self.holdings = holdings
        self.names = names
        self.on_change = on_change
        self.groups: list[dict] = []          # ふつうのグループ(watchlist.json)
        self.marks: dict[str, set[str]] = {}
        self.mtime = None
        self.current = select or ""           # 選んでいるグループの名前

        frame = ttk.Frame(self, padding=PAD)
        frame.pack(fill="both", expand=True)
        panes = ttk.PanedWindow(frame, orient="horizontal")
        panes.pack(side="top", fill="both", expand=True)
        panes.add(self._build_groups(panes), weight=0)
        panes.add(self._build_stocks(panes, listed), weight=1)
        bottom = ttk.Frame(frame)
        bottom.pack(side="bottom", fill="x", pady=(PAD, 0))
        ttk.Button(bottom, text="閉じる", command=self.destroy).pack(side="right")
        self.status_var = tk.StringVar()
        ttk.Label(bottom, textvariable=self.status_var, style="Muted.TLabel", wraplength=700,
                  justify="left").pack(side="left", fill="x", expand=True)

        self.bind("<FocusIn>", lambda e: self._reload_if_changed(), add="+")
        self.bind("<Escape>", lambda e: self.destroy())
        self.reload()

    # ---- 部品 ----

    def _build_groups(self, parent) -> ttk.Frame:
        box = ttk.LabelFrame(parent, text="グループ", padding=PAD // 2, width=260)
        self.group_tree = ttk.Treeview(box, columns=("name", "count"), show="headings", selectmode="browse",
                                       height=16)
        self.group_tree.heading("name", text="グループ")
        self.group_tree.heading("count", text="銘柄数")
        self.group_tree.column("name", width=170)
        self.group_tree.column("count", width=70, anchor="e")
        self.group_tree.tag_configure("fixed", foreground="#6B7280")
        self.group_tree.pack(side="top", fill="both", expand=True)
        self.group_tree.bind("<<TreeviewSelect>>", lambda e: self._on_group_selected())
        buttons = ttk.Frame(box)
        buttons.pack(side="top", fill="x", pady=(PAD // 2, 0))
        ttk.Button(buttons, text="新規", width=5, command=self.new_group).pack(side="left", padx=(0, 2))
        self.group_buttons = []  # 固定のグループでは使えないボタン
        for text, width, command in (("名前変更", 9, self.rename_group), ("削除", 5, self.delete_group),
                                     ("↑", 3, lambda: self.move_group(-1)), ("↓", 3, lambda: self.move_group(1))):
            button = ttk.Button(buttons, text=text, width=width, command=command)
            button.pack(side="left", padx=(0, 2))
            self.group_buttons.append(button)
        return box

    def _build_stocks(self, parent, listed) -> ttk.Frame:
        self.stock_box = ttk.LabelFrame(parent, text="銘柄", padding=PAD // 2)
        self.search = StockSearchBox(self.stock_box, stock_index(listed), on_pick=lambda stock: self.add_stock(stock.code),
                                     on_message=lambda text: self.status_var.set(text), label="銘柄の追加",
                                     button="追加")
        self.search.pack(side="top", fill="x")
        columns = ("code", "name", *EDIT_MARKS)
        body = ttk.Frame(self.stock_box)
        body.pack(side="top", fill="both", expand=True, pady=(PAD // 2, 0))
        self.stock_tree = ttk.Treeview(body, columns=columns, show="headings", selectmode="extended")
        self.stock_tree.heading("code", text="コード")
        self.stock_tree.heading("name", text="銘柄名")
        self.stock_tree.column("code", width=90)
        self.stock_tree.column("name", width=300)
        for mark in EDIT_MARKS:
            self.stock_tree.heading(mark, text=MARK_SYMBOLS[mark][1])
            self.stock_tree.column(mark, width=44, anchor="center", stretch=False)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.stock_tree.yview)
        self.stock_tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.stock_tree.pack(side="left", fill="both", expand=True)
        self.stock_tree.bind("<Button-1>", self._on_stock_click)
        self.stock_tree.bind("<Delete>", lambda e: self.remove_stocks())
        buttons = ttk.Frame(self.stock_box)
        buttons.pack(side="top", fill="x", pady=(PAD // 2, 0))
        self.stock_buttons = []
        for text, width, command in (("削除", 5, self.remove_stocks), ("↑", 3, lambda: self.move_stocks(-1)),
                                     ("↓", 3, lambda: self.move_stocks(1))):
            button = ttk.Button(buttons, text=text, width=width, command=command)
            button.pack(side="left", padx=(0, 2))
            self.stock_buttons.append(button)
        ttk.Label(buttons, text="♡・△・▽ をクリックで付け外し",
                  style="Muted.TLabel").pack(side="left", padx=(PAD, 0))
        return self.stock_box

    # ---- 読み直しと表示 ----

    @property
    def is_fixed(self) -> bool:
        return self.current in FIXED_GROUPS

    def codes_of(self, name: str) -> list[str]:
        """グループの銘柄(固定のグループは作り直す)。"""
        if name == HOLDINGS_LIST:
            return list(self.holdings())
        if name == FEATURED_LIST:
            return featured_codes(self.marks)
        return next((g["codes"] for g in self.groups if g["name"] == name), [])

    def reload(self) -> None:
        """watchlist.json を読み直して、表示し直す。"""
        try:
            self.groups = load_groups()
        except (OSError, ValueError) as e:
            messagebox.showerror(TITLE, f"{WATCHLIST_PATH.name} を読めません。\n{e}", parent=self)
            self.groups = []
        self.marks = load_marks()
        self.mtime = watchlist_mtime()
        names = [*FIXED_GROUPS, *(g["name"] for g in self.groups)]
        if self.current not in names:
            self.current = self.groups[0]["name"] if self.groups else HOLDINGS_LIST
        self._refresh_groups()

    def _reload_if_changed(self) -> None:
        if watchlist_mtime() != self.mtime:
            selected = self.stock_tree.selection()
            self.reload()
            self._select_stocks(selected)

    def _refresh_groups(self) -> None:
        tree = self.group_tree
        tree.delete(*tree.get_children())
        for name in FIXED_GROUPS:
            tree.insert("", "end", iid=name, values=(f"{name}(固定)", len(self.codes_of(name))), tags=("fixed",))
        for group in self.groups:
            tree.insert("", "end", iid=group["name"], values=(group["name"], f"{len(group['codes'])} / {MAX_CODES}"))
        tree.selection_set(self.current)
        tree.see(self.current)
        self._refresh_stocks()

    def _refresh_stocks(self) -> None:
        fixed = self.is_fixed
        codes = self.codes_of(self.current)
        tree = self.stock_tree
        tree.delete(*tree.get_children())
        for code in codes:
            on = self.marks.get(code, set())
            tree.insert("", "end", iid=code, values=(display_code(code), self.names(code),
                                                     *(MARK_SYMBOLS[m][m in on] for m in EDIT_MARKS)))
        limit = "" if fixed else f" / 上限 {MAX_CODES}"
        self.stock_box.configure(text=f"銘柄({self.current}  {len(codes)} 銘柄{limit})")
        state = "disabled" if fixed else "normal"
        for button in (*self.group_buttons, *self.stock_buttons):
            button.configure(state=state)
        self.search.entry.configure(state=state)
        self.status_var.set(FIXED_NOTES.get(self.current, ""))

    def _select_stocks(self, codes) -> None:
        shown = [c for c in codes if self.stock_tree.exists(c)]
        if shown:
            self.stock_tree.selection_set(shown)
            self.stock_tree.see(shown[0])

    def select_group(self, name: str) -> None:
        if self.group_tree.exists(name):
            self.current = name
            self._refresh_groups()

    def _on_group_selected(self) -> None:
        selected = self.group_tree.selection()
        if selected and selected[0] != self.current:
            self.current = selected[0]
            self._refresh_stocks()

    # ---- 変更 ----

    def _apply(self, edit, *args) -> bool:
        """core_watchlist の関数で変えて保存し、表示し直して呼び出し元に知らせる。できたら True。"""
        try:
            edit(*args)
        except ValueError as e:
            messagebox.showerror(TITLE, str(e), parent=self)
            return False
        except OSError as e:
            messagebox.showerror(TITLE, f"{WATCHLIST_PATH.name} に保存できません。\n{e}", parent=self)
            return False
        selected = self.stock_tree.selection()
        self.reload()
        self._select_stocks(selected)
        self.on_change()
        return True

    def _fixed_message(self) -> bool:
        """固定のグループを選んでいれば、編集できないことを知らせて True。"""
        if self.is_fixed:
            self.status_var.set(FIXED_NOTES[self.current])
            return True
        return False

    def _ask_name(self, title: str, initial: str = "") -> str | None:
        name = (simpledialog.askstring(title, "グループの名前", initialvalue=initial, parent=self) or "").strip()
        if not name or name == initial:
            return None
        error = name_error(name, self.groups)
        if error:
            messagebox.showerror(TITLE, error, parent=self)
            return None
        return name

    def new_group(self) -> None:
        name = self._ask_name("グループの新規作成")
        if name and self._apply(create_group, name):
            self.select_group(name)
            self.status_var.set(f"グループ「{name}」を作りました(一覧の最後に足しました)。")

    def rename_group(self) -> None:
        if self._fixed_message():
            return
        old = self.current
        name = self._ask_name("グループの名前変更", old)
        if name:
            self.current = name
            if not self._apply(rename_group, old, name):
                self.current = old

    def delete_group(self) -> None:
        if self._fixed_message():
            return
        name = self.current
        count = len(self.codes_of(name))
        message = f"グループ「{name}」を削除しますか?(ウォッチリストと銘柄比較の両方から消えます)"
        if count:
            message = f"グループ「{name}」と、登録されている {count} 銘柄を削除しますか?(ウォッチリストと銘柄比較の両方から消えます)"
        if not messagebox.askyesno(TITLE, message, parent=self):
            return
        names = [g["name"] for g in self.groups]
        index = names.index(name)
        rest = [n for n in names if n != name]
        self.current = rest[min(index, len(rest) - 1)] if rest else ""
        self._apply(delete_group, name)

    def move_group(self, step: int) -> None:
        if self._fixed_message():
            return
        self._apply(move_group, self.current, step)

    def add_stock(self, code: str) -> None:
        if self._fixed_message():
            return
        if code in self.codes_of(self.current):
            self._select_stocks([code])
            self.status_var.set(f"{display_code(code)} {self.names(code)} は、このグループに登録済みです。")
            return
        result: list[tuple[int, int]] = []
        if not self._apply(lambda: result.append(add_codes_counted(self.current, [code]))):
            return
        if result and result[0][1]:
            self.status_var.set(f"グループ「{self.current}」は {MAX_CODES} 銘柄までです(追加できません)。")
            return
        self._select_stocks([code])
        self.status_var.set(f"{display_code(code)} {self.names(code)} を追加しました。")

    def remove_stocks(self) -> None:
        if self._fixed_message():
            return
        selected = list(self.stock_tree.selection())
        if not selected:
            self.status_var.set("削除する銘柄を選んでください。")
            return
        self._apply(remove_codes, self.current, selected)
        self.status_var.set(f"{len(selected)} 銘柄をグループ「{self.current}」から外しました。")

    def move_stocks(self, step: int) -> None:
        if self._fixed_message():
            return
        selected = list(self.stock_tree.selection())
        if not selected:
            self.status_var.set("動かす銘柄を選んでください。")
            return
        if self._apply(move_codes, self.current, selected, step):
            self.stock_tree.see(selected[0] if step < 0 else selected[-1])

    def _on_stock_click(self, event) -> str | None:
        """印の列をクリックしたら、その銘柄の印を付け外しする。"""
        if self.stock_tree.identify_region(event.x, event.y) != "cell":
            return None
        column = self.stock_tree.identify_column(event.x)
        index = int(column[1:]) - 1
        columns = self.stock_tree["columns"]
        if not 0 <= index < len(columns) or columns[index] not in EDIT_MARKS:
            return None
        code = self.stock_tree.identify_row(event.y)
        if not code:
            return None
        if self.current != FEATURED_LIST and self._fixed_message():  # 注目銘柄は印だけ変えられる
            return "break"
        mark = columns[index]
        self._apply(set_marks, code, toggled(self.marks.get(code, set()), mark))
        return "break"
