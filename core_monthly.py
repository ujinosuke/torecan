"""月足を 20 年分(240 本)取得し、日足とは別のファイルに保存する(pico_26121902_monthly_20years.md)。

日足(stock_database。2016 年 1 月から)を月足にまとめると 130 本ほどしかなく、月足の 200 本移動平均線が出ない。
そこで月足だけを Yahoo から 20 年分取り、monthly_database フォルダに保存する(ファイル名は日足と同じ。T7203.tcan、
U_AAPL.tcan など。形式は日足と同じ TCAN 形式で、時間足だけ 1 か月。core_tcan.py)。

チャート(gui_chart.py)の月足は、今までどおり日足から作った足を使い、日足が始まる月より前の足だけを、
このファイルから足す(monthly_bars)。月足のファイルがない・取れない銘柄は、今までどおり日足だけで表示する。

更新(core_update.py のデータ更新・自動取得で、日足の後に呼ぶ。update_monthly):
    月足を取り直すのは、次のどれかの銘柄だけ(取り直すときは毎回 20 年分をまるごと取る)。
        - 月足のファイルがない
        - 日足の最終日の月が、月足のファイルの最後の足の月より新しい(新しい月に入った)
        - 今回の日足の更新で、日足を全期間取り直した(株式分割などで過去の値が変わった)
    日足がない銘柄・日足の最終日が 2 週間より前の銘柄(上場廃止・売買停止など)は取らない。
    月の途中の足は、取った時点のもの(チャートでは日足から作るので、表示には使わない)。
    取れなかった銘柄は記録するだけで、データ更新の失敗には数えない(日足の表示には影響しない)。

対象: Yahoo から取る銘柄(東証・米国・米国債の利回り・FX・コモディティ・暗号通貨)。日本国債の利回り(財務省)と
合成の指標(日経平均 ドル建て)は、Yahoo に月足がないので対象にしない。

使い方:
    python core_monthly.py 7203 U_AAPL   # 指定した銘柄の月足を取り直す
    python core_monthly.py --test        # 簡単なセルフテスト(取得はしない)
"""

import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd
import yfinance as yf

import core_tcan

from core_gather import (
    BATCH_INTERVAL, BATCH_SIZE, COLUMNS, PRICE_COLUMNS, RATE_SCALE_LIMIT, GatherCancelled, price_path_for, load_last_row,
    short_reason,
)
from core_markets import RATE_JP, price_file_name, is_synthetic, market_of, parse_code, yahoo_ticker
from core_settings import data_root

log = logging.getLogger("core_monthly")

MONTHLY_DATABASE_DIR = data_root() / "monthly_database"
YEARS = 20  # 取る年数(月足 240 本。200 本移動平均線に足りる)
STALE_DAYS = 14  # 日足の最終日がこれより前の銘柄は取らない(core_update.STALE_DAYS と同じ考え方)


def resample(daily: pd.DataFrame, rule: str | None) -> pd.DataFrame:
    """日足を週足("W")や月足("M")にまとめる。日付は期間の最初の取引日。rule が None なら日足のまま。

    チャート(gui_chart.py)とサムネイル(core_thumbnails.py)で共通に使う。
    """
    if rule is None:
        return daily
    grouped = daily.assign(Date=daily.index).groupby(daily.index.to_period(rule))
    return grouped.agg(
        {"Date": "first", "Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    ).set_index("Date")


def monthly_path_for(code: str) -> Path:
    """銘柄の月足のファイル("7203" -> monthly_database/T7203.tcan)。"""
    return MONTHLY_DATABASE_DIR / price_file_name(code)


def supported(code: str) -> bool:
    """月足を取る銘柄か(Yahoo にある銘柄。日本国債の利回りと合成の指標は除く)。"""
    return market_of(code) is not RATE_JP and not is_synthetic(code)


def start_date(today: date | None = None) -> str:
    """取得の開始日(20 年前の同じ月の 1 日)。"""
    today = today or date.today()
    return f"{today.year - YEARS}-{today.month:02d}-01"


def load_monthly(code: str) -> pd.DataFrame | None:
    """保存済みの月足(なければ・読めなければ None)。日付は月の 1 日。"""
    path = monthly_path_for(code)
    if not path.exists():
        return None
    try:
        df = core_tcan.read(path)
    except (OSError, ValueError, KeyError):
        return None
    return df if not df.empty else None


def monthly_bars(code: str, daily_bars: pd.DataFrame, monthly: pd.DataFrame | None = None) -> pd.DataFrame:
    """日足から作った月足(daily_bars)の前に、保存した月足のうち日足が始まる月より前の足を足す。

    月足のファイルがなければ daily_bars のまま。日足の範囲の足は変えない(日足と同じ値のまま)。
    monthly を渡せば、ファイルを読まずにそれを使う(チャートは銘柄を開いたときに 1 回だけ読む)。
    """
    monthly = load_monthly(code) if monthly is None else monthly
    if monthly is None or daily_bars.empty:
        return daily_bars
    first_month = daily_bars.index[0].to_period("M").to_timestamp()
    older = monthly.loc[monthly.index < first_month, COLUMNS].dropna(subset=["Close"])
    if older.empty:
        return daily_bars
    return pd.concat([older, daily_bars[COLUMNS]])


def clean(raw: pd.DataFrame, code: str) -> pd.DataFrame:
    """yfinance の 1 銘柄分の月足を、保存する形に整える(日付は月の 1 日。丸め方は日足と同じ)。"""
    market = market_of(code)
    df = raw[COLUMNS].dropna(subset=["Close"]).copy()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df.index = df.index.to_period("M").to_timestamp()  # 月の 1 日にそろえる
    df = df[~df.index.duplicated(keep="last")]
    df.index.name = "Date"
    df[PRICE_COLUMNS] = df[PRICE_COLUMNS].round({"fx": 6, "crypto": 8}.get(market.kind, 4))
    df["Volume"] = df["Volume"].fillna(0).round().astype("int64")
    if market.kind == "rate":  # 金利指数の 10 倍の表記を % にそろえる(日足と同じ)
        scaled = df["Close"] > RATE_SCALE_LIMIT
        df.loc[scaled, PRICE_COLUMNS] = (df.loc[scaled, PRICE_COLUMNS] / 10).round(4)
    return df


def download(codes: list[str], start: str) -> dict[str, pd.DataFrame]:
    """複数の銘柄の月足を、まとめて取る。取れない銘柄は空の DataFrame。"""
    tickers = [yahoo_ticker(code) for code in codes]
    raw = yf.download(tickers, start=start, interval="1mo", auto_adjust=False, actions=False,
                      group_by="ticker", progress=False, threads=True)
    available = set(raw.columns.get_level_values(0)) if not raw.empty else set()
    return {code: clean(raw[ticker], code) if ticker in available else pd.DataFrame(columns=COLUMNS)
            for code, ticker in zip(codes, tickers)}


@dataclass
class MonthlyResult:
    """月足の更新の結果。"""
    saved: list[str] = field(default_factory=list)    # 取り直して保存した銘柄
    failed: dict[str, str] = field(default_factory=dict)  # 取れなかった銘柄 -> 理由
    skipped: int = 0                                  # 取り直さなくてよかった銘柄数


def needs_update(code: str, refetched: bool = False, today: date | None = None) -> bool:
    """月足を取り直すか(ファイルがない・日足が新しい月に入った・日足を取り直した)。

    日足がない銘柄と、日足の最終日が STALE_DAYS 日より前の銘柄(上場廃止・売買停止など)は取らない
    (取れない銘柄を、更新のたびに問い合わせないため)。
    """
    daily_last = load_last_row(price_path_for(code))
    if daily_last is None or ((today or date.today()) - daily_last.name.date()).days > STALE_DAYS:
        return False
    if refetched:
        return True
    last = load_last_row(monthly_path_for(code))
    return last is None or daily_last.name.to_period("M") > last.name.to_period("M")


def fetch(codes: list[str], on_progress: Callable[[int, int], None] | None = None,
          cancel: threading.Event | None = None) -> MonthlyResult:
    """銘柄の月足を 20 年分取り直して保存する(BATCH_SIZE 銘柄ずつ)。中止されたら GatherCancelled。"""
    MONTHLY_DATABASE_DIR.mkdir(parents=True, exist_ok=True)
    result = MonthlyResult()
    start = start_date()
    for n, i in enumerate(range(0, len(codes), BATCH_SIZE)):
        if cancel is not None and cancel.is_set():
            raise GatherCancelled()
        if n:
            time.sleep(BATCH_INTERVAL)
        batch = codes[i:i + BATCH_SIZE]
        try:
            frames = download(batch, start)
        except Exception as e:  # noqa: BLE001  通信の失敗など。この分は失敗として次へ進む
            result.failed.update({code: short_reason(e) for code in batch})
            frames = {}
        for code, df in frames.items():
            if df.empty:
                result.failed[code] = "月足を取得できません"
                continue
            core_tcan.write(monthly_path_for(code), df, core_tcan.TF_MONTH)
            result.saved.append(code)
        if on_progress is not None:
            on_progress(min(i + BATCH_SIZE, len(codes)), len(codes))
    return result


def update_monthly(codes: list[str], refetched: set[str] = frozenset(),
                   on_progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None) -> MonthlyResult:
    """データ更新の後に呼ぶ。取り直しが必要な銘柄(needs_update)だけ、月足を取り直す。

    refetched: 今回の日足の更新で、全期間を取り直した銘柄(株式分割など)。
    """
    targets = [code for code in codes if supported(code) and needs_update(code, code in refetched)]
    if not targets:
        return MonthlyResult(skipped=len(codes))
    result = fetch(targets, on_progress, cancel)
    result.skipped = len(codes) - len(targets)
    if result.failed:
        log.warning("月足を取れなかった銘柄 %d(例 %s)", len(result.failed), "・".join(list(result.failed)[:5]))
    return result


def _selftest() -> None:
    """取得はしないセルフテスト。"""
    assert start_date(date(2026, 12, 19)) == "2006-12-01"
    assert supported("7203") and supported("U_AAPL") and not supported("R_JP10Y") and not supported("U_N225USD")
    # 日足の範囲は変えず、日足が始まる月より前の足だけを足す
    months = pd.date_range("2010-01-01", "2016-03-01", freq="MS")
    monthly = pd.DataFrame({c: 1.0 for c in COLUMNS}, index=months)
    daily_bars = pd.DataFrame({c: 2.0 for c in COLUMNS}, index=pd.to_datetime(["2016-01-04", "2016-02-01", "2016-03-01"]))
    merged = monthly_bars("7203", daily_bars, monthly)
    assert len(merged) == 72 + 3 and (merged.loc["2016"]["Close"] == 2.0).all() and (merged.loc["2015"]["Close"] == 1.0).all()
    assert monthly_bars("7203", daily_bars, monthly.iloc[0:0]) is daily_bars
    raw = pd.DataFrame({"Open": [1.0], "High": [2.0], "Low": [0.5], "Close": [1.5], "Adj Close": [1.5], "Volume": [None]},
                       index=pd.to_datetime(["2026-12-01"]))
    assert clean(raw, "7203")["Volume"].iloc[0] == 0
    print("core_monthly: セルフテスト OK")


def main(argv: list[str]) -> int:
    if argv == ["--test"]:
        _selftest()
        return 0
    if not argv:
        print(__doc__)
        return 1
    codes = [parse_code(text) for text in argv]
    result = fetch([c for c in codes if supported(c)])
    for code in result.saved:
        df = load_monthly(code)
        print(f"  {code}: {len(df)} 本 ({df.index[0]:%Y-%m} - {df.index[-1]:%Y-%m}) -> {monthly_path_for(code)}")
    for code, reason in result.failed.items():
        print(f"  {code}: [失敗] {reason}")
    return 0 if not result.failed else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
