"""スクリーニングの判定(条件セットに合う銘柄を、全銘柄から探す)。画面(tkinter)は使わない。

fina_screening.py(画面)と core_mcp_server.py(AI から実行)が、同じ判定を使うためにここにまとめる
(Phase 10。pico_doc の pico_26121209_mcp_screening.md)。判定の決まりは fina_screening.py の説明のとおり:
    シグナル    直近 N 本以内(新鮮さ)に、どれか 1 つが点灯した
    フィルター  最新の足で、すべて成り立っている(除外の行は成り立っていない)
    財務条件    会社指標が、すべて条件を満たす(決算はシグナル・フィルターに合った銘柄だけ読む)
    業種        銘柄一覧の業種(東証は 33 業種、米国は GICS セクター)が条件に合う。判定の前に銘柄を絞る
                (target_codes。pico_26121900_screening_sector_marketcap.md)

判定は 1 銘柄ごとに独立しているので、複数のプロセスに分けて同時に行う(scan)。
1 銘柄終わるごとに on_result を呼ぶので、呼び出し側は進み具合(全銘柄数・終わった数)を出せる。

株価は取得しない。stock_database フォルダの保存済みデータだけを使う。
"""

import math
import os
import threading
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from functools import partial

import numpy as np
import pandas as pd

from core_fundamentals import is_target, screening_values
from core_gather import price_path_for, load_saved
from core_markets import COMMODITY, CRYPTO, FX, JP, US, US_INDEX_MARKET, market_of
from core_strategies import (
    BUILTIN_SETS, CAP_METRIC, SECTOR_JP, SECTOR_US, ConditionSet, RuleStrategy, SectorRule, all_strategies,
    load_user_presets, sector_of_listed,
)

# 市場の選択肢(表示名 -> (市場, 「市場・商品区分」に含む文字))。先頭が画面で最初に選ばれる。
# 空文字はその市場のすべて(東証は ETF や REIT も含む。core_gather.py が取得しない市場は除く。
# 米国は指数を除く構成銘柄。FX はペアの一覧 F2612.csv などの全ペア。コモディティは決まった 19 本、
# 暗号通貨は組み合わせの一覧 K2612.csv などの全部)
MARKETS = {
    "プライム": (JP, "プライム"),
    "スタンダード": (JP, "スタンダード"),
    "グロース": (JP, "グロース"),
    "東証すべて": (JP, ""),
    "米国すべて": (US, ""),
    "米国 S&P 500": (US, "S&P 500"),
    "米国 Nasdaq-100": (US, "Nasdaq-100"),
    "FX": (FX, ""),
    "コモディティ": (COMMODITY, ""),
    "暗号通貨": (CRYPTO, ""),
}
MARKET_ALIASES = {"すべて": "東証すべて"}  # 前の版の名前(--market で使える)

# 同時に動かすプロセスの数
WORKERS = max(1, min((os.cpu_count() or 2) - 1, 8))
# 1 つのプロセスにまとめて渡す銘柄数。小さいほど進み具合が細かく分かり、中止も早く効く
CHUNK_SIZE = 16

NO_DATA = "データがありません"  # Judgement.error(データがない銘柄)


@dataclass(frozen=True)
class SignalHit:
    """直近 N 本以内に点灯したシグナル 1 つ(点灯した最後の足)。"""
    label: str           # 条件の行の表示(例: SMAクロス(5,25) の「ゴールデン」)
    condition: str       # パラメータ込みのコンディションの名前(チャートに出すときに使う)
    date: pd.Timestamp
    note: str = ""


@dataclass(frozen=True)
class Judgement:
    """1 銘柄の判定結果。"""
    code: str
    date: pd.Timestamp | None = None  # 最新の足の日付
    close: float = math.nan
    change: float = math.nan          # 前日比(%)
    matched: bool = False             # 条件セットに合ったか
    signals: tuple[SignalHit, ...] = ()  # 点灯したシグナル(合図の日の新しい順)
    reasons: tuple[str, ...] = ()     # フィルターの根拠(最新の足の note)と、財務条件の値
    no_fundamentals: bool = False     # 財務条件を調べようとして、決算が保存されていなかった
    # 財務条件の指標の値(指標のキー -> 条件の単位の値。時価総額は億。値が出なければ None)。財務条件を調べた銘柄だけ
    metric_values: tuple[tuple[str, float | None], ...] = ()
    market_cap: float = math.nan      # 時価総額(億。東証は円、米国はドル)。条件に合った株式だけ。出なければ nan
    error: str = ""                   # 判定できなかった理由。判定できたら空

    @property
    def signal_date(self) -> pd.Timestamp | None:
        """合図の日(いちばん新しいシグナルの日)。フィルターだけの条件なら最新の足の日。"""
        return self.signals[0].date if self.signals else self.date


def market_codes(listed: pd.DataFrame, choice: str) -> list[str]:
    """市場の選択肢に入る銘柄のコード(銘柄一覧の順)。"""
    market, keyword = MARKETS[choice]
    kinds = listed["市場・商品区分"].fillna("")
    in_market = pd.Series([market_of(code) is market for code in listed.index], index=listed.index)
    if market is US:
        chosen = in_market & (kinds != US_INDEX_MARKET) & kinds.str.contains(keyword, regex=False)
    else:
        chosen = in_market & kinds.str.startswith(keyword)
    return listed.index[chosen].tolist()


def sector_market(market) -> str | None:
    """core_markets の市場を、業種の条件の市場(SECTOR_JP・SECTOR_US)にする。業種のない市場は None。"""
    return {JP: SECTOR_JP, US: SECTOR_US}.get(market)


def cap_currency(code: str) -> str:
    """時価総額の通貨(東証は「円」、米国は「ドル」)。株価の通貨のまま。"""
    return "ドル" if market_of(code) is US else "円"


def stock_conditions(condition_set: ConditionSet, choice: str) -> tuple[ConditionSet, list[str]]:
    """株式だけの条件(業種・時価総額)を、株式でない市場(FX・コモディティ・暗号通貨)では外す。

    返り値は (判定に使う条件セット, 外した条件の表示)。株式の市場ならそのまま返す。
    """
    if sector_market(MARKETS[choice][0]) is not None:
        return condition_set, []
    dropped = [row.label for row in condition_set.fundamentals if row.metric == CAP_METRIC]
    if condition_set.sector:
        dropped.append(condition_set.sector.label)
    if not dropped:
        return condition_set, []
    kept = tuple(row for row in condition_set.fundamentals if row.metric != CAP_METRIC)
    return replace(condition_set, fundamentals=kept, sector=None), dropped


def apply_sector(listed: pd.DataFrame, codes: list[str], rule: SectorRule | None) -> list[str]:
    """業種の条件に合う銘柄だけを残す(順はそのまま)。条件がなければそのまま返す。"""
    if rule is None:
        return list(codes)
    found = []
    for code in codes:
        market = sector_market(market_of(code))
        value = listed.at[code, "33業種区分"] if code in listed.index and "33業種区分" in listed.columns else None
        if rule.accepts(market, sector_of_listed(market, value) if market else None):
            found.append(code)
    return found


def target_codes(listed: pd.DataFrame, choice: str, condition_set: ConditionSet) -> list[str]:
    """スクリーニングで判定する銘柄(市場の選択肢の銘柄を、業種の条件で絞ったもの)。"""
    return apply_sector(listed, market_codes(listed, choice), condition_set.sector)


def judge(condition_set: ConditionSet, code: str) -> Judgement:
    """1 銘柄が条件セットに合うかを調べる。

    別のプロセスで動かすので、1 銘柄の失敗で全体が止まらないよう、例外は結果として返す。
    """
    try:
        daily = load_saved(price_path_for(code))
        if daily is None or daily.dropna().empty:
            return Judgement(code, error=NO_DATA)
        daily = daily.dropna()
        close = daily["Close"]
        change = (close.iloc[-1] / close.iloc[-2] - 1) * 100 if len(close) > 1 else math.nan
        base = dict(code=code, date=daily.index[-1], close=float(close.iloc[-1]), change=float(change))

        result = condition_set.evaluate(daily)
        frames = result.frames
        start = max(len(daily) - condition_set.freshness_days, 0)  # 直近 N 本の最初の行
        signals = []
        for row, hit, frame in zip(condition_set.signals, result.signal_hits, frames):
            rows = np.flatnonzero(hit.to_numpy()[start:])
            if rows.size:
                i = start + int(rows[-1])
                note = str(frame["note"].iloc[i]) if "note" in frame else ""
                signals.append(SignalHit(row.label, row.built.name, daily.index[i], note))
        signals.sort(key=lambda s: s.date, reverse=True)
        filters_ok = bool(result.filter_ok.iloc[-1])
        matched = filters_ok and (bool(signals) or not condition_set.signals)
        reasons = []
        if matched:
            for row, frame in zip(condition_set.filters, frames[len(condition_set.signals):]):
                note = "" if row.exclude or "note" not in frame else str(frame["note"].iloc[-1])
                reasons.append(f"{'除外(当てはまらず)' if row.exclude else '条件'}: {row.label} {note}".rstrip())
        no_fundamentals = False
        metric_values = []
        values = None
        stock = sector_market(market_of(code)) is not None
        if matched and (condition_set.fundamentals or stock):  # 決算は、ほかの条件に合った銘柄だけ読む
            values = screening_values(code, base["close"])  # 株式は、結果に時価総額を出すためにも読む
        if matched and condition_set.fundamentals:
            no_fundamentals = values is None and is_target(code)  # ETF・REIT などは数えない
            for row in condition_set.fundamentals:
                value = row.scaled(None if values is None else values.get(row.metric))  # 時価総額は億にする
                matched = matched and row.check(value)
                metric_values.append((row.metric, None if value is None else float(value)))
                currency = cap_currency(code)
                condition = row.label_in(currency).removeprefix(row.name + " ")
                reasons.append(f"財務: {row.name} {row.show(value, currency)}({condition})")
        cap = None if values is None else values.get(CAP_METRIC)
        base["market_cap"] = math.nan if cap is None or not math.isfinite(cap) else float(cap) / 1e8
        return Judgement(**base, matched=matched, signals=tuple(signals), reasons=tuple(reasons),
                         no_fundamentals=no_fundamentals, metric_values=tuple(metric_values))
    except Exception as e:  # noqa: BLE001  壊れたファイルなど、理由を問わず次の銘柄へ進む
        return Judgement(code, error=f"{type(e).__name__}: {e}")


def scan(condition_set: ConditionSet, codes: list[str], on_result: Callable[[Judgement], None] | None = None,
         cancel: threading.Event | None = None, workers: int = WORKERS) -> list[Judgement]:
    """全銘柄を判定し、判定した銘柄の結果を返す(銘柄の順)。複数のプロセスで同時に判定する。

    on_result は 1 銘柄終わるごとに呼ぶ(進み具合の表示用。呼んだスレッドで呼ぶ)。
    cancel が立ったら残りをやめ、そこまでの結果を返す(全銘柄より少なくなる)。
    プロセスを起動できないなどの失敗は、例外のまま投げる。
    """
    results = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for judgement in pool.map(partial(judge, condition_set), codes, chunksize=CHUNK_SIZE):
            if cancel is not None and cancel.is_set():
                pool.shutdown(wait=False, cancel_futures=True)
                break
            results.append(judgement)
            if on_result is not None:
                on_result(judgement)
    return results


@dataclass(frozen=True)
class Summary:
    """判定の結果のまとめ(画面の状態の欄・MCP の結果に出す数)。"""
    total: int                    # 判定する銘柄数(市場の銘柄数)
    finished: int                 # 判定を終えた銘柄数(中止すると total より少ない)
    judged: int                   # 判定できた銘柄数
    latest: pd.Timestamp | None   # 判定できた銘柄の最新の足の日付(データの最終日)
    matched: int                  # 条件に合った銘柄数(データが古い銘柄も含む)
    matched_latest: int           # 条件に合い、最新の足が latest の銘柄数
    stale: int                    # データが古い銘柄数(最新の足が latest より前。売買停止・上場廃止など)
    missing: int                  # データがない銘柄数
    failed: int                   # 判定に失敗した銘柄数
    no_fundamentals: int          # 決算が未保存で、財務条件に合わなかった銘柄数

    @property
    def cancelled(self) -> bool:
        return self.finished < self.total


def summarize(results: list[Judgement], total: int) -> Summary:
    """判定の結果をまとめる。"""
    judged = [j for j in results if not j.error]
    latest = max((j.date for j in judged), default=None)
    hits = [j for j in judged if j.matched]
    missing = sum(j.error == NO_DATA for j in results)
    return Summary(
        total=total,
        finished=len(results),
        judged=len(judged),
        latest=latest,
        matched=len(hits),
        matched_latest=sum(j.date == latest for j in hits),
        stale=0 if latest is None else sum(j.date < latest for j in judged),
        missing=missing,
        failed=len(results) - len(judged) - missing,
        no_fundamentals=sum(j.no_fundamentals for j in judged),
    )


def hits(results: list[Judgement], latest_only: bool = True) -> list[Judgement]:
    """条件に合った銘柄を、合図の日の新しい順(同じ日はコードの逆順。画面の既定の並びと同じ)に返す。

    latest_only なら、最新の足がデータの最終日の銘柄だけ(画面の「最新の取引日の銘柄だけ」と同じ)。
    """
    judged = [j for j in results if not j.error]
    latest = max((j.date for j in judged), default=None)
    found = [j for j in judged if j.matched and (not latest_only or j.date == latest)]
    found.sort(key=lambda j: (j.signal_date, j.code), reverse=True)
    return found


# ---- プリセット(画面のプリセットの欄と同じ 3 種類) ----

KIND_USER = "保存"
KIND_BUILTIN = "組み込み"
KIND_STRATEGY = "ストラテジー"


@dataclass(frozen=True)
class Preset:
    """プリセット 1 つ(種類・条件セット・説明)。"""
    kind: str                 # KIND_USER・KIND_BUILTIN・KIND_STRATEGY
    condition_set: ConditionSet
    description: str = ""     # ストラテジーの説明(ほかは空)

    @property
    def name(self) -> str:
        return self.condition_set.name


def presets() -> tuple[list[Preset], list[str]]:
    """保存(screening_presets.json)・組み込み・ストラテジーのプリセット(この順)。

    読めなかった保存の条件セットは飛ばし、その理由を 2 つ目に返す。
    ストラテジーは定義で書かれたもの(RuleStrategy)の買い条件だけ(画面と同じ。名前はストラテジーの名前)。
    """
    user, problems = load_user_presets()
    found = [Preset(KIND_USER, p) for p in user] + [Preset(KIND_BUILTIN, s) for s in BUILTIN_SETS]
    try:
        strategies = all_strategies()
    except Exception as e:  # noqa: BLE001  usr_strategies.py が壊れていても、ほかのプリセットは使えるように
        problems.append(f"ストラテジーを読めません: {type(e).__name__}: {e}")
        strategies = {}
    for name, strategy in strategies.items():
        if isinstance(strategy, RuleStrategy):
            buy = strategy.definition.buy
            found.append(Preset(KIND_STRATEGY, ConditionSet(name, buy.signals, buy.filters, buy.freshness_days,
                                                            buy.fundamentals, buy.sector), strategy.description))
    return found, problems


def _selftest() -> None:
    """簡単なセルフテスト(python core_screening.py)。保存済みのデータを少しだけ使う。"""
    from core_stocks import load_listed
    from core_strategies import FundamentalRow

    listed = load_listed(us=True, fx=True, commodities=True, crypto=True)
    for choice in MARKETS:
        market_codes(listed, choice)  # どの市場でも落ちない
    codes = market_codes(listed, "プライム")[:40]
    condition_set = ConditionSet("テスト", fundamentals=(FundamentalRow("per", "max", 15.0),))
    seen = []
    results = scan(condition_set, codes, on_result=seen.append, workers=2)
    assert len(results) == len(seen) == len(codes)
    summary = summarize(results, len(codes))
    assert summary.finished == summary.total == len(codes)
    for j in hits(results):
        assert j.matched and j.metric_values and j.metric_values[0][1] <= 15.0
    assert judge(condition_set, "ZZZZ").error == NO_DATA
    found, _ = presets()
    assert {p.kind for p in found} >= {KIND_BUILTIN}

    # 業種の条件: 「のみ」は区分の銘柄だけ、「除く」は区分の銘柄を除く。市場が違う業種は「のみ」なら 0 銘柄
    banks = SectorRule(SECTOR_JP, "include", ("銀行業", "保険業"))
    only = apply_sector(listed, market_codes(listed, "プライム"), banks)
    assert only and all(listed.at[c, "33業種区分"] in ("銀行業", "保険業") for c in only)
    rest = apply_sector(listed, market_codes(listed, "プライム"), replace(banks, mode="exclude"))
    assert len(only) + len(rest) == len(market_codes(listed, "プライム"))
    assert apply_sector(listed, market_codes(listed, "米国すべて"), banks) == []
    us_fin = apply_sector(listed, market_codes(listed, "米国すべて"), SectorRule(SECTOR_US, "include", ("Financials",)))
    assert us_fin and all(listed.at[c, "33業種区分"] == "Financials" for c in us_fin)
    # 条件セットの保存の形: 業種・時価総額を書いて読み戻せる。前の版の形(業種なし)も読める
    with_sector = ConditionSet("業種", fundamentals=(FundamentalRow("market_cap", "min", 1000.0),), sector=banks)
    assert ConditionSet.from_json(with_sector.to_json()) == with_sector
    assert ConditionSet.from_json({"name": "前の版", "signals": [], "filters": [], "freshness_days": 5}).sector is None
    # 時価総額は億で比べる(1,000 億以上)
    cap = FundamentalRow("market_cap", "min", 1000.0)
    assert cap.check(cap.scaled(2e11)) and not cap.check(cap.scaled(5e10))
    assert cap.label == "時価総額 1,000 億以上(東証は億円・米国は億ドル)" and cap.label_in("ドル") == "時価総額 1,000 億ドル以上"
    assert with_sector.to_json()["fundamentals"][0]["unit"].startswith("億")  # 保存したファイルでも単位が分かる
    # 業種が分からない銘柄(未分類)は、「のみ」で外れ、「除く」で残る
    us_all = market_codes(listed, "米国すべて")
    unknown = [c for c in us_all if sector_of_listed(SECTOR_US, listed.at[c, "33業種区分"]) is None]
    us_rule = SectorRule(SECTOR_US, "include", ("Financials",))
    assert not set(unknown) & set(apply_sector(listed, us_all, us_rule))
    assert set(unknown) <= set(apply_sector(listed, us_all, replace(us_rule, mode="exclude")))
    # 株式でない市場(FX など)では、業種・時価総額の条件を外す(ほかの条件は残す)
    mixed = replace(with_sector, fundamentals=(cap, FundamentalRow("per", "max", 15.0)))
    kept, dropped = stock_conditions(mixed, "FX")
    assert kept.sector is None and [r.metric for r in kept.fundamentals] == ["per"] and len(dropped) == 2
    assert stock_conditions(mixed, "プライム") == (mixed, [])
    # 条件に合った株式には、時価総額(億)が付く
    assert any(not math.isnan(j.market_cap) for j in hits(results))
    print(f"core_screening: セルフテスト OK({summary.judged} 銘柄を判定、該当 {summary.matched_latest})")


if __name__ == "__main__":
    _selftest()
