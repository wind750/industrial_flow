# -*- coding: utf-8 -*-
"""產業輪動雷達離線回歸測試：不連網、不碰 data/，全部在暫存資料夾跑。

執行：python -m pytest -q tests
每個測試都對應一個修過的錯誤或一條不可破壞的規則。
"""
import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import compute_stocks  # noqa: E402
import daily_update_and_push as daily  # noqa: E402
import fetch_stocks  # noqa: E402
import fetch_tpex_sector  # noqa: E402
import fetch_twse_sector  # noqa: E402
from price_adjust import TestAdjustPrices  # noqa: E402,F401  還原價既有的自我測試一起跑


@pytest.fixture
def stocks(tmp_path, monkeypatch):
    """把 fetch_stocks 的所有路徑改到暫存資料夾，並取消等待。"""
    raw = tmp_path / "raw_stocks"
    monkeypatch.setattr(fetch_stocks, "DATA_DIR", tmp_path)
    monkeypatch.setattr(fetch_stocks, "TWSE_RAW_DIR", raw / "twse")
    monkeypatch.setattr(fetch_stocks, "TPEX_RAW_DIR", raw / "tpex")
    monkeypatch.setattr(fetch_stocks, "TWSE_NON_TRADING_DAYS_PATH", raw / "twse_non.json")
    monkeypatch.setattr(fetch_stocks, "TPEX_NON_TRADING_DAYS_PATH", raw / "tpex_non.json")
    monkeypatch.setattr(fetch_stocks, "STOCK_CSV_PATH", tmp_path / "stock_prices.csv")
    monkeypatch.setattr(fetch_stocks.time, "sleep", lambda s: None)
    return fetch_stocks


def twse_raw(rows):
    return {"stat": "OK", "tables": [{
        "title": "每日收盤行情(全部)", "fields": ["證券代號", "證券名稱", "成交金額", "收盤價"], "data": rows}]}


def save_twse(mod, ymd, rows):
    mod.TWSE_RAW_DIR.mkdir(parents=True, exist_ok=True)
    (mod.TWSE_RAW_DIR / f"{ymd}.json").write_text(json.dumps(twse_raw(rows), ensure_ascii=False), encoding="utf-8")


def old_csv(mod, days):
    pd.DataFrame([[d, "twse", "2330", "台積電", 100.0 + i, 1e9] for i, d in enumerate(days)],
                 columns=mod.CSV_COLUMNS).to_csv(mod.STOCK_CSV_PATH, index=False, encoding="utf-8")


def test_只有一天raw時不可把歷史縮成一天(stocks):
    """0db1bdf：雲端只有當天 raw，曾把 300 天的 stock_prices.csv 蓋成 1 天。"""
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-01-01", periods=50)]
    old_csv(stocks, days)
    save_twse(stocks, "20260601", [["2330", "台積電", "1,000,000", "1,234.5"]])
    out = stocks.aggregate_csv()
    assert out["date"].nunique() == 51
    saved = pd.read_csv(stocks.STOCK_CSV_PATH, dtype={"code": str})
    assert saved["date"].nunique() == 51
    assert saved.iloc[-1]["close"] == 1234.5
    assert saved.iloc[0]["close"] == 100.0


def test_同一天有raw就以raw為準且不重複(stocks):
    old_csv(stocks, ["2026-06-01"])
    save_twse(stocks, "20260601", [["2330", "台積電", "1", "200"]])
    out = stocks.aggregate_csv()
    assert len(out) == 1 and out.iloc[0]["close"] == 200


def test_沒有任何raw時保留既有歷史(stocks):
    old_csv(stocks, ["2026-06-01", "2026-06-02"])
    assert stocks.aggregate_csv()["date"].nunique() == 2


def test_滾動窗只留最近300天(stocks):
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-01-01", periods=320)]
    old_csv(stocks, days)
    out = stocks.aggregate_csv()
    assert sorted(out["date"].unique()) == days[-300:]


def test_只收普通股且無成交價不填零(stocks):
    save_twse(stocks, "20260601", [["2330", "台積電", "1", "200"], ["0050", "ETF", "1", "90"],
                                   ["2881A", "特別股", "1", "60"], ["1101", "台泥", "0", "--"]])
    assert stocks.aggregate_csv()["code"].tolist() == ["2330"]


def test_抓取失敗不可記成非交易日(stocks, monkeypatch):
    """76de93d：連線失敗的日子之後要能補抓；一旦記成非交易日就永遠漏掉。"""
    monkeypatch.setattr(stocks, "fetch_twse_day", lambda d: None)
    monkeypatch.setattr(stocks, "fetch_tpex_day", lambda d: None)
    day = [date(2026, 12, 1)]
    stocks.process_twse_dates(day, None)
    stocks.process_tpex_dates(day, None)
    assert not stocks.TWSE_NON_TRADING_DAYS_PATH.exists()
    assert not stocks.TPEX_NON_TRADING_DAYS_PATH.exists()


def test_漏掉的日子會補抓而已有的不重抓(stocks, monkeypatch):
    save_twse(stocks, "20261130", [["2330", "台積電", "1", "200"]])
    asked = []
    monkeypatch.setattr(stocks, "fetch_twse_day",
                        lambda d: asked.append(d) or twse_raw([["2330", "台積電", "1", "201"]]))
    stocks.process_twse_dates([date(2026, 11, 28) + timedelta(days=i) for i in range(4)], None)
    assert asked == [date(2026, 12, 1)]  # 11-28、29 是週末，11-30 已有


@pytest.mark.parametrize("mod", [fetch_twse_sector, fetch_tpex_sector])
def test_類股抓取失敗不可記成非交易日(mod, tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(mod, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(mod, "NON_TRADING_DAYS_PATH", tmp_path / "non.json")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "fetch_one_day", lambda d: None)
    mod.process_dates([date(2026, 12, 1)])
    assert not (tmp_path / "non.json").exists()


@pytest.fixture
def pushed(tmp_path, monkeypatch):
    """跑一次每日更新的主流程；子步驟與 git 都換成假的，只記錄被叫了什麼。"""
    steps, calls = [], []
    monkeypatch.setattr(daily, "SCRIPT_DIR", tmp_path)
    monkeypatch.setattr(daily, "log", lambda m: None)
    monkeypatch.setattr(daily, "run_step", lambda desc, args: steps.append(args) or True)

    def fake_git(args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1 if args[0] == "diff" else 0, "ok\n", "")
    monkeypatch.setattr(daily, "git", fake_git)
    return tmp_path, steps, calls


def test_每日更新會回頭補抓前幾天(pushed):
    _, steps, _ = pushed
    assert daily.main() == 0
    for name in ("fetch_twse_sector.py", "fetch_tpex_sector.py", "fetch_stocks.py"):
        args = next(s for s in steps if s[0] == name)
        start = date.fromisoformat(args[args.index("--start") + 1])
        assert (date.today() - start).days >= 5, name


def test_只提交實際存在的檔案(pushed):
    """704758e／e4ff696：git add 有一個路徑不存在就整批失敗，當天資料推不上去。"""
    root, _, calls = pushed
    (root / "data").mkdir()
    (root / "data" / "stock_prices.csv").write_text("x")
    daily.main()
    assert next(c for c in calls if c[0] == "add") == ["add", "data/stock_prices.csv"]


def test_不可用會蓋掉遠端新檔的reset(pushed):
    """2026-07-21：reset --soft 曾把遠端較新的全球資料蓋回舊版。"""
    _, _, calls = pushed
    daily.main()
    assert [c for c in calls if c[0] == "reset"] == [["reset", "--mixed", "origin/main"]]


def test_push失敗要回報失敗(pushed, monkeypatch):
    fake = daily.git
    monkeypatch.setattr(daily, "git", lambda a: subprocess.CompletedProcess(a, 1, "", "401") if "push" in a else fake(a))
    assert daily.main() == 1


def panel(n, amount=5e7):
    """三檔股票：A 越來越強、B 越來越弱、C 強但成交太少。"""
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-01-01", periods=n)]
    t = np.arange(n)
    wave = np.sin(t / 7)
    rows = []
    for code, slope, amt in (("1111", 1.0, amount), ("2222", -0.1, amount), ("3333", 1.0, 1e6)):
        price = 100 + slope * t * t / n + wave
        rows += [[d, "twse", code, code, p, amt] for d, p in zip(days, price)]
    prices = pd.DataFrame(rows, columns=["date", "market", "code", "name", "close", "amount"])
    sector = pd.DataFrame({"甲類指數": 1000.0}, index=pd.Index(days, name="date"))
    imap = pd.DataFrame({"market": "twse", "code": ["1111", "2222", "3333"], "sector_index_name": "甲類指數"})
    return prices, sector, imap


def test_強股入榜而弱股與冷門股不入榜():
    out = compute_stocks.compute_market_panel("twse", *panel(260))
    for window in ("20", "60", "120"):
        assert [r["code"] for r in out["甲類指數"][window]] == ["1111"], window


def test_排行不偷看未來():
    """用全部資料截到某一天，和當天只看得到的資料，結果必須一樣。"""
    prices, sector, imap = panel(260)
    cut = sector.index[219]
    now = compute_stocks.compute_market_panel("twse", prices[prices["date"] <= cut], sector.loc[:cut], imap)
    changed = prices.copy()
    changed.loc[changed["date"] > cut, "close"] *= 5
    later = compute_stocks.compute_market_panel("twse", changed[changed["date"] <= cut], sector, imap)
    assert now == later and now["甲類指數"]["60"]
