"""從月報資料庫（stats-db）產生網站用的 JSON。

用法：python scripts/build_data.py [--db 路徑]
- 資料庫預設在 ../stats-db/stats.db（先在 stats-db 執行 python etl/load.py）
- 網站只用「最近一段連續的單月月報」（目前是 114年9月起），各格取這段期間內最新一期的數字，
  並排除資料庫 exclusions 列出的原表錯誤
- 輸出到 site/data/tNN.json、meta.json、data.js
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = Path(sys.argv[sys.argv.index("--db") + 1]) if "--db" in sys.argv else ROOT.parent / "stats-db" / "stats.db"
OUT = ROOT / "site" / "data"

# 網站有用到的表
TABLES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 38, 39,
          41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56]

warnings: list[str] = []
notes: list[str] = []

# 期間內最新一期的數字（只看 :start 以後的月報，並排除 exclusions）。
# 以「整列」為單位取最新一期，而不是逐格：原表欄名偶有不同寫法（例如表14「剝奪／奪」），
# 逐格取會把舊寫法的欄位也帶進來。
LATEST_SQL = """
SELECT tbl, ref_type, ref_period, section, row_label, col_label, value FROM (
  SELECT o.*, MAX(release) OVER (PARTITION BY tbl, ref_type, ref_period, section, row_label) AS mr
  FROM observations o
  WHERE release >= :start AND tbl = :tbl
    AND NOT EXISTS (SELECT 1 FROM exclusions e WHERE e.release = o.release AND e.tbl = o.tbl
                    AND e.ref_type = o.ref_type AND e.ref_period = o.ref_period)
) WHERE release = mr
ORDER BY release, seq
"""


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def next_month(p: str) -> str:
    y, m = map(int, p.split("-"))
    return f"{y + 1}-01" if m == 12 else f"{y}-{m + 1:02d}"


def monthly_run(releases: list[str]) -> list[str]:
    """最新一期往回，連續每月都有的那一段。"""
    run = [releases[-1]]
    for r in reversed(releases[:-1]):
        if next_month(r) != run[0]:
            break
        run.insert(0, r)
    return run


def build_table(con, t: int, start: str) -> dict | None:
    tbl_id = f"{t:02d}"
    files = con.execute(
        "SELECT release, title, kind, period_label FROM files WHERE tbl=? AND release>=? ORDER BY release", (tbl_id, start)
    ).fetchall()
    if not files:
        return None
    as_of, title, kind, _ = files[-1]
    labels = {r: lab for r, _, _, lab in files}

    # 欄位順序：依各期出現的先後、原表的排列
    first: dict[str, tuple] = {}
    for rel, col, seq in con.execute(
        "SELECT release, col_label, MIN(seq) FROM observations WHERE tbl=? AND release>=? GROUP BY release, col_label",
        (tbl_id, start),
    ):
        if col not in first or (rel, seq) < first[col]:
            first[col] = (rel, seq)
    columns = sorted(first, key=first.get)

    tbl: dict = {"id": t, "title": title, "columns": columns, "kind": kind}
    cells = con.execute(LATEST_SQL, {"start": start, "tbl": tbl_id}).fetchall()

    if kind == "series":
        annual, monthly, ytd = {}, {}, None
        for _, rt, per, _sec, row, col, v in cells:
            if rt == "year":
                annual.setdefault(per, {})[col] = v
            elif rt == "month":
                monthly.setdefault(per, {})[col] = v
            elif rt == "ytd" and per == as_of:
                ytd = ytd or {}
                ytd[col] = v
            elif rt in ("mom", "yoy") and per == as_of:
                tbl.setdefault(rt.replace("mom", "MoM").replace("yoy", "YoY"), {})[col] = v
            elif rt == "other" and per == as_of:
                tbl.setdefault("extra", {}).setdefault(row, {})[col] = v
        cur = int(as_of.split("-")[0])
        if ytd is None:  # 12 月號：今年那一列就是全年
            ytd = annual.get(str(cur), {})
        annual.pop(str(cur), None)
        tbl["annual"] = dict(sorted(annual.items(), key=lambda kv: int(kv[0])))
        tbl["monthly"] = dict(sorted(monthly.items(), key=lambda kv: tuple(map(int, kv[0].split("-")))))
        tbl["ytd"] = {"year": cur, "values": ytd}
        tbl["asOf"] = as_of
        validate_series(tbl)
    else:
        months: dict[str, dict] = defaultdict(dict)
        cum: dict[str, dict] = defaultdict(dict)
        for _, rt, per, sec, row, col, v in cells:
            key = f"{sec}/{row}" if sec else row
            if rt == "month":
                months[per].setdefault(key, {})[col] = v
            elif rt == "cumulative":
                cum[per].setdefault(key, {})[col] = v
        for rel in {per for _, rt, per, *_ in cells if rt == "other"}:
            warnings.append(f"表{tbl_id} {rel} 標示期別為「{labels.get(rel, '')}」，與月份不符，已略過")
        tbl["months"] = dict(months)
        tbl["asOf"] = max(months)
        tbl["periods"] = {per: labels.get(per, "") for per in sorted(months)}
        if cum:
            tbl["_cum"] = dict(cum)
            tbl["cumulative"] = {per: labels[per] for per in sorted(cum)}
        derive_from_cumulative(tbl)
        tbl["months"] = dict(sorted(tbl["months"].items()))
        validate_snapshot(tbl)
    return tbl


# ---------- 查詢分頁用的資料（110 年起全部，每表一檔，選到才載入） ----------
QUERY_SQL = """
SELECT release, ref_type, ref_period, section, row_label, col_label, value, seq FROM (
  SELECT o.*, MAX(release) OVER (PARTITION BY tbl, ref_type, ref_period, section, row_label) AS mr
  FROM observations o
  WHERE tbl = :tbl AND ref_type IN ('month', 'year', 'ytd', 'cumulative')
    AND NOT EXISTS (SELECT 1 FROM exclusions e WHERE e.release = o.release AND e.tbl = o.tbl
                    AND e.ref_type = o.ref_type AND e.ref_period = o.ref_period)
) WHERE release = mr
ORDER BY release DESC, seq
"""
QUERY_KIND = {"month": "m", "year": "y", "ytd": "c", "cumulative": "c"}


def build_query(con) -> int:
    """輸出 site/data/q/tNN.js（window.JQ[表號]）與 index.js（window.JQ_INDEX 表清單）。

    recs 每筆為 [期間類型 m/y/c, 期間, 列序號, [各欄數值]]；c 為「1 月累計到該月」。
    列、欄依最新一期原表的順序，只出現在舊期別的排在後面。
    """
    qdir = OUT / "q"
    qdir.mkdir(parents=True, exist_ok=True)
    index = []
    for tbl_id, title, kind, first, last in con.execute(
        "SELECT tbl, title, kind, first_release, last_release FROM tables ORDER BY tbl"
    ).fetchall():
        rows: list[str] = []
        cols: list[str] = []
        ridx: dict[str, int] = {}
        cidx: dict[str, int] = {}
        recs: dict[tuple, dict] = {}
        for _rel, rt, per, sec, row, col, v, _seq in con.execute(QUERY_SQL, {"tbl": tbl_id}):
            key = f"{sec}/{row}" if sec else row
            if key not in ridx:
                ridx[key] = len(rows)
                rows.append(key)
            if col not in cidx:
                cidx[col] = len(cols)
                cols.append(col)
            recs.setdefault((QUERY_KIND[rt], per, ridx[key]), {})[cidx[col]] = v
        out = [[k, per, r, [vals.get(i) for i in range(len(cols))]] for (k, per, r), vals in sorted(recs.items())]
        doc = {"id": tbl_id, "title": title, "kind": kind, "cols": cols, "rows": rows, "recs": out}
        (qdir / f"t{tbl_id}.js").write_text(
            f"(window.JQ=window.JQ||{{}})['{tbl_id}']=" + json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + ";",
            encoding="utf-8",
        )
        index.append({"id": tbl_id, "title": title, "kind": kind, "first": first, "last": last})
    (qdir / "index.js").write_text(
        "window.JQ_INDEX=" + json.dumps(index, ensure_ascii=False, separators=(",", ":")) + ";", encoding="utf-8"
    )
    return len(index)


def build():
    if not DB.exists():
        sys.exit(f"找不到資料庫 {DB}；請先在 stats-db 執行 python etl/load.py")
    con = sqlite3.connect(DB)
    releases = [r for (r,) in con.execute("SELECT release FROM releases ORDER BY release")]
    run = monthly_run(releases)
    latest_period = run[-1]

    OUT.mkdir(parents=True, exist_ok=True)
    tables: dict[int, dict] = {}
    meta_tables = {}
    for t in TABLES:
        tbl = build_table(con, t, run[0])
        if tbl is None:
            warnings.append(f"資料庫沒有表{t:02d}")
            continue
        tables[t] = tbl
        (OUT / f"t{t:02d}.json").write_text(json.dumps(tbl, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        meta_tables[t] = {"title": tbl["title"], "kind": tbl["kind"], "asOf": tbl["asOf"]}

    y, m = latest_period.split("-")
    meta = {
        "latest": latest_period,
        "latestLabel": f"{y}年{int(m)}月",
        "built": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "months": run,
        "tables": meta_tables,
    }
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    # 同時輸出成 JS，讓網站直接用檔案開啟（file://）也能運作
    bundle = {"meta": meta, "tables": {f"t{t:02d}": tbl for t, tbl in tables.items()}}
    (OUT / "data.js").write_text("window.JUDICIAL_DATA=" + json.dumps(bundle, ensure_ascii=False, separators=(",", ":")) + ";", encoding="utf-8")

    nq = build_query(con)
    print(f"完成：{len(tables)} 張表，{run[0]}～{meta['latestLabel']}，輸出至 {OUT.relative_to(ROOT)}")
    print(f"查詢分頁：{nq} 張表（{releases[0]} 起全部資料），輸出至 {(OUT / 'q').relative_to(ROOT)}")
    if notes:
        print(f"\n說明 {len(notes)} 則：")
        for n in notes:
            print("  -", n)
    if warnings:
        print(f"\n⚠ 驗證警告 {len(warnings)} 則：")
        for w in warnings:
            print("  -", w)
    else:
        print("驗證通過，沒有警告。")


FLOW_HINT = ("新收",)


def validate_series(tbl):
    """本年累計（新收）應等於各月加總。"""
    ytd = tbl.get("ytd")
    if not ytd:
        return
    y = ytd["year"]
    months = [v for k, v in tbl["monthly"].items() if k.startswith(f"{y}-")]
    for col, total in ytd["values"].items():
        if not col.endswith(FLOW_HINT) or not is_num(total):
            continue
        s = sum((mv.get(col) or 0) for mv in months)
        if abs(s - total) > 0.5:
            warnings.append(f"表{tbl['id']:02d}「{col}」{y}年累計 {total} ≠ 各月加總 {s}")


def column_kind(col: str) -> str:
    """判斷欄位能不能用「累計 − 前幾月加總」推算單月。

    flow   期間流量（新收、終結、核發、人數…）：可以相減
    stock  期末存量（未結、未結案件經過時間）：累計表的期末值就是該月底的值
    open   期初存量（舊受）與受理合計：用 舊受 = 未結 + 終結 − 新收 推回
    rate   比率、平均日數、每法官辦結件數：無法由累計還原（少數可重算者另外處理）
    """
    if "未結" in col:
        return "stock"
    if col.endswith(("舊受", "受理件數/合計", "受理人數/合計")):
        return "open"
    if any(k in col for k in ("率", "百分比", "日數", "平均", "占")):
        return "rate"
    return "flow"


# 可以用推算後的件數重算的比率：欄名 → (分子欄, 分母欄們)
RECOMPUTE_RATES = {
    "合計/緩刑率": ("合計/宣告緩刑人數", ["合計/宣告刑符合緩刑條件之被告人數"]),
    "少年被告/緩刑率": ("少年被告/宣告緩刑人數", ["少年被告/宣告刑符合緩刑條件之被告人數"]),
    "一般被告/緩刑率": ("一般被告/宣告緩刑人數", ["一般被告/宣告刑符合緩刑條件之被告人數"]),
    "核發件數占核發與駁回件數": ("終結件數/核發", ["終結件數/核發", "終結件數/駁回"]),
}


def derive_from_cumulative(tbl):
    """用「1–N月累計」減去 1～N−1 月單月，推算 N 月單月資料。"""
    cum = tbl.pop("_cum", None)
    if not cum:
        return
    months = tbl.setdefault("months", {})
    for per, snap in cum.items():
        y, m = map(int, per.split("-"))
        prev = [f"{y}-{k:02d}" for k in range(1, m)]
        missing = [p for p in prev if p not in months]
        if missing:
            warnings.append(f"表{tbl['id']:02d} {per} 為累計資料，但缺少 {', '.join(missing)} 單月，無法推算")
            continue
        out: dict[str, dict] = {}
        negatives = 0
        for row, vals in snap.items():
            r = {}
            for col, v in vals.items():
                kind = column_kind(col)
                if v is None:
                    r[col] = None
                elif kind == "flow":
                    before = [months[p].get(row, {}).get(col) for p in prev]
                    if any(b is None for b in before):
                        r[col] = None
                        continue
                    d = v - sum(before)
                    d = round(d, 4) if isinstance(d, float) else d
                    if d < 0:
                        negatives += 1
                        d = None
                    r[col] = d
                elif kind == "stock":
                    r[col] = v
                else:
                    r[col] = None  # open / rate 之後處理
            # 舊受 = 未結 + 終結 − 新收；受理合計 = 舊受 + 新收
            # 欄名可能帶前綴（如表44「少年法庭案件/受理件數/新收」），依前綴分組套用
            for new in [c for c in r if c.endswith(("受理件數/新收", "受理人數/新收"))]:
                base = new[: -len("/新收")]               # …/受理件數
                pre = base[: -len("受理件數")] if base.endswith("受理件數") else base[: -len("受理人數")]
                unit = "件數" if base.endswith("件數") else "人數"
                old, tot = f"{base}/舊受", f"{base}/合計"
                closed = next((c for c in (f"{pre}終結{unit}", f"{pre}終結{unit}/計", f"{pre}終結{unit}/合計") if c in r), None)
                pend = f"{pre}未結{unit}" if f"{pre}未結{unit}" in r else None
                if old in r and closed and pend and None not in (r[new], r[closed], r[pend]):
                    r[old] = r[pend] + r[closed] - r[new]
                    if tot in r:
                        r[tot] = r[old] + r[new]
            for col, (num, dens) in RECOMPUTE_RATES.items():
                if col in r:
                    nv, dv = r.get(num), [r.get(d) for d in dens]
                    r[col] = round(nv / sum(dv) * 100, 2) if nv is not None and None not in dv and sum(dv) else None
            out[row] = r
        months[per] = out
        tbl.setdefault("periods", {})[per] = f"{y}年{m}月 推算值"
        tbl.setdefault("derived", []).append(per)
        notes.append(f"表{tbl['id']:02d} {per} 由「{tbl['cumulative'][per]}」減去前 {m - 1} 個月推算" + (f"；{negatives} 個值為負數已留空" if negatives else ""))


def validate_snapshot(tbl):
    """機關別：各地方法院加總應等於「臺灣各地方法院計」。"""
    for per, snap in tbl["months"].items():
        total = snap.get("臺灣各地方法院計")
        if not total:
            continue
        courts = [v for k, v in snap.items() if k.startswith("臺灣") and k.endswith(("地方法院", "少家法院"))]
        for col, tv in total.items():
            if not is_num(tv) or not any(x in col for x in ("新收", "終結件數")) or "日數" in col:
                continue
            s = sum((c.get(col) or 0) for c in courts)
            if abs(s - tv) > 0.5:
                warnings.append(f"表{tbl['id']:02d} {per}「{col}」各院加總 {s} ≠ 臺灣各地方法院計 {tv}")




if __name__ == "__main__":
    build()
