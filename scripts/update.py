"""Collect the most recent confirmed session and repair missing next-session OHLC."""
from __future__ import annotations
import argparse
from collections import defaultdict
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import time
import traceback

import pandas as pd
import numpy as np
from security_codes import normalize_code
from history import (ROOT, DATA, TZ, COLS, BUY, SELL, RANK_COLS, now_tw, settings, read_json, write_json,
                     month_path, zip_read, zip_write, read_trades, csv_bytes, day_stats,
                     repair_hits, fill_missing, num, broker_code, build_index, is_price)

def calendar_date_next(day, months, current):
    """Never skip a market session just because the corresponding quote request fails."""
    dt=datetime.strptime(day,"%Y%m%d")
    if day not in months.get(day[:6],[]):
        return None
    for i in range(15):
        month=dt.strftime("%Y%m")
        if month not in months:
            return None
        future=[d for d in months[month] if day<d<=current]
        if future:
            return min(future)
        if month==current[:6]:
            return None
        dt=(dt.replace(day=28)+timedelta(days=4)).replace(day=1)
    return None

def recent_repair_window(sessions, window_days=5):
    """The newest official trading sessions (not the newest pending dates)."""
    return sorted(set(sessions), reverse=True)[:max(0, window_days)]


def repair_candidates(days, window):
    """Never replace a completed recent date with an older pending date."""
    return [day for day in window if days.get(day, {}).get("rows", 0)>0 and
            any(days[day].get(k, 0)>0 for k in
                ("pending", "missing_close", "missing_high", "missing_low"))]


def broker_targets(codes, previous, refresh=False):
    """Fetch never-verified branches first; retry unfinished/failed full checks next."""
    prior=set(previous.get("success_codes", []))
    unfinished=set(previous.get("pending_refresh_codes", [])) | set(previous.get("failed_codes", []))
    missing=[c for c in codes if c not in prior]
    recheck=[c for c in codes if c in prior and (refresh or c in unfinished)]
    return missing+recheck


def calendar_update(source, first, current):
    saved=read_json(DATA/"calendar.json",{}) or {}
    months=saved.get("months",{})
    errors=[]
    for date in source._month_iter(first,current):
        mo=date[:6]
        if mo in months and mo<current[:6]:
            continue
        try:
            source.TAIEX_MONTH_URL_TPL="https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?date={}&response=json"
            try:
                df=source.fetch_taiex_month_df(date,use_cache=False)
            except Exception:
                df=pd.DataFrame()
            if df.empty:
                source.TAIEX_MONTH_URL_TPL="https://www.twse.com.tw/indicesReport/MI_5MINS_HIST?response=json&date={}"
                df=source.fetch_taiex_month_df(date,use_cache=False)
            if df.empty:
                raise RuntimeError("empty TAIEX response")
            days=sorted(set(d for d in df["date"].astype(str) if d.startswith(mo) and d<=current))
            if not days:
                raise RuntimeError("no validated market dates")
            months[mo]=days
        except Exception as e:
            errors.append(mo)
            print(f"[calendar] {mo}: {e}",flush=True)
        time.sleep(0.35)
    write_json(DATA/"calendar.json",{"months":months,"errors":errors,"updated":now_tw()})
    return months,errors

def official_table(raw, stock_code_names, close_names):
    """Return the quote table from official JSON, not its market aggregates."""
    if not isinstance(raw,dict):
        return pd.DataFrame()
    tables=raw.get("tables") or [raw]
    for t in tables:
        fields=t.get("fields") or t.get("columns") or []
        rows=t.get("data") or t.get("aaData") or []
        if not rows or not fields:
            continue
        fields=[str(x).strip() for x in fields]
        if not any(v in fields for v in stock_code_names) or not any(v in fields for v in close_names):
            continue
        cleaned=[r for r in rows if isinstance(r,list) and len(r)==len(fields)]
        if cleaned:
            return pd.DataFrame(cleaned,columns=fields)
    return pd.DataFrame()

def fetch_raw(source, day, market):
    if market=="twse":
        # Official TWSE JSON is preferable to multi-table CSV; original CSV is fallback.
        try:
            r=source.requests.get("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
                params={"date":day,"type":"ALLBUT0999","response":"json"},timeout=25)
            r.raise_for_status()
            data=r.json()
            returned=str(data.get("date") or day).replace("/","").replace("-","")
            if returned!=day: raise ValueError("TWSE response date mismatch")
            df=official_table(data,["證券代號","股票代號","代號"],["收盤價","收盤"])
            if not df.empty: return df
        except Exception as e:
            print(f"[price] {day} TWSE JSON: {e}")
        return source.fetch_twse_df(day)
    try:
        ad=source.yyyymmdd_to_ad_slash(day)
        r=source.requests.get("https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes",
                              params={"date":ad,"id":"","response":"json"},timeout=25)
        r.raise_for_status()
        data=r.json()
        df=official_table(data,["代號","證券代號","股票代號"],["收盤","收盤價"])
        if not df.empty: return df
    except Exception as e:
        print(f"[price] {day} TPEX JSON: {e}")
    return source.fetch_tpex_stock_df(day)

class PriceStore:
    """Cache each validated market independently; retry failed market data."""
    def __init__(self,source):
        self.source=source
        self.cache=source.WORK_DIR/"prices_v2"
        self.cache.mkdir(parents=True,exist_ok=True)
        self.memory={}
        self.errors=[]
    def get(self,day):
        if not day: return None
        if day in self.memory: return self.memory[day]
        parts=[]
        for market in ("twse","tpex"):
            path=self.cache/f"{day}_{market}.csv"
            try:
                if path.exists():
                    parsed=pd.read_csv(path,dtype={"股票代碼":str})
                else:
                    raw=fetch_raw(self.source,day,market)
                    normalize=(self.source._normalize_twse_price_df if market=="twse" else self.source._normalize_tpex_price_df)
                    parsed=normalize(raw).copy()
                    if parsed.empty: raise ValueError("no official stock prices")
                    # Preserve the complete official code, including leading zeroes and suffixes.
                    ac=self.source._pick_col(raw,["成交金額","成交金額(元)","成交金額(新台幣元)"])
                    cc=self.source._pick_col(raw,["證券代號","代號","股票代號"])
                    if ac and cc:
                        a=raw[[cc,ac]].drop_duplicates(cc).copy()
                        a[cc]=a[cc].astype(str).map(normalize_code)
                        a[ac]=num(a[ac])
                        mapping=a.set_index(cc)[ac]
                        parsed["成交金額"]=parsed["股票代碼"].astype(str).map(mapping)
                    else:
                        parsed["成交金額"]=np.nan
                    nc=self.source._pick_col(raw,["證券名稱","股票名稱","名稱","簡稱"])
                    if nc and cc:
                        labels=raw[[cc,nc]].copy()
                        labels[cc]=labels[cc].astype(str).map(normalize_code)
                        labels=labels.drop_duplicates(cc).set_index(cc)[nc]
                        parsed["股票名稱"]=parsed["股票代碼"].map(labels).fillna("")
                    else:
                        parsed["股票名稱"]=""
                    parsed=parsed.drop_duplicates("股票代碼")
                    # Do not cache incomplete/empty market responses.
                    if parsed["當日收盤價"].gt(0).sum()<100:
                        raise ValueError("implausibly few official price rows")
                    parsed.to_csv(path,index=False,encoding="utf-8-sig")
                    time.sleep(0.5)
                parts.append(parsed)
            except Exception as e:
                self.errors.append(f"{day}:{market}")
                print(f"[price] {day} {market}: {e}",flush=True)
        data=pd.concat(parts,ignore_index=True).drop_duplicates("股票代碼") if parts else None
        self.memory[day]=data
        return data

def month_map(maps, day):
    mo=day[:6]
    if mo not in maps: maps[mo]=zip_read(month_path(mo))
    return maps[mo]

def load_day(maps, day):
    arc=month_map(maps,day)
    key=f"trades_{day}.csv"
    return read_trades(arc[key]) if key in arc else pd.DataFrame(columns=COLS)

def put_day(maps,day,df):
    month_map(maps,day)[f"trades_{day}.csv"]=csv_bytes(repair_hits(df))

def records_from_broker(source, result, day, code, conf, prices):
    if result.empty:
        return pd.DataFrame(columns=COLS)
    result=result[result["股票代碼"].apply(source._valid_equity_code)].copy()
    amount=num(result["金額估算"])
    diff=num(result["買賣超_val"])
    threshold=source._broker_min_amount(code,conf["min_amount_thousand"])
    result=result.loc[(amount.abs()>=threshold)&diff.ne(0)&diff.notna()].copy()
    if result.empty: return pd.DataFrame(columns=COLS)
    result["date"]=day
    result["券商分點代號"]=code
    result["方向"]=np.where(num(result["買賣超_val"]).gt(0),"買超","賣超")
    for c in COLS:
        if c not in result:result[c]=""
    result=result[COLS].fillna("").astype(str)
    return fill_missing(result,prices,None)

def collect_day(source,day,maps,store,conf,coverage,refresh=False):
    old=load_day(maps,day)
    if day in coverage and coverage[day].get("status")=="complete" and not refresh:
        return old,False
    px=store.get(day)
    if px is None or px.empty:
        return old,False
    stock_names=dict(zip(px["股票代碼"],px["股票名稱"])) if "股票名稱" in px else {}
    path=source.download_broker_master()
    codes=list(dict.fromkeys(source.load_broker_codes_from_excel(path)))
    names=source.load_broker_name_map_from_excel(path)
    if not codes:
        raise RuntimeError("No broker codes in official master")
    name_map=read_json(DATA/"broker_names.json",{}) or {}
    name_map.update(names)
    write_json(DATA/"broker_names.json",name_map)
    previous=coverage.get(day,{})
    prior=set(previous.get("success_codes",[]))
    # Normal schedules only fetch missing/failed branches. Manual full refresh
    # processes never-verified branches first and keeps previous rows on failure.
    targets=broker_targets(codes,previous,refresh)
    print(f"[broker] mode={'full' if refresh else 'incremental'} total={len(codes)} targets={len(targets)}",flush=True)
    chunks={str(code): d.copy() for code,d in old.groupby("券商分點代號")} if not old.empty else {}
    success=set(prior)
    refreshed=set()
    failed=[]
    new_count=0
    started=time.monotonic()
    consecutive_fail=0
    for i,code in enumerate(targets):
        if time.monotonic()-started>60*conf["broker_time_budget_minutes"]:
            print("[broker] time budget reached; remaining branches retry next run")
            break
        try:
            result=source.fetch_broker_rank_df(code,day,{},max_retries=1,
                         sleep_sec=conf["broker_sleep_sec"],source_mode=conf["source"],stock_names=stock_names)
            if result is None or result.empty or not {"股票代碼","金額估算","買賣超_val"}.issubset(result.columns):
                raise ValueError("unverified or empty source table")
            chunks[code]=records_from_broker(source,result,day,code,conf,px)
            success.add(code);refreshed.add(code);new_count+=1;consecutive_fail=0
        except Exception as e:
            failed.append(code);consecutive_fail+=1
            print(f"[broker] {code}: {e}",flush=True)
            # Stop when repeatedly unavailable instead of hammering the service.
            if consecutive_fail>=10:
                print("[broker] repeated failures; save partial progress and retry next run")
                break
        time.sleep(conf["broker_sleep_sec"])
    # An interrupted full recheck can resume without re-fetching its successful
    # branches. Never-verified codes are already implicit in success_codes.
    outstanding=[c for c in targets if c not in refreshed]
    pending_refresh=[c for c in outstanding if c in success]
    status="complete" if len(success.intersection(codes))==len(codes) and not outstanding else "partial"
    coverage[day]={"status":status,"requested":len(codes),"verified":len(success.intersection(codes)),
                  "success_codes":sorted(success.intersection(codes)),"attempted":new_count+len(failed),
                  "failed_codes":failed,"refreshed":len(refreshed),"pending_refresh_codes":pending_refresh,
                  "updated":now_tw()}
    if not new_count:
        if old.empty:coverage[day]["status"]="unavailable"
        return old,False
    result=pd.concat(list(chunks.values()),ignore_index=True) if chunks else pd.DataFrame(columns=COLS)
    result=repair_hits(result)
    put_day(maps,day,result)
    return result,True

def make_rank(source,df,day,prices,conf):
    """Use a fixed uploaded workbook. Never substitute a new winner universe silently."""
    p=ROOT/conf["winner_file"] if conf.get("winner_file") else None
    if not p or not p.is_file():
        return None, "等待上傳固定 winner XLSX"
    winners={side:set(source.load_winner_codes_from_xlsx(p,side,conf["min_winrate"],conf["min_broker_trades"])) for side in ("買超","賣超")}
    if not any(winners.values()):
        return None, "固定 winner XLSX 未找到符合門檻的分點"
    names=read_json(DATA/"broker_names.json",{}) or {}
    if prices is not None and "成交金額" in prices:
        turnover=prices.drop_duplicates("股票代碼").set_index("股票代碼")["成交金額"]
    else:turnover=pd.Series(dtype=float)
    try:
        spike=source.get_spike_codes_for_day(day)
    except Exception:spike=set()
    buf=io.BytesIO()
    with pd.ExcelWriter(buf,engine="xlsxwriter",engine_kwargs={"options":{"strings_to_formulas":False,"strings_to_urls":False}}) as writer:
        yellow=writer.book.add_format({"bg_color":"#FFF2CC"})
        for side in ("買超","賣超"):
            d=df.loc[df["方向"].eq(side)&df["券商分點代號"].map(broker_code).isin(winners[side])].copy()
            d["金額估算"]=num(d["金額估算"])
            d["股票"]=d.apply(lambda r:source._format_stock_display_name(r["股票"],r["股票代碼"]),axis=1)
            def fmt(x):
                return f"{names[x]}({x})" if x in names else x
            d["券商分點代號"]=d["券商分點代號"].map(broker_code)
            grp=d.groupby(["股票代碼","股票"],dropna=False).agg(
                次數=("券商分點代號","size"),**{"累積金額估算(千)":("金額估算","sum")},
                券商分點代號=("券商分點代號",lambda s:"、".join(sorted({fmt(x) for x in s})))
            ).reset_index().sort_values(["次數","股票代碼"],ascending=[False,True])
            grp["成交金額"]=grp["股票代碼"].map(turnover)
            grp["高勝率分點占比"]=[f"{a*1000/b*100:.2f}%" if pd.notna(b) and b>0 else "" for a,b in zip(grp["累積金額估算(千)"],grp["成交金額"])]
            grp["date"]=day;grp["方向"]=side
            grp[RANK_COLS].to_excel(writer,sheet_name=side,index=False)
            for i,c in enumerate(grp["股票代碼"],start=1):
                if c in spike:writer.sheets[side].set_row(i,None,yellow)
    return buf.getvalue(),f"固定名單：買超 {len(winners['買超'])}；賣超 {len(winners['賣超'])}"

def run(args):
    import broker_source as source
    conf=settings()
    index=read_json(DATA/"index.json",{}) or {}
    current=datetime.now(TZ).strftime("%Y%m%d")
    first=index.get("first_trade") or current
    maps={}
    changed=set()
    errors=[]
    coverage=read_json(DATA/"coverage.json",{}) or {}
    audit=read_json(DATA/"repair_audit.json",{}) or {}
    now=now_tw()
    status={"started":now,"current_date":current}
    try:
        months,cal_errors=calendar_update(source,first,current)
        errors.extend("calendar:"+mo for mo in cal_errors)
        store=PriceStore(source)
        sessions=sorted(d for dates in months.values() for d in dates if d<=current)
        latest=sessions[-1] if sessions else None
        # Collect latest official session only; missed historic sessions are not mistaken for holidays.
        if not args.backfill_only and latest and latest==current:
            try:
                df,updated=collect_day(source,latest,maps,store,conf,coverage,refresh=args.refresh)
                if updated:
                    changed.add(latest[:6])
                if not df.empty:
                    raw,msg=make_rank(source,df,latest,store.get(latest),conf)
                    status["winner"]=msg
                    if raw is not None:
                        month_map(maps,latest)[f"winner_rank_{latest}.xlsx"]=raw
                        changed.add(latest[:6])
            except Exception as e:
                errors.append("collect:"+str(e)[:200])
                traceback.print_exc()
        # Only examine the latest five official trading sessions. Do not reach
        # farther back to fill a quota when recent dates are already complete.
        days=index.get("days",{})
        window_days=min(5,max(0,int(conf["max_repair_days"])))
        repair_limit=min(window_days,max(0,args.max_repair_days))
        window=recent_repair_window(sessions,window_days)
        pending=repair_candidates(days,window)
        print(f"[repair] window={','.join(window)} candidates={len(pending)} limit={repair_limit}",flush=True)
        repaired_rows=0; examined=0
        for day in pending:
            if examined>=repair_limit:break
            if day not in months.get(day[:6],[]):
                continue
            next_day=calendar_date_next(day,months,current)
            info=days[day]
            if not next_day and not info.get("missing_close"):
                continue
            examined+=1
            try:
                df=load_day(maps,day)
                before=day_stats(df,day,conf["min_amount_thousand"])
                today_px=store.get(day) if before["missing_close"] else None
                next_px=store.get(next_day) if next_day and (before["missing_high"] or before["missing_low"]) else None
                out=fill_missing(df,today_px,next_px)
                after=day_stats(out,day,conf["min_amount_thousand"])
                if not out.equals(df):
                    put_day(maps,day,out);changed.add(day[:6])
                repaired_rows+=max(0,after["resolved"]-before["resolved"])
                audit[day]={"attempted":now_tw(),"next_session":next_day,"remaining":after["pending"],
                            "missing_close":after["missing_close"],"missing_high":after["missing_high"],"missing_low":after["missing_low"]}
            except Exception as e:
                errors.append(f"repair:{day}:{str(e)[:120]}")
        status.update({"latest_session":latest,"repair_window_sessions":window,
                       "repair_limit":repair_limit,"repair_candidates":len(pending),
                       "repair_examined":examined,"new_resolved":repaired_rows,
                       "price_errors":store.errors})
    except Exception as e:
        errors.append(str(e)[:200]);traceback.print_exc()
    finally:
        for mo in changed:
            zip_write(month_path(mo),maps[mo])
        write_json(DATA/"coverage.json",coverage)
        write_json(DATA/"repair_audit.json",audit)
        build_index(changed)
        status.update({"finished":now_tw(),"errors":errors,
                       "status":"partial" if errors or status.get("price_errors") or any(v.get("status")!="complete" for d,v in coverage.items() if d==current) else "ok"})
        write_json(DATA/"last_run.json",status)
        print(json.dumps(status,ensure_ascii=False))
    return 0

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--backfill-only",action="store_true")
    parser.add_argument("--refresh",action="store_true")
    parser.add_argument("--max-repair-days",type=int,default=settings()["max_repair_days"])
    raise SystemExit(run(parser.parse_args()))

