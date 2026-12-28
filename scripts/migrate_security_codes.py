"""One-time migration of numeric-truncated codes in the active archive.

No broker requests. Preserve immutable source backups, amounts and counts.
Only the latest five trading sessions request official quotes. Earlier
ambiguous quote joins are invalidated rather than inventing prices.
"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import io
import re
from pathlib import Path
import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import PatternFill
from history import (DATA, DAILY_RE, RANK_RE, BUY, SELL, read_json, read_trades,
                     csv_bytes, zip_read, zip_write, month_path, fill_missing,
                     repair_hits, build_index, write_json, now_tw)
from security_codes import normalize_code, recover_legacy, PAREN_LABEL

MARKER = "security_code_migration_v1.json"
OHLC = ["今日收盤價", "隔日高", "隔日低"]


def official_catalog(source):
    """Official listed/OTC security master; keep working if temporarily blocked."""
    catalog = {}
    errors = []
    for mode in (2, 4):
        try:
            response = source.requests.get(
                "https://isin.twse.com.tw/isin/C_public.jsp",
                params={"strMode": mode}, timeout=20,
                headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW"})
            response.raise_for_status()
            text = source._decode_response_content(response.content)
            for table in pd.read_html(io.StringIO(text), converters={0: str}):
                for val in table.iloc[:, 0].dropna():
                    m = re.match(r"^\s*([0-9]{4,6}[A-Z]?)\s+(.+)$", str(val))
                    if m:
                        code = normalize_code(m.group(1))
                        if code:
                            catalog[code] = m.group(2).strip()
            print(f"[stock-master] mode={mode} accumulated symbols={len(catalog)}", flush=True)
        except Exception as exc:
            errors.append(f"ISIN {mode}: {str(exc)[:160]}")
            print(f"[stock-master] {errors[-1]}", flush=True)
    return catalog, errors


def numeric_prefix(code):
    return code[:-1] if code and code[-1].isalpha() else code


def mapping_for(df, catalog):
    return {(c, n): recover_legacy(c, n, catalog)
            for c, n in df[["股票代碼", "股票"]].drop_duplicates().itertuples(index=False, name=None)}


def migrate_trades(df, catalog, today=None, following=None):
    mappings = mapping_for(df, catalog)
    replacement = [mappings[c, name] for c, name in df[["股票代碼", "股票"]].itertuples(index=False, name=None)]
    mask = pd.Series([c != new[0] or name != new[1]
                      for (c, name), new in zip(df[["股票代碼", "股票"]].itertuples(index=False, name=None), replacement)],
                     index=df.index)
    if not mask.any():
        return df, Counter(), 0, 0
    out = df.copy()
    codes = [x[0] for x in replacement]
    labels = [x[1] for x in replacement]
    out["股票代碼"], out["股票"] = codes, labels
    changed = out.loc[mask].copy()
    old_prices_present = int(df.loc[mask, OHLC].ne("").any(axis=1).sum())
    # The old official price parser excluded suffixed securities. Never
    # transfer a close/high/low obtained using the truncated stock code.
    changed.loc[:, OHLC + [BUY, SELL]] = ""
    fixed = fill_missing(changed, today, following)
    out.loc[mask, OHLC + [BUY, SELL]] = fixed[OHLC + [BUY, SELL]]
    assert len(out) == len(df)
    untouched = [c for c in df if c not in {"股票代碼", "股票", *OHLC, BUY, SELL}]
    assert out[untouched].equals(df[untouched]), "Trade amount or identity fields changed"
    assert out.loc[~mask].equals(df.loc[~mask]), "Unrelated trade rows changed"
    return out, Counter(out.loc[mask, "股票代碼"]), old_prices_present, int(fixed["今日收盤價"].ne("").sum())


def as_positive(value):
    try:
        n = float(str(value).replace(",", ""))
        return n if 0 < n < float("inf") else None
    except (ValueError, TypeError):
        return None


def migrate_rank(raw, catalog, peers, prices):
    """Edit code/name cells; repair exact turnover or clear unsafe collisions.
    Keep original ranking, broker selection, amounts and count. Historical
    turnover for a unique, official-master-confirmed prefix is retained as
    original (not newly verified)."""
    turnover = {}
    if prices is not None and "成交金額" in prices:
        turnover = dict(zip(prices["股票代碼"], prices["成交金額"]))
    counts = Counter()
    workbook = load_workbook(io.BytesIO(raw))
    try:
        for ws in workbook.worksheets:
            if ws.title not in ("買超", "賣超"):
                continue
            col = {str(cell.value): cell.column for cell in ws[1]}
            if not {"股票代碼", "股票", "成交金額", "高勝率分點占比", "累積金額估算(千)"}.issubset(col):
                continue
            for row in range(2, ws.max_row + 1):
                code_cell = ws.cell(row, col["股票代碼"])
                name_cell = ws.cell(row, col["股票"])
                if code_cell.value is None or name_cell.value is None:
                    continue
                original = str(code_cell.value).strip()
                code, label = recover_legacy(original, str(name_cell.value), catalog)
                if code == original:
                    continue
                counts["rank_rows"] += 1
                code_cell.value, name_cell.value = code, label
                amt_cell = ws.cell(row, col["成交金額"])
                ratio_cell = ws.cell(row, col["高勝率分點占比"])
                exact = as_positive(turnover.get(code))
                collision = len(peers.get(numeric_prefix(code), {code})) > 1
                if exact is not None:
                    amt_cell.value = int(exact) if exact.is_integer() else exact
                    amount = as_positive(ws.cell(row, col["累積金額估算(千)"]).value)
                    ratio_cell.value = f"{amount*1000/exact*100:.2f}%" if amount is not None else None
                    counts["rank_turnover_verified"] += 1
                elif collision or code not in catalog:
                    if amt_cell.value is not None or ratio_cell.value is not None:
                        counts["rank_turnover_invalidated"] += 1
                    amt_cell.value = ratio_cell.value = None
                elif amt_cell.value is not None:
                    counts["rank_turnover_retained_unverified"] += 1
                # Historic volume-spike highlighting may also have been based
                # on another security with the same numeric prefix.
                if collision:
                    for cell in ws[row]:
                        color = getattr(cell.fill.fgColor, "rgb", None)
                        if isinstance(color, str) and color[-6:].upper() == "FFF2CC":
                            cell.fill = PatternFill()
        if not counts["rank_rows"]:
            return raw, counts
        buf = io.BytesIO()
        workbook.save(buf)
        return buf.getvalue(), counts
    finally:
        workbook.close()


def collect_peers(months, catalog, archive_loader):
    """Scan all active CSV labels, not only currently listed securities.
    Detect old prefix collisions even for non-current/delisted classes."""
    peers = defaultdict(set)
    unresolved = Counter()
    for c in catalog:
        peers[numeric_prefix(c)].add(c)
    for mo in months:
        archive = archive_loader(mo)
        for name, raw in archive.items():
            if not DAILY_RE.fullmatch(name):
                continue
            df = read_trades(raw)
            for (c, n), (new, _) in mapping_for(df, catalog).items():
                normalized = normalize_code(new)
                if normalized:
                    peers[numeric_prefix(normalized)].add(normalized)
                # Candidates for manual review: unparsed single initial before
                # Chinese text on an ETF/ETN or preferred share.
                m = PAREN_LABEL.fullmatch(n)
                if c == new and c.isdigit() and m and re.match(r"^[A-Z][\u3400-\u9fff]", m.group(1)):
                    if (len(c) == 5 and c.startswith(("00", "02"))) or (len(c) == 4 and "特" in n):
                        unresolved[f"{c} {n}"] += 1
    return peers, unresolved


def migrate_archive(archive, catalog, peers, recent_prices, next_session):
    counts = Counter()
    symbols = Counter()
    modified = False
    for name, raw in list(archive.items()):
        m = DAILY_RE.fullmatch(name)
        if m:
            day = m.group(1)
            df = read_trades(raw)
            out, updates, invalidated, verified = migrate_trades(
                df, catalog, recent_prices.get(day),
                recent_prices.get(next_session.get(day)))
            if updates:
                archive[name] = csv_bytes(out)
                counts["trade_rows"] += sum(updates.values())
                counts["trade_dates"] += 1
                counts["old_ohlc_rows_invalidated"] += invalidated
                counts["recent_close_verified"] += verified
                symbols.update(updates)
                modified = True
        m = RANK_RE.fullmatch(name)
        if m:
            day = m.group(1)
            fixed, rank_counts = migrate_rank(raw, catalog, peers, recent_prices.get(day))
            if rank_counts["rank_rows"]:
                archive[name] = fixed
                counts.update(rank_counts)
                counts["rank_dates"] += 1
                modified = True
    return modified, counts, symbols


def run():
    marker = DATA / MARKER
    if marker.exists():
        print("[stock-code migration] already complete", flush=True)
        return
    import broker_source as source
    from update import PriceStore
    idx = read_json(DATA/"index.json")
    assert idx and idx.get("months")
    months = idx["months"]
    catalog, errors = official_catalog(source)
    store = PriceStore(source)
    sessions = sorted(set(d for ds in idx.get("calendar", {}).get("months", {}).values()
                          for d in ds if d <= idx["latest_trade"]))
    if not sessions:
        sessions = sorted(d for d, val in idx["days"].items() if val.get("rows", 0) > 0)
    recent = sessions[-5:]
    next_session = dict(zip(recent, recent[1:]))
    prices = {}
    for day in recent:
        px = store.get(day)
        prices[day] = px
        if px is not None and "股票名稱" in px:
            catalog.update({c: str(n) for c, n in zip(px["股票代碼"], px["股票名稱"]) if str(n).strip()})
    print(f"[stock-code migration] master={len(catalog)}; recent quote dates={recent}", flush=True)
    loader = lambda mo: zip_read(month_path(mo))
    peers, unresolved = collect_peers(months, catalog, loader)
    changed = set()
    totals = Counter()
    symbols = Counter()
    for mo in months:
        archive = loader(mo)
        modified, counts, per_symbol = migrate_archive(archive, catalog, peers, prices, next_session)
        if modified:
            zip_write(month_path(mo), archive)
            changed.add(mo)
        totals.update(counts)
        symbols.update(per_symbol)
        print(f"[stock-code migration] {mo}: {dict(counts)}", flush=True)
    build_index(changed)
    summary = {"version": 1, "completed": now_tw(), "months": sorted(changed),
               **dict(totals), "symbols": dict(sorted(symbols.items())),
               "recent_quote_dates": recent, "quote_errors": store.errors,
               "master_errors": errors, "master_symbols": len(catalog),
               "unresolved_candidates": dict(unresolved.most_common(100)),
               "unresolved_distinct": len(unresolved),
               "policy": "Historical symbols corrected once; only latest five sessions fetch prices; ambiguous legacy turnover cleared, unique master-confirmed original turnover retained without new verification."}
    write_json(marker, summary)
    print("[stock-code migration] " + str(summary), flush=True)


if __name__ == "__main__":
    run()
