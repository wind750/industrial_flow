#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
price_adjust.py

把 stock_prices.csv 這類「未還原」長表格（date,market,code,close,...）依
fetch_dividends.py 產出的 data/dividend_events.csv 除權息事件，還原成
「後復權」(back-adjusted) 收盤價 close_adj，供 RRG 60 日相對強弱計算使用，
避免除息旺季（7-9月）把「除息造成的價格跳空」誤判成「族群轉弱」。

=== 還原慣例：後復權（back-adjustment），最新價 = 實際市價 ===

對每檔股票 (market, code)、每個價格日期 t：

    close_adj(t) = close(t) * cum_factor(t)
    cum_factor(t) = 該股票所有除權息事件中，事件日期「嚴格晚於」t 的
                    factor（= reference_price / before_price）連乘積。
                    用 pandas.merge_asof(direction='forward',
                    allow_exact_matches=False) 實作：事件日期「等於」t
                    的那筆事件不計入 t 自己的 cum_factor。

也就是說：除權息「當天」的收盤價不會被自己那次事件的 factor 調整——它已經
是新基準下的真實成交價；只有「事件日之前」的歷史價格才需要乘上 factor 往
下（或往上）拉齊，藉此讓事件前後的報酬率序列連續。

為什麼是「事件日之前」而不是「事件日（含）之前」（數學推導）：
    設除息日 E 的「除息前收盤價」before_price ≈ close(E-1)，
    「除息參考價」reference_price ≈ close(E) 附近的新基準，
    factor = reference_price / before_price。
    後復權定義 close_adj(E) = close(E)（E 是目前最新一筆，不調整）、
    close_adj(E-1) = close(E-1) * factor，則
        close_adj(E) / close_adj(E-1)
            = close(E) / (close(E-1) * factor)
            ≈ reference_price / (before_price * factor)
            = reference_price / reference_price = 1
    （殘差是 E 當天真實漲跌，即真實報酬，跳空已被消除）。
    若改成「E 當天也乘 factor」，E 與 E-1 會被乘上同一個 factor，兩者比值
    仍等於原始 close(E)/close(E-1)，跳空完全沒被移除——數學上不成立，故
    本模組不採用「當天也調整」的版本。

本專案既有的權威參考來源 research/data_longhist/stocks_shards/（
CT-20260718-02，經 yfinance 交叉驗證誤差 0.006%）用的正是同一套演算法
（見 research/fetch_longhist_stocks.py 的 compute_adjusted()：
merge_asof(direction='forward', allow_exact_matches=False)），本模組刻意
複用同一慣例，讓 verify_adjust.py 能直接跟該來源比對還原報酬序列。

=== 無前視（no look-ahead） ===

cum_factor(t) 只由「已經發生」的除權息事件決定：events_df 裡的每一筆事件
都是 fetch_dividends.py 向證交所/櫃買中心實際查詢到的歷史紀錄（該事件的
日期必然 <= 抓取當下的日期，不可能有「尚未發生」的未來事件）。

因此本函式具備下述可驗證性質：對任一個「執行當下」（as-of date）而言，
只要 price_df 與 events_df 都只包含「執行當下（含）之前」的資料，則
price_df 中「最新一筆」日期的 cum_factor 必為 1.0（因為沒有任何已知事件的
日期晚於它），close_adj 因此恰好等於原始 close——這正是「最新價=實際
市價」的來源，也是 no-lookahead 的核心：本函式從不需要、也從未使用「執行
當下」尚未發生的未知事件去計算「執行當下」那一天的還原值。

過去日期的還原值會隨著「日後新除權息事件發生」而被追溯修正，這是後復權序
列的固有特性（不是 bug）——但每一次修正永遠只使用「當時已經真實發生」的
事件，不會、也不可能用到尚未發生的事件。見本檔 `_run_self_tests()` 的
`test_no_lookahead_asof_snapshot`。

=== 缺值處理 ===

沒有任何除權息事件的股票：cum_factor 恆為 1.0，close_adj 直接沿用原價。
"""

from __future__ import annotations

import unittest

import pandas as pd


def adjust_prices(price_df: pd.DataFrame, events_df: pd.DataFrame) -> pd.DataFrame:
    """把未還原長表格還原成後復權收盤價。

    Args:
        price_df: 至少需要欄位 date, market, code, close 的長表格（未還原）。
            date 可為字串或可被 pandas.to_datetime 解析的型別；其餘欄位（含
            date 本身的原始型別/值）完全保留、原樣輸出，只新增一欄
            close_adj。列的順序與原始 index 完全不變。
        events_df: 至少需要欄位 date, market, code, factor 的除權息事件表
            （通常是 fetch_dividends.py 產出的 data/dividend_events.csv 讀入
            後的結果）。factor = reference_price / before_price。

    Returns:
        price_df 的複本，多一欄 close_adj（float）。
    """
    required_price_cols = {"date", "market", "code", "close"}
    missing = required_price_cols - set(price_df.columns)
    if missing:
        raise ValueError(f"price_df 缺少必要欄位: {sorted(missing)}")
    required_event_cols = {"date", "market", "code", "factor"}
    missing_ev = required_event_cols - set(events_df.columns)
    if missing_ev:
        raise ValueError(f"events_df 缺少必要欄位: {sorted(missing_ev)}")

    out = price_df.copy()
    out["_market_s"] = out["market"].astype(str)
    out["_code_s"] = out["code"].astype(str)
    out["_date_dt"] = pd.to_datetime(out["date"])

    ev = events_df[["date", "market", "code", "factor"]].copy()
    ev["_market_s"] = ev["market"].astype(str)
    ev["_code_s"] = ev["code"].astype(str)
    ev["_date_dt"] = pd.to_datetime(ev["date"])
    ev = ev.dropna(subset=["factor", "_date_dt"])
    ev = ev[ev["factor"] > 0]
    # 同一 (market, code, date) 若有重複事件，理論上不應發生（fetch_dividends.py
    # 已在寫檔前去重），這裡防禦性地保留最後一筆，避免 cumprod 重複計入。
    ev = ev.drop_duplicates(subset=["_market_s", "_code_s", "_date_dt"], keep="last")

    close_adj = pd.Series(index=out.index, dtype="float64")

    for (mkt, code), grp in out.groupby(["_market_s", "_code_s"], sort=False):
        grp_sorted = grp.sort_values("_date_dt")
        stock_ev = ev[(ev["_market_s"] == mkt) & (ev["_code_s"] == code)]

        if stock_ev.empty:
            close_adj.loc[grp_sorted.index] = grp_sorted["close"].to_numpy(dtype="float64")
            continue

        stock_ev = stock_ev.sort_values("_date_dt")
        # cum_factor(event_i) = event_i 自己到最後一個事件（含）的 factor 連乘積
        cum = stock_ev.assign(
            cum_factor=stock_ev["factor"].to_numpy()[::-1].cumprod()[::-1]
        )[["_date_dt", "cum_factor"]]

        merged = pd.merge_asof(
            grp_sorted[["_date_dt"]],
            cum,
            on="_date_dt",
            direction="forward",
            allow_exact_matches=False,
        )
        cum_factor = merged["cum_factor"].fillna(1.0).to_numpy(dtype="float64")
        close_adj.loc[grp_sorted.index] = grp_sorted["close"].to_numpy(dtype="float64") * cum_factor

    out["close_adj"] = close_adj
    out = out.drop(columns=["_market_s", "_code_s", "_date_dt"])
    return out


# ---------------------------------------------------------------------------
# 單元測試（python price_adjust.py 直接執行即可跑；不額外新增測試檔案，
# 遵守本任務「只准新建/修改 fetch_dividends.py、price_adjust.py、
# verify_adjust.py」的範圍限制）。
# ---------------------------------------------------------------------------


class TestAdjustPrices(unittest.TestCase):
    def test_no_event_passthrough(self):
        """沒有除權息事件的股票，close_adj 應直接等於 close。"""
        price_df = pd.DataFrame({
            "date": ["2026-01-01", "2026-01-02", "2026-01-03"],
            "market": ["twse"] * 3,
            "code": ["9999"] * 3,
            "close": [10.0, 10.5, 11.0],
        })
        events_df = pd.DataFrame(columns=["date", "market", "code", "factor"])
        out = adjust_prices(price_df, events_df)
        pd.testing.assert_series_equal(
            out["close_adj"], out["close"], check_names=False
        )

    def test_single_event_removes_jump(self):
        """單一除息事件：事件日之前的價格應被乘上 factor，事件日當天及之後
        不變；還原後的報酬率在事件日不應再出現機械性跳空。"""
        # before_price=100（除息前一天收盤）, reference_price=95 -> factor=0.95
        factor = 0.95
        price_df = pd.DataFrame({
            "date": ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"],
            "market": ["twse"] * 4,
            "code": ["1234"] * 4,
            # 01-02 = before_price(100), 01-03 = 除息日當天真實成交價 96
            # （96/95=+1.05%的真實報酬，而非官方參考價 95 本身）
            "close": [99.0, 100.0, 96.0, 97.0],
        })
        events_df = pd.DataFrame({
            "date": ["2026-01-03"],
            "market": ["twse"],
            "code": ["1234"],
            "factor": [factor],
        })
        out = adjust_prices(price_df, events_df)
        got = out.set_index("date")["close_adj"]

        # 事件日(01-03)及之後不調整
        self.assertAlmostEqual(got["2026-01-03"], 96.0)
        self.assertAlmostEqual(got["2026-01-04"], 97.0)
        # 事件日之前乘上 factor
        self.assertAlmostEqual(got["2026-01-02"], 100.0 * factor)
        self.assertAlmostEqual(got["2026-01-01"], 99.0 * factor)

        # 跳空消除：還原後 01-02 -> 01-03 的報酬率應接近真實報酬（不再是
        # -4% 的機械性跳空），且與原始未還原報酬明顯不同
        raw_return = 96.0 / 100.0 - 1.0
        adj_return = got["2026-01-03"] / got["2026-01-02"] - 1.0
        self.assertGreater(abs(raw_return), 0.01)  # 原始序列的確有跳空
        self.assertGreater(adj_return, -0.005)  # 還原後跳空實質消除
        self.assertNotAlmostEqual(raw_return, adj_return, places=3)

    def test_multiple_events_compound(self):
        """兩次除息事件應正確連乘：更早的價格要吃到兩次 factor。"""
        f1, f2 = 0.98, 0.95  # f1 發生在 f2 之前
        price_df = pd.DataFrame({
            "date": ["2026-01-01", "2026-02-01", "2026-03-01"],
            "market": ["tpex"] * 3,
            "code": ["5678"] * 3,
            "close": [50.0, 60.0, 70.0],
        })
        events_df = pd.DataFrame({
            "date": ["2026-02-01", "2026-03-01"],
            "market": ["tpex", "tpex"],
            "code": ["5678", "5678"],
            "factor": [f1, f2],
        })
        out = adjust_prices(price_df, events_df).set_index("date")["close_adj"]
        # 03-01（最晚事件日）不調整
        self.assertAlmostEqual(out["2026-03-01"], 70.0)
        # 02-01（第一次事件日）不被自己那次調整，但要吃到之後(03-01)的 f2
        self.assertAlmostEqual(out["2026-02-01"], 60.0 * f2)
        # 01-01 在兩次事件之前，要吃到 f1 * f2
        self.assertAlmostEqual(out["2026-01-01"], 50.0 * f1 * f2)

    def test_no_lookahead_asof_snapshot(self):
        """無前視性質：若把 price_df 與 events_df 都截到某個「執行當下」
        (as-of date)，則「執行當下」那一列的 close_adj 必定等於原始 close
        （cum_factor=1.0），因為沒有任何已知事件的日期晚於它——本函式從不
        需要用到「執行當下」之後才會發生的未知事件。"""
        price_df = pd.DataFrame({
            "date": ["2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01"],
            "market": ["twse"] * 4,
            "code": ["4321"] * 4,
            "close": [80.0, 82.0, 84.0, 86.0],
        })
        full_events = pd.DataFrame({
            "date": ["2026-02-01", "2026-04-01"],
            "market": ["twse", "twse"],
            "code": ["4321", "4321"],
            "factor": [0.97, 0.99],
        })

        for as_of in ["2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01"]:
            price_snapshot = price_df[price_df["date"] <= as_of].copy()
            events_snapshot = full_events[full_events["date"] <= as_of].copy()
            out = adjust_prices(price_snapshot, events_snapshot)
            last_row = out[out["date"] == as_of].iloc[0]
            self.assertAlmostEqual(
                last_row["close_adj"], last_row["close"],
                msg=f"as_of={as_of}: 執行當下最新一筆的 close_adj 應等於原始 close"
                    "（不需要、也未使用尚未發生的未來事件）",
            )

        # 同時驗證：拿到完整（未來）事件後，過去日期的還原值會被追溯修正
        # （後復權固有特性），且修正後與「as-of 當下」快照的值不同——證明
        # as-of 快照當時確實沒有偷看到後來才發生的事件。
        full_out = adjust_prices(price_df, full_events).set_index("date")
        asof_before_f2 = adjust_prices(
            price_df[price_df["date"] <= "2026-03-01"],
            full_events[full_events["date"] <= "2026-03-01"],
        ).set_index("date")
        self.assertNotAlmostEqual(
            full_out.loc["2026-01-01", "close_adj"],
            asof_before_f2.loc["2026-01-01", "close_adj"],
            places=6,
        )

    def test_column_and_row_preservation(self):
        """輸出應保留原始欄位、原始 index 順序，只新增 close_adj。"""
        price_df = pd.DataFrame({
            "date": ["2026-01-02", "2026-01-01"],  # 刻意不照時間排序
            "market": ["twse", "twse"],
            "code": ["1111", "1111"],
            "close": [20.0, 19.0],
            "amount": [1000, 900],
        }, index=[5, 2])
        events_df = pd.DataFrame(columns=["date", "market", "code", "factor"])
        out = adjust_prices(price_df, events_df)
        self.assertListEqual(list(out.index), [5, 2])
        self.assertListEqual(
            list(out.columns), ["date", "market", "code", "close", "amount", "close_adj"]
        )


def _run_self_tests() -> int:
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromTestCase(TestAdjustPrices)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(_run_self_tests())
