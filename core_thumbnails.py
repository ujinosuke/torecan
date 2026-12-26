"""スクリーニングのヒット銘柄の、ミニチャート(サムネイル)の PNG を作ってキャッシュする(GUI を含まない部分)。

指示は pico_261206_thumbnail-implementation-note.md。fina_screening.py のサムネイル一覧が使う。
core_chartstore.py はチャートの「状態」(表示の設定と図形)の JSON を扱うモジュールで、画像は扱わないので、
役割を分けてこのモジュールに置く。

描き方:
    詳細チャート(gui_chart.py の ChartFrame)の既定の表示の縮小版。
        価格の段   日足ローソク足 + SMA 5/25/75/200(常に表示)。チャートの既定でボリンジャーバンドが
                   オンなら重ねる。凡例は付けない(小さい絵では形を隠すので)
        出来高の段 出来高 + 20 本移動平均(価格:出来高 = 4:1 の高さ。詳細チャートと同じ比率)
                   FX は出来高がないので、この段を出さない(価格の段だけ。core_markets.has_volume)
    期間は直近 PERIOD_BARS 本(全銘柄で同じ)。縦軸は銘柄ごとに自動(形だけを見るので、絶対価格は比べない)
    ユーザー設定のサムネイルで未来に図形があるときは、図形の右端が見えるところまで右へずらす
    縦横比は詳細チャートと同じ(11 : 6.5)。幅は WIDTH_PX(表示側で縮小する前提)
    シグナル発生日(合図の日)の足の上に ▼ の印を付ける。期間の外なら付けない
    色は全体設定(settings.json)の色の決まりに従う(core_settings.market_colors)
    ハートなどの印は焼き込まない(画面の側で重ねる)

キャッシュ:
    保存先は cache/thumbnails/(git 管理外)。ファイル名は
        <コード>_<データの最終日>_<合図の日>_<描き方のハッシュ>.png
    描き方のハッシュは、期間・色・ボリンジャーの有無・描き方の版(STYLE_VERSION)・株価ファイルの更新時刻から作る。
    データを更新したり設定を変えたりすると名前が変わるので、古い PNG は使われない。
    新しく作ったときは、同じ銘柄の古い PNG(データの最終日か描き方が違うもの)を消す(フォルダが増え続けないように)。
    合図の日だけが違うもの(スクリーニングの ▼ あり と、ウォッチリストの印なし など)は残す(互いに消し合わないように)。
    並べ替えや再表示では作り直さない(同じ名前のファイルがあればそれを返す)。

matplotlib は pyplot を使わず、Agg のキャンバスに直接描く(tkinter に依存しない。ヘッドレスで動く)。
描き終えたら Figure を片付け、メモリを溜めない。

使い方(他のプログラムから):
    path = make_thumbnail("7716", pd.Timestamp("2026-11-27"))
    paths = make_thumbnails([("7716", date1), ("7203", date2)], progress=lambda done, total, code: ...)
    make_thumbnails_parallel(items, style, on_result=lambda code, path: ..., cancel=event.is_set)  # 複数のプロセスで

確かめ方:
    python core_thumbnails.py 7716 7203 6758     # 作って出力先を表示する。2 回目はキャッシュを使う
"""

import hashlib
import json
import math
import os
import sys
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.colors import to_rgba
from matplotlib.figure import Figure
from matplotlib.patches import FancyArrowPatch, Polygon, Rectangle
from matplotlib.ticker import FuncFormatter, MaxNLocator

from core_chartstore import POSITION_KINDS, channel_lines, fib_lines, load_chart, parse_drawings
from core_gather import price_path_for, load_last_row, load_saved
from core_indicators import BollingerBands, SMAEssential4, VolumeMA
from core_markets import has_volume, is_crypto, is_rate
from core_monthly import monthly_bars, monthly_path_for, resample
from core_settings import APP_DIR, Settings, current_settings, market_colors, replace_file
from core_timeaxis import TIMEFRAME_RULES, TimeAxis

THUMBNAIL_DIR = APP_DIR / "cache" / "thumbnails"
STYLE_VERSION = 2      # 描き方を変えたら上げる(古い PNG を使わないように)
USER_VERSION = 3       # ユーザー設定のサムネイルの描き方を変えたら上げる
PERIOD_BARS = 120      # 描く足の本数(直近。約半年)
WIDTH_PX = 640         # PNG の幅(ピクセル)
ASPECT = 6.5 / 11      # 高さ ÷ 幅。詳細チャート(gui_chart の Figure(figsize=(11, 6.5)))と同じ
DPI = 100
BODY_HALF_WIDTH = 0.35  # ローソク足の実体の半分の幅(gui_chart と同じ)
PANE_HEIGHTS = (4, 1)   # 価格の段 : 出来高の段(gui_chart と同じ)
MARK_COLOR = "#2962ff"  # 合図の日の印(▼)。上昇・下落の意味の色ではないので market_colors には従わない
MARK_BAND = "#2962ff"   # 合図の日の足の後ろに敷く薄い帯
GRID_COLOR = "#e6e6e6"
# 金利(国債の利回り)の折れ線。gui_theme.ACCENT と同じ色(core_ からは gui_theme を読み込めないので値を写す)
RATE_LINE_COLOR = "#2563EB"
# まとめて作るときに同時に動かすプロセスの数と、1 つのプロセスにまとめて渡す銘柄数
WORKERS = max(1, min((os.cpu_count() or 2) - 1, 8))
CHUNK_SIZE = 4

# ユーザー設定のサムネイル(ウォッチリスト)の表示。"" は固定表示(スクリーニング)
USER_SINGLE = "single"   # 1 銘柄モード: チャートの足の種類で 1 枚
USER_MULTI = "multi"     # マルチタイム: 日足・週足・月足を横に 3 枚並べた 1 枚の絵
USER_MODES = {USER_SINGLE: "u1", USER_MULTI: "u3"}  # ファイル名の「合図の日」の欄に入れる印
MULTI_TIMEFRAMES = ("日足", "週足", "月足")
# 段の見出し(日足・週足・月足)のフォント。gui_chart と同じ並び。目盛りの数字のフォントは変えない(固定表示の絵を変えないため)
JAPANESE_FONTS = ["Yu Gothic", "Meiryo", "MS Gothic", "sans-serif"]
POSITION_LINE_COLOR = "#787b86"  # ロング・ショートのエントリーの線(gui_chart と同じ)
DRAWING_WIDTH = 1.1  # 図形の線の太さ(チャートの 1.4 を、小さい絵に合わせて細く)


@dataclass(frozen=True)
class ThumbnailStyle:
    """サムネイルの描き方。どれかが変わると、別のファイル名になる(作り直す)。"""
    period: int = PERIOD_BARS
    up_color: str = "#26a69a"
    down_color: str = "#ef5350"
    bollinger: bool = False
    user_mode: str = ""   # "" は固定表示。USER_SINGLE・USER_MULTI はユーザー設定のサムネイル(チャートの設定と図形)

    def digest(self) -> str:
        text = f"{STYLE_VERSION}|{self.period}|{self.up_color}|{self.down_color}|{self.bollinger}|{WIDTH_PX}"
        if self.user_mode:  # 固定表示のハッシュは前の版のまま(作ってある PNG をそのまま使う)
            text += f"|{USER_VERSION}|{self.user_mode}"
        return hashlib.sha1(text.encode()).hexdigest()[:8]


def current_style(settings: Settings | None = None) -> ThumbnailStyle:
    """全体設定(settings.json)から描き方を決める。色の決まりと、チャートの既定のボリンジャーバンド。"""
    settings = settings or current_settings()
    up, down = market_colors(settings)
    bollinger = settings.chart_defaults.get("bollinger") is True
    return ThumbnailStyle(up_color=up, down_color=down, bollinger=bollinger)


def _file_name(code: str, last_date: pd.Timestamp, signal_date: pd.Timestamp | None, style: ThumbnailStyle,
               data_mtime: int) -> str:
    signal = f"{signal_date:%Y%m%d}" if signal_date is not None else "none"
    # 株価ファイルの更新時刻も混ぜる(同じ最終日のまま、データを取り直したときにも作り直す)
    digest = hashlib.sha1(f"{style.digest()}|{data_mtime}".encode()).hexdigest()[:10]
    return f"{code}_{last_date:%Y%m%d}_{signal}_{digest}.png"


def _mtime_ns(path: Path | None) -> int:
    try:
        return path.stat().st_mtime_ns if path is not None else 0
    except OSError:
        return 0


def cached_path(code: str, signal_date: pd.Timestamp | None, style: ThumbnailStyle | None = None,
                settings: Settings | None = None) -> Path | None:
    """今のデータと描き方で使うファイルの場所(まだ作っていなくても返す)。データがない銘柄は None。

    株価ファイルの最後の足だけを読むので速い。
    ユーザー設定のサムネイル(style.user_mode)は、合図の日の代わりに u1・u3 の印を入れ、ハッシュにチャートの状態
    (表示の設定と図形)と月足のファイルの更新時刻も混ぜる(図形を描き直すと、別の名前になって作り直す)。
    settings は、起動した後に変わった全体設定も使うとき(fina_web.py)に渡す。省くと、起動したときの設定。
    """
    csv_path = price_path_for(code)
    last = load_last_row(csv_path)
    if last is None:
        return None
    style = style or current_style()
    if style.user_mode:
        stamp = f"{csv_path.stat().st_mtime_ns}|{_mtime_ns(monthly_path_for(code))}|{user_view(code, settings).digest()}"
        digest = hashlib.sha1(f"{style.digest()}|{stamp}".encode()).hexdigest()[:10]
        return THUMBNAIL_DIR / f"{code}_{last.name:%Y%m%d}_{USER_MODES[style.user_mode]}_{digest}.png"
    return THUMBNAIL_DIR / _file_name(code, last.name, _day(signal_date), style, csv_path.stat().st_mtime_ns)


def make_thumbnail(code: str, signal_date: pd.Timestamp | None, style: ThumbnailStyle | None = None,
                   force: bool = False, settings: Settings | None = None) -> Path | None:
    """1 銘柄のサムネイルを作り、PNG の場所を返す。同じ条件のファイルがあれば作らずにそれを返す。

    データがない銘柄は None。force なら、あっても作り直す。settings は cached_path と同じ。
    """
    style = style or current_style()
    path = cached_path(code, signal_date, style, settings)
    if path is None:
        return None
    if path.exists() and not force:
        return path
    daily = load_saved(price_path_for(code))
    if daily is None or daily.dropna().empty:
        return None
    THUMBNAIL_DIR.mkdir(parents=True, exist_ok=True)
    # PC の画面とブラウザ版が同じ銘柄を同時に作っても混ざらないように、プロセスごとに別の名前にする
    temporary = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
    if style.user_mode:  # ユーザー設定(チャートの足の種類・表示・図形)
        render_user(code, daily.dropna(), user_view(code, settings), style, temporary)
    elif is_rate(code):  # 金利は折れ線(出来高の段・合図の印なし)。描き分けは core_markets のカテゴリで決める
        render_rate(daily.dropna(), style, temporary)
    else:
        render(daily.dropna(), _day(signal_date), style, temporary, with_volume=has_volume(code))
    replace_file(temporary, path)
    _remove_old(code, keep=path)
    return path


def thumbnail_job(style: ThumbnailStyle, item: tuple[str, pd.Timestamp | None]) -> tuple[str, str | None]:
    """1 銘柄のサムネイルを作り、(コード, PNG の場所) を返す。作れなければ場所は None。

    make_thumbnails_parallel が別のプロセスで動かすので、例外は外に出さない。
    """
    code, signal_date = item
    try:
        path = make_thumbnail(code, signal_date, style)
    except Exception:  # noqa: BLE001  壊れたファイルなど。その銘柄は画像なしにして次へ進む
        path = None
    return code, None if path is None else str(path)


def make_thumbnails_parallel(items: Iterable[tuple[str, pd.Timestamp | None]], style: ThumbnailStyle,
                             on_result: Callable[[str, Path | None], None],
                             cancel: Callable[[], bool] | None = None) -> None:
    """(銘柄コード, 合図の日) のリストのサムネイルを、複数のプロセスで作る。1 銘柄ごとに on_result(コード, 場所) を呼ぶ。

    作ってあるもの(キャッシュ)はその場で返し、残りだけをプロセスに渡す(全部キャッシュならプロセスを起動しない)。
    cancel() が True を返したら、そこで止める。画面のプログラムが、別のスレッドから呼ぶ想定。
    """
    missing = []
    for code, signal_date in items:
        if cancel is not None and cancel():
            return
        path = cached_path(code, signal_date, style)
        if path is not None and path.exists():
            on_result(code, path)
        else:
            missing.append((code, signal_date))
    if not missing:
        return
    with ProcessPoolExecutor(max_workers=min(WORKERS, len(missing))) as pool:
        for code, path in pool.map(partial(thumbnail_job, style), missing, chunksize=CHUNK_SIZE):
            if cancel is not None and cancel():
                pool.shutdown(wait=False, cancel_futures=True)
                return
            on_result(code, None if path is None else Path(path))


def make_thumbnails(items: Iterable[tuple[str, pd.Timestamp | None]],
                    progress: Callable[[int, int, str], None] | None = None,
                    cancel: Callable[[], bool] | None = None,
                    style: ThumbnailStyle | None = None) -> dict[str, Path]:
    """(銘柄コード, 合図の日) のリストのサムネイルをまとめて作り、{コード: PNG の場所} を返す。

    1 銘柄ごとに progress(作り終えた数, 全体の数, コード) を呼ぶ。cancel() が True を返したら、そこで止める。
    データがない・描けなかった銘柄は、戻り値に入れない(1 銘柄の失敗で全体を止めない)。
    """
    items = list(items)
    style = style or current_style()
    paths: dict[str, Path] = {}
    for done, (code, signal_date) in enumerate(items, 1):
        if cancel is not None and cancel():
            break
        try:
            path = make_thumbnail(code, signal_date, style)
        except Exception:  # noqa: BLE001  壊れたファイルなど。その銘柄は画像なしにして次へ進む
            path = None
        if path is not None:
            paths[code] = path
        if progress is not None:
            progress(done, len(items), code)
    return paths


def render(daily: pd.DataFrame, signal_date: pd.Timestamp | None, style: ThumbnailStyle, path: Path,
           with_volume: bool = True) -> None:
    """日足の直近 style.period 本を描いて、PNG に保存する。with_volume が False なら出来高の段を出さない(FX)。

    固定表示のサムネイル(スクリーニング・ウォッチリストの前の版)。図形は描かない。
    """
    fig = _figure(1)
    try:
        _draw_candles(fig, fig.add_gridspec(1, 1)[0], daily, signal_date, style, with_volume, style.bollinger)
        fig.savefig(path, dpi=DPI, format="png", facecolor="white")
    finally:
        fig.clear()  # pyplot を使わないので登録はされないが、線などをすぐに手放す
        del fig


def render_rate(daily: pd.DataFrame, style: ThumbnailStyle, path: Path) -> None:
    """金利(利回り %)の直近 style.period 本を、終値の折れ線で描いて PNG に保存する。

    ローソク足・移動平均・出来高の段・合図の印は描かない。大きさと余白は株価のサムネイルと同じ。
    """
    fig = _figure(1)
    try:
        _draw_rate(fig, fig.add_gridspec(1, 1)[0], daily, style)
        fig.savefig(path, dpi=DPI, format="png", facecolor="white")
    finally:
        fig.clear()
        del fig


def _figure(panels: int) -> Figure:
    """panels 枚を横に並べる Figure(1 枚の大きさは詳細チャートの縮小版。WIDTH_PX × ASPECT)。"""
    width_in = WIDTH_PX / DPI
    fig = Figure(figsize=(width_in * panels, width_in * ASPECT), dpi=DPI)
    FigureCanvasAgg(fig)
    if panels == 1:
        fig.subplots_adjust(left=0.06, right=0.89, top=0.97, bottom=0.08)
    else:  # 縦軸の目盛りは各段の右に出すので、段の間を空ける
        fig.subplots_adjust(left=0.02, right=0.963, top=0.97, bottom=0.08, wspace=0.14)
    return fig


def _style_axes(panes) -> None:
    for a in panes:
        a.yaxis.tick_right()
        a.grid(True, color=GRID_COLOR, linewidth=0.5)
        a.set_axisbelow(True)
        a.tick_params(labelsize=7, length=2, pad=2)


def _view(full: pd.DataFrame, style: ThumbnailStyle, axis: TimeAxis | None, drawings: tuple) -> tuple[int, float, float]:
    """描く範囲(最初の足の番号, 横軸の左端, 右端)。左端・右端は、最初の足を 0 とした番号で返す。

    ふだんは直近 style.period 本。未来に図形があれば、チャートを開いたときと同じように、その分だけ右へずらす。
    """
    count = len(full)
    lo, hi = count - style.period - 1, count + 1
    if axis is not None:
        points = [p for kind, _, points in drawings if kind != "hline" for p in points]
        lo, hi = axis.opening_view(points, style.period + 2, hi)
    first = max(math.ceil(lo + 0.5), 0)  # 左端で足の実体が切れないように、半分以上はみ出す足は描かない
    return first, max(lo, -1) - first, hi - first


def _future_prices(axis: TimeAxis | None, drawings: tuple) -> list[float]:
    """縦軸の範囲に収める、未来の図形の点の価格(水平線・垂直線は除く。gui_chart の _set_view と同じ)。"""
    if axis is None:
        return []
    return [p.price for kind, _, points in drawings if kind not in ("hline", "vline") for p in points
            if p.ahead and axis.position(p) > axis.last]


def _date_axis(bottom, dates: pd.Index, date_format: str, axis: TimeAxis | None = None, offset: int = 0) -> None:
    """横軸は足の番号(休日の隙間を作らない)。日付は下の段にだけ出す。未来を見せているときは、目安の日付も出す。"""
    n = len(dates)
    future = axis is not None and bottom.get_xlim()[1] > n + 1  # 右へずらして、未来を見せているとき
    bottom.xaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))

    def label(value: float, _) -> str:
        i = round(value)
        if 0 <= i < n:
            return f"{dates[i]:{date_format}}"
        return f"{axis.date_at(i + offset):{date_format}}" if future and i >= n else ""

    bottom.xaxis.set_major_formatter(FuncFormatter(label))


def _draw_title(ax, title: str | None) -> None:
    """段の左上に、足の種類(日足・週足・月足)を出す(マルチタイムのとき)。"""
    if title:
        # マルチタイムの絵は横に 3 枚並べて縮めて出すので、見出しは大きめにする
        ax.text(0.01, 0.98, title, transform=ax.transAxes, ha="left", va="top", fontsize=16, fontweight="bold",
                fontfamily=JAPANESE_FONTS,
                color="#1f2937", zorder=4, bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.8, "pad": 1.5})


def _draw_candles(fig: Figure, slot, full: pd.DataFrame, signal_date: pd.Timestamp | None, style: ThumbnailStyle,
                  with_volume: bool, bollinger: bool, drawings: tuple = (), axis: TimeAxis | None = None,
                  title: str | None = None, date_format: str = "%Y/%m/%d") -> None:
    """slot(Figure の区画)に、足(full)の直近 style.period 本のローソク足・移動平均・出来高を描く。

    未来に図形があれば、その分だけ右へずらした範囲を描く(_view)。
    移動平均は期間より前の足も使って計算し、描くのは直近の分だけにする(左端で線が切れないように)。
    """
    sma = SMAEssential4().compute(full)
    bands = BollingerBands().compute(full) if bollinger else None
    volume_ma = VolumeMA().compute(full)
    offset, left, right = _view(full, style, axis, drawings)
    bars = full.iloc[offset:]
    rows = slice(offset, None)
    n = len(bars)
    x = range(n)
    colors = [style.up_color if c >= o else style.down_color for o, c in zip(bars["Open"], bars["Close"])]

    if with_volume:
        grid = slot.subgridspec(2, 1, height_ratios=PANE_HEIGHTS, hspace=0.04)
        ax = fig.add_subplot(grid[0])
        ax_vol = fig.add_subplot(grid[1], sharex=ax)
        panes = (ax, ax_vol)
    else:
        ax = fig.add_subplot(slot)
        ax_vol = None
        panes = (ax,)
    bottom = panes[-1]  # 日付を出す段
    _style_axes(panes)
    if ax_vol is not None:
        ax.tick_params(labelbottom=False)

    # ローソク足
    w = BODY_HALF_WIDTH
    wicks = [((i, lo), (i, hi)) for i, (lo, hi) in enumerate(zip(bars["Low"], bars["High"]))]
    bodies = [((i - w, o), (i - w, c), (i + w, c), (i + w, o)) for i, (o, c) in enumerate(zip(bars["Open"], bars["Close"]))]
    ax.add_collection(LineCollection(wicks, colors=colors, linewidths=0.7))
    ax.add_collection(PolyCollection(bodies, facecolors=colors, edgecolors=colors, linewidths=0.5))

    # 移動平均線(・ボリンジャーバンド)
    lines = [sma.iloc[rows]]
    if bands is not None:
        visible = bands.iloc[rows]
        for fill in BollingerBands.fills:
            ax.fill_between(x, visible[fill.upper], visible[fill.lower], color=to_rgba(fill.color, fill.alpha),
                            linewidth=0, zorder=0.8)
        for column, s in BollingerBands.lines.items():
            ax.plot(x, visible[column], color=s.color, linewidth=s.width * 0.8, zorder=1.5)
        lines.append(visible)
    for column, s in SMAEssential4.lines.items():
        ax.plot(x, sma[column].iloc[rows], color=s.color, linewidth=s.width * 0.8, zorder=1.5)

    # 縦軸は見えている足と線に合わせる(gui_chart の _set_view と同じ考え方)
    low, high = bars["Low"].min(), bars["High"].max()
    values = pd.concat(lines, axis=1).to_numpy().ravel()
    values = values[~pd.isna(values)]
    if values.size:
        low, high = min(low, values.min()), max(high, values.max())
    prices = _future_prices(axis, drawings)
    low, high = min([low, *prices]), max([high, *prices])
    pad = (high - low) * 0.05 or high * 0.01 or 1
    ax.set_xlim(left, right)
    ax.set_ylim(low - pad, high + pad * 2.5)  # 上は ▼ の印の分だけ広めに空ける

    # 出来高
    if ax_vol is not None:
        volumes = [((i - w, 0), (i - w, v), (i + w, v), (i + w, 0)) for i, v in enumerate(bars["Volume"])]
        ax_vol.add_collection(PolyCollection(volumes, facecolors=colors, edgecolors=colors, linewidths=0.5))
        for column, s in VolumeMA.lines.items():
            ax_vol.plot(x, volume_ma[column].iloc[rows], color=s.color, linewidth=s.width * 0.8, zorder=1.5)
        ax_vol.set_ylim(0, max(bars["Volume"].max(), 1) * 1.1)
        ax_vol.yaxis.set_major_locator(MaxNLocator(nbins=2))
        ax_vol.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v / 1e6:g}M"))
        if bars["Volume"].max() <= 0:  # 出来高のない指数(^VIX など)は、目盛りを出さない
            ax_vol.set_yticks([])
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    if high >= 1e6:  # BTC/JPY のように大きい値は、軸の外の「1e7」の表記にせず、100 万単位(12.5M)で出す
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v / 1e6:g}M"))

    dates = bars.index
    _date_axis(bottom, dates, date_format, axis, offset)

    # 合図の日の印(足の上に ▼。後ろに薄い帯を敷いて、出来高の段でも位置が分かるようにする)
    if signal_date is not None and signal_date in dates:
        i = dates.get_loc(signal_date)
        for a in panes:
            a.axvspan(i - 0.5, i + 0.5, color=MARK_BAND, alpha=0.12, linewidth=0, zorder=0.5)
        ax.plot([i], [bars["High"].iloc[i] + pad * 0.9], marker="v", markersize=8, color=MARK_COLOR,
                markeredgecolor="white", markeredgewidth=0.6, linestyle="none", zorder=3)
    _draw_drawings(ax, axis, offset, drawings, style)
    _draw_title(ax, title)


def _draw_rate(fig: Figure, slot, full: pd.DataFrame, style: ThumbnailStyle, drawings: tuple = (),
               axis: TimeAxis | None = None, title: str | None = None, date_format: str = "%Y/%m/%d") -> None:
    """slot に、金利の終値の折れ線(直近 style.period 本)を描く。未来に図形があれば、その分だけ右へずらす(_view)。"""
    offset, left, right = _view(full, style, axis, drawings)
    bars = full.iloc[offset:]
    n = len(bars)
    ax = fig.add_subplot(slot)
    _style_axes((ax,))
    ax.plot(range(n), bars["Close"], color=RATE_LINE_COLOR, linewidth=1.2)
    prices = _future_prices(axis, drawings)
    low, high = min([bars["Close"].min(), *prices]), max([bars["Close"].max(), *prices])
    pad = (high - low) * 0.08 or abs(high) * 0.02 or 0.05
    ax.set_xlim(left, right)
    ax.set_ylim(low - pad, high + pad)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.2f}%"))
    _date_axis(ax, bars.index, date_format, axis, offset)
    _draw_drawings(ax, axis, offset, drawings, style)
    _draw_title(ax, title)


# ---- ユーザー設定のサムネイル(ウォッチリスト。チャートの表示の設定と図形をそのまま描く) ----

def _draw_drawings(ax, axis: TimeAxis | None, offset: int, drawings: tuple, style: ThumbnailStyle) -> None:
    """利用者がチャートに描いた図形を描く(描き方は gui_chart の _render と同じ。線は細め)。

    位置の計算はチャートと共通(core_timeaxis)。未来の図形は、右端まで見える範囲にずらして描く(_view)。
    小さい絵なので、フィボナッチ・ロング・ショートの文字は出さない(文字のメモは user_view で除いてある)。
    """
    if axis is None:
        return
    for kind, color, points in drawings:
        xy = [(axis.position(point) - offset, point.price) for point in points]
        line = {"color": color, "linewidth": DRAWING_WIDTH, "zorder": 2}
        if not xy:
            continue
        if kind == "hline":
            ax.axhline(xy[0][1], **line)
        elif kind == "vline":
            ax.axvline(xy[0][0], **line)
        elif len(xy) < 2:
            continue
        elif kind == "rect":
            (x0, y0), (x1, y1) = xy[0], xy[-1]
            ax.add_patch(Rectangle((min(x0, x1), min(y0, y1)), abs(x1 - x0), abs(y1 - y0),
                                   facecolor=to_rgba(color, 0.12), edgecolor=color, linewidth=DRAWING_WIDTH, zorder=2))
        elif kind == "channel" and len(xy) == 3:
            base, parallel = channel_lines(xy)
            ax.add_patch(Polygon([base[0], base[1], parallel[1], parallel[0]], facecolor=to_rgba(color, 0.12),
                                 edgecolor="none", zorder=2))
            for (x0, y0), (x1, y1) in (base, parallel):
                ax.plot([x0, x1], [y0, y1], **line)
            mid = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(base, parallel)]
            ax.plot([mid[0][0], mid[1][0]], [mid[0][1], mid[1][1]], color=color, linewidth=0.6, linestyle="--",
                    zorder=2)
        elif kind == "fib":
            left = min(x for x, _ in xy)
            for _, price in fib_lines(xy):
                ax.plot([left, max(left, axis.last - offset) + 2], [price, price], **{**line, "linewidth": 0.7})
        elif kind in POSITION_KINDS:
            (x0, entry), (x1, target), (_, stop) = xy
            for price, box_color in ((target, style.up_color), (stop, style.down_color)):
                ax.add_patch(Rectangle((x0, min(entry, price)), x1 - x0, abs(price - entry),
                                       facecolor=to_rgba(box_color, 0.2), edgecolor="none", zorder=2))
            ax.plot([x0, x1], [entry, entry], color=POSITION_LINE_COLOR, linewidth=0.8, zorder=2)
        elif kind == "path":
            if len(xy) > 2:
                ax.plot([x for x, _ in xy[:-1]], [y for _, y in xy[:-1]], **line)
            ax.add_patch(FancyArrowPatch(xy[-2], xy[-1], arrowstyle="-|>", mutation_scale=10, color=color,
                                         linewidth=DRAWING_WIDTH, shrinkA=0, shrinkB=0, zorder=2))
        else:  # トレンドライン
            ax.plot([xy[0][0], xy[1][0]], [xy[0][1], xy[1][1]], **line)


@dataclass(frozen=True)
class UserView:
    """ユーザー設定のサムネイルに使う、銘柄のチャートの状態(charts/<コード>.json と、チャートの既定)。"""
    timeframe: str = "日足"
    bollinger: bool = False
    volume: bool = True
    drawings: tuple = ()   # ((種類, 色, (core_timeaxis.Point, ...)), ...)

    def digest(self) -> str:
        """状態のハッシュ(図形を描き直したり、表示を変えたりすると変わる。ファイル名に混ぜる)。"""
        drawings = [[k, c, [[f"{p.date:%Y-%m-%d}", p.price] + ([p.ahead, p.timeframe] if p.ahead else [])
                           for p in points]] for k, c, points in self.drawings]
        text = json.dumps([self.timeframe, self.bollinger, self.volume, drawings], ensure_ascii=False)
        return hashlib.sha1(text.encode()).hexdigest()[:10]


def user_view(code: str, settings: Settings | None = None) -> UserView:
    """銘柄のチャートの状態を読む。ファイルがない・項目が欠けていれば、チャートの既定(全体設定)の値にする。

    使うのは、足の種類・ボリンジャーバンド・出来高の段と、図形。オシレーター・コンディションの段は描かない。
    """
    settings = settings or current_settings()
    data = load_chart(code) or {}
    display = data.get("display") if isinstance(data.get("display"), dict) else {}
    defaults = settings.chart_defaults if isinstance(settings.chart_defaults, dict) else {}

    def pick(key: str, kind: type, default):
        for source in (display, defaults):
            value = source.get(key)
            if type(value) is kind and (key != "timeframe" or value in TIMEFRAME_RULES):
                return value
        return default

    drawings = tuple((d["type"], d["color"], tuple(d["points"]))
                     for d in parse_drawings(data.get("drawings")) if d["type"] != "text")
    return UserView(pick("timeframe", str, "日足"), pick("bollinger", bool, False), pick("volume", bool, True),
                    drawings)


def bars_of(code: str, daily: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """足の種類の足(週足・月足は日足から作る。月足は保存した 20 年分で 2016 年より前を補う。チャートと同じ)。"""
    rule = TIMEFRAME_RULES[timeframe]
    bars = resample(daily, rule)
    return monthly_bars(code, bars) if rule == "M" else bars


def render_user(code: str, daily: pd.DataFrame, view: UserView, style: ThumbnailStyle, path: Path) -> None:
    """ユーザー設定のサムネイルを描く。1 銘柄モードはチャートの足の種類で 1 枚、マルチタイムは日足・週足・月足を
    横に 3 枚並べた 1 枚の絵。図形・ボリンジャーバンド・出来高の段はチャートの設定のまま(どの足にも同じ図形)。
    """
    timeframes = MULTI_TIMEFRAMES if style.user_mode == USER_MULTI else (view.timeframe,)
    fig = _figure(len(timeframes))
    try:
        outer = fig.add_gridspec(1, len(timeframes))
        for i, timeframe in enumerate(timeframes):
            full = bars_of(code, daily, timeframe)
            axis = TimeAxis(daily.index, full.index, timeframe, is_crypto(code))
            title = timeframe if len(timeframes) > 1 else None
            date_format = "%Y/%m" if timeframe == "月足" else "%Y/%m/%d"
            if is_rate(code):
                _draw_rate(fig, outer[i], full, style, view.drawings, axis, title, date_format)
            else:
                _draw_candles(fig, outer[i], full, None, style, has_volume(code) and view.volume, view.bollinger,
                              view.drawings, axis, title, date_format)
        fig.savefig(path, dpi=DPI, format="png", facecolor="white")
    finally:
        fig.clear()
        del fig


def _day(date) -> pd.Timestamp | None:
    """日付を日の始まりにそろえる(ファイル名と、足の日付との突き合わせのため)。"""
    if date is None or (isinstance(date, float) and math.isnan(date)):
        return None
    return pd.Timestamp(date).normalize()


def _remove_old(code: str, keep: Path) -> None:
    """同じ銘柄の古い PNG を消す(データの更新や設定の変更で、使われなくなったもの)。

    ファイル名は <コード>_<最終日>_<合図の日>_<ハッシュ>.png。最終日とハッシュが keep と同じもの
    (合図の日だけが違う、今も使うもの)は残す。
    米国の銘柄はコードに _ を含む(U_AAPL)ので、コードの後ろだけを _ で分ける。
    """
    def parts_of(path: Path) -> list[str]:
        return path.stem[len(code) + 1:].split("_")  # [最終日, 合図の日, ハッシュ]

    def group(mark: str) -> str:
        """消し合う仲間(固定表示どうし、1 銘柄モードどうし、マルチタイムどうし)。"""
        return mark if mark in USER_MODES.values() else "fixed"

    last, mark, digest = parts_of(keep)
    for old in THUMBNAIL_DIR.glob(f"{code}_*.png"):
        parts = parts_of(old)
        if len(parts) == 3 and group(parts[1]) != group(mark):
            continue  # 別の表示のサムネイルは消さない(スクリーニングとウォッチリストで消し合わないように)
        current = len(parts) == 3 and parts[0] == last and parts[2] == digest
        if old != keep and not current:
            try:
                old.unlink()
            except OSError:
                pass  # ほかのプログラムが開いているなど。次の機会に消す


def _main(codes: list[str]) -> None:
    """確かめ用: 各銘柄の 5 本前の足を合図の日として作り、出力先と時間を表示する。2 回作ってキャッシュを確かめる。"""
    items = []
    for code in codes:
        daily = load_saved(price_path_for(code))
        if daily is None:
            print(f"{code}: データがありません")
            continue
        items.append((code, daily.dropna().index[-6]))
    for attempt in ("1 回目", "2 回目"):
        start = time.perf_counter()
        paths = make_thumbnails(items)
        elapsed = time.perf_counter() - start
        print(f"{attempt}: {len(paths)} 枚 {elapsed:.2f} 秒({elapsed / max(len(items), 1):.3f} 秒/枚)")
    for code, signal_date in items:
        print(f"  {code} 合図の日 {signal_date:%Y-%m-%d} -> {paths.get(code)}")


if __name__ == "__main__":
    _main(sys.argv[1:] or ["7716"])
