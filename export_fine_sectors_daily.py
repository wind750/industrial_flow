#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
export_fine_sectors_daily.py

每日盤後（接在 compute_stocks.py 之後）用當日更新的 data/stock_prices.csv
（未還原、滾動 300 交易日）＋ data/dividend_events.csv 除權息事件，算出
179 個細產業日線等權重指數（除息已還原）與各細產業「相對強度最強個股」
排行，供跨專案介面 exports\\ 給「艾略特波浪架構」的每日 19:00 Discord
卡片消費。

=== 為什麼要自己算，而不是直接讀 research/fine_sectors/fine_sector_indices.csv ===

research/fine_sectors/build_fine_sectors.py 的資料源是
research/data_longhist/stocks_shards/（2016 起、已還原、每日一次性批次
建置，不隨每日行情更新），跑一次要重讀上千個 parquet，不適合排進每日
16:45 排程。本腳本改吃「每日已經在更新」的 data/stock_prices.csv（滾動
300 交易日、未還原），現場用 price_adjust.adjust_prices() 做除息還原
（後復權），才拿去算等權重指數與個股 RS-Ratio——除息旺季（7-9月）不這樣
做，除息造成的價格跳空會被誤判成「族群轉弱」。

指數建構公式完全比照 research/fine_sectors/build_fine_sectors.py：
本檔直接 import 該模組的 load_mapping() / compute_equal_weight_index()
等函式重用，不重寫公式（差別只在「餵進去的價格矩陣」來源：本檔用
stock_prices.csv 現場還原的 close_adj，build_fine_sectors.py 用
shards 裡既有的 close_adj）。

個股排行的 RS-Ratio／RS-Momentum 計算完全比照 compute_stocks.py：直接
import compute_rrg.compute_rs_ratio_momentum()（trailing WMA 平滑、
無前視），對每個細產業算「個股 close_adj / 該細產業指數 close」的相對
強度，60 日窗，流動性門檻 20 日均成交金額 >= LIQUIDITY_FLOOR_AMOUNT。

輸出（登錄於 D:\\Gemini Antigravity\\INTERFACE_REGISTRY.md，本機私有、
禁止進版控——見 exports/.gitignore 與 exports/README.md）：
  - exports/fine_sector_indices_daily.csv   (date,name,close；179 細產業 + 全市場等權指數)
  - exports/fine_sector_stock_picks.json    (各細產業個股 RS-Ratio 排行，最多 5 檔)
  - exports/README.md

用法：
  python export_fine_sectors_daily.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR / "data"
EXPORTS_DIR = SCRIPT_DIR / "exports"
FINE_SECTORS_DIR = SCRIPT_DIR / "research" / "fine_sectors"

STOCK_PRICES_CSV = DATA_DIR / "stock_prices.csv"
DIVIDEND_EVENTS_CSV = DATA_DIR / "dividend_events.csv"

OUT_INDICES_CSV = EXPORTS_DIR / "fine_sector_indices_daily.csv"
OUT_PICKS_JSON = EXPORTS_DIR / "fine_sector_stock_picks.json"
OUT_README = EXPORTS_DIR / "README.md"

RS_WINDOW = 60
LIQUIDITY_FLOOR_AMOUNT = 30_000_000  # 20 日均成交金額（元），比照 compute_stocks.py
TOP_N = 5

# --- 重用 research/fine_sectors/build_fine_sectors.py 的公式（不重寫）---
sys.path.insert(0, str(FINE_SECTORS_DIR))
import build_fine_sectors as bfs  # noqa: E402  load_mapping() / compute_equal_weight_index() / 常數

# --- 重用 compute_rrg.py 的 RS-Ratio/RS-Momentum 公式（不重寫）---
sys.path.insert(0, str(SCRIPT_DIR))
from compute_rrg import clean_float, compute_rs_ratio_momentum  # noqa: E402

# --- 除息還原（唯讀重用，不重寫）---
from price_adjust import adjust_prices  # noqa: E402


def log(msg: str) -> None:
    print(msg, flush=True)


def load_stock_prices() -> pd.DataFrame:
    df = pd.read_csv(STOCK_PRICES_CSV, encoding="utf-8", dtype={"code": str})
    return df


def load_dividend_events() -> pd.DataFrame:
    if not DIVIDEND_EVENTS_CSV.exists():
        log(f"警告: 找不到 {DIVIDEND_EVENTS_CSV}，將視為無除權息事件（close_adj = close）")
        return pd.DataFrame(columns=["date", "market", "code", "factor"])
    return pd.read_csv(DIVIDEND_EVENTS_CSV, encoding="utf-8", dtype={"code": str})


def main() -> int:
    if not STOCK_PRICES_CSV.exists():
        log(f"錯誤: 找不到 {STOCK_PRICES_CSV}")
        return 1

    log(f"[1/7] 讀 {STOCK_PRICES_CSV.name} ...")
    price_raw = load_stock_prices()
    log(f"      {len(price_raw)} 列, {price_raw['code'].nunique()} 檔個股, "
        f"日期範圍 {price_raw['date'].min()} ~ {price_raw['date'].max()}")

    log(f"[2/7] 讀 {DIVIDEND_EVENTS_CSV.name} 並做除息還原 (price_adjust.adjust_prices) ...")
    events = load_dividend_events()
    adjusted = adjust_prices(price_raw, events)
    log(f"      還原完成，{events['code'].nunique() if not events.empty else 0} 檔個股有除權息事件")

    # 寬表：close_adj 價格矩陣 + amount 矩陣
    price_matrix = adjusted.pivot_table(index="date", columns="code", values="close_adj", aggfunc="last")
    price_matrix.index = pd.to_datetime(price_matrix.index)
    price_matrix = price_matrix.sort_index()
    price_matrix = price_matrix.replace(0.0, np.nan)

    amount_matrix = adjusted.pivot_table(index="date", columns="code", values="amount", aggfunc="last")
    amount_matrix.index = pd.to_datetime(amount_matrix.index)
    amount_matrix = amount_matrix.sort_index()

    name_by_code = adjusted.drop_duplicates("code", keep="last").set_index("code")["name"].to_dict()

    log(f"[3/7] 讀對照表 {bfs.MAPPING_CSV.name} 並套用門檻 MIN_CONSTITUENTS={bfs.MIN_CONSTITUENTS} ...")
    mapping_long = bfs.load_mapping()
    mapping_long = mapping_long[mapping_long["code"].isin(price_matrix.columns)].copy()
    label_counts = mapping_long.groupby("label")["code"].nunique().sort_values(ascending=False)
    selected_labels = label_counts[label_counts >= bfs.MIN_CONSTITUENTS].index.tolist()
    log(f"      候選標籤 {len(label_counts)} 個, 入選細產業 {len(selected_labels)} 個 "
        f"(價格庫覆蓋 {mapping_long['code'].nunique()} / 1941 檔對照表個股)")

    label_to_codes: dict[str, list[str]] = {
        label: sorted(mapping_long.loc[mapping_long["label"] == label, "code"].unique().tolist())
        for label in selected_labels
    }

    log("[4/7] 計算各細產業等權重指數（compute_equal_weight_index，重用 build_fine_sectors.py）...")
    index_rows = []
    sector_index_series: dict[str, pd.Series] = {}
    for label, codes in label_to_codes.items():
        idx_series, _ = bfs.compute_equal_weight_index(price_matrix, codes, bfs.MIN_DAILY_VALID)
        sector_index_series[label] = idx_series
        s = idx_series.dropna()
        index_rows.append(pd.DataFrame({
            "date": s.index.strftime("%Y-%m-%d"),
            "name": label,
            "close": s.values,
        }))

    all_codes = list(price_matrix.columns)
    full_idx, _ = bfs.compute_equal_weight_index(price_matrix, all_codes, bfs.MIN_DAILY_VALID)
    sector_index_series[bfs.FULL_MARKET_NAME] = full_idx
    s = full_idx.dropna()
    index_rows.append(pd.DataFrame({
        "date": s.index.strftime("%Y-%m-%d"),
        "name": bfs.FULL_MARKET_NAME,
        "close": s.values,
    }))
    log(f"      {bfs.FULL_MARKET_NAME}: {len(s)} 個有效交易日, 成分股數上限={len(all_codes)}")

    final = pd.concat(index_rows, ignore_index=True)
    final["date"] = pd.to_datetime(final["date"]).dt.strftime("%Y-%m-%d")
    final = final.sort_values(["date", "name"]).reset_index(drop=True)

    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    final.to_csv(OUT_INDICES_CSV, index=False, encoding="utf-8")
    log(f"[5/7] 寫出 {OUT_INDICES_CSV}: {len(final)} 列, {final['name'].nunique()} 個序列, "
        f"日期範圍 {final['date'].min()} ~ {final['date'].max()}")

    log(f"[6/7] 計算各細產業個股 {RS_WINDOW} 日 RS-Ratio 排行（compute_rs_ratio_momentum，重用 compute_rrg.py）...")
    as_of = price_matrix.index.max().strftime("%Y-%m-%d")
    sectors_out: dict[str, list[dict]] = {}
    total_candidates = 0

    for label, codes in label_to_codes.items():
        sector_series = sector_index_series[label]
        sector_valid_index = sector_series.dropna().index
        candidates = []
        for code in codes:
            if code not in price_matrix.columns:
                continue
            stock_close = price_matrix[code]
            common_index = stock_close.dropna().index.intersection(sector_valid_index)
            if len(common_index) < RS_WINDOW:
                continue
            common_index = common_index.sort_values()

            stock_aligned = stock_close.reindex(common_index)
            sector_aligned = sector_series.reindex(common_index)
            rs = 100 * stock_aligned / sector_aligned
            rs_ratio, rs_momentum = compute_rs_ratio_momentum(rs, RS_WINDOW)
            if len(rs_ratio) == 0:
                continue
            x = clean_float(rs_ratio.iloc[-1])
            y = clean_float(rs_momentum.iloc[-1])
            if x is None or y is None:
                continue

            amt_series = amount_matrix[code].reindex(common_index) if code in amount_matrix.columns else pd.Series(dtype=float)
            amt20_series = amt_series.rolling(window=20, min_periods=20).mean()
            amt20_latest = amt20_series.iloc[-1] if len(amt20_series) else None
            if amt20_latest is None or pd.isna(amt20_latest) or amt20_latest < LIQUIDITY_FLOOR_AMOUNT:
                continue

            candidates.append({
                "code": code,
                "name": name_by_code.get(code, ""),
                "x": x,
                "y": y,
                "amt20": int(round(amt20_latest)),
            })

        ranked = sorted(candidates, key=lambda r: -r["x"])[:TOP_N]
        sectors_out[label] = ranked
        total_candidates += len(ranked)

    picks_payload = {
        "as_of": as_of,
        "window": RS_WINDOW,
        "liquidity_floor": LIQUIDITY_FLOOR_AMOUNT,
        "sectors": sectors_out,
    }
    with open(OUT_PICKS_JSON, "w", encoding="utf-8") as f:
        json.dump(picks_payload, f, ensure_ascii=False, indent=2)
    n_sectors_with_picks = sum(1 for v in sectors_out.values() if v)
    log(f"[7/7] 寫出 {OUT_PICKS_JSON}: as_of={as_of}, {len(sectors_out)} 個細產業"
        f"（{n_sectors_with_picks} 個有上榜個股, 共 {total_candidates} 筆）")

    if not OUT_README.exists():
        log(f"      README.md 不存在，另行由使用者/協調流程建立: {OUT_README}")

    log("\n完成。")
    log(f"入選細產業數: {len(selected_labels)}")
    log(f"指數序列總數 (含全市場等權指數): {final['name'].nunique()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
