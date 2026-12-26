"""スマホ・Mac などのブラウザで、ウォッチリストとチャートを見る(PC を自分専用の Web サーバーにする)。試作。

PC でこのプログラムを動かしている間、同じ Wi-Fi の端末や、Tailscale(VPN)でつないだ自分の端末のブラウザから見られる。
株価データ・ウォッチリスト・図形は、PC のファイルをそのまま読む(端末には何も保存しない)。
見るだけで、ウォッチリストや図形は変えない。株価の更新は、今までどおりホームの「データを更新」か自動取得で行う。

使い方:
    python fina_web.py                # 起動して、ブラウザで開くアドレスを表示する(終わるときは Ctrl+C)
    python fina_web.py --port 9000    # ポート番号を変える(既定は 8765)
    python fina_web.py --local        # この PC のブラウザだけで見る
    python fina_web.py --test         # 簡単なセルフテスト
設定の手順と注意点は docs/web-setup.md を参照。

つなげる相手:
    パスワードはまだない。家の中のアドレス(192.168.x.x など)と Tailscale のアドレス以外からの接続は断る。
    同じ Wi-Fi にいる人は誰でも見られるので、保有一覧・資産は出さない。インターネットには公開しないこと。
    名前(Host)も確かめる(外のサイトが、ブラウザを通してこのサーバーの中身を読むのを防ぐ)。

構成:
    画面        web/ フォルダ(HTML・CSS・JavaScript)。チャートは TradingView の Lightweight Charts(web/lib/)
    データ      /api/groups       グループの名前
                /api/group        グループの銘柄と、最新の終値・前日比
                /api/search       銘柄の検索
                /api/chart        足・移動平均線・ボリンジャーバンド・出来高・RSI・保存した図形
    計算はすべて core_ のプログラムを使い、値は gui_chart.py と同じになる。
"""

import argparse
import functools
import ipaddress
import json
import logging
import socket
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pandas as pd

import core_log
from core_chartstore import channel_lines, fib_lines, load_chart, parse_drawings, risk_reward
from core_gather import LISTED_STOCKS_DIR, load_saved, price_path_for, resolve_code
from core_indicators import BollingerBands, SMAEssential4, VolumeMA
from core_markets import (
    display_code, format_change, format_price, has_volume, is_crypto, is_rate, price_digits,
)
from core_monthly import load_monthly, monthly_bars, resample
from core_oscillators import RSI
from core_settings import APP_DIR, __version__, load_settings, market_colors, profit_colors
from core_stocks import load_listed, load_stock_names, search_stocks, stock_index
from core_timeaxis import TIMEFRAME_RULES, TimeAxis
from core_watchlist import FEATURED_LIST, featured_codes, load_groups, load_marks

DEFAULT_PORT = 8765
WEB_DIR = APP_DIR / "web"
SEARCH_LIMIT = 30      # 検索で返す銘柄の数
INITIAL_BARS = 120     # 最初に表示する足の本数(gui_chart と同じ)
RIGHT_MARGIN = 4       # 開いたときの右端の余白(足の本数。gui_chart と同じ)
FUTURE_BARS = 60       # 未来の余白に日付の目安を出す本数(遠い未来に図形があれば、そこまで延ばす)
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")  # Tailscale が端末に割り当てるアドレス
# 出してよいファイルだけを決めておく(ほかのファイルは、名前を工夫されても読めない)
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/lib/lightweight-charts.js": ("lib/lightweight-charts.standalone.production.js", "text/javascript; charset=utf-8"),
}
log = logging.getLogger("fina_web")


class NotFound(Exception):
    """見つからない銘柄・グループなど(理由を画面に出す)。"""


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


def group(name: str) -> list[dict]:
    codes = group_codes().get(name)
    if codes is None:
        raise NotFound(f"グループ「{name}」がありません。")
    return [quote(code) for code in codes]


# ---- チャート ----

def _values(series: pd.Series, digits: int) -> list:
    """JSON にできる値の並び(計算できない足は None)。"""
    return [None if pd.isna(v) else round(float(v), digits) for v in series]


def _lines(indicator, bars: pd.DataFrame, digits: int) -> list[dict]:
    """インジケーターの線(名前・色・太さ・値)。見た目は core_indicators の決まりのまま。"""
    values = indicator.compute(bars)
    return [{"label": style.label, "color": style.color, "width": style.width, "values": _values(values[column], digits)}
            for column, style in indicator.lines.items()]


def _drawing(code: str, drawing: dict, axis: TimeAxis) -> dict:
    """図形 1 つを、点を (足の番号, 価格) に直した形にする。線の位置など、計算の要るものもここで済ませる。"""
    xy = [(axis.position(p), p.price) for p in drawing["points"]]
    kind = drawing["type"]
    item = {"type": kind, "color": drawing["color"], "points": xy}
    if kind == "channel":
        item["lines"] = channel_lines(xy)
    elif kind == "fib":
        item["levels"] = [{"price": price, "label": f"{level * 100:g}%  {format_price(code, price)}"}
                          for level, price in fib_lines(xy)]
    elif kind in ("long", "short"):
        entry, target, stop = (y for _, y in xy)
        ratio = risk_reward(entry, target, stop)
        item["labels"] = [
            f"{'ロング' if kind == 'long' else 'ショート'} {format_price(code, entry)}"
            + (f"  リスクリワード比 {ratio:.2f}" if ratio is not None else ""),
            f"目標 {format_price(code, target)}  {format_change(code, target, entry)}",
            f"損切り {format_price(code, stop)}  {format_change(code, stop, entry)}",
        ]
    elif kind == "text":
        item["text"] = drawing["text"]
    return item


def chart(text: str, timeframe: str = "") -> dict:
    """チャートの表示に使うデータ一式。timeframe が空なら、PC で保存した足の種類(なければ既定)で出す。"""
    code = resolve_code(text)
    daily = load_saved(price_path_for(code)) if code else None
    daily = daily.dropna() if daily is not None else None
    if daily is None or daily.empty:
        raise NotFound(f"{display_code(code) if code else text} の株価データがありません。PC の「データを更新」で取得してください。")
    settings = load_settings()
    saved = load_chart(code) or {}
    display = dict(settings.chart_defaults)
    if isinstance(saved.get("display"), dict):
        display.update(saved["display"])
    if timeframe not in TIMEFRAME_RULES:
        timeframe = display.get("timeframe")
        timeframe = timeframe if isinstance(timeframe, str) and timeframe in TIMEFRAME_RULES else "日足"

    bars = resample(daily, TIMEFRAME_RULES[timeframe])
    if timeframe == "月足":
        bars = monthly_bars(code, bars, load_monthly(code))
    axis = TimeAxis(daily.index, bars.index, timeframe, is_crypto(code))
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
        "drawings": [_drawing(code, d, axis) for d in drawings],
    }
    if has_volume(code) and (bars["Volume"] > 0).any():
        result["volume"] = {"values": _values(bars["Volume"], 0), "ma": _lines(VolumeMA(), bars, 0)[0]}
    return result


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
    """データの問い合わせ 1 つ。知らないパスは None。"""
    if path == "/api/groups":
        up, down = profit_colors(load_settings())
        return {"version": __version__, "up": up, "down": down, "groups": [
            {"name": name, "count": len(codes)} for name, codes in group_codes().items()]}
    if path == "/api/group":
        return group(query.get("name", ""))
    if path == "/api/search":
        return search(query.get("q", ""))
    if path == "/api/chart":
        return chart(query.get("code", ""), query.get("timeframe", ""))
    return None


class Handler(BaseHTTPRequestHandler):
    """GET だけに答える(ファイルを変える操作は受け付けない)。"""

    server_version = "ToreCan"
    sys_version = ""
    timeout = 30  # つないだまま何も送ってこない相手を待つ秒数

    def do_GET(self):  # noqa: N802  名前は http.server の決まり
        if not allowed_client(self.client_address[0]) or not allowed_host(self.headers.get("Host")):
            log.warning("断った接続: %s(Host: %r)", self.client_address[0], self.headers.get("Host"))
            self._json({"error": "この端末・アドレスからは開けません。"}, HTTPStatus.FORBIDDEN)
            return
        url = urlsplit(self.path)
        if url.path in STATIC_FILES:
            name, content_type = STATIC_FILES[url.path]
            self._send((WEB_DIR / name).read_bytes(), content_type)
            return
        try:
            result = api(url.path, {key: values[0] for key, values in parse_qs(url.query).items()})
        except NotFound as e:
            self._json({"error": str(e)}, HTTPStatus.NOT_FOUND)
        except Exception:  # noqa: BLE001  壊れたファイルなど。サーバーは止めず、くわしい内容はログに残す
            log.exception("%s の処理に失敗しました", url.path)
            self._json({"error": "データを読み込めませんでした。くわしくは PC の logs フォルダのログを見てください。"},
                       HTTPStatus.INTERNAL_SERVER_ERROR)
        else:
            if result is None:
                self._json({"error": "ページがありません。"}, HTTPStatus.NOT_FOUND)
            else:
                self._json(result)

    def _json(self, data, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._send(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                   "application/json; charset=utf-8", status)

    def _send(self, body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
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
    # 図形: 平行チャンネルの線と、未来の点の位置
    index = pd.bdate_range("2026-01-05", periods=30)
    axis = TimeAxis(index, index, "日足", False)
    saved = [{"type": "channel", "color": "#2962ff", "points": [["2026-01-05", 100], ["2026-01-19", 110], ["2026-01-12", 120]]},
             {"type": "trend", "color": "#2962ff", "points": [["2026-01-05", 100], [f"{index[-1]:%Y-%m-%d}", 130, 5, "日足"]]}]
    channel, trend = (_drawing("7203", d, axis) for d in parse_drawings(saved))
    assert channel["lines"][1][0] == (0, 115.0) and trend["points"][1] == (34, 130.0)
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
        server = Server(("127.0.0.1" if args.local else "0.0.0.0", args.port), Handler)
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
    print("終わるときは Ctrl+C を押してください。")
    log.info("Web サーバーを起動(ポート %d%s)", args.port, "、この PC だけ" if args.local else "")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        log.info("Web サーバーを終了")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
