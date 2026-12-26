"""チャートの横軸の計算: 足の番号と日付の変換、未来の点の位置(GUI を含まない部分)。

チャート(gui_chart.py)とサムネイル(core_thumbnails.py)で共通に使う。
横軸は足の番号(0 が最初の足)。最新の足より右は、まだ足のない未来として番号を続ける。

図形の点(Point)の持ち方:
    最新の足か、それより左の点    足の日付だけで持つ(ahead = 0)
    最新の足より右(未来)の点   「基準の足の日付」と「そこから何本先か」と「足の種類」で持つ。
                                  日付で持つと、祝日が過ぎるたびに点が左へ寄るため
                                  基準の足は点を置いたときの最新の足。「最新から何本先」だけを持つと、
                                  足が増えるたびに点が右へ動いてしまう
未来の日付は、土日だけを除いた目安(暗号通貨は土日も数える)。祝日は考えない。
目安を使うのは、目盛りと、点を置いたときと違う足の種類で表示するときの換算だけ。

使い方:
    axis = TimeAxis(daily.index, bars.index, "日足", every_day=False)
    point = axis.point_at(len(bars) + 9, 3200.0)   # 最新の足の 10 本先
    axis.position(point)                           # 足の番号
    python core_timeaxis.py --test                 # 簡単なセルフテスト
"""

import sys
from collections.abc import Iterable
from typing import NamedTuple

import numpy as np
import pandas as pd

TIMEFRAME_RULES = {"日足": None, "週足": "W", "月足": "M"}  # 足の種類 -> pandas の期間
MAX_AHEAD = 2600  # 未来の点を置ける本数の上限(日足で約 10 年)
DRAWING_MARGIN = 2   # 未来の図形の右端の先に見せる余白(足の本数)
KEEP_BARS = 20       # 図形が遠い未来にあっても、必ず見せる直近の足の本数
_DAY = pd.Timedelta(days=1)


class Point(NamedTuple):
    """図形の点 1 つ。ahead が 0 なら date の足の上。1 以上なら date の足から、timeframe の足で ahead 本先(未来)。"""
    date: pd.Timestamp
    price: float
    ahead: int = 0
    timeframe: str = ""


def date_at(index: pd.Index, i: int, rule: str | None, every_day: bool) -> pd.Timestamp:
    """足の番号の日付。最新の足より先は目安(日足は次の平日、週足・月足はその期間の最初の平日)。"""
    count = len(index)
    if i < count:
        return index[max(i, 0)]
    ahead = i - count + 1
    if rule:
        date = (index[-1].to_period(rule) + ahead).start_time
        while not every_day and date.weekday() >= 5:
            date += _DAY
        return date
    if every_day:
        return index[-1] + ahead * _DAY
    return pd.Timestamp(np.busday_offset(index[-1].date(), ahead, roll="backward"))


def index_of(index: pd.Index, date: pd.Timestamp, rule: str | None, every_day: bool) -> int:
    """日付を足の番号に直す(その日を含む足。最新の足より先の日付は、目安の番号)。

    週足・月足の足の日付は期間の最初の取引日(月曜が祝日なら火曜)なので、日付ではなく期間で比べる。
    """
    last = index[-1]
    if rule:
        ahead = (date.to_period(rule) - last.to_period(rule)).n
        if ahead > 0:
            return len(index) - 1 + ahead
        date = date.to_period(rule).end_time
    elif date > last:
        ahead = (date - last).days if every_day else int(np.busday_count((last + _DAY).date(), (date + _DAY).date()))
        return len(index) - 1 + ahead
    return max(int(index.searchsorted(date, side="right")) - 1, 0)


class TimeAxis:
    """表示中の足の横軸。日足の日付(daily)は、違う足の種類で置いた点の換算に使う。"""

    def __init__(self, daily: pd.Index, bars: pd.Index, timeframe: str, every_day: bool):
        self.daily, self.bars, self.timeframe, self.every_day = daily, bars, timeframe, every_day
        self.rule = TIMEFRAME_RULES[timeframe]
        self._indexes = {timeframe: bars, "日足": daily}

    @property
    def last(self) -> int:
        """最新の足の番号。"""
        return len(self.bars) - 1

    def date_at(self, i: int) -> pd.Timestamp:
        return date_at(self.bars, i, self.rule, self.every_day)

    def index_of(self, date: pd.Timestamp) -> int:
        return index_of(self.bars, date, self.rule, self.every_day)

    def point_at(self, i: int, price: float) -> Point:
        """足の番号と価格から点を作る。未来なら、最新の足を基準にした本数で持つ。"""
        i = min(max(i, 0), self.last + MAX_AHEAD)
        if i <= self.last:
            return Point(self.bars[i], price)
        return Point(self.bars[-1], price, i - self.last, self.timeframe)

    def position(self, point: Point) -> int:
        """点の足の番号。点を置いたときと同じ足の種類なら本数のまま、違う種類なら目安の日付で換算する。"""
        if not point.ahead:
            return self.index_of(point.date)
        index, i = self._own_index(point)
        if point.timeframe == self.timeframe:
            return i
        return self.index_of(date_at(index, i, TIMEFRAME_RULES[point.timeframe], self.every_day))

    def opening_view(self, points: Iterable[Point], width: float, right: float) -> tuple[float, float]:
        """開いたときの表示範囲(左端, 右端)。right は、未来に点がないときの右端。

        未来に点(points)があれば、いちばん右の点が見えるところまで右へずらす。
        点が遠くても直近の KEEP_BARS 本は見えるよう、足りなければ width より広げる。
        """
        right = max([right, *(self.position(p) + DRAWING_MARGIN for p in points if p.ahead)])
        return min(right - width, len(self.bars) - KEEP_BARS - 1), right

    def settle(self, point: Point) -> Point:
        """実際の足が追いついた未来の点を、足の日付だけの点に直す。まだ未来の点はそのまま。"""
        if point.ahead:
            index, i = self._own_index(point)
            if i < len(index):
                return Point(index[i], point.price)
        return point

    def _own_index(self, point: Point) -> tuple[pd.Index, int]:
        """未来の点を置いたときの足の種類での、足の並びと番号。"""
        index = self._indexes.get(point.timeframe)
        rule = TIMEFRAME_RULES[point.timeframe]
        if index is None:  # 期間ごとの最初の取引日(core_monthly.resample の日付と同じ)
            index = self.daily[~self.daily.to_period(rule).duplicated()]
            self._indexes[point.timeframe] = index
        return index, index_of(index, point.date, rule, self.every_day) + point.ahead


def _selftest() -> None:
    from core_monthly import resample

    holidays = pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-12", "2026-02-11", "2026-02-23", "2026-03-20",
                               "2026-04-29", "2026-05-04", "2026-05-05", "2026-05-06"])
    weekdays = pd.bdate_range("2025-06-02", "2026-06-30")
    for index, every_day in ((weekdays[~weekdays.isin(holidays)], False),
                             (pd.date_range("2025-06-02", "2026-06-30"), True)):
        full = pd.DataFrame({c: 1.0 for c in ("Open", "High", "Low", "Close", "Volume")}, index=index)

        def axis_of(count: int, timeframe: str) -> TimeAxis:
            daily = full.iloc[:count]
            return TimeAxis(daily.index, resample(daily, TIMEFRAME_RULES[timeframe]).index, timeframe, every_day)

        for count in range(120, 200, 3):
            for timeframe in TIMEFRAME_RULES:
                axis = axis_of(count, timeframe)
                # 番号 -> 日付・点 -> 番号 で元に戻る
                for i in range(axis.last + 80):
                    assert axis.index_of(axis.date_at(i)) == i
                    assert axis.position(axis.point_at(i, 1.0)) == i
                # 祝日をはさんで足が増えても、同じ足の種類では位置が変わらない。追いついたら日付だけの点になる
                for ahead in (1, 2, 40):
                    point = axis.point_at(axis.last + ahead, 1.0)
                    for later in (5, 30, 75):
                        after = axis_of(count + later, timeframe)
                        assert after.position(point) == axis.last + ahead
                        settled = after.settle(point)
                        assert (settled.ahead == 0) == (axis.last + ahead <= after.last)
                        assert after.position(settled) == axis.last + ahead
                        # 追いついた後は、ほかの足の種類でも位置が同じ
                        if not settled.ahead:
                            for other in TIMEFRAME_RULES:
                                view = axis_of(count + later, other)
                                assert view.position(point) == view.position(settled)
    # 開いたときの表示範囲: 未来に点がなければそのまま、あれば右へずらし、遠ければ直近の足が残るところまで広げる
    axis = TimeAxis(weekdays, weekdays, "日足", False)
    count = len(weekdays)
    assert axis.opening_view([axis.point_at(5, 1.0)], 120, count + 1) == (count - 119, count + 1)
    for ahead in (30, 300):
        lo, hi = axis.opening_view([axis.point_at(axis.last + ahead, 1.0)], 120, count + 1)
        assert hi == axis.last + ahead + DRAWING_MARGIN
        assert lo == (hi - 120 if ahead == 30 else count - KEEP_BARS - 1)
    print("core_timeaxis: すべての確認に通りました。")


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        _selftest()
    else:
        print(__doc__)
