"""データ更新の流れ(株価と会社指標)。ホーム画面(ToreCan.py)の「データを更新」から使う。GUI を含まない部分。

指示は pico_doc の pico_26121202_fundamentals_update_implementation.md(Phase 3)を参照。

順番(株価と会社指標は同時に取らない。どちらも Yahoo を使うので、アクセス制限を踏みにくくするため):
    1. 優先の銘柄の株価      ウォッチリストの全グループの銘柄 + 保有一覧の銘柄(重複なし。更新の対象にある銘柄だけ)
    2. 優先の銘柄の会社指標  そのうち東証・米国の株式で、未取得・取得から refresh_days 日より古い・失敗した銘柄
    3. 残りの株価            プライム → 残りの東証 → 米国・金利・FX・コモディティ・暗号通貨(渡された順)
    3'. 月足(20 年分)       取り直しが必要な銘柄だけ(core_monthly.update_monthly。ファイルがない・新しい月に入った・
                             日足を取り直した銘柄)。取れなくてもデータ更新の失敗には数えない(pico_26121902)
    4. 残りの会社指標        東証の株式(ETF・REIT などを除く)と米国の株式(指数を除く)のうち、未取得・古い・
                             失敗した銘柄を、取得日時の古い順に update_limit 銘柄まで(東証・米国あわせて。
                             日時が同じ未取得の銘柄は東証が先。続きは次の更新で)
    5. オプション価格(JPX)   東証の分が入る段階(jp・all)だけ。JPX の CSV のうち、まだ持っていない日の分を貯める
                             (core_options.update_options)。取れなくてもデータ更新の失敗には数えないが、
                             掲載は約 2 か月で消えるので、結果では目立たせる
    refresh_days・update_limit は settings.json の fundamentals_refresh_days・fundamentals_update_limit。
株価のロック(gather.lock)は最初から最後まで持つ。会社指標は core_fundamentals の fundamentals.lock も持つ
(コマンドラインの --all が動いていれば、会社指標は取らずに理由を返す)。
会社指標がアクセス制限で止まったら、その回の会社指標(残りの分も)は取らない。株価の扱いは core_gather のまま。
run_update の priority_only=True(ホームの「データを更新」で「ウォッチリスト・保有銘柄」を選んだとき)は、
優先の銘柄だけを更新する(1・2 と、優先の銘柄の月足)。残りの株価・会社指標は取らない。
中止すると、取り終えた分は保存したまま GatherCancelled を出す(次の更新で続きから取る)。

段階(--stage。自動取得 pico_26121205_auto_fetch_setup.md は、夕方に jp、朝に us を動かす):
    jp    東証の株価 + 東証の会社指標
    us    米国株・米国指数・金利(日米)・FX・コモディティ・暗号通貨の株価 + 米国の会社指標
    all   全部(ホームの「データを更新」の「すべて」と同じ)
    どの段階も、ウォッチリスト・保有の銘柄が先(その段階に入る銘柄だけ)。会社指標の上限件数は段階ごとに数える。

使い方:
    python core_update.py                # 全部を更新(--stage all と同じ)
    python core_update.py --stage jp     # 東証の分だけ
    python core_update.py --stage us     # 米国・金利・FX・コモディティ・暗号通貨の分だけ
    python core_update.py --test         # 自己テスト(通信しない)
    コマンドラインで動かしたときは、終わるまで Windows がスリープに入らないようにし(画面は消えてよい)、
    結果を logs/last_auto_fetch.json に段階ごとに残す(ホーム画面のデータの状態に出す)。
    終了コード: 0 成功 / 1 エラー / 2 取得に失敗した銘柄あり / 3 会社指標が止まった(アクセス制限・別の取得中)
              / 4 別の画面・コマンドでデータ更新中のため何もしなかった / 130 中止(Ctrl+C)

使い方(他のプログラムから):
    codes, target = stage_codes("all")
    result = run_update(codes, on_progress=lambda stage, done, total: ..., cancel=event,
                        on_priority_done=lambda: ..., fund_stocks=fund_stocks("all"))
    result.prices.results, result.fund_priority.saved, result.fund_rest.stopped
"""

import argparse
import contextlib
import json
import logging
import os
import sys
import threading
import time
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

import core_fundamentals
import core_tcan
import core_monthly
import core_options
from core_asset_value import load_holdings
from core_fundamentals import FetchResult
from core_gather import (
    GATHER_LOCK, GatherBusy, GatherCancelled, Gatherer, commodity_codes, price_path_for, gather,
    latest_listed_stocks_csv, listed_codes, load_last_date, rate_codes,
)
from core_markets import CRYPTO, FX, JP, SYNTHETICS, US, display_code
from core_settings import APP_DIR, acquire_lock, load_settings, release_lock
from core_watchlist import load_groups

# 進み具合の段階の名前(画面に出す)
PRICE_PRIORITY = "株価(ウォッチリスト・保有)"
FUND_PRIORITY = "会社指標(ウォッチリスト・保有)"
PRICE_REST = "株価(残り)"
PRIORITY_NAME = "ウォッチリスト・保有銘柄"  # 優先の銘柄だけを更新するときの、画面とログに出す名前
MONTHLY = "月足(20 年分)"
FUND_REST = "会社指標(残り)"
OPTIONS = "オプション価格(JPX)"
PRIME_PREFIX = "プライム"  # 銘柄一覧の「市場・商品区分」(プライム(内国株式)・プライム(外国株式))

STAGES = {"jp": "日本分", "us": "米国分", "all": "全部"}  # 段階 -> 画面に出す名前
RESULT_PATH = APP_DIR / "logs" / "last_auto_fetch.json"  # コマンドラインで動かした結果(段階ごとに直近 1 回)
# 終了コード
log = logging.getLogger("core_update")
EXIT_OK, EXIT_ERROR, EXIT_FAILED, EXIT_STOPPED, EXIT_BUSY, EXIT_CANCELLED = 0, 1, 2, 3, 4, 130
# 保存済みの最終日がこの日数より前の銘柄は、株価の取得に失敗しても失敗に数えない(上場廃止・売買停止で、
# 銘柄一覧に残っているだけのものが毎回失敗するため。結果には「古い銘柄」として別に残す)
STALE_DAYS = 14


@dataclass
class UpdateResult:
    """データ更新の結果。"""
    prices: Gatherer = field(default_factory=Gatherer)         # 株価(優先と残りをまとめたもの)
    priority: list[str] = field(default_factory=list)          # 先に更新した銘柄(株価)
    fund_priority: FetchResult = field(default_factory=FetchResult)
    fund_rest: FetchResult = field(default_factory=FetchResult)
    fund_planned: tuple[int, int] = (0, 0)                     # 会社指標を取る予定だった銘柄数(優先, 残り)
    fund_remaining: int = 0                                    # 上限を超えて、次の更新に回した銘柄数
    monthly: core_monthly.MonthlyResult = field(default_factory=core_monthly.MonthlyResult)  # 月足の取り直し
    options: core_options.OptionsResult = field(default_factory=core_options.OptionsResult)  # JPX のオプション価格
    elapsed: float = 0.0


def priority_codes() -> list[str]:
    """ウォッチリストの全グループの銘柄と、保有一覧の銘柄(重複なし。ウォッチリストの順、そのあと評価額の大きい順)。"""
    codes = []
    try:
        for group in load_groups():
            codes += group["codes"]
    except (OSError, ValueError):  # ウォッチリストが読めなくても、更新は続ける
        pass
    codes += list(load_holdings())
    return list(dict.fromkeys(codes))


def priority_targets(codes: list[str]) -> list[str]:
    """codes のうち、優先の銘柄だけを更新するとき(priority_only)に株価を取る銘柄。"""
    return split_codes(codes, priority_codes(), set())[0]


def prime_codes() -> set[str]:
    """東証の銘柄一覧のうち、プライム市場の銘柄。"""
    listed = pd.read_csv(latest_listed_stocks_csv(JP), dtype=str, encoding="utf-8-sig")
    market = listed["市場・商品区分"].fillna("")
    return set(listed.loc[market.str.startswith(PRIME_PREFIX), "コード"].dropna())


def split_codes(codes: list[str], priority: list[str], prime: set[str]) -> tuple[list[str], list[str]]:
    """更新する銘柄を (優先, 残り) に分ける。優先は codes にある銘柄だけ。残りはプライムを先に、あとは渡された順。

    優先に合成の指標(日経平均 ドル建て)があれば、元の 2 銘柄(日経平均・ドル円)も優先にする
    (先に元の株価を新しくしてから合成するため)。
    """
    targets = list(dict.fromkeys(codes))
    included = set(targets)
    first = []
    for c in priority:
        if c in SYNTHETICS:
            first += [source for source in SYNTHETICS[c][:2] if source in included]
        if c in included:
            first.append(c)
    first = list(dict.fromkeys(first))
    taken = set(first)
    rest = [c for c in targets if c not in taken]
    return first, [c for c in rest if c in prime] + [c for c in rest if c not in prime]


def fund_plan(priority: list[str], refresh_days: int, limit: int,
              stocks: list[str] | None = None) -> tuple[list[str], list[str], int]:
    """会社指標を取る銘柄 (優先, 残り(上限まで), 上限で次に回した数)。対象は東証と米国の株式。"""
    stocks = core_fundamentals.listed_stock_codes() if stocks is None else stocks
    stock_set = set(stocks)
    first = core_fundamentals.refresh_order([c for c in priority if c in stock_set], refresh_days=refresh_days)
    taken = set(priority)
    rest = core_fundamentals.refresh_order([c for c in stocks if c not in taken], refresh_days=refresh_days)
    return first, rest[:limit], max(len(rest) - limit, 0)


def stage_codes(stage: str) -> tuple[list[str], str]:
    """段階の株価の銘柄 (銘柄, 画面に出す説明)。東証の銘柄一覧がなければ FileNotFoundError(jp・all)。

    us・all では、米国・FX・暗号通貨の一覧がなければ、その分は飛ばす(金利・コモディティは決まった表)。
    """
    if stage not in STAGES:
        raise ValueError(f"段階は {'・'.join(STAGES)} のどれかです: {stage}")
    codes, parts = [], []
    if stage in ("jp", "all"):
        listed_csv = latest_listed_stocks_csv()
        jp = listed_codes(listed_csv)
        codes += jp
        parts.append(f"{listed_csv.name} の {len(jp):,} 銘柄")
    if stage in ("us", "all"):
        lists = [(US, "米国", "銘柄"), ("rates", "日米の国債の利回り", "本"), (FX, "FX", "ペア"),
                 ("commodities", "コモディティ", "本"), (CRYPTO, "暗号通貨", "銘柄")]
        for market, name, unit in lists:
            if market == "rates":  # 金利・コモディティは決まった表
                codes += (extra := rate_codes())
                parts.append(f"{name} {len(extra)} {unit}")
            elif market == "commodities":
                codes += (extra := commodity_codes())
                parts.append(f"{name} {len(extra)} {unit}")
            else:
                try:
                    csv = latest_listed_stocks_csv(market)
                except FileNotFoundError:  # 一覧がなければ、その市場は飛ばす
                    continue
                codes += (extra := listed_codes(csv))
                parts.append(f"{name} {csv.name} の {len(extra):,} {unit}")
    return codes, "、".join(parts)


def fund_stocks(stage: str) -> list[str]:
    """段階の会社指標の対象(jp は東証の株式、us は米国の株式、all は両方)。"""
    if stage == "jp":
        return core_fundamentals.jp_listed_codes()
    if stage == "us":
        return core_fundamentals.us_listed_codes()
    return core_fundamentals.listed_stock_codes()


def run_update(codes: list[str], on_progress: Callable[[str, int, int], None] | None = None,
               cancel: threading.Event | None = None,
               on_priority_done: Callable[[], None] | None = None,
               fund_stocks: list[str] | None = None, trigger: str = "手動", stage: str = "all",
               priority_only: bool = False) -> UpdateResult:
    """株価と会社指標を、優先の銘柄から順に更新する(_run_update)。始まり・終わり・失敗をログに残す。

    trigger(手動・自動・コマンド)と stage は、ログに書くためだけに使う。
    priority_only なら、codes のうち優先の銘柄(ウォッチリスト・保有)だけを更新する。
    """
    name = f"データ更新({trigger}・{PRIORITY_NAME if priority_only else STAGES.get(stage, stage)})"
    if priority_only:
        log.info("%sを開始", name)
    else:
        log.info("%sを開始: 株価 %s 銘柄", name, f"{len(codes):,}")
    try:
        result = _run_update(codes, on_progress, cancel, on_priority_done, fund_stocks, priority_only,
                             options=stage in ("jp", "all"))
    except GatherBusy as e:
        log.warning("%sは取得せず: %s", name, e)
        raise
    except (GatherCancelled, KeyboardInterrupt):
        log.info("%sを中止しました(取得済みの分は保存済み)", name)
        raise
    except Exception as e:
        log.exception("%sでエラー: %s: %s", name, type(e).__name__, e)
        raise
    log_result(name, summarize(stage, result), result)
    return result


def log_result(name: str, record: dict, result: UpdateResult) -> None:
    """データ更新の結果をログに残す。失敗・停止があれば WARNING。"""
    problem = record["prices_failed"] or record["fund_failed"] or record["stopped"]
    text = (f"{name}完了: 株価 {record['prices_total']:,} 銘柄(更新 {record['prices_updated']:,}、"
            f"失敗 {record['prices_failed']:,}、古い銘柄 {record['prices_stale']:,})、"
            f"会社指標 保存 {record['fund_saved']:,}・失敗 {record['fund_failed']:,}・次回に回す {record['fund_remaining']:,}、"
            f"所要 {record['elapsed'] / 60:.1f} 分")
    (log.warning if problem else log.info)(text)
    if record["prices_failed"]:
        reasons = "、".join(f"{reason}({n:,})" for reason, n in result.prices.failure_reasons()[:3])
        log.warning("株価の取得に失敗 %s 銘柄: %s%s", f"{record['prices_failed']:,}",
                    " ".join(record["prices_failed_codes"]), f" — 理由: {reasons}" if reasons else "")


def _run_update(codes: list[str], on_progress: Callable[[str, int, int], None] | None = None,
                cancel: threading.Event | None = None,
                on_priority_done: Callable[[], None] | None = None,
                fund_stocks: list[str] | None = None, priority_only: bool = False,
                options: bool = False) -> UpdateResult:
    """株価と会社指標を、優先の銘柄から順に更新する(モジュールの説明の順番)。

    on_progress には (段階の名前, 処理済みの数, その段階の数) を渡す。優先の銘柄の株価と会社指標が終わったら
    on_priority_done を呼ぶ。別の画面で株価を更新中なら GatherBusy、中止されたら GatherCancelled を投げる。
    fund_stocks は会社指標の対象の銘柄(省くと東証と米国の株式すべて)。priority_only なら、残りの銘柄は取らない。
    options なら、最後に JPX のオプション価格も貯める。
    """
    started = time.time()
    settings = load_settings()  # ホームで設定を変えていることがあるので、読み直す
    if not acquire_lock(GATHER_LOCK):
        raise GatherBusy("別の画面(ホーム・ブラウザ版・自動取得など)でデータ更新を実行中です")
    try:
        result = UpdateResult()

        def progress(stage: str) -> Callable[[int, int], None] | None:
            if on_progress is None:
                return None
            return lambda done, total: on_progress(stage, done, total)

        def prices(stage: str, stage_codes: list[str]) -> None:
            if not stage_codes:
                return
            if on_progress is not None:
                on_progress(stage, 0, len(stage_codes))
            done = gather(stage_codes, on_progress=progress(stage), cancel=cancel, lock=False)
            result.prices.results.update(done.results)
            result.prices.reasons.update(done.reasons)

        def fundamentals(stage: str, stage_codes: list[str]) -> FetchResult:
            if not stage_codes:
                return FetchResult()
            if on_progress is not None:
                on_progress(stage, 0, len(stage_codes))
            fetched = core_fundamentals.fetch_and_save(stage_codes, on_progress=progress(stage), cancel=cancel)
            if fetched.cancelled:
                raise GatherCancelled()
            return fetched

        try:
            prime = prime_codes()
        except (OSError, KeyError, ValueError):  # 銘柄一覧が読めなければ、渡された順のまま
            prime = set()
        first, rest = split_codes(codes, priority_codes(), prime)
        result.priority = first
        if priority_only:
            codes, rest = first, []
        try:
            if priority_only:  # 会社指標も、優先の銘柄だけを対象にする(残りは 0 銘柄になる)
                stocks = core_fundamentals.listed_stock_codes() if fund_stocks is None else fund_stocks
                fund_stocks = [c for c in stocks if c in set(first)]
            fund_first, fund_rest, remaining = fund_plan(
                first, settings.fundamentals_refresh_days, settings.fundamentals_update_limit, fund_stocks)
        except (OSError, KeyError, ValueError) as e:  # 東証の銘柄一覧が読めない
            fund_first, fund_rest, remaining = [], [], 0
            result.fund_priority = FetchResult(stopped=f"東証の銘柄一覧が読めないため、会社指標は取りません: {e}")
        result.fund_planned = (len(fund_first), len(fund_rest))
        result.fund_remaining = remaining

        prices(PRICE_PRIORITY, first)
        if fund_first:
            result.fund_priority = fundamentals(FUND_PRIORITY, fund_first)
        if on_priority_done is not None:
            on_priority_done()
        prices(PRICE_REST, rest)
        # 月足(20 年分)。日足を全期間取り直した銘柄(株式分割など)は、月足も取り直す
        refetched = {c for c, m in result.prices.results.items() if m.startswith("[再取得]")}
        if on_progress is not None:
            on_progress(MONTHLY, 0, len(codes))
        result.monthly = core_monthly.update_monthly(codes, refetched, on_progress=progress(MONTHLY), cancel=cancel)
        if result.fund_priority.stopped:  # アクセス制限・別の画面で取得中なら、残りの会社指標も取らない
            result.fund_rest = FetchResult(stopped=result.fund_priority.stopped)
        else:
            result.fund_rest = fundamentals(FUND_REST, fund_rest)
        if options:
            result.options = core_options.update_options(on_progress=progress(OPTIONS), cancel=cancel)
            if result.options.cancelled:
                raise GatherCancelled()
        result.elapsed = time.time() - started
        return result
    finally:
        release_lock(GATHER_LOCK)


@contextlib.contextmanager
def keep_awake():
    """この中にいる間、Windows がスリープに入らないようにする(画面は消えてよい)。Windows 以外では何もしない。

    スリープは無操作の時間で決まり、プログラムが動いているかは見ないので、OS に「システムが必要」と伝える。
    """
    if sys.platform != "win32":
        yield
        return
    import ctypes
    es_continuous, es_system_required = 0x80000000, 0x00000001
    kernel32 = ctypes.windll.kernel32
    kernel32.SetThreadExecutionState(es_continuous | es_system_required)
    try:
        yield
    finally:
        kernel32.SetThreadExecutionState(es_continuous)  # 元に戻す


def is_stale(code: str, today: date | None = None) -> bool:
    """保存済みの株価の最終日が STALE_DAYS 日より前か(上場廃止・売買停止など)。データがなければ False。"""
    last = load_last_date(price_path_for(code))  # ファイルの先頭(FileHeader)だけを読む
    if last is None:
        return False
    return (today or date.today()) - last.date() > timedelta(days=STALE_DAYS)


def summarize(stage: str, result: UpdateResult, stale: Callable[[str], bool] = is_stale) -> dict:
    """結果を、ファイルに残す形(数だけ)にする。

    株価の取得に失敗した銘柄のうち、保存済みの最終日が古い銘柄(stale)は、失敗に数えず prices_stale に分ける。
    """
    prices = result.prices.results
    funds = [result.fund_priority, result.fund_rest]
    failed_all = result.prices.failed()
    stale_prices = [c for c in failed_all if stale(c)]
    failed_prices = [c for c in failed_all if c not in set(stale_prices)]
    failed_funds = [f.code for r in funds for f in r.failures]
    stopped = result.fund_rest.stopped or result.fund_priority.stopped
    return {
        "prices_total": len(prices),
        "prices_updated": sum(not m.startswith(("[最新]", "[失敗]")) for m in prices.values()),
        "prices_failed": len(failed_prices),
        "prices_failed_codes": failed_prices[:20],
        "prices_stale": len(stale_prices),        # 失敗したが、最終日が古いので数えない銘柄
        "prices_stale_codes": stale_prices[:20],
        "fund_saved": sum(f.saved for f in funds),
        "fund_failed": len(failed_funds),
        "fund_failed_codes": failed_funds[:20],
        "fund_remaining": result.fund_remaining,
        # 月足(20 年分)。取れなかった銘柄は、データ更新の失敗・終了コードには数えない
        "monthly_saved": len(result.monthly.saved),
        "monthly_failed": len(result.monthly.failed),
        # JPX のオプション価格。取れなくても、データ更新の失敗・終了コードには数えない
        "options_saved": len(result.options.saved),
        "options_error": result.options.error,
        "stopped": stopped,
        "elapsed": round(result.elapsed, 1),
    }


def fund_summary(result: UpdateResult) -> str:
    """データ更新の結果の、会社指標の行。"""
    fetched = [result.fund_priority, result.fund_rest]
    saved = sum(f.saved for f in fetched)
    failed = [f.code for r in fetched for f in r.failures]
    text = f"会社指標: {saved:,} 銘柄を保存"
    if result.priority:
        text += f"(うちウォッチリスト・保有 {result.fund_priority.saved:,})"
    if failed:
        text += f"、失敗 {len(failed):,}({' '.join(failed[:5])}{' ほか' if len(failed) > 5 else ''})"
    stopped = result.fund_rest.stopped or result.fund_priority.stopped
    if stopped:
        text += f"\n{stopped}"
    elif result.fund_remaining:
        text += f"。残り {result.fund_remaining:,} 銘柄は次の更新から(古い順)"
    return text


def result_text(result: UpdateResult) -> str:
    """データ更新の結果の文(ホーム画面とブラウザ版に出す。1 行目が要約、2 行目からが内訳)。"""
    prices = result.prices
    counts = Counter(message.split("]")[0].lstrip("[") for message in prices.results.values())
    text = "完了: " + "、".join(f"{k} {n:,}" for k, n in counts.items()) + f"(所要 {result.elapsed / 60:.1f} 分)"
    failed = prices.failed()
    if failed:
        text += f"\n失敗した銘柄: {' '.join(display_code(c) for c in failed[:10])}{' ほか' if len(failed) > 10 else ''}"
        # 失敗の理由(yfinance のエラー)。全銘柄が同じ理由なら、通信の問題(SSL・アクセス制限など)
        reasons = prices.failure_reasons()
        if reasons:
            reason, n = reasons[0]
            text += f"\n理由({n:,} 銘柄): {reason}"
        if len(failed) == len(prices.results):
            text += ("\nすべての銘柄が取得できませんでした。通信(SSL・プロキシ・アクセス制限)か、"
                     "yfinance が古い可能性があります(pip install -U yfinance curl_cffi)。")
    text += "\n" + fund_summary(result)
    if result.monthly.saved or result.monthly.failed:  # 月足(20 年分)。取れなくても失敗には数えない
        text += f"\n月足(20 年分): {len(result.monthly.saved):,} 銘柄を取り直し"
        if result.monthly.failed:
            text += f"、取れなかった {len(result.monthly.failed):,}"
    if options := core_options.describe(len(result.options.saved), result.options.error):
        text += f"\n{options}"
    return text


def exit_code_of(record: dict) -> int:
    """結果の終了コード(会社指標が止まった > 失敗あり > 成功)。"""
    if record.get("stopped"):
        return EXIT_STOPPED
    if record.get("prices_failed") or record.get("fund_failed"):
        return EXIT_FAILED
    return EXIT_OK


def load_records(path: Path | None = None) -> dict[str, dict]:
    """残してある結果(段階 -> 結果)。ファイルがない・壊れていれば空。"""
    try:
        with open(path or RESULT_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in STAGES and isinstance(v, dict)} if isinstance(data, dict) else {}


def save_record(stage: str, record: dict, path: Path | None = None) -> None:
    """段階の結果を残す(ほかの段階の結果は残したまま。.tmp に書いてから置き換える)。"""
    path = path or RESULT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    records = load_records(path)
    records[stage] = record
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def run_stage(stage: str, path: Path | None = None, trigger: str = "コマンド") -> int:
    """段階を 1 回動かし、結果をファイルに残して終了コードを返す(コマンドラインの入口)。"""
    started = time.time()
    record = {"stage": stage, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    last = {"stage": ""}

    def progress(name: str, done: int, total: int) -> None:
        if name != last["stage"] or done == total or done % 100 == 0:
            print(f"  {name}: {done:,} / {total:,}", flush=True)
            last["stage"] = name

    with keep_awake():
        try:
            codes, target = stage_codes(stage)
            print(f"{STAGES[stage]}: {target}を更新します。", flush=True)
            result = run_update(codes, on_progress=progress, fund_stocks=fund_stocks(stage), trigger=trigger,
                                stage=stage)
            record.update(summarize(stage, result))
            code = exit_code_of(record)
            record["status"] = {EXIT_OK: "ok", EXIT_FAILED: "failed", EXIT_STOPPED: "stopped"}[code]
        except GatherBusy as e:
            code, record["status"], record["error"] = EXIT_BUSY, "busy", str(e)
        except (GatherCancelled, KeyboardInterrupt):
            code, record["status"], record["error"] = EXIT_CANCELLED, "cancelled", "中止しました"
        except Exception as e:  # noqa: BLE001  銘柄一覧がない・通信の失敗など。結果に残して終える
            code, record["status"], record["error"] = EXIT_ERROR, "error", f"{type(e).__name__}: {e}"
    record["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    log.log(logging.INFO if code == EXIT_OK else logging.WARNING, "%s(%s)を終了: 終了コード %d(%s)%s",
            trigger, STAGES[stage], code, record["status"], f" {record['error']}" if record.get("error") else "")
    record.setdefault("elapsed", round(time.time() - started, 1))
    record["exit_code"] = code
    try:
        save_record(stage, record, path)
    except OSError as e:
        print(f"結果を {RESULT_PATH} に残せません: {e}", file=sys.stderr)
    print(describe_record(record), flush=True)
    return code


def describe_record(record: dict) -> str:
    """結果の 1 行(例: 自動取得 12/12 7:02 米国分 完了(株価 523 銘柄、会社指標 200 銘柄、失敗 0、所要 6.5 分))。"""
    when = record.get("finished_at") or record.get("started_at", "")
    try:
        stamp = time.strptime(when, "%Y-%m-%dT%H:%M:%S")
        when = f"{stamp.tm_mon}/{stamp.tm_mday} {stamp.tm_hour}:{stamp.tm_min:02d}"
    except ValueError:
        pass
    name = STAGES.get(record.get("stage", ""), "")
    status = record.get("status", "")
    head = f"自動取得 {when} {name}"
    if status in ("busy", "cancelled", "error"):
        label = {"busy": "取得せず", "cancelled": "中止", "error": "エラー"}[status]
        return f"{head} {label}: {record.get('error', '')}"
    failed = record.get("prices_failed", 0) + record.get("fund_failed", 0)
    text = (f"{head} {'完了' if status == 'ok' else '一部失敗' if status == 'failed' else '会社指標が途中で停止'}"
            f"(株価 {record.get('prices_total', 0):,} 銘柄、会社指標 {record.get('fund_saved', 0):,} 銘柄、"
            f"失敗 {failed:,}、所要 {record.get('elapsed', 0) / 60:.1f} 分)")
    if record.get("monthly_saved") or record.get("monthly_failed"):
        text += f"\n  月足(20 年分): {record.get('monthly_saved', 0):,} 銘柄を取り直し"
        if record.get("monthly_failed"):
            text += f"、取れなかった {record['monthly_failed']:,}(失敗には数えていません)"
    if record.get("prices_stale"):
        text += f"\n  取得できなかった古い銘柄(上場廃止など){record['prices_stale']:,} は失敗に数えていません"
    if options := core_options.describe(record.get("options_saved", 0), record.get("options_error", "")):
        text += f"\n  {options}"
    if record.get("stopped"):
        text += f"\n  {record['stopped']}"
    return text


def record_is_problem(record: dict) -> bool:
    """目立たせる結果か(失敗・停止・エラーなど。成功だけ False)。オプション価格を取れなかったときも目立たせる。"""
    return record.get("status") != "ok" or bool(record.get("options_error"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="株価と会社指標を、ウォッチリスト・保有の銘柄から順に更新する。")
    parser.add_argument("--stage", choices=list(STAGES), default="all",
                        help="jp: 東証の分、us: 米国・金利・FX・コモディティ・暗号通貨の分、all: 全部(既定)")
    parser.add_argument("--auto", action="store_true", help="自動取得(タスクスケジューラ)から動かした印(ログに書く)")
    parser.add_argument("--test", action="store_true", help="自己テスト(通信しない)")
    args = parser.parse_args(argv)
    # タスクスケジューラから pythonw(コンソールなし)で動かすと標準出力がないので、捨て先を用意する
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = sys.stdout
    if args.test:
        _self_test()
        return EXIT_OK
    import core_log
    core_log.setup("core_update")
    return run_stage(args.stage, trigger="自動" if args.auto else "コマンド")


def _self_test_priority_only() -> None:
    """「すべて」と「ウォッチリスト・保有銘柄」で、取る銘柄が変わることを確かめる(取得の関数を差し替える)。"""
    from unittest import mock
    asked = {}

    def fake_gather(codes, **_):
        asked.setdefault("prices", []).append(codes)
        done = Gatherer()
        done.results = {c: "[更新] 1 日分を追加" for c in codes}
        return done

    def fake_fetch(codes, **_):
        asked.setdefault("funds", []).append(codes)
        return FetchResult()

    def fake_monthly(codes, *_, **__):
        asked["monthly"] = codes
        return core_monthly.MonthlyResult()

    here = sys.modules[__name__]
    codes, stocks = ["1301", "7203", "1305", "6758", "U_AAPL"], ["1301", "7203", "6758", "U_AAPL"]
    with (mock.patch.multiple(here, gather=fake_gather, acquire_lock=lambda _: True, release_lock=lambda _: None,
                              prime_codes=lambda: {"1301"}, priority_codes=lambda: ["6758", "9999", "7203"]),
          mock.patch.object(core_monthly, "update_monthly", fake_monthly),
          mock.patch.multiple(core_fundamentals, fetch_and_save=fake_fetch, listed_stock_codes=lambda: stocks,
                              refresh_order=lambda codes, refresh_days: list(codes))):
        assert priority_targets(codes) == ["6758", "7203"]
        _run_update(codes)
        assert asked == {"prices": [["6758", "7203"], ["1301", "1305", "U_AAPL"]],
                         "funds": [["6758", "7203"], ["1301", "U_AAPL"]], "monthly": codes}, asked
        asked.clear()
        result = _run_update(codes, priority_only=True)
        assert asked == {"prices": [["6758", "7203"]], "funds": [["6758", "7203"]],
                         "monthly": ["6758", "7203"]}, asked
        assert result.fund_planned == (2, 0) and result.fund_remaining == 0
        # オプション価格は、東証の分が入る段階だけで貯める。取れなくても更新は成功のままで、結果では目立たせる
        fetched = core_options.OptionsResult(saved=[date(2026, 12, 30)], error="通信できません")
        with mock.patch.object(core_options, "update_options", return_value=fetched) as options:
            run_update(codes, stage="us")
            assert not options.called
            record = summarize("jp", run_update(codes, stage="jp"))
            assert options.call_count == 1 and exit_code_of(record) == EXIT_OK
            assert record_is_problem({**record, "status": "ok"}) and not record_is_problem({"status": "ok"})
            assert "オプション価格(JPX): 1 日分を保存" in describe_record({**record, "stage": "jp", "status": "ok"})
            fetched.cancelled = True
            try:
                run_update(codes)
            except GatherCancelled:
                pass
            else:
                raise AssertionError("中止が伝わっていません")


def _self_test() -> None:
    """銘柄の並べ方・結果の残し方を確かめる(通信しない)。python core_update.py --test"""
    import tempfile
    first, rest = split_codes(["1301", "7203", "1305", "6758", "U_AAPL", "7203"], ["6758", "9999", "7203"],
                              {"7203", "1301"})
    assert first == ["6758", "7203"], first            # 更新の対象にない 9999 は入れない
    assert rest == ["1301", "1305", "U_AAPL"], rest    # プライム(1301)が先
    _self_test_priority_only()
    assert exit_code_of({"prices_failed": 0, "fund_failed": 0, "stopped": ""}) == EXIT_OK
    assert exit_code_of({"prices_failed": 2, "fund_failed": 0, "stopped": ""}) == EXIT_FAILED
    assert exit_code_of({"prices_failed": 2, "fund_failed": 1, "stopped": "アクセス制限"}) == EXIT_STOPPED
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "logs" / "last_auto_fetch.json"
        assert load_records(path) == {}
        save_record("jp", {"stage": "jp", "status": "ok"}, path)
        save_record("us", {"stage": "us", "status": "stopped"}, path)
        save_record("jp", {"stage": "jp", "status": "failed"}, path)  # 同じ段階は上書き、ほかは残す
        records = load_records(path)
        assert records["jp"]["status"] == "failed" and records["us"]["status"] == "stopped"
        path.write_text("{壊れた", encoding="utf-8")
        assert load_records(path) == {}
    text = describe_record({"stage": "us", "status": "ok", "finished_at": "2026-12-12T07:02:00", "prices_total": 523,
                            "fund_saved": 200, "prices_failed": 0, "fund_failed": 0, "elapsed": 390})
    assert text == "自動取得 12/12 7:02 米国分 完了(株価 523 銘柄、会社指標 200 銘柄、失敗 0、所要 6.5 分)", text
    done = UpdateResult()
    done.prices.results = {"1301": "[更新] 1 日分を追加", "2065": "[失敗] データを取得できません",
                           "7203": "[失敗] データを取得できません"}
    record = summarize("jp", done, stale=lambda code: code == "2065")
    assert (record["prices_failed"], record["prices_stale"], record["prices_failed_codes"]) == (1, 1, ["7203"])
    record = summarize("jp", done, stale=lambda code: code in ("2065", "7203"))
    assert exit_code_of({**record, "stopped": ""}) == EXIT_OK  # 古い銘柄の失敗だけなら成功
    assert "古い銘柄" in describe_record({**record, "stage": "jp", "status": "ok"})
    text = result_text(done)
    assert text.startswith("完了: 更新 1、失敗 2(所要 0.0 分)\n失敗した銘柄: 2065 7203\n") and "会社指標: 0" in text, text
    # 最終日が古い銘柄の判定(実データに頼らず、一時フォルダの株価ファイルで確かめる)
    global price_path_for
    real_path_for = price_path_for
    with tempfile.TemporaryDirectory() as directory:
        price_path_for = lambda code: Path(directory) / f"{code}.tcan"  # noqa: E731
        try:
            for code, last in (("2065", "2026-11-06"), ("7203", "2026-12-11")):
                bars = pd.DataFrame({"Open": [1.0], "High": [1.0], "Low": [1.0], "Close": [1.0], "Volume": [0]},
                                    index=pd.to_datetime([last]))
                core_tcan.write(price_path_for(code), bars)
            assert is_stale("2065", date(2026, 12, 12)) and not is_stale("7203", date(2026, 12, 12))
            assert not is_stale("9999", date(2026, 12, 12))  # データがなければ古くない扱い
        finally:
            price_path_for = real_path_for
    assert "取得せず" in describe_record({"stage": "jp", "status": "busy", "error": "更新中"})
    print("core_update: すべての確認に通りました。")


if __name__ == "__main__":
    sys.exit(main())
