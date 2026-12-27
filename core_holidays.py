"""取引所の休場日(祝日・年末年始)を、決まりから計算する。

データが最新かの判定(core_gather.expected_last_day)で、休場日を「データがあるはずの日」に数えないために使う。
どの休場日の表を使うかは、市場ごとに core_markets.Market.holidays に持つ。
    "jp"  東証・日本国債の利回り   国民の祝日(振替休日・国民の休日を含む)と、12/31〜1/3
    "us"  米国株・米国債の利回り・コモディティ   ニューヨーク証券取引所の休場日
    "fx"  FX                       元日とクリスマスだけ(各国の祝日も足がある)
    ""    休場日なし(暗号通貨)
今の決まり(2022 年からの形)で計算する。臨時の休場(大統領の国葬など)と、特別法で動いた祝日(2021 年までの
五輪など)は入らない。臨時の休場の翌日は、前と同じく「更新が必要」と出ることがある。

使い方:
    is_holiday("us", date(2026, 12, 25))  # True
    python core_holidays.py --test        # セルフテスト(通信しない)
"""

import sys
from datetime import date, timedelta
from functools import lru_cache

ONE_DAY = timedelta(days=1)


def _nth_monday(year: int, month: int, n: int) -> date:
    """その月の第 n 月曜日。"""
    return _nth_weekday(year, month, 0, n)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """その月の第 n の曜日(weekday は月曜 0〜日曜 6)。"""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _easter(year: int) -> date:
    """復活祭の日曜日(グレゴリオ暦の計算法)。"""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


@lru_cache
def us_holidays(year: int) -> frozenset[date]:
    """ニューヨーク証券取引所の休場日。土曜の祝日は前の金曜、日曜の祝日は次の月曜に休む。"""
    days = {
        _nth_monday(year, 1, 3),                         # キング牧師の日
        _nth_monday(year, 2, 3),                         # 大統領の日
        _easter(year) - timedelta(days=2),               # 聖金曜日
        date(year, 5, 31) - timedelta(days=date(year, 5, 31).weekday()),  # 戦没者追悼記念日(5 月の最後の月曜)
        _nth_monday(year, 9, 1),                         # 労働者の日
        _nth_weekday(year, 11, 3, 4),                    # 感謝祭(第 4 木曜)
    }
    for month, day in ((1, 1), (6, 19), (7, 4), (12, 25)):
        fixed = date(year, month, day)
        if fixed.weekday() == 6:
            fixed += ONE_DAY
        elif fixed.weekday() == 5:
            if month == 1:  # 元日が土曜の年は、前の金曜(大みそか)も取引する
                continue
            fixed -= ONE_DAY
        days.add(fixed)
    return frozenset(days)


@lru_cache
def jp_holidays(year: int) -> frozenset[date]:
    """東証の休場日(国民の祝日・振替休日・国民の休日と、12/31〜1/3)。"""
    # 春分・秋分の日は天文計算の近似式(1980〜2099 年で使える)。正式には前の年の 2 月に官報で決まる
    spring = int(20.8431 + 0.242194 * (year - 1980)) - (year - 1980) // 4
    autumn = int(23.2488 + 0.242194 * (year - 1980)) - (year - 1980) // 4
    national = {
        date(year, 1, 1), _nth_monday(year, 1, 2), date(year, 2, 11), date(year, 2, 23), date(year, 3, spring),
        date(year, 4, 29), date(year, 5, 3), date(year, 5, 4), date(year, 5, 5), _nth_monday(year, 7, 3),
        date(year, 8, 11), _nth_monday(year, 9, 3), date(year, 9, autumn), _nth_monday(year, 10, 2),
        date(year, 11, 3), date(year, 11, 23),
    }
    days = set(national)
    for day in national:
        if day.weekday() == 6:  # 振替休日: 日曜の祝日の後の、最初の祝日でない日
            while day in national:
                day += ONE_DAY
            days.add(day)
        elif day + 2 * ONE_DAY in national:  # 国民の休日: 祝日に挟まれた日(2026-09-22 など)
            days.add(day + ONE_DAY)
    return frozenset(days | {date(year, 1, 2), date(year, 1, 3), date(year, 12, 31)})


def is_holiday(calendar: str, day: date) -> bool:
    """その日が休場日か(土日は見ない)。calendar は Market.holidays("jp"・"us"・"fx"・"")。"""
    if calendar == "jp":
        return day in jp_holidays(day.year)
    if calendar == "us":
        return day in us_holidays(day.year)
    if calendar == "fx":
        return (day.month, day.day) in ((1, 1), (12, 25))
    if calendar:
        raise ValueError(f"休場日の表がありません: {calendar!r}")
    return False


def _self_test() -> None:
    """休場日と、データがそろっているはずの最終日を確かめる(通信しない)。"""
    from datetime import datetime, timezone

    from core_gather import expected_last_day
    from core_markets import COMMODITY, CRYPTO, FX, JP, RATE_JP, RATE_US, US

    def weekdays(days) -> list[str]:
        return [f"{d:%m-%d}" for d in sorted(days) if d.weekday() < 5]

    # 取引所の発表している休場日(平日の分)
    assert weekdays(us_holidays(2026)) == ["01-01", "01-19", "02-16", "04-03", "05-25", "06-19", "07-03", "09-07",
                                           "11-26", "12-25"]
    assert weekdays(us_holidays(2027)) == ["01-01", "01-18", "02-15", "03-26", "05-31", "06-18", "07-05", "09-06",
                                           "11-25", "12-24"]
    assert weekdays(us_holidays(2022))[0] == "01-17"  # 元日が土曜。前の金曜も休まない
    assert not is_holiday("us", date(2021, 12, 31))
    assert weekdays(jp_holidays(2026)) == ["01-01", "01-02", "01-12", "02-11", "02-23", "03-20", "04-29", "05-04",
                                           "05-05", "05-06", "07-20", "08-11", "09-21", "09-22", "09-23", "10-12",
                                           "11-03", "11-23", "12-31"]
    assert weekdays(jp_holidays(2027)) == ["01-01", "01-11", "02-11", "02-23", "03-22", "04-29", "05-03", "05-04",
                                           "05-05", "07-19", "08-11", "09-20", "09-23", "10-11", "11-03", "11-23",
                                           "12-31"]

    def expected(market, *utc) -> str:
        return expected_last_day(datetime(*utc, tzinfo=timezone.utc), market)

    # 2026-12-28 07:46(日本時間)。クリスマス(金曜)の後の週末。東証は 12/25 も取引日
    now = (2026, 12, 27, 22, 46)
    assert expected(JP, *now) == "2026-12-25"
    assert [expected(m, *now) for m in (US, RATE_US, COMMODITY, FX, RATE_JP)] == ["2026-12-24"] * 5
    assert expected(CRYPTO, *now) == "2026-12-26"
    # 感謝祭(木曜)の翌朝。FX は取引がある
    assert expected(US, 2026, 11, 27, 5) == "2026-11-25"
    assert expected(FX, 2026, 11, 27, 5) == "2026-11-26"
    # 年末年始。1/4(月)の朝は大納会の 12/30 まで、引けた後は当日。日本国債は公表の遅れでもう 1 営業日前
    assert expected(JP, 2027, 1, 3, 23) == "2026-12-30"
    assert expected(JP, 2027, 1, 4, 8) == "2027-01-04"
    assert expected(RATE_JP, 2027, 1, 3, 23) == "2026-12-29"
    assert expected(US, 2027, 1, 3, 23) == "2026-12-31"
    # シルバーウィーク(9/21〜23)の後
    assert expected(JP, 2026, 9, 23, 23) == "2026-09-18"
    # ふつうの週は前と同じ
    assert expected(US, 2026, 12, 23, 23) == "2026-12-23"
    print("core_holidays: OK")


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        _self_test()
    else:
        print("使い方: python core_holidays.py --test")
