"""チャートの状態(表示の設定と図形)を、銘柄ごとのファイルに保存する(GUI を含まない部分)。

仕様は chart-state-spec.md を参照。
保存先はルートの charts フォルダで、1 銘柄 1 ファイル(charts/7203.json)。git 管理外。
どのプログラムからチャートを開いても、同じ銘柄なら同じ図形・表示になるよう、gui_chart.py の ChartFrame が使う。
何も覚えることがない銘柄(図形がなく、表示も既定のまま)はファイルを作らない。

ファイルの形:
    {"version": 1, "code": "7203",
     "display": {"timeframe": "週足", "bollinger": false, "volume": true, "oscillator_on": true, "oscillator": "RSI",
                 "condition_on": false, "condition": "...", "crosshair": false},
     "drawings": [{"type": "trend", "color": "#2962ff", "points": [["2026-03-02", 3120.0], ...]}],
     "updated": "2026-11-18T22:10:00"}
図形の点は [日付, 価格]。最新の足より右(未来)の点は [基準の足の日付, 価格, 何本先か, 足の種類](core_timeaxis.Point)。
文字のメモ(text)は、内容を "text" の項目に入れる。
PC のチャート(gui_chart.py)とブラウザ版(fina_web.py)が同じ銘柄に同時に描いても図形が消えないよう、図形の保存は
update_chart() で「ファイルを読み直す → 変えた分だけを反映する(merge_drawings)→ 書く」を、ロックの中で行う。
display がない・欠けている項目は、ToreCan の設定のチャートの既定を使う(確かめるのは gui_chart の側)。
"""

import contextlib
import json
import math
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pandas as pd

from core_settings import APP_DIR, replace_file
from core_timeaxis import MAX_AHEAD, TIMEFRAME_RULES, Point

CHART_DIR = APP_DIR / "charts"
FORMAT_VERSION = 2  # 2: 未来の点と、フィボナッチ・ロング・ショート・メモを足した(1 のファイルもそのまま読める)
# ファイル名に使えるコード(銘柄コード・ETF・米国の U_AAPL・U_BRK-B など)
CODE_PATTERN = re.compile(r"[0-9A-Z][0-9A-Z_\-]{0,15}")
COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}")  # tkinter と matplotlib の両方で使える色の形
# 図形の種類 -> 持っている点の数(パスは MIN_PATH_POINTS 以上なら何点でも)
POINT_COUNTS = {"hline": 1, "vline": 1, "trend": 2, "rect": 2, "channel": 3, "path": None,
                "fib": 2, "long": 3, "short": 3, "text": 1}
MIN_PATH_POINTS = 2
POSITION_KINDS = ("long", "short")  # 点は エントリー・目標・損切り の順。目標と損切りの横の位置(右端)は同じ
# 図形の色の候補(チャートとブラウザ版で共通)。先頭が最初の色
DRAW_COLORS = ("#2962ff", "#f23645", "#089981", "#ff9800", "#9c27b0", "#131722")
LOCK_NAME = ".lock"   # 図形の保存のロックファイル(charts フォルダの中)
LOCK_SECONDS = 3.0    # ロックを待つ秒数
LOCK_STALE = 10.0     # これより古いロックファイルは、落ちて残ったものとみなす(秒)
_thread_lock = threading.Lock()  # 同じプログラムの中のスレッドどうし(ブラウザ版は問い合わせごとに別のスレッド)
FIB_LEVELS = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0)  # フィボナッチの割合。終点が 0、始点が 1


def chart_path(code: str) -> Path | None:
    """銘柄のファイルの場所。ファイル名に使えないコードは None(保存しない)。"""
    return CHART_DIR / f"{code}.json" if CODE_PATTERN.fullmatch(code or "") else None


def load_chart(code: str) -> dict | None:
    """銘柄のファイルを読む。ない・壊れているときは None(既定の状態で表示する)。"""
    path = chart_path(code)
    if path is None or not path.exists():
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def chart_mtime(code: str) -> float | None:
    """銘柄のファイルの更新時刻(ほかのウィンドウが書き換えたかを確かめるのに使う)。ファイルがなければ None。"""
    path = chart_path(code)
    try:
        return path.stat().st_mtime if path is not None else None
    except OSError:
        return None


def save_chart(code: str, display: dict | None, drawings: list[dict]) -> None:
    """銘柄のファイルに保存する。.tmp に書いて置き換える(途中で止まっても元のファイルが壊れない)。"""
    path = chart_path(code)
    if path is None:
        return
    CHART_DIR.mkdir(exist_ok=True)
    data = {"version": FORMAT_VERSION, "code": code}
    if display is not None:
        data["display"] = display
    data["drawings"] = drawings
    data["updated"] = datetime.now().isoformat(timespec="seconds")
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    replace_file(temporary, path)


@contextlib.contextmanager
def _locked():
    """図形の読み直しと保存の間、ほかのプログラムを待たせる。取れなければ OSError(呼び出し側で画面に出す)。"""
    CHART_DIR.mkdir(exist_ok=True)
    path = CHART_DIR / LOCK_NAME
    with _thread_lock:
        limit = time.monotonic() + LOCK_SECONDS
        while True:
            try:
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except (FileExistsError, PermissionError):  # Windows では、消している途中のファイルは PermissionError
                with contextlib.suppress(OSError):
                    if time.time() - path.stat().st_mtime > LOCK_STALE:
                        path.unlink()
                        continue
            if time.monotonic() > limit:
                raise OSError("ほかの画面が図形を保存中です。もう一度試してください。")
            time.sleep(0.02)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                path.unlink()


_KEEP = object()  # update_chart で、表示の設定をファイルのまま残す印


def update_chart(code: str, change: Callable[[list[dict]], list[dict]], display=_KEEP) -> list[dict]:
    """ファイルを読み直し、change(保存されている図形) の戻り値を保存する。保存した図形(JSON の形)を返す。

    display を渡せば表示の設定も書き換える(None なら既定のまま = 書かない)。渡さなければファイルのまま残す。
    図形も表示もなくなれば、ファイルを消す。読み書きできないときは OSError。change の例外はそのまま投げ、何も保存しない。
    """
    path = chart_path(code)
    if path is None:
        raise OSError(f"{code} の図形は保存できません。")
    with _locked():
        data = {}
        try:  # load_chart と違い、読めないだけのときに「図形なし」とみなして上書きしない
            saved = json.loads(path.read_text(encoding="utf-8"))
            data = saved if isinstance(saved, dict) else {}
        except FileNotFoundError:
            pass
        except ValueError:  # 壊れたファイルは作り直す
            pass
        drawings = change(serialize_drawings(parse_drawings(data.get("drawings"))))
        if display is _KEEP:
            display = data["display"] if isinstance(data.get("display"), dict) else None
        if drawings or display:
            save_chart(code, display or None, drawings)
        else:
            delete_chart(code)
    return drawings


def drawing_id(saved: dict) -> str:
    """図形(JSON の形)の中身から決まる名前。同じ中身の図形は同じ名前になる。"""
    return json.dumps(saved, ensure_ascii=False, sort_keys=True)


def merge_drawings(base: list[dict], ours: list[dict], theirs: list[dict]) -> list[dict]:
    """自分の変更だけを、いま保存されている図形に反映する(どれも JSON の形)。

    base: 最後に読み書きしたときの図形、ours: 自分の画面の図形、theirs: いまファイルにある図形。
    base から消えたものを theirs から消し、ours で増えたものを足す(動かした図形は「消して足す」になる)。
    両方で同じ図形を動かしたときは、両方の図形が残る(どちらかを黙って消さない)。
    """
    if theirs == base:
        return ours
    added = {}  # 図形の名前 -> 残っている数(同じ図形が複数あることもある)
    for drawing in ours:
        added[drawing_id(drawing)] = added.get(drawing_id(drawing), 0) + 1
    removed = {}
    for drawing in base:
        key = drawing_id(drawing)
        if added.get(key):
            added[key] -= 1
        else:
            removed[key] = removed.get(key, 0) + 1
    merged = []
    for drawing in theirs:
        key = drawing_id(drawing)
        if removed.get(key):
            removed[key] -= 1
        else:
            merged.append(drawing)
    for drawing in reversed(ours):  # 同じ図形があれば、後から足した方を新しいものとみなす
        key = drawing_id(drawing)
        if added.get(key):
            added[key] -= 1
            merged.append(drawing)
    return merged


def is_hex_color(value) -> bool:
    """"#2962ff" の形の色か。"""
    return isinstance(value, str) and COLOR_PATTERN.fullmatch(value) is not None


def _parse_point(saved) -> Point:
    """保存されていた点 1 つ。使えない値なら ValueError・TypeError。"""
    date, price = pd.Timestamp(saved[0]), float(saved[1])
    if pd.isna(date) or not math.isfinite(price):
        raise ValueError(saved)
    if len(saved) == 2:
        return Point(date, price)
    ahead, timeframe = saved[2:]
    if type(ahead) is not int or not 1 <= ahead <= MAX_AHEAD or timeframe not in TIMEFRAME_RULES:
        raise ValueError(saved)
    return Point(date, price, ahead, timeframe)


def parse_drawing(saved) -> dict | None:
    """保存されていた図形 1 つを {"type", "points": [Point, ...], "color"} に直す(メモは "text" も)。壊れていれば None。"""
    try:
        kind, color = saved["type"], saved["color"]
        points = [_parse_point(point) for point in saved["points"]]
        needed = POINT_COUNTS[kind]
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if not is_hex_color(color) or (len(points) != needed if needed else len(points) < MIN_PATH_POINTS):
        return None
    drawing = {"type": kind, "points": points, "color": color}
    if kind == "text":
        text = saved.get("text")
        if not isinstance(text, str) or not text.strip():
            return None
        drawing["text"] = text
    return drawing


def parse_drawings(saved) -> list[dict]:
    """保存されていた図形のリスト。壊れた図形は飛ばす。"""
    return [d for d in map(parse_drawing, saved if isinstance(saved, list) else []) if d]


def serialize_drawings(drawings: list[dict]) -> list[dict]:
    """図形を JSON に保存できる形にする。"""
    result = []
    for d in drawings:
        points = [[f"{p.date:%Y-%m-%d}", float(p.price)] + ([p.ahead, p.timeframe] if p.ahead else [])
                  for p in d["points"]]
        item = {"type": d["type"], "color": d["color"], "points": points}
        if d["type"] == "text":
            item["text"] = d["text"]
        result.append(item)
    return result


def fib_lines(xy: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """フィボナッチの (割合, 価格) のリスト。終点(2 点目)が 0、始点(1 点目)が 1。"""
    (_, start), (_, end) = xy
    return [(level, end + (start - end) * level) for level in FIB_LEVELS]


def risk_reward(entry: float, target: float, stop: float) -> float | None:
    """リスクリワード比(目標までの幅 ÷ 損切りまでの幅)。損切りの幅がなければ None。"""
    return abs(target - entry) / abs(entry - stop) if entry != stop else None


def channel_lines(xy: list[tuple[float, float]]):
    """平行チャンネルの 3 点から、基準線と平行線の両端を返す(チャートとサムネイルで共通に使う)。

    1・2 点目が基準線。平行線は基準線と同じ傾きで、3 点目を通る。
    """
    (x0, y0), (x1, y1), (x2, y2) = xy
    base_at_x2 = y0 + (y1 - y0) * (x2 - x0) / (x1 - x0) if x1 != x0 else y0
    offset = y2 - base_at_x2
    return ((x0, y0), (x1, y1)), ((x0, y0 + offset), (x1, y1 + offset))


def delete_chart(code: str) -> None:
    """銘柄のファイルを消す(図形がなく、表示も既定に戻ったとき)。"""
    path = chart_path(code)
    if path is not None and path.exists():
        path.unlink()


def migrate_drawings(drawings_by_code: dict) -> int:
    """前の版の watchlist.json にまとめて入っていた図形を、銘柄ごとのファイルに書き出す。

    ファイルがまだない銘柄だけ書く(表示は書かない = 既定)。書いた銘柄の数を返す。
    """
    count = 0
    for code, drawings in drawings_by_code.items() if isinstance(drawings_by_code, dict) else []:
        if not isinstance(code, str) or not isinstance(drawings, list) or not drawings:
            continue
        if chart_path(code) is None or load_chart(code) is not None:
            continue
        save_chart(code, None, drawings)
        count += 1
    return count


def _selftest() -> None:
    import tempfile

    global CHART_DIR
    a, b, c, d = ({"type": "hline", "color": "#2962ff", "points": [["2026-12-01", float(p)]]} for p in (1, 2, 3, 4))
    assert merge_drawings([a, b], [a, b, c], [a, b]) == [a, b, c]           # ほかに変更なし
    assert merge_drawings([a], [a, c], [a, d]) == [a, d, c]                 # 両方で追加
    assert merge_drawings([a, b], [a], [a, b, d]) == [a, d]                 # 自分が消し、相手が足した
    assert merge_drawings([a, b], [a, b, c], [a]) == [a, c]                 # 相手が消し、自分が足した
    assert merge_drawings([a], [c], [d]) == [d, c]                          # 両方で動かした: 両方残る
    assert merge_drawings([a, a], [a], [a, a, b]) == [a, b]                 # 同じ図形は 1 つだけ消す
    original = CHART_DIR
    with tempfile.TemporaryDirectory() as directory:
        CHART_DIR = Path(directory) / "charts"
        try:
            assert update_chart("7203", lambda old: old + [a], {"timeframe": "週足"}) == [a]
            assert update_chart("7203", lambda old: old + [b]) == [a, b]
            assert load_chart("7203")["display"] == {"timeframe": "週足"}  # 表示は残る
            update_chart("7203", lambda old: [], None)
            assert not chart_path("7203").exists()
            threads = [threading.Thread(target=update_chart, args=("7203", lambda old, p=p: old + [
                {"type": "hline", "color": "#2962ff", "points": [["2026-12-01", float(p)]]}])) for p in range(20)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            assert len(load_chart("7203")["drawings"]) == 20  # 同時に足しても、1 つも消えない
            lock = CHART_DIR / LOCK_NAME
            lock.touch()
            os.utime(lock, (0, 0))  # 落ちて残ったロック
            assert len(update_chart("7203", lambda old: old[:1])) == 1 and not lock.exists()
        finally:
            CHART_DIR = original
    print("core_chartstore: セルフテスト OK")


if __name__ == "__main__":
    _selftest()
