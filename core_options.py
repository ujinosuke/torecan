"""JPX が公開しているオプション理論価格等情報(CSV)を、毎日自分の PC に貯める。GUI を含まない部分。

オプション練習用シミュレーターで、実際の終値を使った練習をするためのデータ。
JPX のページに載っているのは直近の約 2 か月分だけで、古いものは消えていくので、先に貯めておく。
    ページ    https://www.jpx.co.jp/markets/derivatives/option-price/index.html(毎営業日 16:45 ごろに更新)
    項目の説明 https://www.jpx.co.jp/markets/derivatives/option-price/01.html
保存先    option_database/O20261230.csv.gz(データフォルダの中。stock_database と並ぶ。O + 取引日)
          JPX の CSV を、中身を変えずに gzip で縮めたもの(1 日 4 MB ほど → 0.5 MB ほど。1 年で 120 MB ほど)。
          日経225オプション(NK225E)・日経225ミニオプション(NK225MWE)のほか、ほかの指数・かぶオプなども入っている
CSV の列  見出しの行はなく、17 列。商品コード, 種類, 限月, 権利行使価格, 予備,
          プット(銘柄コード, 終値, 予備, 理論価格, ボラティリティ), コール(同じ 5 列), 原資産の終値, 基準ボラティリティ
          取引がなかった銘柄の終値は 0

取り方    掲載の一覧(JSON)を 1 回読み、まだ持っていない日の CSV だけを、INTERVAL 秒ずつ空けて古い順に取る。
          初回は約 2 か月分(50 ファイルほど。数分)、そのあとは 1 日 1 ファイル。持っている日は取り直さない。
          続けて MAX_FAILURES 回失敗したら、その回はやめる(次の更新で続きから取る)。
データ更新(core_update.py)の、東証の分が入る段階(jp・all)の最後に動く。取れなくても株価の更新の失敗には数えない。

取り扱い  JPX のサイトの利用条件(https://www.jpx.co.jp/term-of-use/)は、許諾のない二次利用・再配信を禁じ、
          高頻度・高負荷につながる自動取得を控えるよう求めている。自分だけで使い、貯めたデータを GitHub に含めない
          (option_database/ は .gitignore に入れてある)・人に渡さない。INTERVAL を短くしない。

使い方:
    python core_options.py            # まだ持っていない日の分を取る
    python core_options.py --status   # 貯めた日数と期間を表示する(通信しない)
    python core_options.py --test     # 自己テスト(通信しない)
"""

import argparse
import gzip
import logging
import os
import re
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import requests

from core_settings import data_root

OPTION_DATABASE_DIR = data_root() / "option_database"
SITE = "https://www.jpx.co.jp"
LIST_URL = SITE + "/automation/markets/derivatives/option-price/json/option_theoretical_price.json"
# 一覧に載るファイルの場所。形が違うものは取らない
FILE_PATTERN = re.compile(r"/automation/markets/derivatives/option-price/files/ose(\d{8})tp\.csv")
SAVED_PATTERN = re.compile(r"O(\d{8})\.csv\.gz")
HEADERS = {"User-Agent": "Mozilla/5.0 (ToreCan; personal use)"}
TIMEOUT = 60       # 秒
INTERVAL = 3.0     # CSV を 1 つ取るごとに空ける秒数(相手のサーバーに負荷をかけないため)
MAX_FAILURES = 3   # 続けて失敗したら、その回はやめる回数
COLUMNS = 17       # CSV の列の数
NIKKEI_CODE = b"NK225E "  # 日経225オプションの行の始まり(どの営業日にも必ずある)
log = logging.getLogger("core_options")


@dataclass
class OptionsResult:
    """1 回の取得の結果。"""
    saved: list[date] = field(default_factory=list)
    failed: list[date] = field(default_factory=list)
    error: str = ""          # 取れなかった理由(最後のもの)
    cancelled: bool = False

    @property
    def problem(self) -> bool:
        return bool(self.error)


def day_path(day: date, directory: Path | None = None) -> Path:
    """その取引日の保存先。"""
    return (directory or OPTION_DATABASE_DIR) / f"O{day:%Y%m%d}.csv.gz"


def saved_days(directory: Path | None = None) -> list[date]:
    """貯めてある取引日(古い順)。"""
    days = []
    for path in (directory or OPTION_DATABASE_DIR).glob("O*.csv.gz"):
        if match := SAVED_PATTERN.fullmatch(path.name):
            days.append(datetime.strptime(match.group(1), "%Y%m%d").date())
    return sorted(days)


def parse_list(data) -> dict[date, str]:
    """掲載の一覧(JSON)を {取引日: CSV の URL} にする(古い順)。1 つも読めなければ ValueError。"""
    rows = data.get("TableDatas") if isinstance(data, dict) else None
    found = {}
    for row in rows if isinstance(rows, list) else []:
        match = FILE_PATTERN.fullmatch(str(row.get("File", ""))) if isinstance(row, dict) else None
        if match:
            try:
                found[datetime.strptime(match.group(1), "%Y%m%d").date()] = SITE + match.group(0)
            except ValueError:
                continue
    if not found:
        raise ValueError("JPX の掲載の一覧を読めません(ページの形が変わった可能性があります)")
    return dict(sorted(found.items()))


def check_csv(content: bytes) -> None:
    """取った CSV が、途中で切れていない・別のページでないことを確かめる。おかしければ ValueError。"""
    lines = content.splitlines()
    if not content.endswith(b"\n") or any(line.count(b",") != COLUMNS - 1 for line in lines if line.strip()):
        raise ValueError("CSV の形が違います(途中で切れたか、JPX が形を変えた可能性があります)")
    if not any(line.startswith(NIKKEI_CODE) for line in lines):
        raise ValueError("CSV に日経225オプションの行がありません")


def save_day(day: date, content: bytes, directory: Path | None = None) -> Path:
    """CSV を gzip で縮めて保存する(.tmp に書いてから置き換える)。"""
    path = day_path(day, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(gzip.compress(content))
    os.replace(temporary, path)
    return path


def _get(url: str) -> requests.Response:
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response


def _reason(e: Exception) -> str:
    """失敗の理由の短い文。"""
    if isinstance(e, requests.HTTPError) and e.response is not None:
        return f"JPX のサイトがエラーを返しました(HTTP {e.response.status_code})"
    if isinstance(e, (requests.ConnectionError, requests.Timeout)):  # 原文は長いので、ログだけに残す
        return "JPX のサイトと通信できません"
    return str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"


def update_options(on_progress: Callable[[int, int], None] | None = None, cancel: threading.Event | None = None,
                   directory: Path | None = None) -> OptionsResult:
    """まだ持っていない日の CSV を取って保存する。通信・保存の失敗では例外を出さず、結果の error に理由を入れる。

    同時に 2 つ動かさない(データ更新からは gather.lock を持ったまま呼ぶ)。
    """
    result = OptionsResult()
    cancel = cancel or threading.Event()
    try:
        listed = parse_list(_get(LIST_URL).json())
    except (requests.RequestException, ValueError) as e:
        result.error = _reason(e)
        log.warning("オプション価格の一覧を取れません: %s: %s", type(e).__name__, e)
        return result
    have = set(saved_days(directory))
    targets = [day for day in listed if day not in have]
    if on_progress is not None:
        on_progress(0, len(targets))
    streak = 0
    for number, day in enumerate(targets, start=1):
        if cancel.wait(INTERVAL):  # 一覧や前の CSV から間を空ける。中止されたらすぐ抜ける
            result.cancelled = True
            break
        try:
            content = _get(listed[day]).content
            check_csv(content)
            save_day(day, content, directory)
        except (requests.RequestException, ValueError, OSError) as e:
            result.failed.append(day)
            result.error = _reason(e)
            log.warning("オプション価格 %s を取れません: %s: %s", day, type(e).__name__, e)
            streak += 1
            if streak >= MAX_FAILURES:
                break
        else:
            result.saved.append(day)
            streak = 0
        if on_progress is not None:
            on_progress(number, len(targets))
    if result.saved:
        log.info("オプション価格を保存: %d 日分(%s 〜 %s)", len(result.saved), result.saved[0], result.saved[-1])
    return result


def describe(saved: int, error: str) -> str:
    """結果の 1 行。出すことがなければ空(新しい分がなく、失敗もない)。"""
    if not saved and not error:
        return ""
    return f"オプション価格(JPX): {saved} 日分を保存" + (f"、取れない分あり — {error}" if error else "")


def status_text(directory: Path | None = None) -> str:
    """貯めた日数・期間・大きさの文。"""
    days = saved_days(directory)
    if not days:
        return "オプション価格はまだ貯めていません。"
    size = sum(day_path(day, directory).stat().st_size for day in days) / 1024 ** 2
    return f"オプション価格: {len(days):,} 日分({days[0]} 〜 {days[-1]}、{size:,.1f} MB) {directory or OPTION_DATABASE_DIR}"


def _self_test() -> None:
    """一覧の読み方・CSV の確かめ方・持っている日を飛ばすこと・失敗したときの動きを確かめる(通信しない)。"""
    import tempfile
    from unittest import mock

    def item(day: str) -> dict:
        return {"TradeDate": day, "File": f"/automation/markets/derivatives/option-price/files/ose{day}tp.csv"}

    row = (b"NK225E    ,OOP,202701  ,000000025000.000000,            ,132375018,0000001.0000,0000000.0,0000000.99,"
           b"1.687217,142375018,0000000.0000,0000000.0,0036069.17,0.855464,0061060.46,0.230100\r\n")
    days = [f"2026122{n}" for n in (8, 5, 4, 3, 2, 1)]  # 一覧は新しい順
    listing = {"TableDatas": [item(d) for d in days] + [{"File": "https://example.com/ose20261230tp.csv"}, None]}
    listed = parse_list(listing)
    assert [f"{d:%Y%m%d}" for d in listed] == days[::-1], listed
    for broken in ({}, [], {"TableDatas": []}, {"TableDatas": None}):
        try:
            parse_list(broken)
        except ValueError:
            continue
        raise AssertionError(broken)
    check_csv(row * 2)
    for bad in (b"", b"<html></html>\n", row + row[:40], row + row[:-2], row.replace(b"NK225E ", b"TOPIXE ")):
        try:
            check_csv(bad)
        except ValueError:
            continue
        raise AssertionError(bad)

    asked, bad_days = [], set()

    def fake_get(url, **_):
        asked.append(url)
        response = mock.Mock(content=row)
        response.json.return_value = listing
        if any(d in url for d in bad_days):
            raise requests.ConnectionError("つながりません")
        return response

    log.disabled = True
    with (tempfile.TemporaryDirectory() as name, mock.patch.object(requests, "get", fake_get),
          mock.patch.object(sys.modules[__name__], "INTERVAL", 0)):
        directory = Path(name) / "option_database"
        assert "まだ" in status_text(directory)
        save_day(date(2026, 12, 21), row, directory)
        bad_days = {"20261223"}  # 1 日だけ失敗しても、残りは続ける
        result = update_options(directory=directory)
        assert (len(result.saved), result.failed) == (4, [date(2026, 12, 23)]) and result.problem, result
        assert not any("20261221" in url for url in asked), asked  # 持っている日は取らない
        bad_days, asked[:] = set(), []
        result = update_options(directory=directory)               # 次の回に、抜けた日だけを取る
        assert result.saved == [date(2026, 12, 23)] and not result.problem and len(asked) == 2, (result, asked)
        assert gzip.decompress(day_path(date(2026, 12, 23), directory).read_bytes()) == row  # 中身は変えない
        assert update_options(directory=directory) == OptionsResult()
        assert status_text(directory).startswith("オプション価格: 6 日分(2026-12-21 〜 2026-12-28")
        assert not list(directory.glob("*.tmp"))
        empty, bad_days, asked[:] = Path(name) / "empty", set(days), []
        result = update_options(directory=empty)                   # 続けて失敗したらやめる
        assert len(result.failed) == MAX_FAILURES and len(asked) == 1 + MAX_FAILURES, (result, asked)
        bad_days = {"option_theoretical_price"}
        assert update_options(directory=empty).error == "JPX のサイトと通信できません"
        bad_days, stop = set(), threading.Event()
        stop.set()
        result = update_options(cancel=stop, directory=empty)
        assert result.cancelled and not result.saved
    log.disabled = False
    assert describe(0, "") == "" and describe(2, "") == "オプション価格(JPX): 2 日分を保存"
    print("core_options: すべての確認に通りました。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JPX のオプション理論価格等情報(CSV)を、自分の PC に貯める。")
    parser.add_argument("--status", action="store_true", help="貯めた日数と期間を表示する(通信しない)")
    parser.add_argument("--test", action="store_true", help="自己テスト(通信しない)")
    args = parser.parse_args(argv)
    if args.test:
        _self_test()
        return 0
    if args.status:
        print(status_text())
        return 0
    import core_log
    from core_gather import GATHER_LOCK
    from core_settings import acquire_lock, release_lock
    core_log.setup("core_options")
    if not acquire_lock(GATHER_LOCK):
        print("別の画面(ホーム・ブラウザ版・自動取得など)でデータ更新を実行中です。", file=sys.stderr)
        return 4
    try:
        result = update_options(on_progress=lambda done, total: print(f"  オプション価格: {done} / {total}", flush=True))
    except KeyboardInterrupt:
        print("中止しました(取れた分は保存してあります)。")
        return 130
    finally:
        release_lock(GATHER_LOCK)
    print(describe(len(result.saved), result.error) or "新しい分はありません。")
    print(status_text())
    return 2 if result.problem else 0


if __name__ == "__main__":
    sys.exit(main())
