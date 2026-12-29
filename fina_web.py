"""スマホ・Mac などのブラウザで、ウォッチリストとチャートを見る(PC を自分専用の Web サーバーにする)。試作。

PC でこのプログラムを動かしている間、同じ Wi-Fi の端末や、Tailscale(VPN)でつないだ自分の端末のブラウザから見られる。
株価データ・ウォッチリスト・図形は、PC のファイルをそのまま読む。
図形は、登録した端末からだけ描ける(PC と同じ charts フォルダに保存する)。
ほかに書くのは、株価の更新で取ったデータと、サムネイルのキャッシュ(cache/thumbnails。PC と共通)・ログだけ。
株価の更新も、登録した端末から始められる(取るのは PC。ホームの「データを更新」と同じ core_update.run_update。
対象も同じく「すべて」「ウォッチリスト・保有銘柄」から選ぶ)。

使い方:
    python fina_web.py                # 起動して、ブラウザで開くアドレスを表示する(終わるときは Ctrl+C)
    python fina_web.py --port 9000    # ポート番号を変える(既定は 8765)
    python fina_web.py --local        # この PC のブラウザだけで見る
    python fina_web.py --test         # 簡単なセルフテスト
設定の手順と注意点は docs/web-setup.md を参照。

つなげる相手:
    見るだけならパスワードはない。家の中のアドレス(192.168.x.x など)と Tailscale のアドレス以外からの接続は断る。
    同じ Wi-Fi にいる人は誰でも見られるので、保有一覧・資産は出さない。インターネットには公開しないこと。
    名前(Host)も確かめる(外のサイトが、ブラウザを通してこのサーバーの中身を読むのを防ぐ)。

図形を描く・株価を更新できる端末:
    起動のたびに変わる 6 桁の番号を PC の画面に出す。端末で最初に「描く」か「更新を始める」を押したときにこの番号を入れると、
    その端末を登録する(Cookie に鍵を入れる。サーバーを起動し直しても登録は残る)。
    鍵は web_key.json に保存する(git 管理外)。このファイルを消して起動し直すと、全部の端末の登録が外れる。

切断と再開の記録:
    PC の画面と logs フォルダのログに、切断(Disconnected)と再開(Resumed)を 1 行ずつ英語で出す(Connections)。
    出すのは、端末との接続が途中で切れたとき・その端末がまた開いたとき・PC がスリープから戻ったとき。
    ブラウザは用があるときだけつなぐので、スマホの画面を閉じただけでは、ふつう何も出ない。

構成:
    画面        web/ フォルダ(HTML・CSS・JavaScript)。チャートは TradingView の Lightweight Charts(web/lib/)
    データ      /api/groups       グループの名前
                /api/group        グループの銘柄と、最新の終値・前日比(mode を付けると、印とサムネイルの版も)
                /api/thumbnail    サムネイル(PNG)。PC のウォッチリストの「一覧」「マルチタイム」と同じ絵
                /api/search       銘柄の検索
                /api/chart        足・移動平均線・ボリンジャーバンド・出来高・RSI・保存した図形
                /api/update       株価の更新の進み具合と結果
                /api/pair         端末の登録(POST)
                /api/drawing      図形の追加・変更・削除(POST。登録した端末だけ)
                /api/update       株価の更新を始める・中止する(POST。登録した端末だけ)
    計算はすべて core_ のプログラムを使い、値は gui_chart.py と同じになる。
"""

import argparse
import functools
import hmac
import ipaddress
import json
import logging
import math
import secrets
import socket
import struct
import sys
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pandas as pd

import core_log
import core_update
from core_chartstore import (
    DRAW_COLORS, FIB_LEVELS, drawing_id, is_hex_color, load_chart, parse_drawing, parse_drawings, serialize_drawings,
    update_chart,
)
from core_gather import (
    GATHER_LOCK, LISTED_STOCKS_DIR, STOCK_DATABASE_DIR, GatherBusy, GatherCancelled, load_saved, price_path_for,
    resolve_code,
)
from core_indicators import BollingerBands, SMAEssential4, VolumeMA
from core_markets import (
    display_code, format_change, format_price, has_volume, is_crypto, is_fx, is_rate, price_digits,
)
from core_monthly import load_monthly, monthly_bars, resample
from core_oscillators import RSI
from core_settings import (
    APP_DIR, Settings, __version__, load_settings, lock_owner, market_colors, profit_colors, replace_file,
)
from core_stocks import load_listed, load_stock_names, search_stocks, stock_index
from core_thumbnails import USER_MULTI, USER_SINGLE, cached_path, current_style, make_thumbnail
from core_timeaxis import MAX_AHEAD, TIMEFRAME_RULES, TimeAxis
from core_watchlist import FEATURED_LIST, FEATURED_MARKS, featured_codes, load_groups, load_marks

DEFAULT_PORT = 8765
WEB_DIR = APP_DIR / "web"
KEY_PATH = APP_DIR / "web_key.json"   # 登録した端末の Cookie に入れる鍵
COOKIE = "torecan_key"
COOKIE_SECONDS = 400 * 24 * 3600      # 登録を覚えておく期間(ブラウザの上限の約 400 日)
PAIR_TRIES = 10                       # 登録の番号を続けて間違えられる回数(超えたら、起動し直すまで登録できない)
MAX_BODY = 64 * 1024                  # 受け取るデータの大きさの上限(バイト)
MAX_POINTS = 200                      # 図形 1 つの点の数の上限
MAX_TEXT = 1000                       # メモの文字数の上限
THUMBNAIL_MODES = (USER_SINGLE, USER_MULTI)  # サムネイルの表示(一覧 / マルチタイム)
MAX_FAILURES = 300     # 更新の結果に出す、失敗した銘柄の数の上限
STOP_WAIT = 90         # 終わるときに、株価の更新が止まるのを待つ秒数の上限
SLEEP_GAP = 30         # 見回り(ふだんは 0.5 秒ごと)がこの秒数より空いたら、PC がスリープしていたとみなす
SEARCH_LIMIT = 30      # 検索で返す銘柄の数
INITIAL_BARS = 120     # 最初に表示する足の本数(gui_chart と同じ)
RIGHT_MARGIN = 4       # 開いたときの右端の余白(足の本数。gui_chart と同じ)
FUTURE_BARS = 60       # 未来の余白に日付の目安を出す本数(遠い未来に図形があれば、そこまで延ばす)
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")  # Tailscale が端末に割り当てるアドレス
# 出してよいファイルだけを決めておく(ほかのファイルは、名前を工夫されても読めない)
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/draw.js": ("draw.js", "text/javascript; charset=utf-8"),
    "/update.js": ("update.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/lib/lightweight-charts.js": ("lib/lightweight-charts.standalone.production.js", "text/javascript; charset=utf-8"),
}
log = logging.getLogger("fina_web")


class NotFound(Exception):
    """見つからない銘柄・グループなど(理由を画面に出す)。"""


class BadRequest(Exception):
    """使えない図形など(理由を画面に出す)。"""


class Conflict(Exception):
    """直そうとした図形が、ほかの画面で変わっていた(画面は読み直す)。"""


# ---- 銘柄の名前と検索 ----

def _listed_stamp() -> tuple:
    """銘柄一覧のファイルの更新時刻。一覧が新しくなったら読み直すために使う。"""
    return tuple(sorted((p.name, p.stat().st_mtime) for p in LISTED_STOCKS_DIR.glob("*.csv")))


@functools.lru_cache(maxsize=1)
def _stocks(_stamp: tuple) -> tuple[dict, list]:
    """(コード -> 銘柄名, 検索用の一覧)。銘柄一覧がなければ、検索は空。"""
    try:
        index = stock_index(load_listed(us=True, rates=True, fx=True, commodities=True, crypto=True))
    except FileNotFoundError:
        index = []
    return load_stock_names(), index


def search(query: str) -> list[dict]:
    """銘柄の検索。株価データのない銘柄も出す(has_data が False)。"""
    _, index = _stocks(_listed_stamp())
    return [{"code": s.code, "display": display_code(s.code), "name": s.name, "market": s.market,
             "has_data": price_path_for(s.code).exists()} for s in search_stocks(index, query, SEARCH_LIMIT)]


# ---- ウォッチリスト ----

def group_codes() -> dict[str, list[str]]:
    """グループの名前 -> 銘柄。注目銘柄が先頭(保有一覧は出さない)。"""
    return {FEATURED_LIST: featured_codes(load_marks())} | {g["name"]: g["codes"] for g in load_groups()}


@functools.lru_cache(maxsize=2000)
def _last_closes(path: Path, _mtime: float) -> tuple[str, float, float | None] | None:
    """(最新の足の日付, 終値, 前日の終値)。ファイルが変わるまで覚えておく。"""
    daily = load_saved(path)
    closes = daily["Close"].dropna() if daily is not None else []
    if not len(closes):
        return None
    return f"{closes.index[-1]:%Y-%m-%d}", float(closes.iloc[-1]), float(closes.iloc[-2]) if len(closes) > 1 else None


def quote(code: str) -> dict:
    """一覧の 1 行(最新の終値と前日比)。株価データがない・壊れているときは price が None。"""
    names, _ = _stocks(_listed_stamp())
    row = {"code": code, "display": display_code(code), "name": names.get(code, ""), "price": None, "change": "",
           "direction": 0, "date": None}
    path = price_path_for(code)
    try:
        last = _last_closes(path, path.stat().st_mtime)
    except (OSError, ValueError):
        return row
    if last is None:
        return row
    date, close, previous = last
    row.update(price=format_price(code, close), date=date)
    if previous is not None:
        row.update(change=format_change(code, close, previous), direction=(close > previous) - (close < previous))
    return row


def group(name: str, mode: str = "") -> list[dict]:
    """グループの銘柄。mode(THUMBNAIL_MODES)を付けると、サムネイルのセルに出すものも入れる。"""
    codes = group_codes().get(name)
    if codes is None:
        raise NotFound(f"グループ「{name}」がありません。")
    rows = [quote(code) for code in codes]
    if mode in THUMBNAIL_MODES:
        marks, settings = load_marks(), load_settings()
        for row in rows:
            code = row["code"]
            row.update(label="利回り" if is_rate(code) else "レート" if is_fx(code) else "終値",
                       marks=[m for m in FEATURED_MARKS if m in marks.get(code, ())],
                       thumbnail=thumbnail_version(code, mode, settings))
    return rows


# ---- サムネイル ----

_painting = threading.Lock()  # matplotlib は同時に描けないので、1 枚ずつ作る


def thumbnail_version(code: str, mode: str, settings: Settings) -> str | None:
    """今のサムネイルの版。株価・図形・表示の設定・色が変わると変わる。株価データがなければ None。"""
    try:
        path = cached_path(code, None, replace(current_style(settings), user_mode=mode), settings)
    except (OSError, ValueError):
        return None
    return path.stem.rpartition("_")[2] if path is not None else None


def thumbnail(code: str, mode: str) -> bytes:
    """サムネイルの PNG。まだなければ作る(PC のウォッチリストと同じ絵で、キャッシュも共通)。"""
    if mode not in THUMBNAIL_MODES or not code or resolve_code(code) != code:
        raise NotFound("サムネイルがありません。")
    settings = load_settings()
    style = replace(current_style(settings), user_mode=mode)
    for _ in range(3):  # 読む直前に、PC の画面が新しい絵に入れ替えて消すことがある
        try:
            path = cached_path(code, None, style, settings)
            if path is not None and not path.exists():
                with _painting:
                    path = make_thumbnail(code, None, style, settings=settings)
            if path is None:
                break
            return path.read_bytes()
        except FileNotFoundError:
            continue
    raise NotFound("サムネイルがありません。")


# ---- チャート ----

def _values(series: pd.Series, digits: int) -> list:
    """JSON にできる値の並び(計算できない足は None)。"""
    return [None if pd.isna(v) else round(float(v), digits) for v in series]


def _lines(indicator, bars: pd.DataFrame, digits: int) -> list[dict]:
    """インジケーターの線(名前・色・太さ・値)。見た目は core_indicators の決まりのまま。"""
    values = indicator.compute(bars)
    return [{"label": style.label, "color": style.color, "width": style.width, "values": _values(values[column], digits)}
            for column, style in indicator.lines.items()]


def _drawings(saved, axis: TimeAxis) -> list[dict]:
    """図形を、点を (足の番号, 価格) に直した形にする。id は、直す・消すときに図形を指す名前。"""
    drawings = parse_drawings(saved)
    return [{"id": drawing_id(item), "type": d["type"], "color": d["color"], "text": d.get("text", ""),
             "points": [(axis.position(p), p.price) for p in d["points"]]}
            for d, item in zip(drawings, serialize_drawings(drawings))]


def _bars(code: str, timeframe: str) -> tuple[pd.DataFrame, TimeAxis]:
    """(表示する足, その横軸)。gui_chart.py と同じ作り方。"""
    daily = load_saved(price_path_for(code)) if code else None
    daily = daily.dropna() if daily is not None else None
    if daily is None or daily.empty:
        raise NotFound(f"{display_code(code)} の株価データがありません。PC の「データを更新」で取得してください。")
    bars = resample(daily, TIMEFRAME_RULES[timeframe])
    if timeframe == "月足":
        bars = monthly_bars(code, bars, load_monthly(code))
    return bars, TimeAxis(daily.index, bars.index, timeframe, is_crypto(code))


def chart(text: str, timeframe: str = "") -> dict:
    """チャートの表示に使うデータ一式。timeframe が空なら、PC で保存した足の種類(なければ既定)で出す。"""
    code = resolve_code(text)
    if not code:
        raise NotFound("銘柄を選んでください。")
    settings = load_settings()
    saved = load_chart(code) or {}
    display = dict(settings.chart_defaults)
    if isinstance(saved.get("display"), dict):
        display.update(saved["display"])
    if timeframe not in TIMEFRAME_RULES:
        timeframe = display.get("timeframe")
        timeframe = timeframe if isinstance(timeframe, str) and timeframe in TIMEFRAME_RULES else "日足"

    bars, axis = _bars(code, timeframe)
    drawings = parse_drawings(saved.get("drawings"))
    points = [p for d in drawings if d["type"] != "hline" for p in d["points"]]
    left, right = axis.opening_view(points, INITIAL_BARS, len(bars) + RIGHT_MARGIN)
    last = axis.last + max(FUTURE_BARS, int(right) - axis.last)

    digits = price_digits(code, float(bars["Close"].iloc[-1]))
    line_digits = digits + 2  # 平均線などは、価格より細かく持つ
    result = {
        **quote(code), "timeframe": timeframe, "digits": digits, "rate": is_rate(code),
        "colors": market_colors(settings), "bollinger_on": display.get("bollinger") is True,
        "times": [f"{d:%Y-%m-%d}" for d in bars.index],
        "future": [f"{axis.date_at(i):%Y-%m-%d}" for i in range(len(bars), last + 1)],
        "view": [left, right],
        **{key.lower(): _values(bars[key], 8) for key in ("Open", "High", "Low", "Close")},
        "sma": _lines(SMAEssential4(), bars, line_digits),
        "bollinger": _lines(BollingerBands(), bars, line_digits),
        "rsi": {"lines": _lines(RSI(), bars, 2), "levels": RSI.levels},
        "volume": None,
        "drawings": _drawings(saved.get("drawings"), axis),
        "draw": {"colors": DRAW_COLORS, "color": settings.draw_color if is_hex_color(settings.draw_color) else DRAW_COLORS[0],
                 "fib_levels": FIB_LEVELS, "max_index": axis.last + MAX_AHEAD},
    }
    if has_volume(code) and (bars["Volume"] > 0).any():
        result["volume"] = {"values": _values(bars["Volume"], 0), "ma": _lines(VolumeMA(), bars, 0)[0]}
    return result


# ---- 図形の保存 ----

def _new_drawing(data, axis: TimeAxis, old: dict | None) -> dict:
    """端末から届いた図形(点は (足の番号, 価格))を、保存する形にする。使えない値は BadRequest。

    old(直す前の図形)と同じ位置の点は、元の点のまま残す(週足で直しても、日足で置いた点の日付が変わらないように)。
    """
    try:
        kind, color, text = data["type"], data["color"], data.get("text", "")
        points = [(i, float(price)) for i, price in data["points"]]
        if (len(points) > MAX_POINTS or not isinstance(text, str) or len(text) > MAX_TEXT
                or any(type(i) is not int or not math.isfinite(price) for i, price in points)):
            raise ValueError
        before = old["points"] if old is not None else []
        placed = []
        for n, (i, price) in enumerate(points):
            if n < len(before) and axis.position(before[n]) == i:
                placed.append(before[n]._replace(price=price))
            else:
                placed.append(axis.point_at(i, price))
        (item,) = serialize_drawings([{"type": kind, "color": color, "points": placed, "text": text}])
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise BadRequest("この図形は保存できません。") from None
    if parse_drawing(item) is None:
        raise BadRequest("この図形は保存できません。")
    return item


def edit_drawing(request: dict) -> dict:
    """図形を 1 つ、足す(add)・直す(replace)・消す(delete)。保存した後の全部の図形を返す。

    ファイルを読み直して、頼まれた 1 つだけを変える(PC やほかの端末が描いた図形は、そのまま残る)。
    """
    code, timeframe, op = request.get("code"), request.get("timeframe"), request.get("op")
    if not isinstance(code, str) or resolve_code(code) != code or timeframe not in list(TIMEFRAME_RULES):
        raise BadRequest("銘柄か足の種類が正しくありません。")
    bars, axis = _bars(code, timeframe)
    if op != "delete" and request.get("first") != f"{bars.index[0]:%Y-%m-%d}":  # 足の番号がずれていないか
        raise Conflict("株価データが新しくなったので、読み直しました。もう一度操作してください。")

    new = []  # 保存した図形(消したときは空)

    def change(saved: list[dict]) -> list[dict]:
        if op == "add":
            new.append(_new_drawing(request.get("drawing"), axis, None))
            return saved + new
        if op not in ("replace", "delete"):
            raise BadRequest("操作が正しくありません。")
        place = next((n for n, item in enumerate(saved) if drawing_id(item) == request.get("id")), None)
        if place is None:
            raise Conflict("この図形はほかの画面で変更されたので、読み直しました。")
        if op == "replace":
            new.append(_new_drawing(request.get("drawing"), axis, parse_drawing(saved[place])))
        return saved[:place] + new + saved[place + 1:]

    drawings = _drawings(update_chart(code, change), axis)
    return {"drawings": drawings, "id": drawing_id(new[0]) if new else None}


# ---- 株価の更新 ----

class Updater:
    """株価の更新を裏のスレッドで動かし、進み具合と結果を覚えておく(端末の画面を閉じても続く)。

    中身はホームの「データを更新」と同じ core_update.run_update。gather.lock で、ホーム・自動取得と重ならない。
    """

    def __init__(self):
        self.lock = threading.Lock()  # 下の値を守る
        self.thread: threading.Thread | None = None
        self.cancel = threading.Event()
        # target: 更新の対象。all(すべて)/ priority(ウォッチリスト・保有銘柄だけ)
        # state: idle(まだ動かしていない)/ running / done / cancelled / busy(別の画面で更新中だった)/ error
        self.values = {"state": "idle", "target": "all", "stage": "", "done": 0, "total": 0, "priority_done": False, "text": "",
                       "failures": [], "started_at": None, "finished_at": None}

    def status(self) -> dict:
        """画面に出す今の状態。other は、ホームか自動取得が更新中か。auto は自動取得の直近の結果。"""
        with self.lock:
            values = dict(self.values)
        records = sorted(core_update.load_records().values(), key=lambda r: str(r.get("finished_at", "")), reverse=True)
        return values | {
            "cancelling": values["state"] == "running" and self.cancel.is_set(),
            "other": values["state"] != "running" and lock_owner(GATHER_LOCK) is not None,
            "auto": [{"text": core_update.describe_record(r), "problem": core_update.record_is_problem(r)}
                     for r in records]}

    def _set(self, **values) -> None:
        with self.lock:
            self.values.update(values)

    def start(self, target: str = "all") -> None:
        with self.lock:  # 続けて 2 回押されても、1 つしか動かさない(gather.lock は同じプロセスの中では防げない)
            if self.values["state"] == "running":
                raise Conflict("すでに更新しています。")
            if lock_owner(GATHER_LOCK) is not None:
                raise Conflict("PC のホームか自動取得が更新しています。終わってから始めてください。")
            self.cancel.clear()
            self.values.update(state="running", target=target, stage="", done=0, total=0, priority_done=False,
                               text="", failures=[], started_at=time.strftime("%Y-%m-%dT%H:%M:%S"), finished_at=None)
            self.thread = threading.Thread(target=self._work, args=(target == "priority",), name="update", daemon=True)
            self.thread.start()

    def _work(self, priority_only: bool) -> None:
        failures = []
        try:
            with core_update.keep_awake():  # 更新が終わるまで、PC をスリープさせない
                codes, _ = core_update.stage_codes("all")
                if priority_only and not core_update.priority_targets(codes):
                    raise NotFound("ウォッチリストと保有一覧に、更新できる銘柄がありません。")
                STOCK_DATABASE_DIR.mkdir(parents=True, exist_ok=True)
                result = core_update.run_update(
                    codes, on_progress=lambda stage, done, total: self._set(stage=stage, done=done, total=total),
                    cancel=self.cancel, trigger="ブラウザ", priority_only=priority_only,
                    # 残りの銘柄がないときは、途中の「ウォッチリスト・保有の更新完了」を出さない
                    on_priority_done=None if priority_only else lambda: self._set(priority_done=True))
            state, text = "done", core_update.result_text(result)
            failures = self._failures(result.prices)
        except GatherCancelled:
            state, text = "cancelled", "中止しました(取得済みの銘柄は保存されています)。"
        except GatherBusy as e:  # 始めるのと同時に、ホームか自動取得が始めた
            state, text = "busy", str(e)
        except (FileNotFoundError, NotFound) as e:  # 銘柄一覧がない・更新する銘柄がない
            state, text = "error", str(e)
        except Exception as e:  # noqa: BLE001  通信の失敗など。サーバーは止めず、画面に出す
            log.exception("株価の更新でエラー")
            state, text = "error", f"データ更新でエラーが起きました: {type(e).__name__}: {e}"
        self._set(state=state, text=text, failures=failures, finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"))

    @staticmethod
    def _failures(prices) -> list[dict]:
        """株価を取れなかった銘柄。上場廃止などで最終日が古い銘柄(old)は後ろに並べる。"""
        names, _ = _stocks(_listed_stamp())
        rows = [{"display": display_code(code), "name": names.get(code, ""), "old": core_update.is_stale(code),
                 "reason": prices.results[code].removeprefix("[失敗] ")} for code in prices.failed()]
        return sorted(rows, key=lambda row: row["old"])[:MAX_FAILURES]

    def stop(self) -> None:
        """中止を頼む。株価は今の 100 銘柄、会社指標は今の銘柄が終わったら止まる。"""
        self.cancel.set()

    def close(self) -> None:
        """サーバーを終えるとき。更新中なら中止して、止まるのを待つ。"""
        if self.thread is not None and self.thread.is_alive():
            print("株価の更新を中止しています(取得済みの銘柄は保存されます)…", flush=True)
            self.stop()
            self.thread.join(STOP_WAIT)


def change_update(updater: Updater, request: dict) -> dict:
    """株価の更新を始める(start。target は all か priority で、省くと all)・中止する(cancel)。"""
    if request.get("op") == "start":
        target = request.get("target", "all")
        if target not in ("all", "priority"):
            raise BadRequest("更新の対象が正しくありません。")
        updater.start(target)
    elif request.get("op") == "cancel":
        updater.stop()
    else:
        raise BadRequest("操作が正しくありません。")
    return updater.status()


# ---- 端末の登録 ----

class Devices:
    """図形を描く・株価を更新できる端末の登録。番号(起動のたびに変わる)を入れた端末に、鍵の Cookie を渡す。"""

    def __init__(self, path: Path = KEY_PATH):
        self.code = f"{secrets.randbelow(10 ** 6):06d}"
        self.failures = 0
        self.lock = threading.Lock()
        try:
            self.key = json.loads(path.read_text(encoding="utf-8"))["key"]
            if not isinstance(self.key, str) or len(self.key) < 32:
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError):
            self.key = secrets.token_urlsafe(32)
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_text(json.dumps({"key": self.key}), encoding="utf-8")
            replace_file(temporary, path)

    def allowed(self, cookie: str | None) -> bool:
        try:
            morsel = SimpleCookie(cookie or "").get(COOKIE)
        except CookieError:
            return False
        return morsel is not None and hmac.compare_digest(morsel.value.encode(), self.key.encode())

    def pair(self, code) -> bool:
        """番号が合えば True。続けて間違えたら、起動し直すまで受け付けない(総当たりを防ぐ)。"""
        with self.lock:
            if self.failures >= PAIR_TRIES:
                raise BadRequest("番号を何度も間違えたため、登録を止めました。PC で fina_web.py を起動し直してください。")
            if isinstance(code, str) and hmac.compare_digest(code.strip().encode(), self.code.encode()):
                self.failures = 0
                return True
            self.failures += 1
            return False


# ---- 切断と再開の記録 ----

def _span(seconds: float) -> str:
    """時間の長さ("45s"・"12m"・"3h 5m")。"""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


class Connections:
    """端末との切断・再開と、PC のスリープを、PC の画面とログに 1 行ずつ出す。

    切断は端末ごとに 1 回だけ出し、その端末がまた開いたら Resumed を出す(同時に何本も切れても 1 行)。
    スリープに入る瞬間は分からないので、戻ったときに、最後に動いていた時刻の Disconnected と一緒に出す。
    """

    def __init__(self, clock=time.time, show=print):
        self.clock = clock   # スリープの間も進む時計(time.monotonic は、OS によってはスリープ中に止まる)
        self.show = show
        self.lock = threading.Lock()
        self.last_tick: float | None = None
        self.seen: set[str] = set()        # 開いたことのある端末
        self.lost: dict[str, float] = {}   # 切れたままの端末と、切れた時刻

    def _write(self, when: float, text: str) -> None:
        stamp = f"{datetime.fromtimestamp(when):%m/%d %H:%M:%S}"
        self.show(f"{stamp}  {text}", flush=True)
        log.info("%s [%s]", " ".join(text.split()), stamp)

    def tick(self) -> None:
        """見回り。前回から大きく空いていたら、PC がスリープしていたとみなす。"""
        with self.lock:
            now, last = self.clock(), self.last_tick
            self.last_tick = now
            if last is None or now - last < SLEEP_GAP:
                return
            for address in self.seen:
                self.lost.setdefault(address, last)
            self._write(last, "Disconnected  PC went to sleep")
            self._write(now, f"Resumed       PC woke up (after {_span(now - last)})")

    def disconnected(self, address: str) -> None:
        """端末との接続が途中で切れた。"""
        with self.lock:
            if address in self.lost or not allowed_client(address):
                return
            self.lost[address] = now = self.clock()
            self._write(now, f"Disconnected  {address}")

    def opened(self, address: str) -> None:
        """端末から問い合わせが来た。"""
        with self.lock:
            self.seen.add(address)
            since = self.lost.pop(address, None)
            if since is not None:
                now = self.clock()
                self._write(now, f"Resumed       {address} (after {_span(now - since)})")


# ---- サーバー ----

def allowed_client(address: str) -> bool:
    """つないでよい相手か(この PC・家の中のアドレス・Tailscale だけ)。"""
    try:
        ip = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or (ip.version == 4 and ip in TAILSCALE)


def allowed_host(host: str | None) -> bool:
    """ブラウザが開いたアドレスの名前が、自分の PC を指すものか。

    IP アドレス・点のない PC の名前・.local(Mac などの名前)・.ts.net(Tailscale の名前)だけを受け付ける。
    外のサイトが自分のドメインをこの PC に向けて中身を読む手口(DNS リバインディング)を防ぐ。
    """
    try:
        name = (urlsplit(f"//{host or ''}").hostname or "").rstrip(".")
    except ValueError:
        return False
    if not name:
        return False
    try:
        return allowed_client(str(ipaddress.ip_address(name)))
    except ValueError:
        return "." not in name or name.endswith((".local", ".ts.net"))


def api(path: str, query: dict[str, str]):
    """データの問い合わせ 1 つ(サムネイルは PNG の bytes、ほかは JSON にする値)。知らないパスは None。"""
    if path == "/api/groups":
        settings = load_settings()
        up, down = profit_colors(settings)
        return {"version": __version__, "up": up, "down": down, "mark_colors": market_colors(settings),
                "columns": settings.thumbnail_columns, "groups": [
            {"name": name, "count": len(codes)} for name, codes in group_codes().items()]}
    if path == "/api/group":
        return group(query.get("name", ""), query.get("mode", ""))
    if path == "/api/thumbnail":
        return thumbnail(query.get("code", ""), query.get("mode", ""))
    if path == "/api/search":
        return search(query.get("q", ""))
    if path == "/api/chart":
        return chart(query.get("code", ""), query.get("timeframe", ""))
    return None


class Handler(BaseHTTPRequestHandler):
    """GET(見る)と、POST(端末の登録・図形の保存・株価の更新)に答える。"""

    server_version = "ToreCan"
    sys_version = ""
    timeout = 30  # つないだまま何も送ってこない相手を待つ秒数

    def handle(self) -> None:
        try:
            super().handle()
        except ConnectionError:  # 相手が急に切った(PC や端末のスリープ・Wi-Fi の切り替えなど)。サーバーは動き続ける
            self.server.connections.disconnected(self.client_address[0])

    def _refused(self) -> bool:
        """つないではいけない相手なら断って True。"""
        if allowed_client(self.client_address[0]) and allowed_host(self.headers.get("Host")):
            self.server.connections.opened(self.client_address[0])
            return False
        log.warning("断った接続: %s(Host: %r)", self.client_address[0], self.headers.get("Host"))
        self.close_connection = True
        self._json({"error": "この端末・アドレスからは開けません。"}, HTTPStatus.FORBIDDEN)
        return True

    def do_POST(self):  # noqa: N802
        if self._refused():
            return
        origin = urlsplit(self.headers.get("Origin") or "")
        length = self.headers.get("Content-Length") or ""
        # ほかのサイトのページから送られたものは受け付けない(Origin はブラウザが付け、ページからは変えられない)
        if (origin.netloc != self.headers.get("Host") or self.headers.get_content_type() != "application/json"
                or not length.isdecimal() or int(length) > MAX_BODY):
            self.close_connection = True
            self._json({"error": "この操作は受け付けられません。"}, HTTPStatus.BAD_REQUEST)
            return
        path = urlsplit(self.path).path
        devices = self.server.devices
        try:
            request = json.loads(self.rfile.read(int(length)))
            if not isinstance(request, dict):
                raise BadRequest("データの形が正しくありません。")
            if path == "/api/pair":
                if not devices.pair(request.get("code")):
                    log.warning("端末の登録の番号が違います: %s", self.client_address[0])
                    raise BadRequest("番号が違います。PC の画面に出ている 6 桁の番号を入れてください。")
                log.info("端末を登録: %s", self.client_address[0])
                self._json({"can_draw": True}, cookie=f"{COOKIE}={devices.key}; Max-Age={COOKIE_SECONDS}; Path=/; HttpOnly; SameSite=Strict")
            elif path not in ("/api/drawing", "/api/update"):
                self._json({"error": "ページがありません。"}, HTTPStatus.NOT_FOUND)
            elif not devices.allowed(self.headers.get("Cookie")):
                self._json({"error": "この端末はまだ登録されていません。"}, HTTPStatus.UNAUTHORIZED)
            elif path == "/api/update":
                log.info("株価の更新(%r): %s", request.get("op"), self.client_address[0])
                self._json(change_update(self.server.updater, request))
            else:
                self._json(edit_drawing(request))
        except (BadRequest, UnicodeDecodeError, json.JSONDecodeError) as e:
            self._json({"error": str(e) if isinstance(e, BadRequest) else "データの形が正しくありません。"}, HTTPStatus.BAD_REQUEST)
        except NotFound as e:
            self._json({"error": str(e)}, HTTPStatus.NOT_FOUND)
        except Conflict as e:
            self._json({"error": str(e)}, HTTPStatus.CONFLICT)
        except ConnectionError:  # 受け取る途中で切れた(handle で記録する)
            raise
        except Exception:  # noqa: BLE001  ファイルに書けないなど
            log.exception("%s の処理に失敗しました", path)
            self._json({"error": "処理できませんでした。くわしくは PC の logs フォルダのログを見てください。"},
                       HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_GET(self):  # noqa: N802  名前は http.server の決まり
        if self._refused():
            return
        url = urlsplit(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        if url.path in STATIC_FILES:
            name, content_type = STATIC_FILES[url.path]
            self._send((WEB_DIR / name).read_bytes(), content_type)
            return
        try:
            result = self.server.updater.status() if url.path == "/api/update" else api(url.path, query)
        except NotFound as e:
            self._json({"error": str(e)}, HTTPStatus.NOT_FOUND)
        except Exception:  # noqa: BLE001  壊れたファイルなど。サーバーは止めず、くわしい内容はログに残す
            log.exception("%s の処理に失敗しました", url.path)
            self._json({"error": "データを読み込めませんでした。くわしくは PC の logs フォルダのログを見てください。"},
                       HTTPStatus.INTERNAL_SERVER_ERROR)
        else:
            if result is None:
                self._json({"error": "ページがありません。"}, HTTPStatus.NOT_FOUND)
            elif isinstance(result, bytes):
                # 版(v)が付いていれば、変わったときはアドレスも変わるので、ブラウザに覚えておいてもらう
                self._send(result, "image/png", cache="private, max-age=2592000, immutable" if "v" in query else "no-cache")
            else:
                if url.path == "/api/groups":
                    result["can_draw"] = self.server.devices.allowed(self.headers.get("Cookie"))
                self._json(result)

    def _json(self, data, status: HTTPStatus = HTTPStatus.OK, cookie: str | None = None) -> None:
        self._send(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                   "application/json; charset=utf-8", status, cookie)

    def _send(self, body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK, cookie: str | None = None,
              cache: str = "no-cache") -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:  # 読み込みの途中でブラウザが閉じられた
            pass

    def log_message(self, format, *args):  # noqa: A002
        pass  # 問い合わせごとの表示はしない


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows では True だと、同じポートで 2 つ目が起動できてしまう
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, address: tuple[str, int], devices: Devices):
        super().__init__(address, Handler)
        self.devices = devices
        self.updater = Updater()
        self.connections = Connections()

    def service_actions(self) -> None:  # serve_forever が 0.5 秒ごとに呼ぶ
        super().service_actions()
        self.connections.tick()

    def process_request(self, request, client_address) -> None:
        self.connections.tick()  # スリープから戻った直後の問い合わせでも、先に復帰を記録する
        super().process_request(request, client_address)


def addresses() -> list[str]:
    """ほかの端末から開くときの、この PC のアドレス。"""
    found = []
    try:  # ふだんの通信に使うアドレス(UDP の connect は相手を決めるだけで、何も送らない)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return [a for a in dict.fromkeys(found) if allowed_client(a) and not a.startswith("127.")]


def _selftest_update() -> None:
    """株価の更新(通信はしない。取得の関数を差し替えて、進み具合・結果・中止・二重の開始を確かめる)。"""
    real = core_update.run_update, core_update.stage_codes, STOCK_DATABASE_DIR, core_update.priority_targets
    go = threading.Event()
    asked = []  # 届いた priority_only

    def fake(codes, on_progress, cancel, on_priority_done, trigger, priority_only):
        asked.append(priority_only)
        on_progress("株価(残り)", 1, 2)
        if on_priority_done is not None:
            on_priority_done()
        go.wait(10)
        if cancel.is_set():
            raise GatherCancelled()
        result = core_update.UpdateResult()
        result.prices.results = {"1301": "[更新] 1 日分を追加", "0000": "[失敗] データを取得できません"}
        return result

    try:
        with tempfile.TemporaryDirectory() as directory:
            globals()["STOCK_DATABASE_DIR"] = Path(directory)
            core_update.run_update, core_update.stage_codes = fake, lambda stage: (["1301", "0000"], "")
            updater = Updater()
            assert updater.status()["state"] == "idle"
            for cancelled in (False, True):
                go.clear()
                updater.start()
                try:
                    updater.start()
                except Conflict:
                    pass
                else:
                    raise AssertionError("二重に始められる")
                if cancelled:
                    updater.stop()
                    assert updater.status()["cancelling"]
                go.set()
                updater.thread.join(10)
                status = updater.status()
                assert status["state"] == ("cancelled" if cancelled else "done"), status
                assert status["finished_at"] and status["priority_done"] and status["done"] == 1
                assert [f["reason"] for f in status["failures"]] == ([] if cancelled else ["データを取得できません"])
            for priority, state in ((["1301"], "done"), ([], "error")):  # 対象を選ぶ。銘柄がなければ始めない
                core_update.priority_targets = lambda codes, priority=priority: priority
                change_update(updater, {"op": "start", "target": "priority"})
                updater.thread.join(10)
                status = updater.status()
                assert (status["state"], status["target"], status["priority_done"]) == (state, "priority", False), status
            assert asked == [False, False, True], asked
            try:
                change_update(updater, {"op": "start", "target": "x"})
            except BadRequest:
                pass
            else:
                raise AssertionError("知らない対象で始められる")
    finally:
        (core_update.run_update, core_update.stage_codes, globals()["STOCK_DATABASE_DIR"],
         core_update.priority_targets) = real


def _selftest_connections() -> None:
    """切断と再開の記録(時計を差し替えて、出る行を確かめる)。最後に、本物の接続を途中で切る。"""
    now, lines = [1_000_000.0], []
    book = Connections(lambda: now[0], lambda text, flush: lines.append(text.split("  ", 1)[1]))

    def after(seconds: float) -> list[str]:
        now[0] += seconds
        lines.clear()
        return lines

    phone = "192.168.1.20"
    book.tick()
    book.opened(phone)
    after(0.5)
    book.tick()
    assert lines == []
    book.disconnected(phone)
    book.disconnected(phone)       # 同時に何本切れても 1 行
    book.disconnected("8.8.8.8")   # 断る相手は出さない
    assert lines == [f"Disconnected  {phone}"]
    after(20)
    book.opened(phone)
    book.opened(phone)
    assert lines == [f"Resumed       {phone} (after 20s)"]
    book.tick()
    after(3 * 3600 + 300)
    book.tick()
    book.disconnected(phone)       # スリープで切れた分は、スリープの行にまとめる
    book.opened(phone)
    assert lines == ["Disconnected  PC went to sleep", "Resumed       PC woke up (after 3h 5m)",
                     f"Resumed       {phone} (after 3h 5m)"]

    with tempfile.TemporaryDirectory() as directory:
        server = Server(("127.0.0.1", 0), Devices(Path(directory) / "web_key.json"))
    lines, written = [], threading.Event()
    server.connections.show = lambda text, flush: (lines.append(text), written.set())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with socket.create_connection(server.server_address) as s:
            s.sendall(b"GET / HT")
            time.sleep(0.2)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0))
        # SO_LINGER が 0 秒だと、閉じたときに RST を送る(相手には ConnectionResetError になる)
        assert written.wait(5) and lines[0].endswith("Disconnected  127.0.0.1"), lines
        written.clear()
        with socket.create_connection(server.server_address) as s:
            s.sendall(b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n")
            assert s.recv(100).startswith(b"HTTP/1.0 200")
        assert written.wait(5) and "Resumed       127.0.0.1" in lines[1], lines
    finally:
        server.shutdown()
        server.server_close()


def _selftest() -> None:
    for address in ("127.0.0.1", "192.168.1.20", "10.0.0.5", "100.101.102.103"):
        assert allowed_client(address), address
    for address in ("8.8.8.8", "100.63.0.1", "100.128.0.1", "", "abc"):
        assert not allowed_client(address), address
    for host in ("192.168.1.20:8765", "localhost:8765", "my-pc:8765", "macbook.local", "my-pc.tail1234.ts.net"):
        assert allowed_host(host), host
    for host in (None, "", "example.com", "192.168.1.20.example.com", "ts.net.example.com", "8.8.8.8", "[::1"):
        assert not allowed_host(host), host
    assert all((WEB_DIR / name).is_file() for name, _ in STATIC_FILES.values())
    assert api("/settings.json", {}) is None and "/../settings.json" not in STATIC_FILES
    for code, mode in (("../settings", USER_SINGLE), ("", USER_SINGLE), ("7203", ""), ("7203", "../single")):
        try:
            thumbnail(code, mode)
        except NotFound:
            continue
        raise AssertionError((code, mode))
    # 図形: 未来の点の位置と、直したときに動かしていない点の日付が残ること
    index = pd.bdate_range("2026-01-05", periods=30)
    trend = {"type": "trend", "color": "#2962ff", "points": [["2026-01-07", 100.0], [f"{index[-1]:%Y-%m-%d}", 130.0, 5, "日足"]]}
    daily = TimeAxis(index, index, "日足", False)
    (shown,) = _drawings([trend], daily)
    assert shown["points"] == [(2, 100.0), (34, 130.0)] and shown["id"] == drawing_id(trend)
    assert _new_drawing({"type": "trend", "color": "#2962ff", "points": [[2, 100], [34, 130]]}, daily, None) == trend
    weeks = resample(pd.DataFrame(1.0, index=index, columns=["Open", "High", "Low", "Close", "Volume"]), "W")
    weekly = TimeAxis(index, weeks.index, "週足", False)
    (shown,) = _drawings([trend], weekly)
    moved = _new_drawing(shown | {"points": [shown["points"][0], (3, 120)]}, weekly, parse_drawing(trend))
    assert moved["points"] == [["2026-01-07", 100.0], ["2026-01-26", 120.0]]
    for points in ([[0, 1]], [[0, "x"], [1, 2]], [[0.5, 1], [1, 2]], [[0, float("nan")], [1, 2]], None):
        try:
            _new_drawing({"type": "trend", "color": "#2962ff", "points": points}, daily, None)
        except BadRequest:
            continue
        raise AssertionError(points)
    _selftest_update()
    _selftest_connections()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "web_key.json"
        devices = Devices(path)
        assert devices.pair(devices.code) and not devices.pair("x") and not devices.pair(None)
        assert devices.allowed(f"a=b; {COOKIE}={devices.key}") and not devices.allowed(f"{COOKIE}=x") and not devices.allowed(None)
        assert Devices(path).key == devices.key
        devices.failures = PAIR_TRIES
        try:
            devices.pair(devices.code)
        except BadRequest:
            pass
        else:
            raise AssertionError("間違いが続いた後も登録できる")
    print("fina_web: セルフテスト OK")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="ウォッチリストとチャートを、スマホなどのブラウザで見る")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"ポート番号(既定 {DEFAULT_PORT})")
    parser.add_argument("--local", action="store_true", help="この PC のブラウザだけで見る")
    parser.add_argument("--test", action="store_true", help="セルフテスト")
    args = parser.parse_args(argv)
    if args.test:
        _selftest()
        return 0
    core_log.setup("fina_web")
    try:
        server = Server(("127.0.0.1" if args.local else "0.0.0.0", args.port), Devices())
    except (OSError, OverflowError) as e:
        print(f"ポート {args.port} で起動できません(すでに起動しているか、ほかのプログラムが使っています): {e}")
        return 1
    print(f"ToreCan web v{__version__} を起動しました。ブラウザで次のアドレスを開いてください。")
    print(f"  この PC        http://localhost:{args.port}/")
    if not args.local:
        for address in addresses():
            place = "外出先(Tailscale)" if ipaddress.ip_address(address) in TAILSCALE else "同じ Wi-Fi の端末"
            print(f"  {place}  http://{address}:{args.port}/")
        print("同じ Wi-Fi にいる人は誰でも見られます。公共の Wi-Fi では使わないでください。")
    print(f"図形を描く・株価を更新する端末の登録番号  {server.devices.code}  (端末で最初に「描く」か「更新を始める」を押したときに入れます。人に教えないでください)")
    print("終わるときは Ctrl+C を押してください。")
    log.info("Web サーバーを起動(ポート %d%s)", args.port, "、この PC だけ" if args.local else "")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.updater.close()
        server.server_close()
        log.info("Web サーバーを終了")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
