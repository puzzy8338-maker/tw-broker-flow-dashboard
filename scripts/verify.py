"""Validate source archive checksums and active metadata before publishing."""
from __future__ import annotations
import argparse, gzip, hashlib, json, zipfile
from pathlib import Path
from history import DATA, read_json, month_path, DAILY_RE, RANK_RE, read_trades, day_stats, BUY, SELL, repair_hits, settings
def verify(deep=False):
    index=read_json(DATA/"index.json")
    assert index["schema"]==1 and index["months"] and index["latest_rank"]
    manifest=read_json(DATA/"backup"/"manifest.json")
    counts=0
    if deep:
        found={}
        for n in manifest["archives"]:
            with zipfile.ZipFile(DATA/"backup"/n) as a:
                assert a.testzip() is None
                for name in a.namelist():
                    raw=a.read(name)
                    assert name not in found
                    found[name]={"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()}
        assert found==manifest["sha256"],"Source backup hash mismatch"
        assert sum(x["bytes"] for x in found.values())==manifest["bytes"]
        assert len(found)==manifest["files"]
    for mo in index["months"]:
        stat=json.loads(gzip.decompress((DATA/"stats"/f"{mo}.json.gz").read_bytes()))
        rank=json.loads(gzip.decompress((DATA/"ranks"/f"{mo}.json.gz").read_bytes()))
        with zipfile.ZipFile(month_path(mo)) as archive:
            if deep: assert archive.testzip() is None
            files=set(archive.namelist())
            assert len(files)==len(archive.namelist())
            for day,info in stat.items():
                name="trades_"+day+".csv"
                assert name in files and day.startswith(mo)
                assert info["resolved"]+info["pending"]==info["eligible"]
                assert 0<=info["hits"]<=info["resolved"]<=info["rows"]
                assert sum(r[2] for r in info["brokers"])==info["resolved"]
                assert sum(r[3] for r in info["brokers"])==info["hits"]
                assert sum(r[4] for r in info["brokers"])==info["pending"]
                assert all(index["days"][day][k]==v for k,v in info.items() if k!="brokers")
                if deep:
                    df=read_trades(archive.read(name));assert len(df)==info["rows"]
                    assert df[[BUY,SELL]].equals(repair_hits(df)[[BUY,SELL]]),f"Invalid unresolved flag {day}"
                    assert day_stats(df,day,settings()["min_amount_thousand"])==info
                counts+=info["rows"]
            for day,r in rank.items():
                assert "winner_rank_"+day+".xlsx" in files
                assert len(r["B"])==index["days"][day]["rank_buy"]
                assert len(r["S"])==index["days"][day]["rank_sell"]
    size=sum(p.stat().st_size for p in DATA.rglob("*") if p.is_file())
    assert size<900*1024*1024,"Pages data exceeds safe 900 MiB budget; archive/retention review required."
    print(f"verified {len(index['months'])} months, {len(index['days'])} dated files, {counts:,} trades, {manifest['files']} source files; {size/1e6:.1f} MB")
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--deep",action="store_true");a=p.parse_args();verify(a.deep)
