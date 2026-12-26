"""Immutable source archive plus repairable monthly active history."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from datetime import datetime, timezone, timedelta
from collections import defaultdict
import pandas as pd
import numpy as np
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "docs" / "data"
SETTINGS = ROOT / "config" / "settings.json"
TZ = timezone(timedelta(hours=8))
COLS = ["date", "方向", "券商分點代號", "股票", "股票代碼", "買賣超", "現價", "金額估算",
        "今日收盤價", "隔日高", "隔日低", "命中_買_隔日高>=今收*1.02", "命中_賣_隔日低<=今收*0.98"]
BUY, SELL = COLS[-2:]
RANK_COLS = ["date","方向","股票代碼","股票","次數","累積金額估算(千)","成交金額","高勝率分點占比","券商分點代號"]
DAILY_RE = re.compile(r"trades_(\d{8})\.csv$")
RANK_RE = re.compile(r"winner_rank_(\d{8})\.xlsx$")


def now_tw():
    return datetime.now(TZ).isoformat(timespec="seconds")


def settings():
    return json.loads(SETTINGS.read_text("utf-8"))


def write_if_changed(path: Path, payload: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == payload:
        return False
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(path)
    return True


def write_json(path, obj, gz=False):
    content = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    return write_if_changed(path, gzip.compress(content, compresslevel=6, mtime=0) if gz else content)


def read_json(path, default=None):
    return json.loads(path.read_text("utf-8")) if path.exists() else default


def zip_read(path: Path):
    if not path.exists():
        return {}
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def zip_write(path: Path, entries: dict[str, bytes]):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for name, data in sorted(entries.items()):
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    return write_if_changed(path, buf.getvalue())


def month_path(month):
    if not re.fullmatch(r"\d{6}", month):
        raise ValueError("Invalid month")
    return DATA / "monthly" / f"{month}.zip"


def read_trades(raw: bytes):
    for enc in ("utf-8-sig", "cp950", "big5"):
        try:
            df = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False, encoding=enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("CSV encoding invalid")
    if not {"date", "方向", "券商分點代號", "股票代碼", "金額估算"}.issubset(df.columns):
        raise ValueError("Invalid trades CSV header")
    for c in COLS:
        if c not in df:
            df[c] = ""
    return df


def csv_bytes(df):
    return df.to_csv(index=False, lineterminator="\n").encode("utf-8-sig")


def num(series):
    return pd.to_numeric(series.astype(str).str.replace(",", "", regex=False), errors="coerce").where(
        lambda x: np.isfinite(x)
    )


def is_price(s):
    return num(s).gt(0)


def broker_code(value):
    # Case-sensitive: 989F and 989f can be different branches.
    t = str(value).strip()
    m = re.search(r"\(([0-9A-Za-z]{3,6})\)\s*$", t)
    return m.group(1) if m else t


def repair_hits(df):
    """Only valid prices imply True or False; other side and pending remain blank."""
    df = df.copy()
    close, high, low = [num(df[c]) for c in ("今日收盤價", "隔日高", "隔日低")]
    b = df["方向"].eq("買超") & close.gt(0) & high.gt(0)
    s = df["方向"].eq("賣超") & close.gt(0) & low.gt(0)
    df[BUY] = ""
    df[SELL] = ""
    buy_hit = high.ge(close*1.02) | np.isclose(high, close*1.02, rtol=1e-12, atol=1e-10)
    sell_hit = low.le(close*0.98) | np.isclose(low, close*0.98, rtol=1e-12, atol=1e-10)
    df.loc[b, BUY] = np.where(buy_hit[b], "True", "False")
    df.loc[s, SELL] = np.where(sell_hit[s], "True", "False")
    return df


def fill_missing(df, today_prices=None, next_prices=None):
    """Fill only absent/nonpositive OHLC, using an exact date's official data."""
    df = df.copy()
    code = df["股票代碼"].astype(str).str.strip()
    for prices, src, dst in ((today_prices, "當日收盤價", "今日收盤價"),
                             (next_prices, "當日高", "隔日高"), (next_prices, "當日低", "隔日低")):
        if prices is None or prices.empty or src not in prices:
            continue
        p = prices.drop_duplicates("股票代碼").set_index("股票代碼")[src]
        p.index = p.index.astype(str)
        values = num(code.map(p))
        mask = (~is_price(df[dst])) & values.gt(0)
        df.loc[mask, dst] = values[mask].map(lambda x: format(x, ".12g"))
    return repair_hits(df)


def day_stats(df, day, base=10000):
    df = repair_hits(df)
    code = df["券商分點代號"].map(broker_code)
    thresh = np.where(code.eq("9268") | code.str.endswith("0"), 100000, base)
    mask = df["date"].eq(day) & df["方向"].isin(["買超","賣超"]) & code.str.fullmatch(r"[0-9A-Za-z]{3,6}",na=False) & num(df["金額估算"]).abs().ge(thresh)
    eligible = df.loc[mask].copy()
    eligible["code"] = code[mask]
    eligible["side"] = eligible["方向"].map({"買超":"B","賣超":"S"})
    hit = eligible[BUY].where(eligible["side"].eq("B"),eligible[SELL])
    eligible["n"] = hit.isin(["True","False"]).astype(int)
    eligible["hit"] = hit.eq("True").astype(int)
    eligible["pending"] = 1-eligible["n"]
    grp = eligible.groupby(["code","side"],sort=True)[["n","hit","pending"]].sum().reset_index()
    # Compact daily associative sufficient statistics (not rounded percentages).
    rows = grp[["code","side","n","hit","pending"]].values.tolist()
    return {"rows":int(len(df)), "eligible":int(len(eligible)),
            "resolved":int(eligible["n"].sum()),"hits":int(eligible["hit"].sum()),
            "pending":int(eligible["pending"].sum()),"excluded":int(len(df)-len(eligible)),
            "missing_close":int((~is_price(df["今日收盤價"])).sum()),
            "missing_high":int((~is_price(df["隔日高"])).sum()),
            "missing_low":int((~is_price(df["隔日低"])).sum()),
            "brokers":rows}


def json_value(x):
    if x is None or pd.isna(x):
        return None
    if isinstance(x, (np.integer, np.floating)):
        return x.item()
    return x


def ranks_from_xlsx(raw, day):
    out={"B":[],"S":[]}
    wb=load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        for side, key in [("買超","B"),("賣超","S")]:
            if side not in wb.sheetnames:
                continue
            rows=wb[side].iter_rows()
            header=[str(c.value or "").strip() for c in next(rows, [])]
            if not set(RANK_COLS).issubset(header):
                raise ValueError(f"Rank sheet {side} invalid header")
            indexes=[header.index(c) for c in RANK_COLS]
            for row in rows:
                if not row or all(c.value is None for c in row):
                    continue
                vals=[json_value(row[i].value) for i in indexes]
                if str(vals[0]) != day or str(vals[1])!=side:
                    continue
                vals[2]=str(vals[2])
                # Original yellow highlight indicates spike, preserve the row marker.
                color=getattr(row[indexes[2]].fill.fgColor,"rgb",None)
                green= isinstance(color,str) and color[-6:].upper()=="FFF2CC"
                out[key].append(vals[2:]+[bool(green)])
    finally:
        wb.close()
    return out


def format_broker_map(names, ranks):
    for side in ["B","S"]:
        for row in ranks[side]:
            for b in str(row[6] or "").split("、"):
                match = re.fullmatch(r"(.+)\(([0-9A-Za-z]{3,6})\)", b.strip())
                if match:
                    names.setdefault(match.group(2),match.group(1))


def build_month(month, names):
    archive=zip_read(month_path(month))
    stats={}
    ranks={}
    for name, raw in sorted(archive.items()):
        m=DAILY_RE.fullmatch(name)
        if m:
            stats[m.group(1)]=day_stats(read_trades(raw),m.group(1),settings()["min_amount_thousand"])
        m=RANK_RE.fullmatch(name)
        if m:
            date=m.group(1)
            ranks[date]=ranks_from_xlsx(raw,date)
            format_broker_map(names,ranks[date])
    write_json(DATA/"stats"/f"{month}.json.gz",stats,gz=True)
    write_json(DATA/"ranks"/f"{month}.json.gz",ranks,gz=True)
    return stats, ranks


def build_index(changed_months=None):
    old=read_json(DATA/"index.json",{}) or {}
    names=read_json(DATA/"broker_names.json",{}) or {}
    months=sorted(p.stem for p in (DATA/"monthly").glob("*.zip"))
    days={}
    for month in months:
        sp=DATA/"stats"/f"{month}.json.gz"
        rp=DATA/"ranks"/f"{month}.json.gz"
        if changed_months is None or month in changed_months or not sp.exists() or not rp.exists():
            stats,ranks=build_month(month,names)
        else:
            stats=json.loads(gzip.decompress(sp.read_bytes()))
            ranks=json.loads(gzip.decompress(rp.read_bytes()))
        for d in sorted(set(stats)|set(ranks)):
            s=stats.get(d); r=ranks.get(d)
            days[d]={k:v for k,v in (s or {}).items() if k!="brokers"}
            days[d]["trades"]=s is not None
            days[d]["rank"]=r is not None
            days[d]["rank_buy"]=len(r["B"]) if r else 0
            days[d]["rank_sell"]=len(r["S"]) if r else 0
    trades=[d for d,v in days.items() if v["trades"] and v.get("rows",0)>0]
    ranks=[d for d,v in days.items() if v["rank"] and v["rank_buy"]+v["rank_sell"]>0]
    # Preserve explicit zero-row dates, distinguish unknown sessions using official calendar.
    calendar=read_json(DATA/"calendar.json",{}) or {}
    coverage=read_json(DATA/"coverage.json",{}) or {}
    backup=read_json(DATA/"backup"/"manifest.json",{}) or {}
    obj={"schema":1,"updated":now_tw(),"months":months,"days":days,
         "latest_trade":max(trades,default=None),"latest_rank":max(ranks,default=None),
         "first_trade":min(trades,default=None),"calendar":calendar,"coverage":coverage,
         "winner_file":settings().get("winner_file"),"min_amount_thousand":settings()["min_amount_thousand"],
         "min_winrate":settings()["min_winrate"],"min_broker_trades":settings()["min_broker_trades"],
         "backup_files":backup.get("files",0),"backup_bytes":backup.get("bytes",0),"backup_archives":backup.get("archives",[])}
    write_json(DATA/"broker_names.json",names)
    write_json(DATA/"index.json",obj)
    return obj


def import_history(source: Path):
    """Save byte-for-byte source files in immutable archives, then make an active copy."""
    if (DATA/"backup"/"manifest.json").exists():
        raise RuntimeError("Existing import; refuse to overwrite source backup")
    original=defaultdict(dict)
    active=defaultdict(dict)
    hashes={}
    nbytes=0
    for p in sorted(source.rglob("*")):
        if not p.is_file() or p.name.endswith(".tmp"):
            continue
        rel=p.relative_to(source).as_posix()
        raw=p.read_bytes()
        nbytes+=len(raw)
        hashes[rel]={"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()}
        m=DAILY_RE.fullmatch(p.name) or RANK_RE.fullmatch(p.name)
        mo=m.group(1)[:6] if m else "other"
        original[mo][rel]=raw
        if m:
            if DAILY_RE.fullmatch(p.name):
                df=read_trades(raw)
                active[mo][p.name]=csv_bytes(repair_hits(df))
            else:
                active[mo][p.name]=raw
    for mo,entries in original.items():
        zip_write(DATA/"backup"/f"drive_{mo}.zip",entries)
    for mo,entries in active.items():
        zip_write(month_path(mo),entries)
    write_json(DATA/"backup"/"manifest.json",{"imported":now_tw(),"files":len(hashes),"bytes":nbytes,
        "archives":sorted(f"drive_{m}.zip" for m in original),"sha256":hashes})
    obj=build_index()
    print("Imported",len(hashes),"files,",nbytes,"bytes;",len(obj["days"]),"dates; latest rank",obj["latest_rank"])
    return obj


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("source",type=Path)
    a=p.parse_args()
    import_history(a.source)
