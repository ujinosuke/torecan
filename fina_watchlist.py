"""株価チャートのウォッチリスト。銘柄をグループに分けて登録し、チャートを見て回る。

左側にグループと銘柄の一覧、右側にチャート(gui_chart.py の ChartFrame)を表示する。
グループはいくつでも作れ、1 つのグループに複数の銘柄を登録できる
(同じ銘柄を複数のグループに登録してもよい)。

グループは銘柄比較(fina_compare.py)と共有する。どちらで変えても、もう片方に出る
(同時に開いているときは、ウィンドウに戻ってきたときに読み直す)。
グループの仕様は groups-spec.md。

一覧の先頭の 2 つは固定のグループ(watchlist.json には保存しない。名前変更・削除・銘柄の追加・削除・並べ替えはできない。
銘柄比較にも同じ名前で出る)。
    保有一覧    資産管理(asset.json)で今保有している日本株・米国株・投資信託が、評価額の大きい順に自動で入る
                (銘柄は資産管理で取引を入れると変わる)。資産管理で保有が変わったら、自動で作り直す
                (ウィンドウに戻ってきたとき・数秒ごとに asset.json の更新を確かめる)
    注目銘柄    ♥・▲・▼ の印を付けた銘柄が、♥ → ▲ → ▼ の順(それぞれコードの順)に自動で入る。印がなくても出す
ふつうのグループは 1 つ 102 銘柄まで(core_watchlist.MAX_CODES)。

登録した内容は、ルートディレクトリの watchlist.json に保存し、次回の起動時に自動で読み込む。
チャートの表示と図形は、どのプログラムから開いても同じになるよう、銘柄ごとに charts フォルダに保存する
(gui_chart.py。前の版で watchlist.json に入っていた図形は、起動時に charts へ引き継ぐ)。
登録内容は変えたときにすぐ保存する(毎回 watchlist.json を読み直してから変える。core_watchlist.py)。
選んでいるグループと銘柄は、銘柄を選んだとき・ウィンドウを閉じるときに保存する。

株価は取得しない。stock_database フォルダの保存済みデータだけを使うので、
先に core_gather.py で株価を取得しておくこと。

米国株・米国指数(S&P 500・Nasdaq-100 の構成銘柄と主な指数。core_markets.py)も、東証の銘柄と同じように
検索して登録できる(同じグループに混ぜてよい)。一覧のコードはティッカー(AAPL・^GSPC)で出し、
終値は米国株はドル($345.87)、指数はポイントで出す。

使い方:
    python fina_watchlist.py         # 前回の状態で起動
    python fina_watchlist.py 7203    # 指定した銘柄を選んだ状態で起動(登録していなければチャートだけ)
    python fina_watchlist.py U_AAPL  # 米国株・米国指数は U_ + ティッカー(^GSPC・AAPL の形でもよい)

操作:
    グループ        上の欄で選ぶ。「新規」ボタンでグループを作る。名前変更・削除・並べ替えは
                    「グループ編集」→「編集…」の画面で行う(固定のグループは編集できない)。
                    銘柄と印のまとめての編集も、その画面(gui_groupedit.py)で行う
    銘柄の登録      「銘柄の追加」欄に銘柄コードまたは銘柄名の一部を入力すると、候補が出る。
                    上下キーで選んで Enter、または候補をダブルクリックで、選択中のグループに登録する。
                    空白で区切ると、すべての語を含む銘柄に絞り込む。
                    全角・半角、大文字・小文字、ひらがな・カタカナは区別しない
    チャートの表示  一覧の銘柄をクリック、または上下キーで選ぶ。
                    チャートの操作は gui_chart.py と同じ
    並べ替え        銘柄を選んで「↑」「↓」ボタン
    銘柄の削除      銘柄を選んで「削除」ボタン、または Delete キー(図形は残る)
    右クリック      銘柄のメニュー(上へ・下へ・グループから削除・グループに追加・コードをコピー。gui_menu.py)
    表示の切り替え  左上の「個別」「一覧」「マルチタイム」(pico_26121904)。
                    個別        右にチャートを 1 銘柄ずつ出す(前からの表示)
                    一覧        選んだグループの銘柄のミニチャート(core_thumbnails.py)を、一覧と同じ順に
                                格子に並べる(gui_thumbgrid.py。スクリーニングのサムネイル一覧と同じ部品)。
                                ユーザー設定のサムネイル: 銘柄のチャートの足の種類・ボリンジャー・出来高の段と、
                                描いた図形をそのまま描く(charts/<コード>.json。図形を描き直すと作り直す)。
                                列数(1 - 3)はホームの設定の「サムネイルの列数」で決める(スクリーニングと共通。
                                settings.json の thumbnail_columns)
                    マルチタイム  1 銘柄の日足・週足・月足を横に 3 枚並べた 1 枚の絵を、1 行に 1 銘柄ずつ並べる。
                                チャートの設定・図形はどの足にも同じものを描く
                    画像か「チャートへ」で、その銘柄を選んで個別の表示に切り替える
    グループ編集    「グループ編集」ボタンのメニュー。「編集…」でグループ編集の画面(gui_groupedit.py)を開く。
                    エクスポート・インポートは core_watchlist_io.py。
                    エクスポート  選択中のグループ、または全グループを CSV(グループ,コード,銘柄名,ハート,上げ,下げ。
                                  UTF-8 BOM 付きで Excel で開ける)に書き出す。固定のグループは書き出さない
                    インポート    エクスポートした CSV か、コードだけのテキスト・CSV(7203・AAPL・USDJPY などの混在可)を
                                  取り込む。グループの列がない行は、確認の画面で選んだグループに入れる。
                                  取り込む前に、追加されるグループと銘柄数・取り込めない行を確認に出す。
                                  見つからない米国のティッカー(ANT など)は、確認の画面でチェックを入れると Yahoo で調べ、
                                  あれば米国の追加銘柄(listed_stocks/user_symbols.csv)に登録して株価を取ってから取り込む
    印              グループの表示とグループ編集の画面で、♥ お気に入り / ▲ 上がる見立て / ▼ 下がる見立て を
                    付け外しする(いいね は出さない。スクリーニングなどで使う予定)。印を付けた銘柄は「注目銘柄」に入る。
                    上げと下げはどちらか 1 つ(もう一度押すと外れる)。印は銘柄ごとに watchlist.json の
                    marks に保存し、次の起動でも残る(同じ銘柄なら、どのグループでも同じ印)
"""

import os
import sys
import tkinter as tk
from dataclasses import replace
from tkinter import messagebox, simpledialog, ttk

from gui_theme import apply_theme
from core_chartstore import migrate_drawings
from gui_chart import DISPLAY_KEYS, ChartFrame
from core_settings import app_title, current_settings, load_settings, update_settings
from core_thumbnails import ASPECT, MULTI_TIMEFRAMES, USER_MULTI, USER_SINGLE, current_style
from core_asset_value import asset_mtime, load_holdings
from core_gather import price_path_for, load_saved, resolve_code
from core_markets import display_code, format_change, format_price, is_fx, is_rate
from core_stocks import load_listed, stock_index
from core_watchlist import (
    FEATURED_LIST, FIXED_GROUPS, HOLDINGS_LIST, WATCHLIST_PATH, add_codes_counted, create_group,
    featured_codes, limit_message, load_groups, load_marks, move_code, name_error, parse_groups,
    parse_marks, read_watchlist, remove_codes, set_marks, watchlist_mtime, write_selected,
)
from gui_groupedit import open_group_editor
from gui_groupio import export_groups, group_edit_button, import_groups
from gui_menu import SHOWING, MenuAction, bind_tree, popup_stock_menu
from gui_thumbgrid import ThumbItem, ThumbnailGrid, toggled
from gui_widgets import StockSearchBox

LIST_WIDTH = 400      # 一覧の最初の幅(ピクセル)
MODES = ("個別", "一覧", "マルチタイム")  # 右側の表示(チャート 1 銘柄 / サムネイル / 日足・週足・月足のサムネイル)
# サムネイルの表示 -> core_thumbnails のユーザー設定のサムネイルの表示(pico_26121904)
GRID_MODES = {"一覧": USER_SINGLE, "マルチタイム": USER_MULTI}
GRID_MARKS = ("heart", "up", "down")  # グループの表示で出す印(いいね は出さない)
HOLDINGS_CHECK_MS = 5000  # 保有一覧のために asset.json の更新を確かめる間隔(ミリ秒)
# 固定のグループを変えようとしたときの案内({} は「追加」「削除」など)
FIXED_NOTES = {
    HOLDINGS_LIST: "保有一覧の銘柄は、資産管理の保有から自動で作られます({}は資産管理で行います)。",
    FEATURED_LIST: "注目銘柄は、♥・▲・▼ の印を付けた銘柄から自動で作られます({}はできません。印を付け外ししてください)。",
}

# 一覧の列(列の名前 -> (見出し、幅、文字の寄せ方))
LIST_COLUMNS = {
    "code": ("コード", 54, "center"),
    "name": ("銘柄名", 170, "w"),
    "close": ("終値", 74, "e"),
    "change": ("前日比", 62, "e"),
}


def migrate_chart_state(chart: dict) -> None:
    """前の版の watchlist.json の chart(表示の設定と全銘柄の図形)を引き継ぐ。

    図形は銘柄ごとのファイル(charts/)に書き出す(ファイルがまだない銘柄だけ)。
    表示の設定と描く色は、ToreCan の設定にまだなければ、チャートの既定・描く色にする。
    何度呼んでも同じ結果になる(次に保存した watchlist.json からは chart がなくなる)。
    """
    try:
        migrate_drawings(chart.get("drawings"))
        settings = load_settings()
        changes = {}
        if not settings.chart_defaults:
            changes["chart_defaults"] = {k: chart[k] for k in DISPLAY_KEYS if k in chart}
        if not settings.draw_color and isinstance(chart.get("color"), str):
            changes["draw_color"] = chart["color"]
        if changes:
            update_settings(**changes)
    except OSError:
        pass  # 引き継げなくても、ウォッチリストは使える(次の起動でもう一度試す)


class WatchlistFrame(ttk.Frame):
    """グループと銘柄の一覧(左)と、チャート(右)をまとめた部品。"""

    def __init__(self, master, data: dict):
        super().__init__(master)
        # 東証と米国(米国株・米国指数)と金利(国債の利回り)と FX・コモディティ・暗号通貨。どれも登録でき、グループに混ぜてよい
        self.listed = load_listed(us=True, rates=True, fx=True, commodities=True, crypto=True)
        # 保有一覧(固定のグループ)の銘柄。資産管理の保有から作る(評価額の大きい順)
        self.asset_mtime = asset_mtime()
        holdings = load_holdings()
        self.holding_codes: list[str] = list(holdings)
        self.holding_names = {code: info.name for code, info in holdings.items()}  # 銘柄一覧にない投資信託などの名前
        # 銘柄の印(コード -> {heart / up / down})。watchlist.json の marks に保存する。
        # サムネイルの格子と同じ辞書を使うので、入れ替えずに中身を変える
        self.marks: dict[str, set[str]] = parse_marks(data.get("marks"))
        self.groups = self._with_fixed(parse_groups(data.get("groups")))
        self.group_index = len(FIXED_GROUPS)  # 前回の選択がなければ、固定のグループの次(保存しているグループの先頭)
        self.quotes: dict[str, tuple[str, str]] = {}  # コード -> (終値、前日比) の表示
        self.thumb_style = current_style()  # サムネイルの描き方(全体設定の色など。起動時に 1 回決める)
        # 他のプログラム(銘柄比較・fina_asset.py など)が変えたかを見るための、読んだときの更新時刻
        self.saved_mtime = watchlist_mtime()

        panes = ttk.PanedWindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left = ttk.Frame(panes, width=LIST_WIDTH)
        left.pack_propagate(False)
        self._build_group_bar(left)
        self._build_mode_bar(left)
        self._build_list(left)
        self._build_search(left)
        if isinstance(data.get("chart"), dict):
            migrate_chart_state(data["chart"])
        # 右側は、チャート(個別)とサムネイルの格子(グループ)を入れ替えて出す
        right = ttk.Frame(panes)
        self.chart = ChartFrame(right)
        self.chart.pack(fill="both", expand=True)
        self.grid_view = ThumbnailGrid(right, on_open=self._open_chart_of, on_toggle=self._toggle_mark,
                                       on_menu=self._on_grid_menu, columns=current_settings().thumbnail_columns,
                                       marks=GRID_MARKS, chart_button=True)
        panes.add(left, weight=0)
        panes.add(right, weight=1)

        # 前回の状態に戻す(チャートの表示と図形は、銘柄を選んだときに charts/ から読まれる)
        selected = data.get("selected") if isinstance(data.get("selected"), dict) else {}
        names = [group["name"] for group in self.groups]
        if selected.get("group") in names:
            self.group_index = names.index(selected["group"])
        self._refresh_groups()
        self._refresh_stocks(select=selected.get("code"))
        # 他のプログラムでグループや銘柄を変えたら、戻ってきたときに読み直す
        master.winfo_toplevel().bind("<FocusIn>", lambda e: self._reload_if_changed(), add="+")
        # 資産管理で保有が変わったら、保有一覧を作り直す(開いたままでも、数秒ごとに確かめる)
        self.after(HOLDINGS_CHECK_MS, self._watch_holdings)

    @property
    def group(self) -> dict:
        """選択中のグループ。"""
        return self.groups[self.group_index]

    @property
    def is_holdings(self) -> bool:
        """保有一覧(固定のグループ)を選んでいるか。"""
        return self.group["name"] == HOLDINGS_LIST

    @property
    def is_fixed(self) -> bool:
        """固定のグループ(保有一覧・注目銘柄)を選んでいるか。"""
        return self.group["name"] in FIXED_GROUPS

    def _fixed_note(self, action: str) -> str:
        return FIXED_NOTES[self.group["name"]].format(action)

    def _with_fixed(self, groups: list[dict]) -> list[dict]:
        """保存しているグループの前に、固定のグループ(保有一覧・注目銘柄)を足す。"""
        return [{"name": HOLDINGS_LIST, "codes": list(self.holding_codes)},
                {"name": FEATURED_LIST, "codes": featured_codes(self.marks)}, *groups]

    # ---- 画面の組み立て ----

    def _build_group_bar(self, parent):
        bar = ttk.Frame(parent)
        bar.pack(side="top", fill="x", padx=4, pady=(4, 0))
        ttk.Label(bar, text="グループ").pack(side="left")
        self.group_box = ttk.Combobox(bar, state="readonly", width=14)
        self.group_box.pack(side="left", fill="x", expand=True, padx=(4, 4))
        self.group_box.bind("<<ComboboxSelected>>", lambda e: self._on_group_selected())
        self.edit_buttons = []  # 固定のグループでは使えないボタン(↑・↓・銘柄の削除)
        # グループの名前変更・削除・並べ替えは「グループ編集」の画面で行う(ここは新規だけ)
        ttk.Button(bar, text="新規", width=5, command=self.new_group).pack(side="left", padx=(0, 2))
        # グループ編集の画面と、グループの書き出し・取り込み(CSV。gui_groupio.py)。新規の右隣
        group_edit_button(bar, on_edit=self.open_editor, on_export=self.export_groups,
                          on_import=self.import_groups).pack(side="left")

    def _build_mode_bar(self, parent):
        """右側の表示(個別・グループ)。グループの表示の列数は、ホームの設定(サムネイルの列数)で決める。"""
        bar = ttk.Frame(parent)
        bar.pack(side="top", fill="x", padx=4, pady=(6, 0))
        ttk.Label(bar, text="表示").pack(side="left", padx=(0, 6))
        self.mode_var = tk.StringVar(value=MODES[0])
        for mode in MODES:
            ttk.Radiobutton(bar, text=mode, value=mode, variable=self.mode_var, command=self._show_mode).pack(
                side="left", padx=(0, 8))

    def _build_search(self, parent):
        self.search = StockSearchBox(
            parent, stock_index(self.listed),
            on_pick=lambda stock: self.add_stock(stock.code),
            on_message=self.status_var.set,
            label="銘柄の追加", button="追加",
        )
        # 銘柄の一覧(_build_list で先に配置済み)より上に置く
        self.search.pack(side="top", fill="x", padx=(4, 0), pady=(6, 0), before=self.list_frame)

    def _build_list(self, parent):
        self.status_var = tk.StringVar()
        ttk.Label(parent, textvariable=self.status_var, wraplength=LIST_WIDTH - 12, justify="left").pack(
            side="bottom", fill="x", padx=6, pady=4,
        )
        bar = ttk.Frame(parent)
        bar.pack(side="bottom", fill="x", padx=4, pady=(4, 0))
        up = ttk.Button(bar, text="↑", width=3, command=lambda: self.move_stock(-1))
        up.pack(side="left")
        down = ttk.Button(bar, text="↓", width=3, command=lambda: self.move_stock(1))
        down.pack(side="left", padx=(2, 0))
        remove = ttk.Button(bar, text="削除", width=5, command=self.remove_stock)
        remove.pack(side="right")
        self.edit_buttons += [up, down, remove]

        self.list_frame = frame = ttk.Frame(parent)
        frame.pack(side="top", fill="both", expand=True, padx=(4, 0), pady=(6, 0))
        self.tree = ttk.Treeview(frame, columns=list(LIST_COLUMNS), show="headings", selectmode="browse")
        for column, (heading, width, anchor) in LIST_COLUMNS.items():
            self.tree.heading(column, text=heading)
            self.tree.column(column, width=width, anchor=anchor, stretch=column == "name")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._on_select())
        self.tree.bind("<Delete>", lambda e: self.remove_stock())
        bind_tree(self.tree, self._on_right_click)

    def _on_right_click(self, event, code: str):
        """銘柄の右クリックのメニュー。チャートは右に出しているので「チャートを開く」はグレー。"""
        codes = self.group["codes"]
        i = codes.index(code) if code in codes else -1
        editable = not self.is_fixed  # 固定のグループは並べ替え・削除ができない
        popup_stock_menu(self.tree, event, codes=[code], app_name="fina_watchlist", chart_note=SHOWING, actions=[
            MenuAction("上へ", lambda: self.move_stock(-1), enabled=editable and i > 0),
            MenuAction("下へ", lambda: self.move_stock(1), enabled=editable and 0 <= i < len(codes) - 1),
            MenuAction("グループから削除", self.remove_stock, enabled=editable),
        ], on_message=self.status_var.set)

    # ---- 保存 ----

    def save(self) -> bool:
        """選んでいるグループと銘柄を watchlist.json に保存する。保存できたら True。

        グループと銘柄は、変えたときに保存済み(_apply)。
        チャートの表示と図形は、ChartFrame が銘柄ごとに charts/ へ保存する。
        """
        selected = self.tree.selection()
        try:
            write_selected(self.group["name"], selected[0] if selected else None)
        except (OSError, ValueError) as e:
            messagebox.showerror("fina_watchlist", f"{WATCHLIST_PATH.name} に保存できません。\n{e}", parent=self)
            return False
        self.saved_mtime = watchlist_mtime()
        return True

    def _apply(self, edit, *args, group: str | None = None, select: str | None = None) -> bool:
        """グループや銘柄を core_watchlist の関数 edit で変えて保存し、表示し直す。できたら True。

        edit はファイルを読み直してから変えるので、他のプログラムでの変更は消えない。
        group: 変えたあとに選ぶグループ(なければ今のグループ)。select: 選ぶ銘柄。
        """
        try:
            result = edit(*args)
            groups = result if isinstance(result, list) else load_groups()  # add_codes は足した数を返す
        except (OSError, ValueError) as e:
            messagebox.showerror("fina_watchlist", f"{WATCHLIST_PATH.name} に保存できません。\n{e}", parent=self)
            return False
        self.saved_mtime = watchlist_mtime()
        self._set_groups(self._with_fixed(groups), group or self.group["name"], select)
        return True

    def _set_groups(self, groups: list[dict], name: str, select: str | None) -> None:
        """グループの一覧を入れ替え、name のグループ(なければ同じ位置のグループ)と select の銘柄を選ぶ。"""
        index = self.group_index
        self.groups = groups
        names = [g["name"] for g in groups]
        self.group_index = names.index(name) if name in names else min(index, len(groups) - 1)
        self._refresh_groups()
        self._refresh_stocks(select=select)

    def _reload_if_changed(self) -> None:
        """他のプログラムが watchlist.json を変えていたら、読み直して表示し直す。保有一覧も確かめる。"""
        self._reload_holdings_if_changed()
        mtime = watchlist_mtime()
        if mtime == self.saved_mtime:
            return
        try:
            saved = load_groups()
        except (OSError, ValueError):
            return  # 読めないときは、今の表示のまま(次に戻ってきたときにもう一度試す)
        self.saved_mtime = mtime
        marks = load_marks()
        marks_changed = marks != self.marks
        if marks_changed:  # 印も読み直す(同じ辞書の中身を入れ替える。格子と共有しているので)
            self.marks.clear()
            self.marks.update(marks)
        groups = self._with_fixed(saved)  # 注目銘柄は読み直した印から作る
        if groups == self.groups:
            if marks_changed and self.mode_var.get() in GRID_MODES:
                self._refresh_grid()
            return
        selected = self.tree.selection()
        self._set_groups(groups, self.group["name"], selected[0] if selected else None)

    def _watch_holdings(self) -> None:
        """数秒ごとに、資産管理で保有が変わったかを確かめる。"""
        self._reload_holdings_if_changed()
        self.after(HOLDINGS_CHECK_MS, self._watch_holdings)

    def _reload_holdings_if_changed(self) -> None:
        """asset.json が変わっていたら、保有一覧の銘柄を作り直す(資産管理で取引を入れたとき)。"""
        mtime = asset_mtime()
        if mtime == self.asset_mtime:
            return
        self.asset_mtime = mtime
        holdings = load_holdings()
        self.holding_names = {code: info.name for code, info in holdings.items()}
        codes = list(holdings)
        if codes == self.holding_codes:
            return
        self.holding_codes = codes
        self.groups[0]["codes"] = list(codes)
        if self.is_holdings:
            selected = self.tree.selection()
            self._refresh_stocks(select=selected[0] if selected else None)

    # ---- グループ ----

    def open_editor(self) -> None:
        """グループ編集の画面(gui_groupedit.py)を開く。変えたら、その場で読み直して表示し直す。"""
        open_group_editor(self, self.listed, holdings=lambda: self.holding_codes, names=self._stock_name,
                          on_change=self._reload_if_changed, select=self.group["name"])

    def _refresh_groups(self):
        self.group_box.configure(values=[group["name"] for group in self.groups])
        self.group_box.current(self.group_index)
        for button in self.edit_buttons:  # 固定のグループは並べ替え・銘柄の削除ができない
            button.state(["disabled"] if self.is_fixed else ["!disabled"])

    def _on_group_selected(self):
        self.group_index = self.group_box.current()
        self.group_box.selection_clear()
        self._refresh_stocks()
        self.save()

    def _ask_group_name(self, title: str, initial: str = "") -> str | None:
        """グループの名前を尋ねる。取り消しや、使えない名前のときは None。"""
        name = simpledialog.askstring(title, "グループの名前", initialvalue=initial, parent=self)
        name = (name or "").strip()
        if not name or name == initial:
            return None
        error = name_error(name, self.groups)
        if error:
            messagebox.showerror("fina_watchlist", error, parent=self)
            return None
        return name

    def new_group(self) -> None:
        """グループを作り、そのグループを選ぶ。"""
        name = self._ask_group_name("グループの新規作成")
        if name is not None and self._apply(create_group, name, group=name):
            self.save()

    # ---- 銘柄の登録 ----

    def show_code(self, code: str) -> None:
        """銘柄を選ぶ。登録済みのグループ(選択中のグループを優先)を探し、どこにもなければチャートだけ出す。"""
        order = [self.group_index, *(i for i in range(len(self.groups)) if i != self.group_index)]
        for i in order:
            if code in self.groups[i]["codes"]:
                self.group_index = i
                self._refresh_groups()
                self._refresh_stocks(select=code)
                return
        if price_path_for(code).exists():
            self.chart.set_code(code)
            self.status_var.set(f"{display_code(code)} はウォッチリストに登録されていません(チャートだけ表示しています)。")

    def add_stock(self, code: str) -> None:
        """銘柄を選択中のグループに登録して選ぶ。登録済みなら選ぶだけ。"""
        if self.is_fixed and code not in self.group["codes"]:
            self.status_var.set(self._fixed_note("追加"))
            return
        added = code not in self.group["codes"]
        counted: list[tuple[int, int]] = []
        if added and not self._apply(lambda: counted.append(add_codes_counted(self.group["name"], [code])),
                                     select=code):
            return
        if counted and counted[0][1]:  # 上限(102 銘柄)で足せなかった
            self.status_var.set(limit_message(self.group["name"], counted[0][1]))
            return
        self._refresh_stocks(select=code)
        if not added:
            self.status_var.set(f"{display_code(code)} {self._stock_name(code)} は、このグループに登録済みです。")
        self.save()

    def remove_stock(self) -> None:
        """選択中の銘柄を、選択中のグループから外す。次の銘柄(なければ前の銘柄)を選ぶ。"""
        if self.is_fixed:
            self.status_var.set(self._fixed_note("削除"))
            return
        selected = self.tree.selection()
        if not selected:
            return
        codes = self.group["codes"]
        i = codes.index(selected[0])
        rest = [c for c in codes if c != selected[0]]
        neighbor = rest[min(i, len(rest) - 1)] if rest else None
        if self._apply(remove_codes, self.group["name"], [selected[0]], select=neighbor):
            self.save()

    def move_stock(self, step: int) -> None:
        """選択中の銘柄を、一覧の中で上(step=-1)または下(step=1)に動かす。"""
        if self.is_fixed:
            self.status_var.set(self._fixed_note("並べ替え"))
            return
        selected = self.tree.selection()
        if not selected:
            return
        codes = self.group["codes"]
        if not 0 <= codes.index(selected[0]) + step < len(codes):
            return
        if self._apply(move_code, self.group["name"], selected[0], step, select=selected[0]):
            self.save()

    # ---- 入出力(CSV) ----

    def export_groups(self, all_groups: bool) -> None:
        """選択中のグループ(all_groups なら固定のグループを除く全グループ)を CSV に書き出す。"""
        if not all_groups and self.is_fixed:
            self.status_var.set(f"{self.group['name']}は自動で作られる固定のグループなので、エクスポートしません。")
            return
        groups = [g for g in self.groups if g["name"] not in FIXED_GROUPS] if all_groups else [self.group]
        message = export_groups(self, "fina_watchlist", groups, self.marks, self._stock_name, all_groups)
        if message:
            self.status_var.set(message)

    def import_groups(self) -> None:
        """CSV・テキストのコードを、ウォッチリストに取り込む(取り込む前に確認を出す。gui_groupio.py)。"""
        saved = [g for g in self.groups if g["name"] not in FIXED_GROUPS]
        default = self.group["name"] if not self.is_fixed else saved[0]["name"]
        result = import_groups(self, "fina_watchlist", self.listed, saved, self.marks, default, self.status_var.set)
        if result is None:
            return
        if result.listed is not None:  # 米国の追加銘柄を登録したので、一覧・検索の候補を読み直す
            self.listed = result.listed
            self.search.index = stock_index(self.listed)
        self.saved_mtime = watchlist_mtime()
        marks = load_marks()
        self.marks.clear()  # 格子と共有している辞書なので、中身を入れ替える
        self.marks.update(marks)
        # 一覧・マルチタイムの表示なら、_set_groups の中で格子も並べ直す(個別の表示では並べない)
        self._set_groups(self._with_fixed(result.groups), result.target or self.group["name"], None)
        self.save()
        self.status_var.set(result.message())

    # ---- 銘柄の一覧 ----

    def _stock_name(self, code: str) -> str:
        """銘柄名。銘柄一覧にない銘柄は、資産管理の商品名(投資信託など)か空文字(上場廃止など)。"""
        name = self.listed["銘柄名"].get(code, "")
        return name if isinstance(name, str) and name else self.holding_names.get(code, "")

    def _quote(self, code: str) -> tuple[str, str]:
        """保存済みの株価から、最新の終値と前日比の表示を作る。"""
        if code not in self.quotes:
            try:
                daily = load_saved(price_path_for(code))
                close = daily["Close"].dropna() if daily is not None else []
            except (OSError, ValueError, KeyError):  # 壊れたファイルは、データなしとして扱う
                close = []
            if len(close) == 0:
                self.quotes[code] = ("データなし", "")
            else:
                # 東証は円、米国株はドル($)、指数はポイント、金利は %(core_markets.format_price)。
                # 前日比は株価は騰落率、金利は変化幅(bp)
                change = format_change(code, close.iloc[-1], close.iloc[-2]) if len(close) > 1 else ""
                self.quotes[code] = (format_price(code, close.iloc[-1]), change)
        return self.quotes[code]

    def _refresh_stocks(self, select: str | None = None):
        """選択中のグループの銘柄で一覧を作り直す。select の銘柄(なければ先頭の銘柄)を選ぶ。"""
        self.tree.delete(*self.tree.get_children())
        codes = self.group["codes"]
        for code in codes:
            self.tree.insert("", "end", iid=code, values=(display_code(code), self._stock_name(code), *self._quote(code)))
        if codes:
            self.status_var.set("")
        elif self.is_holdings:
            self.status_var.set("保有している銘柄がありません。資産管理で取引を登録すると、ここに出ます。")
        elif self.is_fixed:
            self.status_var.set("印を付けた銘柄がありません。一覧・マルチタイムの表示かグループ編集で ♥・▲・▼ を付けると、"
                                "ここに出ます。")
        else:
            self.status_var.set("「銘柄の追加」欄に銘柄コードまたは銘柄名を入力して、銘柄を登録してください。")
        if self.mode_var.get() in GRID_MODES:
            self._refresh_grid()
        if codes:
            code = select if select in codes else codes[0]
            self.tree.selection_set(code)
            self.tree.see(code)

    def _on_select(self):
        selected = self.tree.selection()
        if not selected:
            return
        code = selected[0]
        if not price_path_for(code).exists():
            # チャートを表示できないので、前の銘柄のままにして理由を出す
            self.status_var.set(
                f"{display_code(code)} {self._stock_name(code)} の株価データがありません。\n"
                f"先に python core_gather.py {code} を実行してください。",
            )
        elif code != self.chart.code:
            self.chart.set_code(code)
        self.grid_view.select(code, see=self.mode_var.get() in GRID_MODES)
        self.save()

    # ---- グループの表示(サムネイル) ----

    def _grid_style(self):
        """今のサムネイルの表示の描き方(ユーザー設定のサムネイル。チャートの足の種類・表示・図形を描く)。"""
        return replace(self.thumb_style, user_mode=GRID_MODES[self.mode_var.get()])

    def _show_mode(self) -> None:
        """右側を、チャート(個別)とサムネイルの格子(一覧・マルチタイム)で入れ替える。

        マルチタイムは、1 銘柄の日足・週足・月足を横に並べた 1 枚の絵を、1 行に 1 銘柄ずつ並べる(列数は設定によらない)。
        """
        mode = self.mode_var.get()
        if mode in GRID_MODES:
            if GRID_MODES[mode] == USER_MULTI:
                self.grid_view.set_columns(1, ASPECT / len(MULTI_TIMEFRAMES))
            else:
                self.grid_view.set_columns(current_settings().thumbnail_columns, ASPECT)
            self.chart.pack_forget()
            self.grid_view.pack(fill="both", expand=True)
            self._refresh_grid()
        else:
            self.grid_view.cancel_generation()
            self.grid_view.pack_forget()
            self.chart.pack(fill="both", expand=True)

    def _refresh_grid(self) -> None:
        """選択中のグループの銘柄を、一覧と同じ順に格子に並べ、まだない画像を作り始める。"""
        codes = self.group["codes"]
        style = self._grid_style()
        # 作ってある画像が今の表示・チャートの状態(図形など)と違う銘柄は、並べる前に外して作り直す
        missing = self.grid_view.missing(codes, style)
        items = []
        for code in codes:
            close, change = self._quote(code)
            label = "利回り" if is_rate(code) else "レート" if is_fx(code) else "終値"  # 金利は利回り(%)と変化幅(bp)
            title = f"{self._stock_name(code)}({display_code(code)})".lstrip()
            if close == "データなし":
                items.append(ThumbItem(code, title, "株価データがありません"))
            else:  # 前日比は値段の右に大きな太字で(gui_thumbgrid)
                items.append(ThumbItem(code, title, price=f"{label} {close}", change=change))
        self.grid_view.set_items(items, self.marks, "このグループには銘柄がありません。")
        selected = self.tree.selection()
        self.grid_view.select(selected[0] if selected else None)
        if not missing:
            return

        def progress(done: int, total: int) -> None:
            self.status_var.set(f"サムネイルを作成中: {done} / {total} 銘柄")

        def finished() -> None:
            self.status_var.set("")

        # 合図の日がないので None(▼ の印を付けない。期間の終わりは最新のデータの日)
        self.grid_view.generate([(code, None) for code in missing], style, on_progress=progress,
                                on_done=finished)

    def _toggle_mark(self, code: str, mark: str) -> None:
        """印を付け外しして、watchlist.json に保存する(上げと下げはどちらか 1 つ)。"""
        try:
            marks = set_marks(code, toggled(self.marks.get(code, set()), mark))
        except (OSError, ValueError) as e:
            messagebox.showerror("fina_watchlist", f"{WATCHLIST_PATH.name} に保存できません。\n{e}", parent=self)
            return
        self.saved_mtime = watchlist_mtime()
        self.marks.clear()
        self.marks.update(marks)
        featured = featured_codes(self.marks)
        self.groups[1]["codes"] = featured  # 注目銘柄(固定のグループ)を作り直す
        if self.group["name"] == FEATURED_LIST:  # 注目銘柄を見ているときは、出し入れ・並びが変わる
            selected = self.tree.selection()
            self._refresh_stocks(select=selected[0] if selected else None)
        else:
            self.grid_view.update_marks(code)

    def _open_chart_of(self, code: str) -> None:
        """サムネイルの画像・「チャートへ」で、その銘柄を選んで個別の表示(右にチャート)に切り替える。"""
        if code in self.group["codes"]:
            self.tree.selection_set(code)
            self.tree.see(code)
        self.mode_var.set(MODES[0])
        self._show_mode()

    def _on_grid_menu(self, event, code: str) -> None:
        """サムネイルの右クリック。一覧と同じ共通のメニュー(チャートを開く・グループに追加・コードをコピー)。"""
        if code in self.group["codes"]:
            self.tree.selection_set(code)
        popup_stock_menu(event.widget, event, codes=[code], app_name="fina_watchlist",
                         open_chart=lambda: self._open_chart_of(code), on_message=self.status_var.set)


def main() -> int:
    root = tk.Tk()
    apply_theme(root)  # ToreCan の色・フォント(gui_theme.py)
    root.title(app_title("watchlist"))
    root.geometry("1600x880")
    try:
        data = read_watchlist()
    except OSError as e:
        messagebox.showerror("fina_watchlist", f"{WATCHLIST_PATH.name} を読み込めません。\n{e}", parent=root)
        return 1
    except ValueError as e:
        # 壊れたファイルを上書きして失わないよう、名前を変えて残しておく
        backup = WATCHLIST_PATH.with_name(WATCHLIST_PATH.name + ".bak")
        os.replace(WATCHLIST_PATH, backup)
        messagebox.showwarning(
            "fina_watchlist",
            f"{WATCHLIST_PATH.name} が壊れているため、読み込めません。\n{e}\n\n"
            f"壊れたファイルを {backup.name} に残し、空のウォッチリストで起動します。",
            parent=root,
        )
        data = {}
    try:
        frame = WatchlistFrame(root, data)
    except FileNotFoundError as e:
        messagebox.showerror("fina_watchlist", str(e), parent=root)
        return 1
    frame.pack(fill="both", expand=True)
    if len(sys.argv) > 1:  # 引数の銘柄を選んだ状態で起動する(python fina_watchlist.py 7203)
        frame.show_code(resolve_code(sys.argv[1]))  # 7203・U_AAPL・^GSPC・AAPL などの形

    def on_close():
        # 最後に描いた図形や表示の設定を保存する。保存できなければ、閉じるかどうかを尋ねる
        if frame.save() or messagebox.askyesno("fina_watchlist", "保存せずに終了しますか?", parent=root):
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
