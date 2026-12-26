"""株価データのバイナリ形式(TCAN)の読み書き(pico_26121906_binary_format.md)。

1 銘柄 1 ファイル(stock_database/T7203.tcan、monthly_database/T7203.tcan など。ファイル名で銘柄を決める)。
日足と月足は別ファイルで、形式は同じ(FileHeader の時間足で区別する)。銘柄名・市場・セクターは持たない(マスター側で持つ)。
数値はすべてリトルエンディアン。

FileHeader(32 バイト固定)
    0   マジック "TCAN"           4 バイト
    4   バージョン(今は 2)        uint16   1 は小数の桁数(bit5-7)を使わない形。2 でも読める
    6   時間足(TIMEFRAMES)        uint16   0:1分 1:5分 2:10分 3:15分 4:30分 5:1時間 6:4時間 7:1日 8:1週間 9:1か月
    8   件数                       uint32
    12  最初の日付                 int32    (日付の表現は下の「日付」。件数 0 のときは 0)
    16  最後の日付                 int32    差分更新の判定で、Payload を走査しなくて済むように持つ
    20  Payload のバイト数         uint32
    24  CRC32(Payload の)         uint32
    28  予約(0)                   uint32

Payload: レコードの繰り返し。各レコードは 4 バイトの倍数の長さで、32bit の値は 4 バイト境界に置く
(足りないところは 0 の詰め物 2 バイト)。レコードの中の並び:
    RecordHeader       uint16 (下の表)
    出来高             16bit   出来高なしのビットが 0 のときだけ。RecordHeader の次は必ずこれ
    日付               int32   日付更新のビットが 1 のときだけ(28bit。うち 1bit は符号)
    始値・高値・安値・終値     フォーマットの型で 4 つ(終値のみのビットが 1 なら終値だけ 1 つ)。
                               整数の型(uint16・int32)は、値 ÷ 10^(小数の桁数) が価格

    普通の株(日付なし・uint16): RecordHeader + 出来高 + 始値・高値・安値・終値 = 12 バイト
    最小(出来高なし・終値のみ・16bit): RecordHeader + 終値 = 4 バイト

RecordHeader(16bit)
    bit0      日付更新。0 なら前の足の日付に時間足を足す(1 か月は暦の 1 か月)。1 なら日付を持つ
              (先頭の足、金曜→月曜、祝日の後など、足して合わない足はすべて 1)
    bit1-4    フォーマット(4bit)
                  bit1-2  価格の型 0:uint16 1:float16 2:int32 3:float32
                  bit3    出来高なし(出来高が 0 の足。出来高の 16bit を省く)
                  bit4    終値のみ(始値=高値=安値=終値の足。値を 1 つだけ持つ)
    bit5-7    小数の桁数(0〜7。バージョン 2 から)。整数の型(uint16・int32)の値を 10^桁数 で割ったものが価格
              (1467.4 円は 14674 と 1 桁、$25.65 は 2565 と 2 桁)。float16・float32 では 0
    bit8-15   将来の拡張(今は 0。0 でないファイルは読まない)

日付: 1970-01-01 00:00 UTC からの分。日足・月足の日付(取引所の日付)は、その日の 00:00 UTC として持つ。
    28bit(符号付き)で ±約 255 年(1715 年〜2225 年)。

価格の型の選び方(足ごと。始値・高値・安値・終値のすべてで判定。choose_type):
    まず、4 つの値が「小数 d 桁の整数」で正確に表せる一番小さい d(0〜7)を探す(10^d 倍して整数にし、
    10^d で割ると元の値に戻ること。int32 の範囲に収まること)。
    整数(d = 0)  マイナスがあれば int32 / 0〜65535 なら uint16 / それより大きければ int32 / int32 でも表せなければ float32
    小数(d ≥ 1)  10^d 倍した値が 0〜65535 なら uint16(小数 d 桁) / float16 で元の値に戻れば float16 /
                  10^d 倍した値が int32 に収まれば int32(小数 d 桁) / どれも無理なら float32
    (小数の桁数つきの型は指示書の 4 つの型の外。容量を小さくするために本人の指示で足した)
    「float16 で戻る」は、float16 にした値を最短の 10 進数に直したもの(numpy の表示)が元の値と一致すること。
    読み込みでも float16・float32 の値は最短の 10 進数に直す(float32 の 1467.4000244… を 1467.4 に戻す)。
    float32 は有効数字が約 7 桁なので、それより細かい値(BTC/JPY の 15,000,000.1234 など)は丸まる。

出来高: 16bit の独自の浮動小数(符号なし。上位 6bit が指数 e、下位 10bit が仮数 m)。
    e = 0 なら m(0〜1023)、e ≥ 1 なら (1024 + m) × 2^(e-1)。2,047 までは正確、それより大きい値の誤差は最大約 0.05%。
    最大は約 9.2 × 10^18(暗号通貨の円建ての出来高 3.7 × 10^13 も入る)。
    IEEE の float16 は最大 65,504 で株の出来高が入らないため、この形にした(本人の確認済み)。

保存は一時ファイルに書いてから置き換える(書き込みの途中でアプリを閉じても、前のファイルは壊れない)。

使い方:
    python core_tcan.py --test           # セルフテスト
    python core_tcan.py stock_database/T7203.tcan   # 中身を表示する
"""

import os
import struct
import sys
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from core_settings import replace_file

EXTENSION = ".tcan"
MAGIC = b"TCAN"
VERSION = 2
COLUMNS = ["Open", "High", "Low", "Close", "Volume"]
PRICE_COLUMNS = ["Open", "High", "Low", "Close"]

# 時間足(FileHeader に入れる値)
TF_1MIN, TF_5MIN, TF_10MIN, TF_15MIN, TF_30MIN, TF_1HOUR, TF_4HOUR, TF_DAY, TF_WEEK, TF_MONTH = range(10)
TIMEFRAMES = {TF_1MIN: "1分", TF_5MIN: "5分", TF_10MIN: "10分", TF_15MIN: "15分", TF_30MIN: "30分",
              TF_1HOUR: "1時間", TF_4HOUR: "4時間", TF_DAY: "1日", TF_WEEK: "1週間", TF_MONTH: "1か月"}
# 時間足 1 本の長さ(分)。1 か月は長さが決まらないので、暦で足す(_next_minutes)
STEP_MINUTES = {TF_1MIN: 1, TF_5MIN: 5, TF_10MIN: 10, TF_15MIN: 15, TF_30MIN: 30, TF_1HOUR: 60, TF_4HOUR: 240,
                TF_DAY: 1440, TF_WEEK: 10080}

HEADER = struct.Struct("<4sHHIiiIII")
assert HEADER.size == 32

# RecordHeader のビット
FLAG_DATE = 1 << 0
TYPE_SHIFT = 1
FLAG_NO_VOLUME = 1 << 3
FLAG_CLOSE_ONLY = 1 << 4
SCALE_SHIFT = 5  # bit5-7: 小数の桁数(整数の型だけ)
MAX_SCALE = 7
KNOWN_BITS = 0xFF

# 価格の型(RecordHeader の bit1-2)
UINT16, FLOAT16, INT32, FLOAT32 = range(4)
TYPE_NAMES = {UINT16: "uint16", FLOAT16: "float16", INT32: "int32", FLOAT32: "float32"}

EPOCH = pd.Timestamp("1970-01-01")
DATE_MIN, DATE_MAX = -(1 << 27), (1 << 27) - 1  # 28bit(符号付き)

VOLUME_MANTISSA_BITS = 10
VOLUME_MAX_EXPONENT = 53  # (1024 + 1023) × 2^52 が int64 に収まる最大


class TcanError(ValueError):
    """TCAN ファイルが壊れている・読めない形式。"""


@dataclass(frozen=True)
class FileInfo:
    """FileHeader の中身。"""
    timeframe: int
    count: int
    first: pd.Timestamp | None  # 件数 0 なら None
    last: pd.Timestamp | None
    payload_size: int
    crc32: int
    version: int = VERSION


# ---- 日付 ----

def to_minutes(index: pd.Index) -> np.ndarray:
    """日付(DatetimeIndex)を 1970-01-01 UTC からの分にする。時間帯つきなら UTC に直す。範囲外は TcanError。"""
    index = pd.DatetimeIndex(index)
    if index.tz is not None:
        index = index.tz_convert("UTC").tz_localize(None)
    minutes = (index - EPOCH) // pd.Timedelta(minutes=1)
    minutes = np.asarray(minutes, dtype=np.int64)
    if len(minutes) and (minutes.min() < DATE_MIN or minutes.max() > DATE_MAX):
        raise TcanError("日付が 28bit で表せる範囲(1715 年〜2225 年)の外です")
    return minutes


def from_minutes(minutes) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(EPOCH + pd.to_timedelta(np.asarray(minutes, dtype=np.int64), unit="min"))


# ---- 出来高(16bit の独自の浮動小数) ----

def encode_volume(volume) -> np.ndarray:
    """出来高を 16bit の符号に。NaN・マイナスは 0、大きすぎる値は最大値にする。"""
    v = np.nan_to_num(np.asarray(volume, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    v = np.rint(np.maximum(v, 0.0))
    small = v < 1024
    _, k = np.frexp(np.where(small, 1024.0, v))  # v = f × 2^k(0.5 ≤ f < 1)
    e = k.astype(np.int64) - 10                # (1024〜2047) × 2^(e-1) になる e
    q = np.rint(v / np.ldexp(1.0, e - 1))
    carry = q >= 2048                          # 丸めで 2048 になったら、指数を 1 つ上げる
    e = np.where(carry, e + 1, e)
    q = np.where(carry, 1024, q)
    over = e > VOLUME_MAX_EXPONENT
    e = np.where(over, VOLUME_MAX_EXPONENT, e)
    q = np.where(over, 2047, q)
    code = np.where(small, v, (e << VOLUME_MANTISSA_BITS) | (q.astype(np.int64) - 1024))
    return code.astype(np.uint16)


def decode_volume(code) -> np.ndarray:
    code = np.asarray(code, dtype=np.int64)
    e = code >> VOLUME_MANTISSA_BITS
    m = code & ((1 << VOLUME_MANTISSA_BITS) - 1)
    big = (1024 + m) << np.maximum(e - 1, 0)
    return np.where(e == 0, m, big).astype(np.int64)


# ---- 価格 ----

def _shortest(values: np.ndarray, dtype) -> np.ndarray:
    """dtype(float16・float32)にした値を、最短の 10 進数で float64 に戻す(1467.4000244… -> 1467.4)。

    numpy の表示(astype(str))と同じ値になるが、文字列を通すと遅いので、有効数字 1 桁から順に丸めて、
    dtype に戻すと元と同じになる一番短い桁を探す(float16 は 5 桁、float32 は 9 桁あれば必ず戻る)。
    """
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        small = np.asarray(values, dtype=dtype)
        out = small.astype(np.float64)
        targets = np.isfinite(out) & (out != 0)
        if not targets.any():
            return out
        x, goal = out[targets], small[targets]
        exponent = np.floor(np.log10(np.abs(x))).astype(np.int64)
        found = np.full(x.shape, np.nan)
        done = np.zeros(x.shape, dtype=bool)
        for digits in range(1, (5 if np.dtype(dtype) == np.float16 else 9) + 1):
            k = digits - 1 - exponent  # 小数点以下の桁数(マイナスなら 10 の位以上で丸める)
            up = 10.0 ** np.abs(k)
            rounded = np.where(k >= 0, np.rint(x * up) / up, np.rint(x / up) * up)
            hit = ~done & (rounded.astype(dtype) == goal)
            found[hit] = rounded[hit]
            done |= hit
            if done.all():
                break
        if not done.all():  # 念のため(ここには来ない見込み)。numpy の表示で直す
            found[~done] = goal[~done].astype(str).astype(np.float64)
        out[targets] = found
        return out


def choose_type(prices: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """足ごとの価格の型を選ぶ(prices は 足の数 × 4 の float64)。選び方はこのファイルの説明のとおり。

    戻り値は (型, 小数の桁数, 整数の型で持つ値 足の数 × 4)。小数の桁数は整数の型の足だけ(ほかは 0)。
    """
    prices = np.asarray(prices, dtype=np.float64).reshape(-1, 4)
    n = len(prices)
    finite = np.all(np.isfinite(prices), axis=1)
    scales = np.full(n, -1, dtype=np.int64)  # 小数 d 桁の整数で表せる一番小さい d(表せなければ -1)
    scaled = np.zeros((n, 4), dtype=np.int64)
    with np.errstate(invalid="ignore", over="ignore"):
        for digits in range(MAX_SCALE + 1):
            unit = 10.0 ** digits
            whole = np.rint(prices * unit)
            exact = np.all((np.abs(whole) < 2 ** 31) & (whole / unit == prices), axis=1)  # 読み込みと同じ計算で戻るか
            new = finite & exact & (scales < 0)
            scales[new] = digits
            scaled[new] = whole[new].astype(np.int64)
            if not (finite & (scales < 0)).any():
                break
        fits = scales >= 0
        u16 = fits & np.all((scaled >= 0) & (scaled <= 65535), axis=1)
        decimal = scales != 0  # 小数がある(または小数の桁数で表せない)足だけ float16 を考える
        back16 = np.zeros_like(prices)
        back16[decimal] = _shortest(prices[decimal], np.float16)
        f16 = decimal & np.all((back16 == prices) | (np.isnan(prices) & np.isnan(back16)), axis=1)
    kinds = np.select([u16, f16, fits], [UINT16, FLOAT16, INT32], default=FLOAT32).astype(np.int64)
    scales = np.where((kinds == UINT16) | (kinds == INT32), scales, 0)
    return kinds, scales, scaled


# ---- レコードの形 ----

@dataclass(frozen=True)
class Layout:
    """RecordHeader の値ごとのレコードの形(詰め物込みで 4 バイトの倍数)。"""
    size: int
    has_volume: bool
    has_date: bool
    close_only: bool
    kind: int
    scale: int       # 小数の桁数(整数の型の値 ÷ 10^scale が価格)
    dtype: np.dtype  # numpy の構造体の型(h: RecordHeader、v: 出来高、d: 日付、p: 価格)


_NUMPY_TYPE = {UINT16: "<u2", FLOAT16: "<f2", INT32: "<i4", FLOAT32: "<f4"}
_layouts: dict[int, Layout] = {}


def _layout(flags: int) -> Layout:
    found = _layouts.get(flags)
    if found is not None:
        return found
    if flags & ~KNOWN_BITS:
        raise TcanError(f"このバージョンでは読めないレコードです(RecordHeader {flags:#06x})")
    has_volume = not flags & FLAG_NO_VOLUME
    has_date = bool(flags & FLAG_DATE)
    close_only = bool(flags & FLAG_CLOSE_ONLY)
    kind = (flags >> TYPE_SHIFT) & 0b11
    scale = flags >> SCALE_SHIFT
    if scale and kind in (FLOAT16, FLOAT32):
        raise TcanError(f"浮動小数の型に小数の桁数があります(RecordHeader {flags:#06x})")
    names, formats, offsets = ["h"], ["<u2"], [0]
    offset = 2
    if has_volume:  # RecordHeader の次は必ず出来高
        names, formats, offsets, offset = names + ["v"], formats + ["<u2"], offsets + [offset], offset + 2
    if has_date:
        offset += offset % 4  # 32bit の値は 4 バイト境界に置く
        names, formats, offsets, offset = names + ["d"], formats + ["<i4"], offsets + [offset], offset + 4
    width = 2 if kind in (UINT16, FLOAT16) else 4
    if width == 4:
        offset += offset % 4
    count = 1 if close_only else 4
    names, formats, offsets = names + ["p"], formats + [(_NUMPY_TYPE[kind], (count,))], offsets + [offset]
    offset += width * count
    size = offset + (-offset) % 4
    dtype = np.dtype({"names": names, "formats": formats, "offsets": offsets, "itemsize": size})
    found = Layout(size, has_volume, has_date, close_only, kind, scale, dtype)
    _layouts[flags] = found
    return found


def _size(flags: int) -> int:
    try:
        return _layout(flags).size
    except TcanError:
        return 0  # 読めない組み合わせ(_walk で TcanError にする)


_SIZES = [_size(flags) for flags in range(KNOWN_BITS + 1)]


# ---- 日付の続き(日付更新のビットが 0 の足) ----

def _next_minutes(minutes: np.ndarray, timeframe: int, steps=1) -> np.ndarray:
    """日付(分)に時間足 steps 本分を足す。1 か月は暦で足し、その月にない日(31 日の翌月など)は DATE_MAX + 1。"""
    minutes = np.asarray(minutes, dtype=np.int64)
    if timeframe != TF_MONTH:
        return minutes + STEP_MINUTES[timeframe] * np.asarray(steps, dtype=np.int64)
    stamp = minutes.astype("datetime64[m]")
    month = stamp.astype("datetime64[M]")
    within = stamp - month.astype("datetime64[m]")  # 月の初めからの時間
    target = month + np.asarray(steps, dtype=np.int64)
    result = target.astype("datetime64[m]") + within
    valid = result.astype("datetime64[M]") == target
    return np.where(valid, result.astype(np.int64), DATE_MAX + 1)


# ---- 書き込み ----

def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    """保存する形にそろえる(日付の昇順。同じ日付は後の行を残す)。"""
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise TcanError(f"列がありません: {missing}")
    df = df[COLUMNS]
    if not df.index.is_monotonic_increasing or df.index.has_duplicates:
        df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


def encode(df: pd.DataFrame, timeframe: int = TF_DAY) -> bytes:
    """DataFrame(日付の index、Open・High・Low・Close・Volume の列)をファイルの中身(bytes)にする。"""
    if timeframe not in TIMEFRAMES:
        raise TcanError(f"時間足の値が違います: {timeframe}")
    df = _prepare(df)
    n = len(df)
    minutes = to_minutes(df.index)
    prices = df[PRICE_COLUMNS].to_numpy(dtype=np.float64)
    kinds, scales, scaled = choose_type(prices)
    volumes = encode_volume(df["Volume"].to_numpy())
    with np.errstate(invalid="ignore"):
        close_only = (prices[:, 0] == prices[:, 3]) & (prices[:, 1] == prices[:, 3]) & (prices[:, 2] == prices[:, 3])
    dated = np.ones(n, dtype=bool)  # 先頭の足と、前の足に時間足を足しても合わない足は日付を持つ
    if n > 1:
        dated[1:] = minutes[1:] != _next_minutes(minutes[:-1], timeframe)
    flags = (kinds << TYPE_SHIFT) | (scales << SCALE_SHIFT) | np.where(dated, FLAG_DATE, 0) | np.where(volumes == 0, FLAG_NO_VOLUME, 0) \
        | np.where(close_only, FLAG_CLOSE_ONLY, 0)
    sizes = np.take(_SIZES, flags) if n else np.zeros(0, dtype=np.int64)
    starts = np.concatenate([[0], np.cumsum(sizes)[:-1]]).astype(np.int64) if n else sizes
    payload = np.zeros(int(sizes.sum()), dtype=np.uint8)
    for value in np.unique(flags):
        layout = _layout(int(value))
        rows = np.nonzero(flags == value)[0]
        records = np.zeros(len(rows), dtype=layout.dtype)
        records["h"] = value
        if layout.has_volume:
            records["v"] = volumes[rows]
        if layout.has_date:
            records["d"] = minutes[rows]
        values = scaled[rows] if layout.kind in (UINT16, INT32) else prices[rows]  # 整数の型は 10^桁数 倍した値
        records["p"] = values[:, 3:4] if layout.close_only else values
        payload[starts[rows, None] + np.arange(layout.size)] = records.view(np.uint8).reshape(len(rows), layout.size)
    payload = payload.tobytes()
    first, last = (int(minutes[0]), int(minutes[-1])) if n else (0, 0)
    header = HEADER.pack(MAGIC, VERSION, timeframe, n, first, last, len(payload), zlib.crc32(payload), 0)
    return header + payload


def write(path: Path, df: pd.DataFrame, timeframe: int = TF_DAY) -> None:
    """ファイルに保存する。一時ファイルに書いてから置き換える(途中で止まっても前のファイルは壊れない)。"""
    data = encode(df, timeframe)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.stem + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        replace_file(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def append(path: Path, added: pd.DataFrame, timeframe: int = TF_DAY) -> None:
    """保存済みのファイルの後ろに足を足す(全体を書き直す。保存済みと同じ日付の足は added で置き換える)。"""
    saved = read(path) if Path(path).exists() else None
    df = added if saved is None else pd.concat([saved, added[COLUMNS]])
    write(path, df, timeframe)


# ---- 読み込み ----

def _parse_header(data: bytes) -> FileInfo:
    if len(data) < HEADER.size:
        raise TcanError("ファイルが短すぎます")
    magic, version, timeframe, count, first, last, size, crc, _ = HEADER.unpack_from(data)
    if magic != MAGIC:
        raise TcanError("TCAN のファイルではありません")
    if version > VERSION:
        raise TcanError(f"新しいバージョンのファイルです(バージョン {version})")
    if timeframe not in TIMEFRAMES:
        raise TcanError(f"時間足の値が違います: {timeframe}")
    stamps = (None, None) if count == 0 else tuple(from_minutes([first, last]))
    return FileInfo(timeframe, count, stamps[0], stamps[1], size, crc, version)


def read_info(path: Path) -> FileInfo:
    """FileHeader だけを読む(最後の日付を知るのに Payload を読まなくてよい)。"""
    with open(path, "rb") as f:
        return _parse_header(f.read(HEADER.size))


def _payload(data: bytes) -> tuple[FileInfo, bytes]:
    info = _parse_header(data)
    payload = data[HEADER.size:]
    if len(payload) != info.payload_size:
        raise TcanError(f"Payload の長さが合いません({len(payload)} / {info.payload_size} バイト)")
    if zlib.crc32(payload) != info.crc32:
        raise TcanError("CRC32 が合いません(ファイルが壊れています)")
    return info, payload


def _walk(payload: bytes, count: int) -> tuple[np.ndarray, np.ndarray]:
    """RecordHeader をたどって、各レコードの (先頭の位置, RecordHeader の値) を返す。"""
    starts, flags = [], []
    pos, end, sizes = 0, len(payload), _SIZES
    try:
        while pos < end:
            value = payload[pos] | (payload[pos + 1] << 8)
            if value > KNOWN_BITS or not sizes[value]:
                _layout(value)  # 読めないレコード(TcanError)
            starts.append(pos)
            flags.append(value)
            pos += sizes[value]
    except IndexError as e:
        raise TcanError("レコードの長さが合いません") from e
    if pos != end or len(starts) != count:
        raise TcanError(f"件数が合いません({len(starts)} / {count} 件)")
    return np.array(starts, dtype=np.int64), np.array(flags, dtype=np.int64)


def _records(payload: bytes, starts: np.ndarray, flags: np.ndarray):
    """レコードの中身を取り出す -> (出来高の符号, 日付(持たない足は 0), 価格 n × 4, 価格の型)。"""
    n = len(starts)
    buffer = np.frombuffer(payload, dtype=np.uint8)
    volumes = np.zeros(n, dtype=np.int64)
    minutes = np.zeros(n, dtype=np.int64)
    prices = np.empty((n, 4), dtype=np.float64)
    kinds = (flags >> TYPE_SHIFT) & 0b11
    for value in np.unique(flags):
        layout = _layout(int(value))
        rows = np.nonzero(flags == value)[0]
        records = buffer[starts[rows, None] + np.arange(layout.size)].copy().view(layout.dtype)[:, 0]
        if layout.has_volume:
            volumes[rows] = records["v"]
        if layout.has_date:
            minutes[rows] = records["d"]
        values = records["p"].astype(np.float64)
        if layout.scale:
            values = values / 10.0 ** layout.scale  # 書き込みの確かめ(choose_type)と同じ計算
        prices[rows] = values  # 終値のみ(1 つ)は 4 つに広がる
    # float16・float32 の値は最短の 10 進数に戻す(float32 の 1467.4000244… -> 1467.4)
    for kind, dtype in ((FLOAT16, np.float16), (FLOAT32, np.float32)):
        rows = kinds == kind
        if rows.any():
            prices[rows] = _shortest(prices[rows], dtype)
    return volumes, minutes, prices, kinds


def decode(data: bytes) -> tuple[FileInfo, pd.DataFrame]:
    """ファイルの中身(bytes)を (FileHeader, DataFrame) にする。壊れていれば TcanError。"""
    info, payload = _payload(data)
    starts, flags = _walk(payload, info.count)
    volumes, minutes, prices, _ = _records(payload, starts, flags)
    if len(flags):
        dated = (flags & FLAG_DATE) != 0
        if not dated[0]:
            raise TcanError("先頭のレコードに日付がありません")
        index = np.arange(len(flags))
        base = np.maximum.accumulate(np.where(dated, index, 0))  # その足より前で、最後に日付を持つ足
        minutes = np.where(dated, minutes, _next_minutes(minutes[base], info.timeframe, index - base))
    df = pd.DataFrame(prices, columns=PRICE_COLUMNS, index=from_minutes(minutes))
    df["Volume"] = decode_volume(volumes)
    df.index.name = "Date"
    return info, df


def read(path: Path) -> pd.DataFrame:
    """ファイル全体を読む(件数 0 なら空の DataFrame)。壊れていれば TcanError(ValueError の仲間)。"""
    with open(path, "rb") as f:
        return decode(f.read())[1]


def read_types(path: Path) -> pd.Series:
    """足ごとの価格の型の名前(確かめる用。uint16・float16・int32・float32。小数の桁数つきは "uint16/10^1" など)。"""
    with open(path, "rb") as f:
        info, payload = _payload(f.read())
    _, flags = _walk(payload, info.count)
    return pd.Series([type_name(int(value)) for value in flags], dtype=str)


def type_name(flags: int) -> str:
    """RecordHeader の値から、価格の型の名前。"""
    layout = _layout(flags)
    return TYPE_NAMES[layout.kind] + (f"/10^{layout.scale}" if layout.scale else "")


def last_row(path: Path) -> pd.Series | None:
    """最後の足だけを読む(Open・High・Low・Close・Volume。name が日付)。件数 0 なら None。

    日付は FileHeader の最後の日付。レコードは長さが足ごとに違うので、RecordHeader だけをたどって最後を探す。
    """
    with open(path, "rb") as f:
        info, payload = _payload(f.read())
    if info.count == 0:
        return None
    starts, flags = _walk(payload, info.count)
    volumes, _, prices, _ = _records(payload, starts[-1:], flags[-1:])
    return pd.Series([*prices[0], int(decode_volume(volumes)[0])], index=COLUMNS, name=info.last)


# ---- セルフテスト ----

def _selftest() -> None:

    # 出来高: 2047 までは正確、大きい値は誤差 0.05% 以内
    small = np.arange(0, 3000)
    assert (decode_volume(encode_volume(small))[:2048] == small[:2048]).all()
    big = np.array([45828500, 270597600, 37411440676187, 9.0e18, 12345, 2049, 4095, 4097])
    back = decode_volume(encode_volume(big))
    assert np.all(np.abs(back - big) <= big * 0.0005), back
    assert decode_volume(encode_volume([np.nan, -5, 1e30]))[:2].tolist() == [0, 0]
    # 価格の型
    kinds, scales, _ = choose_type(np.array([
        [1480, 1499, 1465, 1467],            # uint16
        [1480.0, 1499.0, 1465.0, 1467.4],    # 小数 1 桁(分割調整) -> uint16/10^1
        [38000, 38500, 37900, 38123],        # uint16 の範囲
        [70000, 71000, 69000, 70500],        # int32
        [-37.63, 10.0, -40.32, -37.63],      # マイナスの小数 -> int32/10^2
        [-37, 10, -40, -37],                 # マイナスの整数 -> int32
        [25.5, 26.25, 25.0, 26.0],           # 小数 2 桁 -> uint16/10^2
        [4.25, 4.5, 4.0, 0.1],               # uint16/10^2
        [3e9, 3e9, 3e9, 3e9],                # int32 でも表せない整数 -> float32
        [-0.25, -0.2, -0.3, -0.25],          # マイナスの小数で float16 に戻る -> float16(本人の確認済み)
        [38123.45, 38500.0, 37900.12, 38001.0],  # 日経平均 -> int32/10^2
        [120.288002, 120.3, 120.1, 120.2],   # FX の小数 6 桁 -> int32/10^6
        [15000000.12345678, 1.5e7, 1.5e7, 1.5e7],  # int32 に収まらない小数 -> float32
        [1.5e-8, 2e-8, 1e-8, 1e-8],          # 小数 8 桁以上 -> float16 でも戻らない -> float32
    ]))
    assert kinds.tolist() == [UINT16, UINT16, UINT16, INT32, INT32, INT32, UINT16, UINT16, FLOAT32, FLOAT16, INT32,
                              INT32, FLOAT32, FLOAT32], kinds
    assert scales.tolist() == [0, 1, 0, 0, 2, 0, 2, 2, 0, 0, 2, 6, 0, 0], scales
    # 書いて読むと同じ値(出来高は 2047 まで正確)
    index = pd.to_datetime(["2016-01-04", "2016-01-05", "2016-01-06", "2016-01-08", "2016-01-11", "2016-01-12"])
    df = pd.DataFrame({"Open": [1480.0, 1453.6, -1.5, 120.288, 0.04895, 2.0], "High": [1499.0, 1458.6, 2.0, 120.288, 0.05, 2.0],
                       "Low": [1465.0, 1440.0, -3.0, 120.288, 0.048, 2.0], "Close": [1467.4, 1445.2, 1.0, 120.288, 0.049, 2.0],
                       "Volume": [1000, 0, 2047, 0, 45828500, 0]}, index=index)
    df.index.name = "Date"
    info, back = decode(encode(df))
    assert info.count == 6 and info.first == index[0] and info.last == index[-1] and info.timeframe == TF_DAY
    assert back.index.equals(df.index) and np.allclose(back[PRICE_COLUMNS], df[PRICE_COLUMNS], rtol=0, atol=0)
    assert back["Volume"].tolist()[:5] == [1000, 0, 2047, 0, 45842432] and back["Volume"].dtype == np.int64
    # 普通の株のレコードは 12 バイト、日付つきは 16 バイト、最小は 4 バイト
    one = pd.DataFrame({"Open": [10.0, 11], "High": [12, 12], "Low": [9, 10], "Close": [11, 11], "Volume": [100, 0]},
                       index=pd.to_datetime(["2016-01-04", "2016-01-05"]))
    data = encode(one)
    assert len(data) == 32 + 16 + 12, len(data)
    flat = one.assign(Open=11.0, High=11.0, Low=11.0)
    assert len(encode(flat)) == 32 + 12 + 4  # 2 本目は 出来高なし・終値のみ・日付なし = 4 バイト
    # 月足は暦の 1 か月を足す(日付のないレコードになる)
    months = pd.date_range("2006-12-01", periods=15, freq="MS")
    monthly = pd.DataFrame({c: 100.0 for c in PRICE_COLUMNS} | {"Volume": 5}, index=months)
    data = encode(monthly, TF_MONTH)
    assert len(data) == 32 + 12 + 14 * 8 and decode(data)[1].index.equals(months)
    # 壊れたファイルは TcanError
    broken = bytearray(encode(df))
    broken[-1] ^= 0xFF
    try:
        decode(bytes(broken))
        raise AssertionError("CRC の誤りを見逃した")
    except TcanError:
        pass
    # ファイルへの保存・追記・最後の足
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "T7203.tcan"
        write(path, df.iloc[:4])
        append(path, df.iloc[4:])
        assert read(path).index.equals(df.index) and read_info(path).last == index[-1]
        last = last_row(path)
        assert last.name == index[-1] and last["Close"] == 2.0 and last["Volume"] == 0
        assert list(Path(directory).iterdir()) == [path]  # 一時ファイルは残らない
        empty = Path(directory) / "empty.tcan"
        write(empty, df.iloc[0:0])
        assert read(empty).empty and last_row(empty) is None and read_info(empty).first is None

    print("core_tcan: セルフテスト OK")


def main(argv: list[str]) -> int:
    if argv == ["--test"]:
        _selftest()
        return 0
    if len(argv) != 1:
        print(__doc__)
        return 1
    path = Path(argv[0])
    info = read_info(path)
    df = read(path)
    types = read_types(path).value_counts()
    print(f"{path.name}: {TIMEFRAMES[info.timeframe]}足 {info.count} 本 "
          f"({info.first} - {info.last}) {path.stat().st_size:,} バイト")
    print("価格の型: " + "、".join(f"{name} {n}" for name, n in types.items()))
    print(df.to_string(max_rows=10))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
