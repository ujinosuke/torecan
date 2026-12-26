"""ウォッチリストの保存ファイル(watchlist.json)の読み書き(GUI を含まない部分)。

ウォッチリストの画面は fina_watchlist.py。グループは銘柄比較(fina_compare.py)と共有する。
他のプログラム(fina_asset.py・fina_screening.py)からも銘柄を足せるように、読み書きをここにまとめる。

複数のプログラムを同時に開いていても変更を消さないよう、グループや銘柄を変えるときは
update_groups()(とそれを使う関数)で、毎回ファイルを読み直してから変えて保存する。

ファイルの形:
    {"version": 1,
     "groups": [{"name": "ウォッチリスト", "codes": ["7203", "6758"]}, ...],
     "selected": {"group": "ウォッチリスト", "code": "7203"},
     "marks": {"7203": ["heart", "up"], ...}}
marks はウォッチリストのサムネイルとグループ編集で付けた印(銘柄ごと。どのグループでも同じ。
♥ heart お気に入り / ▲ up 上がる見立て / ▼ down 下がる見立て。like はスクリーニングなどで使う予定で、今は出さない)。
♥・▲・▼ を付けた銘柄は、固定のグループ「注目銘柄」に入る(featured_codes)。
固定のグループ(保有一覧・注目銘柄)は保存しない。ふつうのグループは 1 つ MAX_CODES 銘柄まで。
仕様は groups-spec.md。
後から足した項目で、ないファイルも読める。印のない銘柄は書かない。
どの関数も、知らない項目(marks など)はファイルにそのまま残す(fina_compare など、印を使わない
プログラムがグループを変えても、印は消えない)。

使い方(他のプログラムから):
    added = add_codes("ウォッチリスト", ["7203", "6758"])   # 1 グループ MAX_CODES 銘柄まで
    codes = watched_codes()
    groups = rename_group("半導体", "半導体・製造装置")
"""

import json

from core_gather import BASE_DIR
from core_settings import replace_file

WATCHLIST_PATH = BASE_DIR / "watchlist.json"
FORMAT_VERSION = 1
DEFAULT_GROUP = "ウォッチリスト"  # グループが 1 つもないときに作るグループの名前
HOLDINGS_LIST = "保有一覧"         # 固定のグループ(資産管理の保有から自動で作る。保存しない)
FEATURED_LIST = "注目銘柄"         # 固定のグループ(♥・▲・▼ の印を付けた銘柄から自動で作る。保存しない)
FIXED_GROUPS = (HOLDINGS_LIST, FEATURED_LIST)  # 固定のグループ(一覧の先頭にこの順で置く。編集できない)
# 使えないグループの名前。「保有資産」は前の版の銘柄比較の固定のグループの名前(取り違えないよう、今も使えなくする)
RESERVED_NAMES = (*FIXED_GROUPS, "保有資産")
MAX_CODES = 102  # 1 グループに登録できる銘柄の数の上限(6 の倍数。固定のグループは除く)
MARK_NAMES = ("heart", "like", "up", "down")  # 保存できる印の名前(gui_thumbgrid.MARKS と同じ)
# 注目銘柄に入れる印(この順に並べる)。like はスクリーニングなどで使う予定の印で、注目銘柄には入れない
FEATURED_MARKS = ("heart", "up", "down")


def read_watchlist() -> dict:
    """watchlist.json を読み込む。ファイルがなければ空の辞書を返す。"""
    if not WATCHLIST_PATH.exists():
        return {}
    with open(WATCHLIST_PATH, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("ファイルの形式が違います")
    return data


def write_watchlist(data: dict) -> None:
    """watchlist.json に保存する。

    書き込みの途中で止まっても元のファイルが壊れないよう、別のファイルに書いてから置き換える。
    """
    temporary = WATCHLIST_PATH.with_name(WATCHLIST_PATH.name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    replace_file(temporary, WATCHLIST_PATH)


def watchlist_mtime() -> float | None:
    """watchlist.json の更新時刻。ファイルがなければ None。"""
    try:
        return WATCHLIST_PATH.stat().st_mtime
    except OSError:
        return None


def parse_groups(saved) -> list[dict]:
    """保存されていたグループを、{"name": 名前, "codes": [コード, ...]} の一覧に直す。

    手で書き換えたファイルでも止まらないよう、形の違うものや重複は除く。
    グループが 1 つもなければ、空のグループを 1 つ作る。
    """
    groups = []
    for group in saved if isinstance(saved, list) else []:
        if not isinstance(group, dict):
            continue
        name, codes = group.get("name"), group.get("codes")
        if not isinstance(name, str) or not name.strip() or any(g["name"] == name.strip() for g in groups):
            continue
        codes = [c for c in codes if isinstance(c, str) and c] if isinstance(codes, list) else []
        groups.append({"name": name.strip(), "codes": list(dict.fromkeys(codes))})
    return groups or [{"name": DEFAULT_GROUP, "codes": []}]


def group_names() -> list[str]:
    """グループの名前の一覧(ファイルが読めなければ、既定のグループだけ)。"""
    try:
        data = read_watchlist()
    except (OSError, ValueError):
        return [DEFAULT_GROUP]
    return [g["name"] for g in parse_groups(data.get("groups"))]


def load_groups() -> list[dict]:
    """グループの一覧(ファイルがなければ、空の既定のグループだけ)。

    ファイルが壊れているときは ValueError、読めないときは OSError。
    """
    return parse_groups(read_watchlist().get("groups"))


def update_groups(change) -> list[dict]:
    """ファイルを読み直し、change(groups) でグループの一覧をその場で書き換えて保存する。変えたあとの一覧を返す。

    他のプログラムでの変更を消さないよう、画面が持っている一覧ではなく、ファイルの一覧を変える。
    グループが 1 つもなくなったら、空の既定のグループを作る。
    ファイルが壊れているときは ValueError、読み書きできないときは OSError。
    """
    data = read_watchlist()
    groups = parse_groups(data.get("groups"))
    change(groups)
    if not groups:
        groups.append({"name": DEFAULT_GROUP, "codes": []})
    data["version"] = FORMAT_VERSION
    data["groups"] = groups
    write_watchlist(data)
    return groups


def name_error(name: str, groups: list[dict]) -> str | None:
    """グループの名前に使えないときは、その理由。使えるときは None。"""
    if not name:
        return "グループの名前を入れてください。"
    if name in FIXED_GROUPS:
        return f"「{name}」は固定のグループ(保有一覧・注目銘柄)の名前なので、使えません。"
    if name in RESERVED_NAMES:
        return f"「{name}」は前の版の固定のグループの名前(今の保有一覧)なので、使えません。"
    if any(g["name"] == name for g in groups):
        return f"「{name}」という名前のグループは、すでにあります。"
    return None


def _find(groups: list[dict], name: str) -> dict | None:
    return next((g for g in groups if g["name"] == name), None)


def create_group(name: str) -> list[dict]:
    """グループを作る(同じ名前があれば何もしない)。"""
    def change(groups):
        if _find(groups, name) is None:
            groups.append({"name": name, "codes": []})
    return update_groups(change)


def rename_group(old: str, new: str) -> list[dict]:
    """グループの名前を変える。新しい名前がすでにあれば ValueError(元のグループがなければ何もしない)。"""
    def change(groups):
        group = _find(groups, old)
        if group is None:
            return
        error = name_error(new, [g for g in groups if g is not group])
        if error:
            raise ValueError(error)
        group["name"] = new
    return update_groups(change)


def delete_group(name: str) -> list[dict]:
    """グループを消す(最後の 1 つを消したときは、空の既定のグループを作り直す)。"""
    return update_groups(lambda groups: groups.remove(g) if (g := _find(groups, name)) else None)


def add_codes(group_name: str, codes: list[str]) -> int:
    """指定のグループ(なければ作る)に銘柄を足して保存する。足した数を返す(登録済みの銘柄は数えない)。

    上限(MAX_CODES)を超える分は足さない(足せなかった数は add_codes_counted で分かる)。
    ファイルが壊れているときは ValueError、読み書きできないときは OSError。
    """
    return add_codes_counted(group_name, codes)[0]


def add_codes_counted(group_name: str, codes: list[str]) -> tuple[int, int]:
    """add_codes と同じ。(足した数, 上限で足せなかった数) を返す。"""
    added, over = [], []

    def change(groups):
        group = _find(groups, group_name)
        if group is None:
            group = {"name": group_name, "codes": []}
            groups.append(group)
        new = [c for c in dict.fromkeys(codes) if c not in group["codes"]]
        room = max(MAX_CODES - len(group["codes"]), 0)
        added.extend(new[:room])
        over.extend(new[room:])
        group["codes"].extend(added)
    update_groups(change)
    return len(added), len(over)


def limit_message(group_name: str, over: int) -> str:
    """上限で足せなかったときの案内。"""
    return f"グループ「{group_name}」は {MAX_CODES} 銘柄までなので、{over} 銘柄は追加しませんでした。"


def move_group(name: str, step: int) -> list[dict]:
    """グループを、一覧の中で上(step=-1)または下(step=1)に動かす(端では動かさない)。"""
    def change(groups):
        group = _find(groups, name)
        if group is None:
            return
        i = groups.index(group)
        j = i + step
        if 0 <= j < len(groups):
            groups[i], groups[j] = groups[j], groups[i]
    return update_groups(change)


def remove_codes(group_name: str, codes) -> list[dict]:
    """グループから銘柄を外す。"""
    removed = set(codes)

    def change(groups):
        group = _find(groups, group_name)
        if group is not None:
            group["codes"][:] = [c for c in group["codes"] if c not in removed]
    return update_groups(change)


def move_code(group_name: str, code: str, step: int) -> list[dict]:
    """グループの中で、銘柄を上(step=-1)または下(step=1)に動かす(端では動かさない)。"""
    return move_codes(group_name, [code], step)


def move_codes(group_name: str, codes, step: int) -> list[dict]:
    """グループの中で、いくつかの銘柄をまとめて 1 つ上(step=-1)または下(step=1)に動かす。

    端に着いた銘柄は動かさない。その銘柄に続いて並んでいる選んだ銘柄も、追い越さずに止まる。
    """
    moving = set(codes)

    def change(groups):
        group = _find(groups, group_name)
        if group is None:
            return
        order = group["codes"]
        # 動かす向きの先頭から順に、1 つ隣の「動かさない銘柄」と入れ替える
        indexes = range(len(order)) if step < 0 else range(len(order) - 1, -1, -1)
        for i in indexes:
            j = i + step
            if order[i] in moving and 0 <= j < len(order) and order[j] not in moving:
                order[i], order[j] = order[j], order[i]
    return update_groups(change)


def merge_groups(incoming: list[dict]) -> list[dict]:
    """グループの一覧を取り込む(前の版の compare.json のグループを移すときに使う)。

    同じ名前のグループがあれば、まだない銘柄だけを足す。使えない名前(固定のグループの名前)は除く。
    """
    def change(groups):
        for new in incoming:
            if new["name"] in RESERVED_NAMES:
                continue
            group = _find(groups, new["name"])
            if group is None:
                group = {"name": new["name"], "codes": []}
                groups.append(group)
            new_codes = [c for c in dict.fromkeys(new["codes"]) if c not in group["codes"]]
            group["codes"].extend(new_codes[:max(MAX_CODES - len(group["codes"]), 0)])  # 上限を超える分は移さない
    return update_groups(change)


def write_selected(group_name: str, code: str | None) -> None:
    """ウォッチリストで選んでいるグループと銘柄を保存する(グループはファイルのものをそのまま残す)。"""
    data = read_watchlist()
    data["version"] = FORMAT_VERSION
    data["groups"] = parse_groups(data.get("groups"))
    data["selected"] = {"group": group_name, "code": code}
    data.pop("chart", None)  # 前の版の図形などは、起動時に charts/ へ引き継ぎ済み
    write_watchlist(data)


def parse_marks(saved) -> dict[str, set[str]]:
    """保存されていた印を {コード: {印, ...}} に直す。知らない印や形の違うものは除く。"""
    marks = {}
    for code, names in saved.items() if isinstance(saved, dict) else ():
        if isinstance(code, str) and code and isinstance(names, list):
            on = {n for n in names if n in MARK_NAMES}
            if on:
                marks[code] = on
    return marks


def load_marks() -> dict[str, set[str]]:
    """銘柄の印。ファイルがない・読めないときは空。"""
    try:
        return parse_marks(read_watchlist().get("marks"))
    except (OSError, ValueError):
        return {}


def set_marks(code: str, marks: set[str]) -> dict[str, set[str]]:
    """銘柄の印を marks にして保存する(ファイルを読み直してから変える)。変えたあとの全銘柄の印を返す。

    ファイルが壊れているときは ValueError、読み書きできないときは OSError。
    """
    data = read_watchlist()
    all_marks = parse_marks(data.get("marks"))
    on = {m for m in marks if m in MARK_NAMES}
    if on:
        all_marks[code] = on
    else:
        all_marks.pop(code, None)
    data["version"] = FORMAT_VERSION
    data["groups"] = parse_groups(data.get("groups"))
    data["marks"] = {c: [m for m in MARK_NAMES if m in names] for c, names in all_marks.items()}
    write_watchlist(data)
    return all_marks


def featured_codes(marks: dict[str, set[str]]) -> list[str]:
    """注目銘柄(固定のグループ)の銘柄。♥ → ▲ → ▼ の順に、それぞれコードの順(重複なし。like は入れない)。"""
    codes: list[str] = []
    for mark in FEATURED_MARKS:
        codes += sorted(c for c, on in marks.items() if mark in on and c not in codes)
    return codes


def watched_codes() -> list[str]:
    """全グループの銘柄(重複なし、登録順)。ファイルが読めなければ空。"""
    try:
        data = read_watchlist()
    except (OSError, ValueError):
        return []
    return list(dict.fromkeys(c for g in parse_groups(data.get("groups")) for c in g["codes"]))
