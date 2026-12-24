#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify_adjust.py

驗證 fetch_dividends.py + price_adjust.py 產出的還原股價是否可信，兩件事：

  (A) 除息跳空消除：挑 3 檔今年（2026）已除息、配息明顯的知名個股，列出
      除息日前後幾天的「原始收盤價」vs「還原收盤價」對照表，證明還原後
      不再有除息造成的機械性跳空。

  (B) 交叉比對（本任務最重要的驗收證據）：與本專案既有的權威還原價來源
      research/data_longhist/stocks_shards/（FinMind 原始資料 + 自建還原
      因子，CT-20260718-02 已用 yfinance 交叉驗證誤差 0.006%）比對——同一
      檔股票、同一個重疊時間窗，各自算出「還原後日報酬率序列」，計算兩者
      的 Pearson 相關係數與最大絕對誤差。用「報酬率」而非「還原後價格水
      準」比較，是因為兩邊的後復權基準日不同（本專案以 stock_prices.csv
      最新一天為基準、shards 以其自身最新一天 2026-07-17 為基準），價格
      水準會因基準日不同而整體有一個乘數差異；報酬率序列則與基準日選擇
      無關，才是公平的比較對象。

挑選的 3 檔股票（皆為知名高股息成分股，2026 年已除息，且在
research/data_longhist/stocks_shards/ 有對應 shard 可供交叉比對）：
  2412 中華電（2026-07-09 除息）
  2882 國泰金（2026-06-30 除息）
  2891 中信金（2026-07-10 除息）

用法：
  python verify_adjust.py
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from price_adjust import adjust_prices

SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR / "data"
SHARDS_DIR = SCRIPT_DIR / "research" / "data_longhist" / "stocks_shards"

STOCK_PRICES_PATH = DATA_DIR / "stock_prices.csv"
DIVIDEND_EVENTS_PATH = DATA_DIR / "dividend_events.csv"

CANDIDATES = [
    ("twse", "2412", "中華電"),
    ("twse", "2882", "國泰金"),
    ("twse", "2891", "中信金"),
]

WINDOW_DAYS = 200


def log(msg: str) -> None:
    print(msg, flush=True)


def load_inputs() -> tuple[pd.DataFrame, pd.DataFrame]:
    price_df = pd.read_csv(STOCK_PRICES_PATH, dtype={"code": str})
    events_df = pd.read_csv(DIVIDEND_EVENTS_PATH, dtype={"code": str})
    return price_df, events_df


def load_shard(market: str, code: str) -> pd.DataFrame:
    path = SHARDS_DIR / f"{market}_{code}.parquet"
    df = pd.read_parquet(path)
    df["date"] = pd.to_datetime(df["date"]).dt.date.astype(str)
    return df[["date", "close_adj"]].rename(columns={"close_adj": "close_adj_finmind"})


def build_our_adjusted(price_df: pd.DataFrame, events_df: pd.DataFrame,
                        market: str, code: str) -> pd.DataFrame:
    sub = price_df[(price_df["market"] == market) & (price_df["code"] == code)].copy()
    sub = sub.sort_values("date").reset_index(drop=True)
    out = adjust_prices(sub, events_df)
    return out[["date", "close", "close_adj"]]


def crosscheck_one(market: str, code: str, name: str,
                    price_df: pd.DataFrame, events_df: pd.DataFrame) -> dict:
    ours = build_our_adjusted(price_df, events_df, market, code)
    finmind = load_shard(market, code)

    merged = pd.merge(ours, finmind, on="date", how="inner").sort_values("date")
    # 取重疊窗口最後 WINDOW_DAYS 個交易日（重疊上限即 shard 的最新日
    # 2026-07-17，因兩邊後復權基準日不同，故只在重疊窗內比較「報酬率」）。
    merged = merged.tail(WINDOW_DAYS).reset_index(drop=True)

    merged["our_return"] = merged["close_adj"].pct_change()
    merged["finmind_return"] = merged["close_adj_finmind"].pct_change()
    ret = merged.dropna(subset=["our_return", "finmind_return"])

    corr = ret["our_return"].corr(ret["finmind_return"])
    max_abs_err = (ret["our_return"] - ret["finmind_return"]).abs().max()
    mean_abs_err = (ret["our_return"] - ret["finmind_return"]).abs().mean()

    return {
        "market": market, "code": code, "name": name,
        "n_overlap_days": len(merged),
        "n_return_obs": len(ret),
        "date_min": merged["date"].min(), "date_max": merged["date"].max(),
        "corr": corr, "max_abs_err": max_abs_err, "mean_abs_err": mean_abs_err,
    }


def gap_table_one(market: str, code: str, name: str,
                   price_df: pd.DataFrame, events_df: pd.DataFrame,
                   window: int = 4) -> pd.DataFrame:
    ours = build_our_adjusted(price_df, events_df, market, code)
    ev = events_df[(events_df["market"] == market) & (events_df["code"] == code)]
    ev2026 = ev[ev["date"].str.startswith("2026")]
    if ev2026.empty:
        return pd.DataFrame()
    ex_date = ev2026.sort_values("date").iloc[0]["date"]

    ours = ours.sort_values("date").reset_index(drop=True)
    idx = ours.index[ours["date"] == ex_date]
    if len(idx) == 0:
        # 除息日當天在 stock_prices.csv 裡缺值（例如 2891 中信金
        # 2026-07-10 全市場皆缺該日資料，屬於上游生產資料的既有缺口，本
        # 腳本唯讀不修補）——退而求其次，取「除息日之後最接近的一個有價
        # 格資料的交易日」當錨點，仍可展示跳空是否消除。
        after = ours.index[ours["date"] > ex_date]
        if len(after) == 0:
            return pd.DataFrame()
        i = after[0]
        log(f"  [{code}] 注意: {ex_date} 在 stock_prices.csv 缺值，改用最近的 "
            f"{ours.loc[i, 'date']} 當錨點展示對照表")
    else:
        i = idx[0]
    lo, hi = max(0, i - window), min(len(ours), i + window + 1)
    tbl = ours.iloc[lo:hi].copy()
    tbl["raw_pct_change"] = tbl["close"].pct_change() * 100
    tbl["adj_pct_change"] = tbl["close_adj"].pct_change() * 100
    tbl.insert(0, "code", code)
    tbl.insert(1, "name", name)
    tbl["is_ex_date"] = tbl["date"] == ex_date
    return tbl


def main() -> int:
    price_df, events_df = load_inputs()

    log("=" * 78)
    log("(B) 交叉比對：本專案還原報酬序列 vs FinMind 還原報酬序列（權威來源）")
    log("=" * 78)
    results = []
    for market, code, name in CANDIDATES:
        r = crosscheck_one(market, code, name, price_df, events_df)
        results.append(r)
        log(
            f"{market} {code} {name}: 重疊 {r['n_overlap_days']} 個交易日 "
            f"({r['date_min']} ~ {r['date_max']})，報酬率樣本數={r['n_return_obs']}"
        )
        log(
            f"  相關係數 corr = {r['corr']:.6f}   "
            f"最大絕對誤差 max_abs_err = {r['max_abs_err']:.6f}   "
            f"平均絕對誤差 mean_abs_err = {r['mean_abs_err']:.6f}"
        )

    all_pass = all(r["corr"] > 0.99 for r in results)
    log("-" * 78)
    log(f"三檔相關係數是否全數 > 0.99: {'PASS' if all_pass else 'FAIL'}")

    log("")
    log("=" * 78)
    log("(A) 除息跳空消除：除息日前後 原始收盤價 vs 還原收盤價 對照表")
    log("=" * 78)
    for market, code, name in CANDIDATES:
        tbl = gap_table_one(market, code, name, price_df, events_df)
        if tbl.empty:
            log(f"{code} {name}: 找不到 2026 年除息事件或價格資料，略過")
            continue
        log(f"--- {code} {name} ---")
        log(tbl[["date", "close", "close_adj", "raw_pct_change", "adj_pct_change", "is_ex_date"]]
            .to_string(index=False))
        log("")

    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
