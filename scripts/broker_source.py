"""Broker/official-market acquisition helpers adapted from user-provided Colab source.
Original parsing, broker case sensitivity, and amount thresholds retained.
No Colab mount, cookie files, or network calls at import time.
"""
import os, re, io, math, time, json, hashlib, zipfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Dict
from io import StringIO
from urllib.parse import urlparse, parse_qs

import pandas as pd
import requests
from bs4 import BeautifulSoup

WORK_DIR = Path(os.environ.get("BROKER_WORK_DIR", ".runtime")).resolve()
WORK_DIR.mkdir(parents=True, exist_ok=True)
# =========================
TWSE_URL_TPL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={}&type=ALLBUT0999&response=csv"

# TPEX 權證日資料，供成交量放大 1.5x 判定使用
TPEX_URL_TPL = "https://www.tpex.org.tw/web/extend/warrant/dailyQ/wntQuts_result.php?l=zh-tw&o=data&t=D&d={}"  # YYYY/MM/DD

# TPEX 上櫃股票日成交資訊
TPEX_STOCK_URL_TPL = "https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php?l=zh-tw&d={}&se=EW&o=data"

TWSE_SAVE_TPL = "MI_INDEX_ALLBUT0999_{date}.csv"
TPEX_SAVE_TPL = "NEWWT_{rocdate}.csv"

OFFICIAL_PRICE_CACHE_DIR = WORK_DIR / "official_price_cache"
OFFICIAL_PRICE_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# ============================================================
# Colab 長時間執行斷線保護
# - 每處理 N 個券商，把「本日已完成券商 + 累積結果」存成單一 checkpoint 檔到 Drive。
# - 不把每個 broker cache 都搬到 Drive，避免大量小檔案 I/O 反而增加 Drive 掛載壓力。
# - 重連後，只要輸入參數一致，就會自動從 checkpoint 接著跑。
# ============================================================
CHECKPOINT_EVERY_BROKERS = 20


# ============================================================
# 非 HiStock 備援資料源設定
# - auto：先用 MoneyDJ；若抓不到或解析不到表格，自動改用 HiStock
# - histock：只用 HiStock
# - moneydj：只用 MoneyDJ
#
# MoneyDJ 欄位是「買進金額 / 賣出金額 / 差額」，單位通常可視為千元；
# 原程式的金額估算也是「張數 * 價格」，等價於千元尺度，因此可沿用 Min Amount。
# ============================================================
BROKER_DATA_SOURCE = os.environ.get("BROKER_DATA_SOURCE", "auto").strip().lower()
if BROKER_DATA_SOURCE not in {"auto", "histock", "moneydj"}:
    BROKER_DATA_SOURCE = "auto"

MONEYDJ_BROKER_RANK_URLS = [
    "https://5850web.moneydj.com/z/zg/zgb/zgb0.djhtm",
    "https://www.moneydj.com/Z/ZG/ZGB/ZGB0/ZGB0.djhtm",
    "https://djinfo.cathaysec.com.tw/z/zg/zgb/zgb0.djhtm",
    "https://stock.capital.com.tw/z/zg/zgb/zgb0.djhtm",
    "https://newjust.masterlink.com.tw/z/zg/zgb/zgb0.djhtm",
    "https://fubon-ebrokerdj.fbs.com.tw/z/zg/zgb/zgb0.djhtm",
]

MONEYDJ_BROKER_RANK_CACHE_DIR = WORK_DIR / "moneydj_broker_rank_cache"
MONEYDJ_BROKER_RANK_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# MoneyDJ 需要同時帶：
# - a：總公司 / 群組代號，例如 元大=9800、合庫=1020
# - b：分點代號，英數混合分點通常要轉 UTF-16BE hex，例如 989F -> 0039003800390046
# 這個 mapping 會在讀取「證券商基本資料.xls」時自動建立。
MONEYDJ_BROKER_A_MAP: Dict[str, str] = {}
MONEYDJ_BROKER_NAME_MAP: Dict[str, str] = {}

# ============================================================
# 股票代碼價格資料與 winner_rank 圖表輸出
# - 使用者可由 Widget 輸入股票代碼，預設 2330
# - 第一張圖：指定股票的官方日行情收盤價（TWSE / TPEX）
# - 第二張圖：指定股票 winner_rank 買超次數
# - 第三張圖：指定股票外資賣超張數（由外資淨買賣超換算，賣超以正數張數呈現）
# ============================================================
# 保留原 TAIEX 常數 / 函式，避免影響既有程式相容性；新版 winner_rank 圖不再使用加權指數。
TAIEX_MONTH_URL_TPL = "https://www.twse.com.tw/indicesReport/MI_5MINS_HIST?response=json&date={}"
TAIEX_INDEX_CACHE_DIR = WORK_DIR / "taiex_index_cache"
TAIEX_INDEX_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# TWSE 三大法人買賣超日報（T86）
TWSE_T86_URL_TPL = "https://www.twse.com.tw/rwd/zh/fund/T86?date={}&selectType=ALLBUT0999&response=json"
TWSE_T86_CACHE_DIR = WORK_DIR / "twse_t86_cache"
TWSE_T86_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# TPEX 三大法人日交易資訊；當指定代碼不在 TWSE 時作為上櫃股票備援。
TPEX_3INSTI_URL_TPL = (
    "https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php"
    "?l=zh-tw&o=json&se=EW&t=D&d={}&s=0,asc"
)
TPEX_3INSTI_CACHE_DIR = WORK_DIR / "tpex_3insti_cache"
TPEX_3INSTI_CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _try_decodes(content: bytes, encs=("utf-8-sig", "utf-8", "cp950", "big5")):
    last = None
    for enc in encs:
        try:
            return content.decode(enc)
        except Exception as e:
            last = e
    raise last


def _read_csv_bytes(content: bytes, encs=("utf-8-sig", "utf-8", "cp950", "big5"), **kw):
    last = None
    for enc in encs:
        try:
            return pd.read_csv(io.BytesIO(content), encoding=enc, **kw)
        except Exception as e:
            last = e
    raise last


def normalize_number(x):
    if pd.isna(x):
        return math.nan
    s = str(x).strip().replace(",", "")
    if s in ["", "--", "—", "－", "null", "None", "nan", "NaN"]:
        return math.nan
    try:
        return float(s)
    except Exception:
        return math.nan


def _bytes_find_header_index(content_bytes, candidate_encs=("utf-8-sig", "utf-8", "cp950", "big5")):
    lines = content_bytes.split(b"\n")
    keys_by_enc = []
    for enc in candidate_encs:
        try:
            keys_by_enc.append(("證券代號".encode(enc), "證券名稱".encode(enc)))
        except Exception:
            pass

    for i, raw in enumerate(lines[:500]):
        for k1, k2 in keys_by_enc:
            if k1 in raw and k2 in raw:
                return i
    return None


def _bytes_find_tpex_header_index(content_bytes, candidate_encs=("utf-8-sig", "utf-8", "cp950", "big5")):
    lines = content_bytes.split(b"\n")
    for i, raw in enumerate(lines[:500]):
        for enc in candidate_encs:
            try:
                k1 = "代號".encode(enc)
                k2 = "成交股數".encode(enc)
            except Exception:
                continue
            if k1 in raw and k2 in raw:
                return i
    return None


def yyyymmdd_to_roc_yyyymmdd(y4md8: str) -> str:
    year = int(y4md8[:4]) - 1911
    return f"{year}{y4md8[4:]}"


def yyyymmdd_to_roc_slash(yyyymmdd: str) -> str:
    year = int(yyyymmdd[:4]) - 1911
    return f"{year}/{yyyymmdd[4:6]}/{yyyymmdd[6:]}"


def yyyymmdd_to_ad_slash(yyyymmdd: str) -> str:
    return f"{yyyymmdd[:4]}/{yyyymmdd[4:6]}/{yyyymmdd[6:]}"


def fetch_twse_df(yyyymmdd: str) -> pd.DataFrame:
    """
    下載 TWSE ALLBUT0999。
    回傳原始 DataFrame。
    """
    url = TWSE_URL_TPL.format(yyyymmdd)
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    content = r.content

    try:
        with open(TWSE_SAVE_TPL.format(date=yyyymmdd), "wb") as f:
            f.write(content)
    except Exception:
        pass

    lines = content.split(b"\n")
    hdr_idx = _bytes_find_header_index(content)

    if hdr_idx is None:
        for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
            try:
                df = pd.read_csv(io.BytesIO(content), encoding=enc, encoding_errors="ignore")
                if "證券代號" in df.columns and "證券名稱" in df.columns:
                    return df
            except Exception:
                continue
        raise UnicodeError("TWSE CSV 解析失敗：無法定位表頭且多編碼讀取皆失敗。")

    trimmed = b"\n".join(lines[hdr_idx:])

    for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            df = pd.read_csv(io.BytesIO(trimmed), encoding=enc, encoding_errors="ignore")
            if "證券代號" in df.columns and "證券名稱" in df.columns:
                return df
        except Exception:
            continue

    txt = None
    for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            txt = trimmed.decode(enc, errors="ignore")
            break
        except Exception:
            pass

    if txt is None:
        raise UnicodeError("TWSE CSV decode failed")

    txt = re.sub(r"[^\S\r\n]+$", "", txt, flags=re.MULTILINE)
    return pd.read_csv(io.StringIO(txt))


def fetch_tpex_df(yyyymmdd: str) -> pd.DataFrame:
    """
    下載 TPEX 權證日資料。
    用於 process_tpex 聚合至「標的代號 / 證券」層級。
    """
    ymd_slash = yyyymmdd_to_ad_slash(yyyymmdd)
    url = TPEX_URL_TPL.format(ymd_slash)

    r = requests.get(url, timeout=30)
    r.raise_for_status()
    content = r.content

    try:
        with open(TPEX_SAVE_TPL.format(rocdate=yyyymmdd_to_roc_yyyymmdd(yyyymmdd)), "wb") as f:
            f.write(content)
    except Exception:
        pass

    for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            return pd.read_csv(io.BytesIO(content), encoding=enc)
        except Exception:
            continue

    return pd.read_csv(io.BytesIO(content), encoding_errors="ignore")


def fetch_tpex_stock_df(yyyymmdd: str) -> pd.DataFrame:
    """
    下載 TPEX 上櫃股票日成交資訊。
    強化：
    - 先嘗試民國年格式 115/05/14
    - 再嘗試西元年格式 2026/05/14
    """
    date_candidates = [
        yyyymmdd_to_roc_slash(yyyymmdd),
        yyyymmdd_to_ad_slash(yyyymmdd),
    ]

    last_err = None

    for dstr in date_candidates:
        url = TPEX_STOCK_URL_TPL.format(dstr)

        try:
            r = requests.get(url, timeout=30)
            r.raise_for_status()
            content = r.content

            hdr_idx = _bytes_find_tpex_header_index(content)

            if hdr_idx is not None:
                lines = content.split(b"\n")
                trimmed = b"\n".join(lines[hdr_idx:])

                for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
                    try:
                        df = pd.read_csv(io.BytesIO(trimmed), encoding=enc, encoding_errors="ignore")
                        if "代號" in df.columns and any("成交金額" in str(c) for c in df.columns):
                            return df
                    except Exception:
                        continue

            for enc in ("utf-8", "utf-8-sig", "cp950", "big5"):
                try:
                    df = pd.read_csv(io.BytesIO(content), encoding=enc, encoding_errors="ignore")
                    if "代號" in df.columns:
                        return df
                except Exception:
                    continue

        except Exception as e:
            last_err = e
            continue

    if last_err:
        print(f"[warn] TPEX stock fetch failed for {yyyymmdd}: {last_err}")

    return pd.DataFrame()


def _pick_col(df: pd.DataFrame, candidates: List[str]) -> Optional[str]:
    for cand in candidates:
        if cand in df.columns:
            return cand

    for cand in candidates:
        for c in df.columns:
            if cand in str(c):
                return c

    return None


def _normalize_twse_price_df(df: pd.DataFrame) -> pd.DataFrame:
    """
    將 TWSE 官方行情轉成原本 stocks_YYYYMMDD.csv 需要欄位：
    股票代碼、當日開盤價、當日高、當日低、當日收盤價
    """
    empty = pd.DataFrame(columns=["股票代碼", "當日開盤價", "當日高", "當日低", "當日收盤價"])

    if df is None or df.empty:
        return empty

    code_col = _pick_col(df, ["證券代號", "股票代號", "代號"])
    open_col = _pick_col(df, ["開盤價"])
    high_col = _pick_col(df, ["最高價"])
    low_col = _pick_col(df, ["最低價"])
    close_col = _pick_col(df, ["收盤價"])

    if not all([code_col, open_col, high_col, low_col, close_col]):
        return empty

    out = df[[code_col, open_col, high_col, low_col, close_col]].copy()
    out.columns = ["股票代碼", "當日開盤價", "當日高", "當日低", "當日收盤價"]

    out["股票代碼"] = out["股票代碼"].astype(str).str.strip()
    out = out[out["股票代碼"].astype(str).str.fullmatch(r"\d{3,6}", na=False)]

    for c in ["當日開盤價", "當日高", "當日低", "當日收盤價"]:
        out[c] = out[c].map(normalize_number)

    out = out.dropna(subset=["股票代碼"])
    return out


def _normalize_tpex_price_df(df: pd.DataFrame) -> pd.DataFrame:
    """
    將 TPEX 官方行情轉成原本 stocks_YYYYMMDD.csv 需要欄位：
    股票代碼、當日開盤價、當日高、當日低、當日收盤價
    """
    empty = pd.DataFrame(columns=["股票代碼", "當日開盤價", "當日高", "當日低", "當日收盤價"])

    if df is None or df.empty:
        return empty

    code_col = _pick_col(df, ["代號", "股票代號", "證券代號"])
    open_col = _pick_col(df, ["開盤", "開盤價"])
    high_col = _pick_col(df, ["最高", "最高價"])
    low_col = _pick_col(df, ["最低", "最低價"])
    close_col = _pick_col(df, ["收盤", "收盤價"])

    if not all([code_col, open_col, high_col, low_col, close_col]):
        return empty

    out = df[[code_col, open_col, high_col, low_col, close_col]].copy()
    out.columns = ["股票代碼", "當日開盤價", "當日高", "當日低", "當日收盤價"]

    out["股票代碼"] = out["股票代碼"].astype(str).str.strip()
    out = out[out["股票代碼"].astype(str).str.fullmatch(r"\d{3,6}", na=False)]

    for c in ["當日開盤價", "當日高", "當日低", "當日收盤價"]:
        out[c] = out[c].map(normalize_number)

    out = out.dropna(subset=["股票代碼"])
    return out


def fetch_official_stock_prices(yyyymmdd: str, use_cache: bool = True) -> Optional[pd.DataFrame]:
    """
    取代原本 stocks_YYYYMMDD.csv：
    從 TWSE + TPEX 官方資料抓日行情，回傳：
    股票代碼、當日開盤價、當日高、當日低、當日收盤價
    """
    cache_path = OFFICIAL_PRICE_CACHE_DIR / f"stocks_{yyyymmdd}.csv"

    if use_cache and cache_path.exists():
        try:
            df = pd.read_csv(cache_path, dtype={"股票代碼": str})
            need_cols = ["股票代碼", "當日開盤價", "當日高", "當日低", "當日收盤價"]

            if all(c in df.columns for c in need_cols) and not df.empty:
                for c in ["當日開盤價", "當日高", "當日低", "當日收盤價"]:
                    df[c] = pd.to_numeric(df[c], errors="coerce")

                print(f"[price-cache] reuse {cache_path} ({len(df)} rows)")
                return df[need_cols].copy()

        except Exception as e:
            print(f"[warn] failed to read price cache {cache_path}: {e}")

    parts = []

    try:
        twse_raw = fetch_twse_df(yyyymmdd)
        twse_px = _normalize_twse_price_df(twse_raw)

        if not twse_px.empty:
            parts.append(twse_px)
            print(f"[price] TWSE {yyyymmdd}: {len(twse_px)} rows")

    except Exception as e:
        print(f"[warn] TWSE official price fetch failed for {yyyymmdd}: {e}")

    try:
        tpex_raw = fetch_tpex_stock_df(yyyymmdd)
        tpex_px = _normalize_tpex_price_df(tpex_raw)

        if not tpex_px.empty:
            parts.append(tpex_px)
            print(f"[price] TPEX {yyyymmdd}: {len(tpex_px)} rows")

    except Exception as e:
        print(f"[warn] TPEX official price fetch failed for {yyyymmdd}: {e}")

    if not parts:
        print(f"[warn] no official price data for {yyyymmdd}")
        return None

    out = pd.concat(parts, ignore_index=True)
    out["股票代碼"] = out["股票代碼"].astype(str).str.strip()
    out = out.drop_duplicates(subset=["股票代碼"], keep="first")

    for c in ["當日開盤價", "當日高", "當日低", "當日收盤價"]:
        out[c] = pd.to_numeric(out[c], errors="coerce")

    if out.empty:
        return None

    try:
        out.to_csv(cache_path, index=False, encoding="utf-8-sig")
        print(f"[price-cache] saved {cache_path} ({len(out)} rows)")
    except Exception as e:
        print(f"[warn] failed to save price cache {cache_path}: {e}")

    return out[["股票代碼", "當日開盤價", "當日高", "當日低", "當日收盤價"]].copy()


def process_twse(df_today: pd.DataFrame, df_prev: pd.DataFrame):
    """
    清欄位 -> 合併 -> 計算成交股數放大倍數。
    回傳：
    - merged
    - 篩出 >= 1.5
    """
    def clean(df):
        mapping = {
            "證券代號": ["證券代號", "股票代號", "代號", "證券代號 "],
            "證券名稱": ["證券名稱", "股票名稱", "名稱", "證券名稱 "],
            "成交股數": ["成交股數", "成交股數(股)", "成交股數(股/單位)", "成交股數(股) "],
        }

        col_map = {}

        for std, alts in mapping.items():
            for a in alts:
                if a in df.columns:
                    col_map[a] = std
                    break

        df = df.rename(columns=col_map)

        if "證券代號" in df.columns:
            df = df[df["證券代號"].astype(str).str.fullmatch(r"\d{4,6}", na=False)]

        keep = [c for c in ["證券代號", "證券名稱", "成交股數"] if c in df.columns]
        df = df[keep].copy()

        if "成交股數" in df.columns:
            df["成交股數"] = df["成交股數"].map(normalize_number)

        return df

    t = clean(df_today).rename(columns={"成交股數": "成交股數_今"})
    p = clean(df_prev).rename(columns={"成交股數": "成交股數_昨"})

    if t.empty or p.empty:
        return pd.DataFrame(), pd.DataFrame()

    merged = pd.merge(t, p[["證券代號", "成交股數_昨"]], on="證券代號", how="left")
    merged["放大倍數"] = merged["成交股數_今"] / merged["成交股數_昨"]

    filt = (
        merged[merged["放大倍數"] >= 1.5]
        .copy()
        .sort_values("放大倍數", ascending=False)
        .reset_index(drop=True)
    )

    return merged, filt


def process_tpex(df_today: pd.DataFrame, df_prev: pd.DataFrame):
    """
    把權證按『標的代號 / 證券』加總成交量(股) -> 計算放大倍數。
    回傳：
    - merged
    - 篩出 >= 1.5
    """
    def clean(df):
        mapping = {
            "標的代號": ["標的代號", "標的證券代號", "Underlying ID"],
            "證券": ["證券", "Underlying Name"],
            "成交量(股)": ["成交量(股)", "成交量", "Volume(Share)"],
        }

        col_map = {}

        for std, alts in mapping.items():
            for a in alts:
                if a in df.columns:
                    col_map[a] = std
                    break

        df = df.rename(columns=col_map)

        if "標的代號" in df.columns:
            df = df[df["標的代號"].astype(str).str.fullmatch(r"\d{4,6}", na=False)]

        keep = [c for c in ["標的代號", "證券", "成交量(股)"] if c in df.columns]
        df = df[keep].copy()

        if "成交量(股)" in df.columns:
            df["成交量(股)"] = df["成交量(股)"].map(normalize_number)

        if df.empty or "成交量(股)" not in df.columns:
            return pd.DataFrame(columns=["標的代號", "證券", "成交量(股)"])

        df = df.groupby(["標的代號", "證券"], as_index=False)["成交量(股)"].sum()
        return df

    t = clean(df_today).rename(columns={"成交量(股)": "成交量_今"})
    p = clean(df_prev).rename(columns={"成交量(股)": "成交量_昨"})

    if t.empty or p.empty:
        return pd.DataFrame(), pd.DataFrame()

    merged = pd.merge(t, p[["標的代號", "成交量_昨"]], on="標的代號", how="left")
    merged["放大倍數"] = merged["成交量_今"] / merged["成交量_昨"]

    filt = (
        merged[merged["放大倍數"] >= 1.5]
        .copy()
        .sort_values("放大倍數", ascending=False)
        .reset_index(drop=True)
    )

    return merged, filt


def get_prev_trading_day(yyyymmdd: str) -> str:
    """
    簡單跳過週末，回傳前一交易日。
    不含國定假日判斷。
    """
    d = datetime.strptime(yyyymmdd, "%Y%m%d").date()
    d -= timedelta(days=1)

    while d.weekday() >= 5:
        d -= timedelta(days=1)

    return d.strftime("%Y%m%d")


def get_spike_codes_for_day(yyyymmdd: str) -> set:
    """
    計算該日相對『前一交易日』是否放大 >=1.5 倍：
    - TWSE：成交股數
    - TPEX：權證彙總的標的成交量(股)

    回傳符合條件的 4~6 碼股票代碼集合。
    """
    prev = get_prev_trading_day(yyyymmdd)

    twse_codes = set()
    tpex_codes = set()

    try:
        twse_today = fetch_twse_df(yyyymmdd)
        twse_prev = fetch_twse_df(prev)
        _, twse_ge15 = process_twse(twse_today, twse_prev)

        if not twse_ge15.empty:
            twse_codes = set(twse_ge15["證券代號"].astype(str))

    except Exception as e:
        print(f"[warn] TWSE spike calc failed for {yyyymmdd}: {e}")

    try:
        tpex_today = fetch_tpex_df(yyyymmdd)
        tpex_prev = fetch_tpex_df(prev)
        _, tpex_ge15 = process_tpex(tpex_today, tpex_prev)

        if not tpex_ge15.empty:
            tpex_codes = set(tpex_ge15["標的代號"].astype(str))

    except Exception as e:
        print(f"[warn] TPEX spike calc failed for {yyyymmdd}: {e}")

    return set(sorted(twse_codes.union(tpex_codes)))


# =========================
# 既有程式
# =========================
TARGET_HEADERS = [
    "股票", "績效", "總損益(仟)", "己實現(仟)", "未實現(仟)",
    "買賣超", "買張", "賣張", "均價", "均買", "均賣", "現價"
]


def _read_broker_excel_df(path: Path) -> pd.DataFrame:
    """
    讀取證券商基本資料 Excel。
    最小修正重點：
    - Colab 讀 .xls 需要 xlrd，所以安裝清單已補 xlrd。
    - 有些 FileUpload 會把 .xls 內容暫存成 .xlsx 檔名；若自動判斷失敗，改用 xlrd retry。
    - dtype=str 避免 1020 被讀成 1020.0。
    """
    try:
        return pd.read_excel(path, dtype=str)
    except Exception as e1:
        try:
            return pd.read_excel(path, dtype=str, engine="xlrd")
        except Exception as e2:
            # 部分官方 .xls 實際為 HTML table（Excel 相容格式）。
            try:
                raw = path.read_bytes()
                for enc in ("utf-8-sig", "cp950", "big5"):
                    try:
                        html = raw.decode(enc)
                        tables = pd.read_html(StringIO(html), dtype=str)
                        for df in tables:
                            df.columns = [str(c).strip() for c in df.columns]
                            if "證券商代號" in df.columns:
                                return df
                    except Exception:
                        continue
            except Exception:
                pass
            raise RuntimeError(f"Excel read failed: auto={e1}; xlrd={e2}")


BROKER_MASTER_URL = "https://www.twse.com.tw/rwd/zh/brokerService/outPutExcel"
BROKER_MASTER_FILENAME = "證券商基本資料.xls"


def download_broker_master() -> Path:
    """自動下載最新證交所證券商基本資料；下載／解析失敗時停止，不使用過期名冊。"""
    dest = WORK_DIR / BROKER_MASTER_FILENAME
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
        "Accept": "application/vnd.ms-excel,application/octet-stream,*/*",
        "Referer": "https://www.twse.com.tw/",
    }
    last_error = None
    for attempt in range(1, 4):
        try:
            resp = requests.get(BROKER_MASTER_URL, params={"response": "xls"},
                                headers=headers, timeout=45)
            resp.raise_for_status()
            data = resp.content
            # Excel 2003 OLE / Excel xlsx (有些網站雖叫 xls，實際送 xlsx)
            if not (data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")) or
                    data.startswith(b"PK\x03\x04") or
                    b"<table" in data[:5000].lower()):
                raise ValueError(f"下載內容不是 Excel 檔案：{data[:100]!r}")
            tmp = dest.with_name(dest.name + ".tmp")
            tmp.write_bytes(data)
            try:
                df = _read_broker_excel_df(tmp)
                if not any(str(c).strip() in {"證券商代號", "券商代號", "分點代號", "代號"}
                           for c in df.columns):
                    raise ValueError(f"缺少證券商代號欄位：{list(df.columns)}")
                if df.empty:
                    raise ValueError("證券商基本資料為空")
                tmp.replace(dest)
            finally:
                tmp.unlink(missing_ok=True)
            print(f"[broker-master] downloaded {dest} ({len(df)} rows)")
            return dest
        except Exception as e:
            last_error = e
            print(f"[warn] broker master download attempt {attempt}/3 failed: {e}")
            if attempt < 3:
                time.sleep(attempt * 2)
    raise RuntimeError(f"無法下載有效的證券商基本資料，已停止執行：{last_error}")


def _expand_broker_master_df(df: pd.DataFrame) -> pd.DataFrame:
    """將 8888/8889/888V 展開為三列，名稱和其他欄位保持一致。"""
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    code_col = next((c for c in ["證券商代號", "券商代號", "分點代號", "代號"]
                     if c in df.columns), None)
    if code_col is None:
        raise RuntimeError(f"券商名冊缺少代號欄位：{list(df.columns)}")
    df[code_col] = df[code_col].fillna("").astype(str).str.replace("／", "/", regex=False)
    df[code_col] = df[code_col].str.split("/")
    df = df.explode(code_col, ignore_index=True)
    df[code_col] = df[code_col].map(_clean_broker_master_code)
    df = df[df[code_col] != ""].drop_duplicates(subset=[code_col], keep="first")
    return df.reset_index(drop=True)


def _clean_broker_master_code(x) -> str:
    """將 Excel / CSV 的券商代號正規化：保留英數原始大小寫、去掉 .0。"""
    if x is None or pd.isna(x):
        return ""

    s = str(x).strip()
    s = s.replace("　", "").replace(" ", "")
    s = re.sub(r"\.0$", "", s)

    # 允許 1020、102Q、538A、9A88、989F 等。
    m = re.search(r"[0-9A-Za-z]{3,6}", s)
    return m.group(0) if m else ""


def _normalize_broker_name_key(x) -> str:
    """用券商名稱推總公司：元大-三民 -> 元大；合庫 - 彰化 -> 合庫。"""
    if x is None or pd.isna(x):
        return ""

    s = str(x).strip()
    s = s.replace("　", " ")
    s = re.sub(r"\s+", "", s)
    s = s.replace("－", "-").replace("—", "-").replace("–", "-").replace("﹣", "-")
    s = s.replace("臺", "台")

    if "-" in s:
        s = s.split("-", 1)[0]

    return s.strip()


def _setup_moneydj_broker_master_from_df(df: pd.DataFrame) -> Dict[str, str]:
    """
    從「證券商基本資料.xls」建立 MoneyDJ a 參數 mapping。

    範例：
    - 989F 元大-三民 -> a=9800, b=0039003800390046
    - 102A 合庫-新竹 -> a=1020, b=0031003000320041

    若名稱推不到總公司，仍保留後面的候選規則做 fallback。
    """
    global MONEYDJ_BROKER_A_MAP, MONEYDJ_BROKER_NAME_MAP

    MONEYDJ_BROKER_A_MAP = {}
    MONEYDJ_BROKER_NAME_MAP = {}

    if df is None or df.empty:
        return MONEYDJ_BROKER_A_MAP

    code_col = None
    name_col = None

    for cand in ["證券商代號", "券商代號", "分點代號", "代號"]:
        if cand in df.columns:
            code_col = cand
            break

    for cand in ["證券商名稱", "分點名稱", "名稱", "券商名稱"]:
        if cand in df.columns:
            name_col = cand
            break

    if code_col is None:
        return MONEYDJ_BROKER_A_MAP

    tmp = _expand_broker_master_df(df)
    tmp["__code"] = tmp[code_col].apply(_clean_broker_master_code)
    tmp = tmp[tmp["__code"] != ""].copy()

    if name_col is not None:
        tmp["__name"] = tmp[name_col].astype(str).str.strip()
        tmp["__name_key"] = tmp[name_col].apply(_normalize_broker_name_key)
    else:
        tmp["__name"] = ""
        tmp["__name_key"] = ""

    code_set = set(tmp["__code"].astype(str))

    # 先找每個券商名稱 prefix 的總公司代號：名稱沒有 '-' 的那列通常就是總公司。
    prefix_head = {}
    if name_col is not None:
        for _, row in tmp.iterrows():
            code = str(row["__code"]).strip()
            name = str(row["__name"]).strip()
            key = str(row["__name_key"]).strip()
            compact_name = _normalize_broker_name_key(name)

            if not key:
                continue

            # 沒有 '-' 且名稱本身等於 key，視為總公司。
            if "-" not in name.replace("－", "-") and compact_name == key:
                if key not in prefix_head:
                    prefix_head[key] = code

    for _, row in tmp.iterrows():
        code = str(row["__code"]).strip()
        name = str(row["__name"]).strip()
        key = str(row["__name_key"]).strip()

        if name:
            MONEYDJ_BROKER_NAME_MAP[code] = name

        head = prefix_head.get(key, "")

        if not head:
            # fallback 候選：保留原本最小改動邏輯，但只選 Excel 內存在者。
            cands = []

            def add(x):
                x = str(x).strip()
                if x and x not in cands:
                    cands.append(x)

            add(code)
            if len(code) >= 4:
                # 1021 / 102A 類通常總公司是 1020；989F 這類若名稱沒推到，後面仍會試 9800。
                add(code[:3] + "0")
                add(code[:2] + "00")

            for cand in cands:
                if cand in code_set:
                    head = cand
                    break

        if head:
            MONEYDJ_BROKER_A_MAP[code] = str(head).strip()

    print(f"[moneydj-master] loaded broker master mapping: {len(MONEYDJ_BROKER_A_MAP)} codes")

    # 顯示幾個容易出錯的英數混合例子，方便確認。
    for sample in ["989F", "989f", "102A", "102Q", "538A", "538a", "9A88"]:
        if sample in MONEYDJ_BROKER_A_MAP:
            print(f"[moneydj-master] sample {sample}: a={MONEYDJ_BROKER_A_MAP[sample]}, b={_moneydj_utf16be_hex(sample)}")

    return MONEYDJ_BROKER_A_MAP


def load_broker_codes_from_excel(path: Path) -> List[str]:
    df = _expand_broker_master_df(_read_broker_excel_df(path))
    _setup_moneydj_broker_master_from_df(df)

    for cand in ["證券商代號", "券商代號", "分點代號", "代號"]:
        if cand in df.columns:
            codes = df[cand].apply(_clean_broker_master_code).tolist()
            return [c for c in codes if c]

    raise RuntimeError(
        f"Excel missing required column among {['證券商代號','券商代號','分點代號','代號']}, "
        f"actual columns={list(df.columns)}"
    )


def load_broker_codes_from_csv(path: Path) -> List[str]:
    df = _expand_broker_master_df(pd.read_csv(path, dtype=str))

    for cand in ["證券商代號", "券商代號", "分點代號", "代號"]:
        if cand in df.columns:
            return df[cand].apply(_clean_broker_master_code).tolist()

    raise RuntimeError(
        f"CSV missing required column among {['證券商代號','券商代號','分點代號','代號']}, "
        f"actual columns={list(df.columns)}"
    )


def load_broker_name_map_from_excel(path: Path) -> Dict[str, str]:
    df = _expand_broker_master_df(_read_broker_excel_df(path))
    _setup_moneydj_broker_master_from_df(df)

    code_col = None
    name_col = None

    for cand in ["證券商代號", "券商代號", "分點代號", "代號"]:
        if cand in df.columns:
            code_col = cand
            break

    for cand in ["證券商名稱", "分點名稱", "名稱", "券商名稱"]:
        if cand in df.columns:
            name_col = cand
            break

    if code_col is None or name_col is None:
        return {}

    m = dict(zip(
        df[code_col].apply(_clean_broker_master_code),
        df[name_col].astype(str).str.strip()
    ))

    return {k: v for k, v in m.items() if k}


def load_broker_name_map_from_csv(path: Path) -> Dict[str, str]:
    df = _expand_broker_master_df(pd.read_csv(path, dtype=str))

    code_col = None
    name_col = None

    for cand in ["證券商代號", "券商代號", "分點代號", "代號"]:
        if cand in df.columns:
            code_col = cand
            break

    for cand in ["證券商名稱", "分點名稱", "名稱", "券商名稱"]:
        if cand in df.columns:
            name_col = cand
            break

    if code_col is None or name_col is None:
        return {}

    m = dict(zip(
        df[code_col].apply(_clean_broker_master_code),
        df[name_col].astype(str).str.strip()
    ))

    return {k: v for k, v in m.items() if k}


def load_cookies_from_file(cookies_path: Path) -> Dict[str, str]:
    cookies = {}

    txt = cookies_path.read_text(encoding="utf-8", errors="ignore").strip().splitlines()

    for line in txt:
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        parts = line.split("\t")

        if len(parts) >= 7 and parts[0] != "":
            name = parts[-2]
            value = parts[-1]
            cookies[name] = value
        else:
            if "=" in line:
                name, value = line.split("=", 1)
                cookies[name.strip()] = value.strip()

    return cookies


def sanitize_cookies_ascii_only(cookies: Dict[str, str]) -> Dict[str, str]:
    safe = {}

    for k, v in cookies.items():
        try:
            v.encode("latin-1")
            safe[k] = v
        except Exception:
            pass

    return safe


def fetch_with_retries(
    url: str,
    cookies: dict,
    max_retries: int = 4,
    sleep_sec: float = 2.0,
    timeout: int = 30
) -> Optional[str]:

    last_status = None

    for i in range(max_retries):
        try:
            r = requests.get(
                url,
                cookies=cookies,
                timeout=timeout,
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Chrome Safari",
                    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
                    "Referer": "https://histock.tw/",
                },
            )

            last_status = r.status_code

            if r.status_code == 200:
                return _decode_response_content(r.content)

            print(f"[warn] GET {url} -> HTTP {r.status_code}; retry after {sleep_sec:.1f}s", flush=True)

        except Exception as e:
            print(f"[warn] GET {url} exception: {e}; retry after {sleep_sec:.1f}s", flush=True)

        time.sleep(sleep_sec * (i + 1))

    print(f"[skip] Failed to fetch {url}, last status={last_status}, skipping.")
    return None


def parse_histock_table(html_text: str) -> pd.DataFrame:
    if not html_text or not isinstance(html_text, str):
        return pd.DataFrame()

    lower = html_text.lower()

    suspicious = [
        "please enable javascript",
        "access denied",
        "too many requests",
        "cloudflare",
        "captcha",
        "error 500",
        "internal server error",
    ]

    if any(m in lower for m in suspicious):
        return pd.DataFrame()

    soup = BeautifulSoup(html_text, "html.parser")
    tables = soup.find_all("table")
    best_table = None

    def headers_of(table):
        return [th.get_text(strip=True) for th in table.find_all("th")]

    for tb in tables:
        heads = headers_of(tb)

        if heads:
            match_cnt = sum(1 for h in TARGET_HEADERS if any(h in hh for hh in heads))

            if match_cnt >= 6:
                best_table = tb
                break

    if best_table is None:
        try:
            dfs = pd.read_html(StringIO(html_text))
        except Exception:
            return pd.DataFrame()

        for df in dfs:
            cols = [str(c) for c in df.columns]

            if any("股票" in c for c in cols):
                df2 = df.copy()

                if "股票" not in df2.columns:
                    for c in list(df2.columns):
                        if "股票" in str(c):
                            df2 = df2.rename(columns={c: "股票"})
                            break

                if "股票" not in df2.columns:
                    continue

                df2 = df2[df2["股票"].astype(str).str.strip() != ""]
                return df2

        return pd.DataFrame()

    heads = headers_of(best_table)
    rows = []
    stock_titles = []
    href_nos = []
    stock_col_idx = None

    try:
        stock_col_idx = next(i for i, h in enumerate(heads) if "股票" in h)
    except StopIteration:
        stock_col_idx = None

    for tr in best_table.find_all("tr"):
        tds = tr.find_all("td")

        if not tds:
            continue

        row = [td.get_text(strip=True) for td in tds]

        if row:
            if len(row) < len(heads):
                row += [""] * (len(heads) - len(row))

            rows.append(row[:len(heads)])

            title_val = None
            href_no_val = None

            if stock_col_idx is not None and stock_col_idx < len(tds):
                a = tds[stock_col_idx].find("a")

                if a is not None:
                    candidate = a.get("title", "").strip()
                    title_val = candidate if candidate else (a.get_text(strip=True) or None)

                    href = a.get("href", "")

                    try:
                        q = parse_qs(urlparse(href).query)
                        no_list = q.get("no", [])

                        if no_list:
                            href_no_val = no_list[0].strip()

                    except Exception:
                        href_no_val = None

            stock_titles.append(title_val)
            href_nos.append(href_no_val)

    if not rows:
        return pd.DataFrame(columns=heads)

    df = pd.DataFrame(rows, columns=heads)

    if "股票" not in df.columns:
        for c in list(df.columns):
            if "股票" in str(c):
                df = df.rename(columns={c: "股票"})
                break

    if "股票" not in df.columns:
        return pd.DataFrame()

    if len(stock_titles) == len(df):
        rep = []

        for orig, newv in zip(df["股票"].astype(str).tolist(), stock_titles):
            rep.append(str(newv).strip() if newv and str(newv).strip() else orig)

        df["股票"] = rep

    if len(href_nos) == len(df):
        df["__href_no"] = href_nos

    df = df[df["股票"].astype(str).str.strip() != ""]

    return df


_code_pat = re.compile(r"\((\d{3,6})\)")
_digits_pat = re.compile(r"(\d{3,6})")


def extract_stock_code(text: str) -> Optional[str]:
    if not isinstance(text, str):
        return None

    m = _code_pat.search(text)

    if m:
        return m.group(1)

    m2 = _digits_pat.search(text)
    return m2.group(1) if m2 else None


def _valid_equity_code(code: str) -> bool:
    """
    股票代碼允許：
    - 4 碼數字
    - 5~6 碼數字
    """
    if not isinstance(code, str):
        return False

    code = code.strip()
    return bool(re.fullmatch(r"\d{4,6}", code))


def _format_stock_display_name(stock_text, stock_code: Optional[str] = None) -> str:
    """
    將來源表格中的股票欄位統一成「名稱(代號)」。

    最小修正重點：
    - HiStock / pandas.read_html 有時會把 JS 註解留下來：
      <!-- GenLink2stk('AS2330','台積電'); //-->
      這裡統一轉成 台積電(2330)。
    - MoneyDJ 常見格式 2330台積電，也一併轉成 台積電(2330)。
    """
    s = "" if stock_text is None or pd.isna(stock_text) else str(stock_text).strip()
    code_hint = "" if stock_code is None or pd.isna(stock_code) else str(stock_code).strip()
    code_hint = re.sub(r"\D", "", code_hint)

    # 1) HiStock 常見 JS 註解格式：GenLink2stk('AS2330','台積電')
    m = re.search(
        r"GenLink2stk\s*\(\s*['\"][A-Za-z]*(\d{3,6})['\"]\s*,\s*['\"]([^'\"]+)['\"]",
        s,
        flags=re.IGNORECASE,
    )
    if m:
        code = m.group(1).strip()
        name = m.group(2).strip()
        if name and _valid_equity_code(code):
            return f"{name}({code})"

    # 基本 HTML/註解雜訊清理。
    s2 = s.replace("<!--", "").replace("//-->", "").replace("-->", "")
    s2 = re.sub(r"<[^>]+>", "", s2)
    s2 = re.sub(r"\s+", " ", s2).strip()

    # 2) 已經是 台積電(2330) / 台積電（2330）就標準化括號。
    m = re.search(r"^(.+?)[\(（]\s*(\d{3,6})\s*[\)）]$", s2)
    if m:
        name = m.group(1).strip()
        code = m.group(2).strip()
        if name and _valid_equity_code(code):
            return f"{name}({code})"

    # 3) MoneyDJ 常見：2330台積電 / 2330 台積電。
    m = re.search(r"^(\d{3,6})\s*([^\d\(（]+.+|[^\d\(（]+)$", s2)
    if m:
        code = m.group(1).strip()
        name = m.group(2).strip()
        if name and _valid_equity_code(code):
            return f"{name}({code})"

    # 4) 有 code_hint 時，盡量保留名稱並補上代號；若名稱仍是 JS/空值則回傳原字串。
    if code_hint and _valid_equity_code(code_hint) and s2:
        # 避免把純代號變成 2330(2330)。
        if s2 != code_hint and "GenLink2stk" not in s2:
            # 若文字中含有代號，嘗試去掉代號後當名稱。
            name = re.sub(re.escape(code_hint), "", s2).strip(" -_()（）")
            if name:
                return f"{name}({code_hint})"

    return s2 or s


# ============================================================
# 修正：支援英數混合券商分點代號
# 例如 102Q、218A、538a、616X、9A88
# ============================================================
_broker_code_pat = re.compile(r"\(([0-9A-Za-z]{3,6})\)|\b([0-9A-Za-z]{3,6})\b")


def _extract_any_digits(s: str) -> Optional[str]:
    """
    保留原函式名稱，避免其他程式要改。
    但內容改成抓券商分點代號：
    - 支援 9268
    - 支援 102Q / 218A / 538a / 616X / 9A88
    - 支援 分點名稱(102Q)
    """
    if not isinstance(s, str):
        s = str(s)

    s = s.strip()

    if not s:
        return None

    m = _broker_code_pat.search(s)

    if not m:
        return None

    code = m.group(1) or m.group(2)

    return code.strip() if code else None


def _normalize_broker_code_for_match(x) -> str:
    """
    winner_rank 比對用：
    - 保留券商分點代號大小寫，避免 989F / 989f、538A / 538a 被誤合併。
    - 分點名稱(102Q) -> 102Q；分點名稱(538a) -> 538a。
    """
    code = _extract_any_digits(str(x))
    return code.strip() if code else str(x).strip()


def _normalize_winrate(x) -> Optional[float]:
    if pd.isna(x):
        return None

    if isinstance(x, (int, float)):
        val = float(x)

        if val > 1.0:
            return val / 100.0

        if 0 <= val <= 1:
            return val

        return None

    s = str(x).strip()

    if s.endswith("%"):
        try:
            return float(s[:-1]) / 100.0
        except Exception:
            return None

    try:
        val = float(s)
        return val / 100.0 if val > 1.0 else (val if 0 <= val <= 1 else None)
    except Exception:
        return None


def load_winner_codes_from_xlsx(
    path: Path,
    side: str,
    min_winrate: float = 0.60,
    min_trades: int = 0
) -> List[str]:

    winners: List[str] = []
    xls = pd.ExcelFile(path)
    cand_sheets = []

    for sh in xls.sheet_names:
        if (side == "買超" and ("買" in sh)) or (side == "賣超" and ("賣" in sh)):
            cand_sheets.append(sh)

    if not cand_sheets:
        cand_sheets = xls.sheet_names

    for sh in cand_sheets:
        try:
            df = xls.parse(sh)
        except Exception:
            continue

        if df is None or df.empty:
            continue

        code_col = None

        for cand in ["券商分點代號", "券商分點代碼", "分點代號", "代號", "代碼", "券商代號", "分點"]:
            if cand in df.columns:
                code_col = cand
                break

        if code_col is None and len(df.columns) > 0:
            df["__code_guess"] = df.iloc[:, 0].astype(str)
            code_col = "__code_guess"

        win_col = None

        for cand in ["win_rate", "勝率", "winrate", "WinRate", "WIN_RATE"]:
            if cand in df.columns:
                win_col = cand
                break

        nt_col = None

        for cand in ["n_trades", "交易次數", "次數", "trades", "NTrades", "N_TRADES"]:
            if cand in df.columns:
                nt_col = cand
                break

        if code_col is None or win_col is None:
            continue

        tmp = df[[code_col, win_col] + ([nt_col] if nt_col else [])].copy()
        tmp["__code"] = tmp[code_col].apply(_normalize_broker_code_for_match)
        tmp["__wr"] = tmp[win_col].apply(_normalize_winrate)

        if nt_col:
            tmp["__nt"] = pd.to_numeric(tmp[nt_col], errors="coerce")
        else:
            tmp["__nt"] = pd.NA

        fil = tmp.dropna(subset=["__code", "__wr"]).copy()
        fil = fil[fil["__wr"] >= float(min_winrate)]

        if min_trades and not fil.empty:
            fil = fil[(~fil["__nt"].isna()) & (fil["__nt"] >= int(min_trades))]

        winners.extend(fil["__code"].astype(str).str.strip().tolist())

    winners = sorted(set([w for w in winners if w]))

    return winners


# ============================================================
# 取代原本 load_stocks_csv：
# 不再讀 history data/stocks_YYYYMMDD.csv
# 改由官方行情即時下載 + 快取
# ============================================================
def load_stocks_csv(stocks_dir: Path, yyyymmdd: str) -> Optional[pd.DataFrame]:
    try:
        return fetch_official_stock_prices(yyyymmdd, use_cache=True)
    except Exception as e:
        print(f"[warn] official price fetch failed for {yyyymmdd}: {e}")
        return None


def find_next_trading_stocks(stocks_dir: Path, yyyymmdd: str, max_ahead: int = 14):
    """
    找隔一個有效交易日的行情。

    v3 最小修正：
    - 若回測日是今天或接近今天，隔日行情尚未公布，不再連續嘗試未來 14 天造成大量 warning。
    - 歷史日期仍會照原邏輯往後找下一個有資料的交易日。
    """
    try:
        d0 = datetime.strptime(yyyymmdd, "%Y%m%d")
    except Exception:
        return None, None

    today_tw = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d")
    printed_future_msg = False

    for i in range(1, max_ahead + 1):
        cand = (d0 + timedelta(days=i)).strftime("%Y%m%d")

        if cand > today_tw:
            if not printed_future_msg:
                print(f"[info] next trading price after {yyyymmdd} is not available yet; skip next-day hit check")
                printed_future_msg = True
            break

        df = load_stocks_csv(stocks_dir, cand)

        if df is not None and not df.empty:
            return cand, df

    return None, None

def _merge_prices(
    base_df: pd.DataFrame,
    today_df: Optional[pd.DataFrame],
    next_df: Optional[pd.DataFrame]
) -> pd.DataFrame:

    merged = base_df.copy()

    if today_df is not None and not today_df.empty:
        merged = merged.merge(
            today_df[["股票代碼", "當日收盤價"]].rename(columns={"當日收盤價": "今日收盤價"}),
            on="股票代碼",
            how="left",
        )
    else:
        merged["今日收盤價"] = float("nan")

    if next_df is not None and not next_df.empty:
        merged = merged.merge(
            next_df[["股票代碼", "當日高", "當日低"]].rename(columns={"當日高": "隔日高", "當日低": "隔日低"}),
            on="股票代碼",
            how="left",
        )
    else:
        merged["隔日高"] = float("nan")
        merged["隔日低"] = float("nan")

    return merged



def _normalize_text_number(x):
    """處理 MoneyDJ / HiStock 表格常見數字格式。"""
    if pd.isna(x):
        return math.nan

    s = str(x).strip()
    s = s.replace(",", "")
    s = s.replace("\u202f", "")
    s = s.replace("\xa0", "")
    s = s.replace("%", "")
    s = s.replace("＋", "+").replace("－", "-")
    s = s.replace("--", "").replace("—", "")

    if s in ["", "null", "None", "nan", "NaN"]:
        return math.nan

    try:
        return float(s)
    except Exception:
        return math.nan


def _moneydj_utf16be_hex(s: str) -> str:
    """
    MoneyDJ 分點代號 b 參數遇到英數混合代號時，常使用 UTF-16BE hex。
    例：104A -> 0031003000340041；989f -> 0039003800390066。
    """
    return "".join(f"{ord(ch):04x}" for ch in str(s).strip())


def _moneydj_a_code_candidates(broker_code: str) -> List[str]:
    """
    MoneyDJ URL：
      a = 總公司 / 群組代號
      b = 分點代號，英數混合時常需 UTF-16BE hex

    最小修正：
    - 優先使用「證券商基本資料.xls」用券商名稱推回的總公司代號。
      例：989F 元大-三民 -> a=9800。
    - 若沒有 Excel mapping，再保留原本候選嘗試。
    """
    code = str(broker_code).strip()
    cands = []

    def add(x):
        x = str(x).strip()
        if x and x not in cands:
            cands.append(x)

    mapped = MONEYDJ_BROKER_A_MAP.get(code, "")
    if mapped:
        add(mapped)

    # 原本邏輯保留為 fallback。
    add(code)

    if len(code) >= 4:
        # 1021 / 102A 類型常見 a=1020。
        add(code[:3] + "0")
        # 989F / 元大分點依附件範例常見 a=9800。
        add(code[:2] + "00")

    return cands


def _moneydj_b_code_candidates(broker_code: str) -> List[str]:
    """MoneyDJ b 參數：英數混合分點優先使用 UTF-16BE hex，且保留大小寫；純數字保留原碼優先。"""
    code = str(broker_code).strip()
    cands = []

    def add(x):
        x = str(x).strip()
        if x and x not in cands:
            cands.append(x)

    if code.isdigit():
        add(code)
        add(_moneydj_utf16be_hex(code))
    else:
        add(_moneydj_utf16be_hex(code))
        add(code)

    return cands


def _format_moneydj_date(yyyymmdd: str) -> str:
    yyyymmdd = str(yyyymmdd)
    return f"{int(yyyymmdd[:4])}-{int(yyyymmdd[4:6])}-{int(yyyymmdd[6:8])}"


def _decode_response_content(content: bytes) -> str:
    """Decode UTF-8 or Taiwan legacy encodings without dropping bytes.

    MoneyDJ pages can be Big5/CP950. A permissive UTF-8 decode would always
    succeed and silently remove Chinese characters before trying CP950.
    Reject undecodable responses so the caller can retry/fall back.
    """
    return _try_decodes(content)


def _moneydj_has_no_data(text: str) -> bool:
    if not text:
        return True
    markers = [
        "無此券商分點交易資料",
        "查無資料",
        "無資料",
        "access denied",
        "captcha",
        "too many requests",
    ]
    low = text.lower()
    return any(m.lower() in low for m in markers)


def _moneydj_clean_cell(x) -> str:
    """MoneyDJ 表格文字清理：保留股票名稱中的空白以外，去除常見雜訊。"""
    if x is None or pd.isna(x):
        return ""
    s = str(x)
    s = s.replace("\u3000", " ").replace("\xa0", " ").replace("\u202f", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if s.lower() in {"nan", "none", "null"}:
        return ""
    return s


def _moneydj_is_noise_name(s: str) -> bool:
    s = _moneydj_clean_cell(s)
    if not s:
        return True
    noise_terms = [
        "券商名稱", "股票名稱", "證券名稱", "買進金額", "賣出金額", "差額",
        "買超", "賣超", "排名", "排行", "合計", "無此券商分點交易資料", "查無資料", "無資料",
        "日", "張數", "金額", "日期", "上一頁", "下一頁",
    ]
    # Header/no-data labels are not stock names. Do not reject valid names
    # containing a common word (e.g. 日月光投控 or 元大日經225).
    return s in noise_terms


def _moneydj_group_to_record(cells: List[str], side_hint: Optional[str] = None) -> Optional[dict]:
    """
    將 MoneyDJ 一組 4 欄資料轉成 record：
      券商名稱/股票名稱, 買進金額, 賣出金額, 差額

    MoneyDJ 實際欄名雖叫「券商名稱」，但在 zgb0 分點頁列的是股票，例如 2330台積電。
    """
    if len(cells) < 4:
        return None

    name = _moneydj_clean_cell(cells[0])
    if _moneydj_is_noise_name(name):
        return None

    stock_code = extract_stock_code(name)
    if not _valid_equity_code(str(stock_code)):
        return None

    buy_amt = _normalize_text_number(cells[1])
    sell_amt = _normalize_text_number(cells[2])
    diff = _normalize_text_number(cells[3])

    # 必須至少有差額，且買進/賣出至少一個可解析。
    if pd.isna(diff) or (pd.isna(buy_amt) and pd.isna(sell_amt)):
        return None

    # MoneyDJ 賣超區有時差額已是負數；若沒有負號，依區塊提示修正方向。
    diff_val = float(diff)
    if diff_val >= 0 and side_hint == "sell":
        diff_val = -abs(diff_val)
    elif diff_val >= 0 and side_hint == "buy":
        diff_val = abs(diff_val)

    return {
        "股票": _format_stock_display_name(name, stock_code),
        "股票代碼": str(stock_code),
        "買進金額": buy_amt,
        "賣出金額": sell_amt,
        "差額": diff_val,
        "買賣超": diff_val,
        "買賣超_val": diff_val,
        "現價": pd.NA,
        "現價_val": pd.NA,
        "金額估算": abs(diff_val),
        "資料源": "moneydj",
    }


def parse_moneydj_broker_rank_table(html_text: str) -> pd.DataFrame:
    """
    解析 MoneyDJ 系列券商進出排行。

    v3 最小修正重點：
    - 不再假設 pd.read_html 一定能產生「股票」欄位，避免 KeyError: '股票'。
    - 同時支援 MoneyDJ 常見的：
        1) 單表：券商名稱 / 買進金額 / 賣出金額 / 差額
        2) 左右並排買超/賣超表：同一列有兩組 4 欄
        3) 第一列才是真正表頭、或欄位被 pandas 壓成 Unnamed/複合欄名
    - MoneyDJ 這頁雖然欄名常叫「券商名稱」，實際列值是股票，例如 2330台積電。
    """
    if not html_text or not isinstance(html_text, str):
        return pd.DataFrame()

    if _moneydj_has_no_data(html_text):
        return pd.DataFrame()

    try:
        dfs = pd.read_html(StringIO(html_text))
    except Exception:
        return pd.DataFrame()

    records = []

    for raw in dfs:
        if raw is None or raw.empty:
            continue

        df = raw.copy()

        # MultiIndex/重複欄名不要直接依欄位取值，統一改成 row matrix 掃描。
        matrix = []

        # 先把欄名也當一列掃，因為 MoneyDJ 有時資料被 pandas 放進欄名層。
        if isinstance(df.columns, pd.MultiIndex):
            header_cells = [" ".join(_moneydj_clean_cell(x) for x in tup if _moneydj_clean_cell(x)) for tup in df.columns]
        else:
            header_cells = [_moneydj_clean_cell(c) for c in df.columns]
        matrix.append(header_cells)

        for _, row in df.iterrows():
            matrix.append([_moneydj_clean_cell(x) for x in row.tolist()])

        side_hint = None

        for row in matrix:
            cells = [_moneydj_clean_cell(x) for x in row]
            # 保留非空 cell；MoneyDJ 表格空欄通常只是排版隔線。
            cells = [x for x in cells if x]
            if not cells:
                continue

            row_text = " ".join(cells)
            has_buy_title = "買超" in row_text
            has_sell_title = "賣超" in row_text

            if has_buy_title and not has_sell_title:
                side_hint = "buy"
            elif has_sell_title and not has_buy_title:
                side_hint = "sell"

            # 直接掃描每個可能的 4 欄資料組。
            # 例：['2330台積電','224,145','27,640','196,505']
            # 例：['2330台積電','224,145','27,640','196,505','6138茂達','1,886','153,276','-151,390']
            i = 0
            while i <= len(cells) - 4:
                group = cells[i:i + 4]
                rec = _moneydj_group_to_record(group, side_hint=side_hint)

                if rec is not None:
                    records.append(rec)
                    i += 4
                    continue

                # 有些表格前面多一欄序號，例如 ['1','2330台積電','224,145','27,640','196,505']。
                if i <= len(cells) - 5:
                    rec = _moneydj_group_to_record(cells[i + 1:i + 5], side_hint=side_hint)
                    if rec is not None:
                        records.append(rec)
                        i += 5
                        continue

                i += 1

    if not records:
        return pd.DataFrame()

    out = pd.DataFrame(records)
    out = out.dropna(subset=["股票代碼"])
    out = out[out["股票代碼"].apply(_valid_equity_code)].copy()

    # 同一股票若買超/賣超各出現一次，保留兩筆；完全重複才去掉。
    out = out.drop_duplicates(subset=["股票代碼", "買賣超_val"], keep="first")
    out = out[[
        "股票", "股票代碼", "買賣超", "現價", "買賣超_val", "現價_val", "金額估算", "資料源"
    ]]
    return out.reset_index(drop=True)

def fetch_moneydj_broker_rank_df(
    broker_code: str,
    yyyymmdd: str,
    max_retries: int = 2,
    sleep_sec: float = 1.0,
    debug_dir: Optional[Path] = None,
    use_cache: bool = True,
) -> pd.DataFrame:
    """非 HiStock 備援：用 MoneyDJ 系列頁面抓指定分點、指定日期的買賣超金額排行。"""
    broker_code = str(broker_code).strip()
    yyyymmdd = str(yyyymmdd)
    cache_path = MONEYDJ_BROKER_RANK_CACHE_DIR / f"moneydj_{yyyymmdd}_{broker_code}.csv"

    if use_cache and cache_path.exists():
        try:
            cached = pd.read_csv(cache_path, dtype={"股票代碼": str})
            if not cached.empty and all(c in cached.columns for c in ["股票", "股票代碼", "買賣超_val", "金額估算"]):
                print(f"[moneydj-cache] reuse {cache_path} ({len(cached)} rows)")
                return cached
        except Exception as e:
            print(f"[warn] failed to read MoneyDJ cache {cache_path}: {e}")

    date_s = _format_moneydj_date(yyyymmdd)
    a_cands = _moneydj_a_code_candidates(broker_code)
    b_cands = _moneydj_b_code_candidates(broker_code)

    last_err = None

    for base_url in MONEYDJ_BROKER_RANK_URLS:
        for a in a_cands:
            for b in b_cands:
                params = {
                    "a": a,
                    "b": b,
                    "c": "B",
                    "e": date_s,
                    "f": date_s,
                }

                for attempt in range(max_retries):
                    try:
                        r = requests.get(
                            base_url,
                            params=params,
                            timeout=12,
                            headers={
                                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                                              "(KHTML, like Gecko) Chrome Safari",
                                "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
                                "Referer": "https://www.moneydj.com/",
                            },
                        )
                        r.raise_for_status()
                        text = _decode_response_content(r.content)

                        if debug_dir is not None:
                            try:
                                day_dir = debug_dir / yyyymmdd
                                day_dir.mkdir(parents=True, exist_ok=True)
                                fn = f"moneydj_{broker_code}_{a}_{b}.html".replace("/", "_")
                                (day_dir / fn).write_text(text or "", encoding="utf-8")
                            except Exception:
                                pass

                        df = parse_moneydj_broker_rank_table(text)

                        if df is not None and not df.empty:
                            df["券商分點代號"] = broker_code
                            try:
                                df.to_csv(cache_path, index=False, encoding="utf-8-sig")
                                print(f"[moneydj-cache] saved {cache_path} ({len(df)} rows)")
                            except Exception as e:
                                print(f"[warn] failed to save MoneyDJ cache {cache_path}: {e}")

                            print(f"[moneydj] {broker_code} {yyyymmdd}: {len(df)} rows, url={r.url}")
                            return df

                    except Exception as e:
                        last_err = e

                    if attempt + 1 < max_retries:
                        time.sleep(float(sleep_sec) * (attempt + 1))

    if last_err:
        print(f"[warn] MoneyDJ fetch failed for {broker_code} {yyyymmdd}: {last_err}")
    else:
        print(f"[warn] MoneyDJ no usable rows for {broker_code} {yyyymmdd}")

    return pd.DataFrame()


def _normalize_histock_broker_df(df: pd.DataFrame) -> pd.DataFrame:
    """將 HiStock 表格整理成 backtest_one_day 可直接使用的欄位。"""
    if df is None or df.empty or "股票" not in df.columns:
        return pd.DataFrame()

    out = df.copy()

    for col in ["買賣超", "現價"]:
        if col in out.columns:
            out[col] = (
                out[col].astype(str)
                .str.replace(",", "", regex=False)
                .str.replace("\u202f", "", regex=False)
                .str.replace("\xa0", "", regex=False)
                .str.replace("%", "", regex=False)
                .str.strip()
            )

    out["買賣超_val"] = pd.to_numeric(out.get("買賣超", pd.Series(dtype=float)), errors="coerce")
    out["現價_val"] = pd.to_numeric(out.get("現價", pd.Series(dtype=float)), errors="coerce")
    out["金額估算"] = out["買賣超_val"] * out["現價_val"]

    if "__href_no" in out.columns:
        out["股票代碼"] = out["__href_no"].astype(str)
        mask_bad = ~out["股票代碼"].astype(str).str.fullmatch(r"\d{3,6}")

        if mask_bad.any():
            out.loc[mask_bad, "股票代碼"] = out.loc[mask_bad, "股票"].apply(extract_stock_code)
    else:
        out["股票代碼"] = out["股票"].apply(extract_stock_code)

    # ✅ 最小修正：避免 winner_rank 的股票欄位出現
    # <!-- GenLink2stk('AS2330','台積電'); //-->，統一轉成 台積電(2330)。
    out["股票"] = out.apply(
        lambda r: _format_stock_display_name(r.get("股票", ""), r.get("股票代碼", "")),
        axis=1,
    )

    out = out[out["股票代碼"].apply(_valid_equity_code)]
    out["資料源"] = "histock"
    return out.reset_index(drop=True)


def fetch_broker_rank_df(
    broker_code: str,
    yyyymmdd: str,
    cookies: dict,
    max_retries: int = 4,
    sleep_sec: float = 2.0,
    debug_dir: Optional[Path] = None,
    source_mode: Optional[str] = None,
) -> pd.DataFrame:
    """
    統一取得單一券商分點排行。
    最小改動策略：原本 HiStock 邏輯保留；多加 MoneyDJ fallback。
    """
    broker_code = str(broker_code).strip()
    mode = (source_mode or BROKER_DATA_SOURCE or "auto").strip().lower()

    if mode == "moneydj":
        order = ["moneydj"]
    elif mode == "histock":
        order = ["histock"]
    else:
        # ✅ auto：先 MoneyDJ；若抓不到或解析不到表格，再 fallback HiStock。
        order = ["moneydj", "histock"]

    for src in order:
        if src == "histock":
            url = f"https://histock.tw/stock/brokerprofit.aspx?bno={broker_code}&from={yyyymmdd}&to={yyyymmdd}"
            html = fetch_with_retries(url, cookies, max_retries=max_retries, sleep_sec=sleep_sec)

            if debug_dir is not None:
                day_dir = debug_dir / yyyymmdd
                try:
                    day_dir.mkdir(parents=True, exist_ok=True)
                    (day_dir / f"{broker_code}.html").write_text(html or "", encoding="utf-8")
                except Exception:
                    pass

            if html:
                df = _normalize_histock_broker_df(parse_histock_table(html))
                if df is not None and not df.empty:
                    return df

            if mode == "auto":
                print(f"[warn] HiStock also empty/failed for {broker_code} {yyyymmdd}")

        elif src == "moneydj":
            df = fetch_moneydj_broker_rank_df(
                broker_code=broker_code,
                yyyymmdd=yyyymmdd,
                max_retries=max(1, min(int(max_retries), 2)),
                sleep_sec=sleep_sec,
                debug_dir=debug_dir,
                use_cache=True,
            )
            if df is not None and not df.empty:
                return df

            if mode == "auto":
                print(f"[fallback] MoneyDJ empty/failed for {broker_code} {yyyymmdd}; try HiStock")

    return pd.DataFrame()

def _broker_min_amount(broker_code: str, base_min: float) -> float:
    bc = str(broker_code).strip()
    return 100000.0 if (bc == "9268" or bc.endswith("0")) else float(base_min)


# ============================================================
# Colab 斷線續跑 checkpoint
# ============================================================
_BACKTEST_RESULT_COLUMNS = [
    "date", "方向", "券商分點代號", "股票", "股票代碼", "買賣超", "現價", "金額估算",
    "今日收盤價", "隔日高", "隔日低",
    "命中_買_隔日高>=今收*1.02", "命中_賣_隔日低<=今收*0.98"
]


def _checkpoint_signature(
    yyyymmdd: str,
    broker_codes: List[str],
    min_amount: float,
    source_mode: str,
) -> str:
    """參數不同時不誤用舊 checkpoint。"""
    payload = {
        "date": str(yyyymmdd),
        "broker_codes": [str(x).strip() for x in broker_codes],
        "min_amount": float(min_amount),
        "source_mode": str(source_mode or "auto").strip().lower(),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _checkpoint_path(checkpoint_dir: Optional[Path], yyyymmdd: str) -> Optional[Path]:
    if checkpoint_dir is None:
        return None
    return Path(checkpoint_dir) / f"backtest_{yyyymmdd}.checkpoint.zip"


def _load_day_checkpoint(
    checkpoint_dir: Optional[Path],
    yyyymmdd: str,
    signature: str,
):
    path = _checkpoint_path(checkpoint_dir, yyyymmdd)

    if path is None or not path.exists():
        return set(), pd.DataFrame(columns=_BACKTEST_RESULT_COLUMNS)

    try:
        with zipfile.ZipFile(path, "r") as zf:
            state = json.loads(zf.read("state.json").decode("utf-8"))

            if state.get("signature") != signature:
                print(f"[checkpoint] {yyyymmdd} 參數已改變，忽略舊 checkpoint")
                return set(), pd.DataFrame(columns=_BACKTEST_RESULT_COLUMNS)

            processed = set(
                str(x).strip()
                for x in state.get("processed_brokers", [])
                if str(x).strip()
            )

            csv_bytes = zf.read("partial.csv")
            partial = pd.read_csv(
                io.BytesIO(csv_bytes),
                dtype={"券商分點代號": str, "股票代碼": str},
            )

        for c in _BACKTEST_RESULT_COLUMNS:
            if c not in partial.columns:
                partial[c] = pd.NA

        partial = partial[_BACKTEST_RESULT_COLUMNS].copy()

        print(
            f"[checkpoint-reuse] {yyyymmdd}: "
            f"已完成 {len(processed)} 個券商，累積 {len(partial)} 筆交易，從中斷處續跑"
        )
        return processed, partial

    except Exception as e:
        print(f"[warn] checkpoint 讀取失敗 {path}: {e}; 本日從頭跑")
        return set(), pd.DataFrame(columns=_BACKTEST_RESULT_COLUMNS)


def _save_day_checkpoint(
    checkpoint_dir: Optional[Path],
    yyyymmdd: str,
    signature: str,
    processed_brokers,
    partial_df: pd.DataFrame,
) -> None:
    path = _checkpoint_path(checkpoint_dir, yyyymmdd)

    if path is None:
        return

    try:
        path.parent.mkdir(parents=True, exist_ok=True)

        processed = sorted(
            set(str(x).strip() for x in processed_brokers if str(x).strip())
        )
        state = {
            "version": 1,
            "date": str(yyyymmdd),
            "signature": signature,
            "processed_brokers": processed,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
        }

        tmp = path.with_suffix(path.suffix + ".tmp")
        csv_text = partial_df.to_csv(index=False)

        with zipfile.ZipFile(
            tmp,
            "w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
        ) as zf:
            zf.writestr(
                "state.json",
                json.dumps(state, ensure_ascii=False, indent=2),
            )
            zf.writestr("partial.csv", csv_text)

        os.replace(tmp, path)

        print(
            f"[checkpoint-save] {yyyymmdd}: "
            f"{len(processed)} brokers / {len(partial_df)} rows -> {path}"
        )

    except Exception as e:
        # Drive 暫時掛掉時不要把整個回測直接終止；後面仍可繼續執行。
        print(f"[warn] checkpoint 寫入失敗（本輪仍繼續）: {e}")


def _remove_day_checkpoint(checkpoint_dir: Optional[Path], yyyymmdd: str) -> None:
    path = _checkpoint_path(checkpoint_dir, yyyymmdd)
    if path is None:
        return

    try:
        if path.exists():
            path.unlink()
            print(f"[checkpoint-done] removed {path}")
    except Exception as e:
        print(f"[warn] checkpoint cleanup failed: {e}")


def backtest_one_day(
    yyyymmdd: str,
    broker_codes: List[str],
    cookies: dict,
    stocks_dir: Path,
    min_amount: float = 10_000_000,
    max_retries: int = 4,
    sleep_sec: float = 2.0,
    debug_dir: Optional[Path] = None,
    checkpoint_dir: Optional[Path] = None,
    force_refresh: bool = False,
    checkpoint_every: int = CHECKPOINT_EVERY_BROKERS,
) -> pd.DataFrame:

    today_df = load_stocks_csv(stocks_dir, yyyymmdd)

    if today_df is None or today_df.empty:
        return pd.DataFrame(columns=_BACKTEST_RESULT_COLUMNS)

    next_day, next_df = find_next_trading_stocks(stocks_dir, yyyymmdd, max_ahead=14)

    if next_day:
        print(f"[next-price] {yyyymmdd} next trading price date = {next_day}")
    else:
        print(f"[warn] next trading price not found within 14 days after {yyyymmdd}")

    signature = _checkpoint_signature(
        yyyymmdd=yyyymmdd,
        broker_codes=broker_codes,
        min_amount=min_amount,
        source_mode=BROKER_DATA_SOURCE,
    )

    if force_refresh:
        _remove_day_checkpoint(checkpoint_dir, yyyymmdd)
        processed_brokers = set()
        partial_df = pd.DataFrame(columns=_BACKTEST_RESULT_COLUMNS)
    else:
        processed_brokers, partial_df = _load_day_checkpoint(
            checkpoint_dir=checkpoint_dir,
            yyyymmdd=yyyymmdd,
            signature=signature,
        )

    records = []
    if partial_df is not None and not partial_df.empty:
        records.append(partial_df.copy())

    checkpoint_every = max(1, int(checkpoint_every or CHECKPOINT_EVERY_BROKERS))
    newly_processed_since_checkpoint = 0

    for idx, code in enumerate(broker_codes, start=1):
        code = str(code).strip()

        if code in processed_brokers:
            continue

        df = fetch_broker_rank_df(
            broker_code=code,
            yyyymmdd=yyyymmdd,
            cookies=cookies,
            max_retries=max_retries,
            sleep_sec=sleep_sec,
            debug_dir=debug_dir,
            source_mode=BROKER_DATA_SOURCE,
        )

        broker_records = []

        if df is None or df.empty or "股票" not in df.columns:
            print(f"[warn] {code} {yyyymmdd} no valid broker table from {BROKER_DATA_SOURCE}, skip")
        else:
            df = df[df["股票代碼"].apply(_valid_equity_code)].copy()

            if not df.empty:
                thr = _broker_min_amount(code, min_amount)

                buy_df = df[(df["買賣超_val"] > 0) & (df["金額估算"].abs() >= float(thr))].copy()

                if not buy_df.empty:
                    buy_df["date"] = yyyymmdd
                    buy_df["券商分點代號"] = str(code)
                    buy_df["方向"] = "買超"
                    buy_df = _merge_prices(buy_df, today_df, next_df)
                    buy_df["命中_買_隔日高>=今收*1.02"] = buy_df["隔日高"] >= buy_df["今日收盤價"] * 1.02
                    buy_df["命中_賣_隔日低<=今收*0.98"] = pd.NA

                    buy_df = buy_df[_BACKTEST_RESULT_COLUMNS]
                    broker_records.append(buy_df)

                sell_df = df[(df["買賣超_val"] < 0) & (df["金額估算"].abs() >= float(thr))].copy()

                if not sell_df.empty:
                    sell_df["date"] = yyyymmdd
                    sell_df["券商分點代號"] = str(code)
                    sell_df["方向"] = "賣超"
                    sell_df = _merge_prices(sell_df, today_df, next_df)
                    sell_df["命中_賣_隔日低<=今收*0.98"] = sell_df["隔日低"] <= sell_df["今日收盤價"] * 0.98
                    sell_df["命中_買_隔日高>=今收*1.02"] = pd.NA

                    sell_df = sell_df[_BACKTEST_RESULT_COLUMNS]
                    broker_records.append(sell_df)

        if broker_records:
            records.extend(broker_records)

        # 券商不論有沒有符合 Min Amount，都算本日已處理完成。
        processed_brokers.add(code)
        newly_processed_since_checkpoint += 1

        # 每 N 個券商存一次「單一 checkpoint」到 Drive。
        if newly_processed_since_checkpoint >= checkpoint_every:
            current = (
                pd.concat(records, ignore_index=True)
                if records else pd.DataFrame(columns=_BACKTEST_RESULT_COLUMNS)
            )
            _save_day_checkpoint(
                checkpoint_dir=checkpoint_dir,
                yyyymmdd=yyyymmdd,
                signature=signature,
                processed_brokers=processed_brokers,
                partial_df=current,
            )
            newly_processed_since_checkpoint = 0

    result = (
        pd.concat(records, ignore_index=True)
        if records else pd.DataFrame(columns=_BACKTEST_RESULT_COLUMNS)
    )

    # 所有券商跑完也再存一次；若剛好在「回傳後、daily CSV 寫入前」斷線，
    # 下次也能立刻從 100% checkpoint 恢復，不必重抓。
    _save_day_checkpoint(
        checkpoint_dir=checkpoint_dir,
        yyyymmdd=yyyymmdd,
        signature=signature,
        processed_brokers=processed_brokers,
        partial_df=result,
    )

    return result

def daterange(start: str, end: str):
    d0 = datetime.strptime(start, "%Y%m%d")
    d1 = datetime.strptime(end, "%Y%m%d")

    d = d0

    while d <= d1:
        yield d.strftime("%Y%m%d")
        d += timedelta(days=1)



def _roc_slash_to_yyyymmdd(x: str) -> Optional[str]:
    """
    將 TWSE 指數月資料日期轉成 YYYYMMDD。
    例如：115/06/01 -> 20260601
    """
    if x is None or pd.isna(x):
        return None

    s = str(x).strip()
    m = re.search(r"(\d{2,3})/(\d{1,2})/(\d{1,2})", s)

    if not m:
        return None

    year = int(m.group(1)) + 1911
    month = int(m.group(2))
    day = int(m.group(3))

    return f"{year:04d}{month:02d}{day:02d}"


def _month_iter(start_yyyymmdd: str, end_yyyymmdd: str):
    """列出起訖日期涵蓋到的月份，回傳每月 1 號 YYYYMMDD。"""
    d0 = datetime.strptime(start_yyyymmdd, "%Y%m%d").replace(day=1)
    d1 = datetime.strptime(end_yyyymmdd, "%Y%m%d").replace(day=1)

    cur = d0

    while cur <= d1:
        yield cur.strftime("%Y%m%d")

        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)


def fetch_taiex_month_df(month_yyyymmdd: str, use_cache: bool = True) -> pd.DataFrame:
    """
    下載單月『發行量加權股價指數歷史資料』。
    回傳欄位：date, 加權指數收盤價
    """
    ym = str(month_yyyymmdd)[:6]
    cache_path = TAIEX_INDEX_CACHE_DIR / f"taiex_{ym}.csv"

    if use_cache and cache_path.exists():
        try:
            df = pd.read_csv(cache_path, dtype={"date": str})

            if not df.empty and "date" in df.columns and "加權指數收盤價" in df.columns:
                df["加權指數收盤價"] = pd.to_numeric(df["加權指數收盤價"], errors="coerce")
                print(f"[taiex-cache] reuse {cache_path} ({len(df)} rows)")
                return df[["date", "加權指數收盤價"]].copy()
        except Exception as e:
            print(f"[warn] failed to read TAIEX cache {cache_path}: {e}")

    url = TAIEX_MONTH_URL_TPL.format(month_yyyymmdd)
    r = requests.get(
        url,
        timeout=30,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome Safari",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
        },
    )
    r.raise_for_status()
    js = r.json()

    data = js.get("data") or []
    fields = js.get("fields") or []

    # 部分 TWSE JSON 可能包在 tables 內，保留相容處理。
    if not data and js.get("tables"):
        for tb in js.get("tables", []):
            tb_fields = tb.get("fields") or []
            tb_data = tb.get("data") or []

            if any("收盤" in str(c) for c in tb_fields) and tb_data:
                fields = tb_fields
                data = tb_data
                break

    if not data:
        return pd.DataFrame(columns=["date", "加權指數收盤價"])

    df = pd.DataFrame(data, columns=fields if fields and len(fields) == len(data[0]) else None)

    date_col = _pick_col(df, ["日期"])
    close_col = _pick_col(df, ["收盤指數", "收盤", "收盤價"])

    if date_col is None or close_col is None:
        return pd.DataFrame(columns=["date", "加權指數收盤價"])

    out = df[[date_col, close_col]].copy()
    out.columns = ["date", "加權指數收盤價"]
    out["date"] = out["date"].apply(_roc_slash_to_yyyymmdd)
    out["加權指數收盤價"] = out["加權指數收盤價"].map(normalize_number)
    out = out.dropna(subset=["date", "加權指數收盤價"])
    out["date"] = out["date"].astype(str)

    try:
        out.to_csv(cache_path, index=False, encoding="utf-8-sig")
        print(f"[taiex-cache] saved {cache_path} ({len(out)} rows)")
    except Exception as e:
        print(f"[warn] failed to save TAIEX cache {cache_path}: {e}")

    return out[["date", "加權指數收盤價"]].copy()


def fetch_taiex_history(start_yyyymmdd: str, end_yyyymmdd: str, use_cache: bool = True) -> pd.DataFrame:
    """
    下載起訖日期內的加權指數收盤價。
    """
    parts = []

    for month_yyyymmdd in _month_iter(start_yyyymmdd, end_yyyymmdd):
        try:
            df = fetch_taiex_month_df(month_yyyymmdd, use_cache=use_cache)

            if df is not None and not df.empty:
                parts.append(df)
        except Exception as e:
            print(f"[warn] TAIEX fetch failed for {month_yyyymmdd}: {e}")

    if not parts:
        return pd.DataFrame(columns=["date", "加權指數收盤價"])

    out = pd.concat(parts, ignore_index=True)
    out = out.drop_duplicates(subset=["date"], keep="last")
    out = out[(out["date"] >= str(start_yyyymmdd)) & (out["date"] <= str(end_yyyymmdd))]
    out = out.sort_values("date").reset_index(drop=True)

    return out[["date", "加權指數收盤價"]].copy()



