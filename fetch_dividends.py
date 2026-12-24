#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_dividends.py

抓取上市（證交所）／上櫃（櫃買中心）個股除權息事件，輸出還原股價所需的
「除權息前收盤價」與「除權息參考價」，存成：
  data/dividend_events.csv   欄位: date,market,code,name,before_price,reference_price,factor

用途：下游 price_adjust.py 用 factor = reference_price / before_price 把
stock_prices.csv 的未還原收盤價往回還原，避免除息旺季（7-9月）RRG 把「除息
跳空」誤判為「族群轉弱」。

=== 端點實測結果（2026-08-05）===

1. 證交所（TWSE）「除權除息計算結果表」TWT49U —— 可用，支援日期區間查詢：
     GET https://www.twse.com.tw/rwd/zh/exRight/TWT49U
         ?response=json&startDate=YYYYMMDD&endDate=YYYYMMDD
   實測：
     - 不帶 startDate/endDate（或帶 date= 參數）：該參數會被忽略，永遠只回
       「最近一個交易日」的除權息事件（約 10 餘筆），適合 --update 用但不能
       拿來回補歷史。
     - 帶 startDate=20250101&endDate=20260805：一次回傳 2413 筆（涵蓋整個
       2025-01-01 ~ 2026-08-05），無需分頁或逐日打。
   欄位（fields，中文）：
     資料日期（民國，格式「114年01月02日」）、股票代號、股票名稱、
     除權息前收盤價、除權息參考價、權值+息值、權/息、漲停價格、跌停價格、
     開盤競價基準、減除股利參考價、詳細資料、最近一次申報資料、
     最近一次申報每股(單位)淨值、最近一次申報每股(單位)盈餘。
     數字欄位含千分位逗號字串（例："1,415.00"），需去逗號轉 float。
   → 採用 除權息前收盤價 / 除權息參考價 這兩欄直接算還原因子，不拆現金/股票
     股利分開處理（後者由官方參考價公式已內含，見附註公式）。

2. 櫃買中心（TPEx）—— 已探明兩條路，採用可回補歷史的那條：
   (a) OpenAPI /tpex_exright_daily、/tpex_exright_prepost
       （https://www.tpex.org.tw/openapi/v1/tpex_exright_daily）：可用，
       但同 TWSE 的「不帶日期」行為——固定只回「最近一個交易日」，不支援
       日期區間，query string 的 date 參數會被忽略。不適合回補。
   (b) 舊式 bulletin 頁面 exDailyQ（本腳本實際採用）——支援日期區間，格式
       與 fetch_tpex_sector.py 的 indexSummary 同源（www/zh-tw/ 前綴），但
       日期參數必須是「YYYY/MM/DD」斜線格式（YYYYMMDD 會被忽略、回退成
       「最近一個交易日」，行為與 TWSE 不帶參數時相同，實測踩過這個坑）：
         GET https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ
             ?startDate=YYYY/MM/DD&endDate=YYYY/MM/DD&response=json
       實測 startDate=2025/01/01&endDate=2026/08/05 一次回傳 2152 筆。
       回應外層是 {"date":...,"tables":[{...}],"stat":"ok"}，資料在
       tables[0]["data"]（第一個表格），與 fetch_tpex_sector.py 的
       indexSummary 回應結構不同（那邊 tables 在頂層、這邊多包一層）。
   欄位（tables[0]["fields"]，中文）：
     除權息日期（民國，格式「114/01/02」，斜線）、代號、名稱、
     除權息前收盤價、除權息參考價、權值、息值、權值+息值、權/息、漲停價、
     跌停價、開始交易基準價、減除股利參考價、現金股利、每仟股無償配股、
     現金增資股數、現金增資認購價、公開承銷股數、員工認購股數、
     原股東認購股數、按持股比例仟股認購。
   → 同樣採 除權息前收盤價 / 除權息參考價 算還原因子。SSL：本機 Python
     3.14 打 *.tpex.org.tw 需要放寬 VERIFY_X509_STRICT，沿用
     fetch_tpex_sector.py 的 _TpexSSLAdapter（同源，兩處程式碼需同步維護）。

   失敗/不採用的端點：
     - https://www.tpex.org.tw/www/zh-tw/afterTrading/exRightPrice 及
       .../exRight（仿 indexSummary 命名猜測）：皆 404。
     - https://www.tpex.org.tw/web/stock/exright/dailyquo/exDailyQ_result.php
       （帶 d= 參數）：200 但日期參數同樣被忽略，固定回最近一個交易日，
       不適合回補（本腳本不使用此舊路徑）。
     - https://openapi.twse.com.tw/v1/exchangeReport/TWT49U：回應非合法
       JSON（空字串），不採用。

3. FinMind TaiwanStockDividendResult（備援，本腳本未預設啟用）：
   本機找不到 FINMIND_TOKEN（環境變數與
   回測系統旗艦站/法人相關UI/options_core_finmind.py 皆為空字串，沿用
   research/fetch_longhist_stocks.py 2026-07-18 的查找結論，未變）。匿名層
   可用但額度不明。research/data_longhist/stocks_shards/ 已用這條路徑建好
   一份「自建還原價」長歷史（CT-20260718-02 驗證與 yfinance 差 0.006%），
   本任務直接把它當作 verify_adjust.py 的交叉比對權威來源，不重複抓取。
   若未來 TWSE/TPEx 端點失效，可參考該腳本改用 FinMind 當備援資料源。

=== 還原因子定義 ===
   factor = reference_price / before_price（除權息參考價 ÷ 除權息前收盤價）
   即該事件當天造成的價格斷層比例，現金與股票股利效果已內含在官方參考價
   公式中（見附註公式，不需自己拆開處理）：
     除權(息)參考價 = (除權息前收盤價 - 息值 + 現金增資認購價x增資股權比)
                     / (1 + 無償配股率 + 現金增資股權比)

=== 冪等與輸出 ===
   data/dividend_events.csv 欄位: date,market,code,name,before_price,
   reference_price,factor。重跑時：抓回的資料與既有 CSV 依
   (market, code, date) 去重合併（新抓的覆蓋舊的，因應官方偶爾更正參考價），
   不會產生重複列。--start/--end 可指定任意區間重複執行皆安全。

用法：
  python fetch_dividends.py --start 2025-01-01 --end 2026-08-05   # 回補
  python fetch_dividends.py --update                               # 只抓最近幾天（含今天）
"""

from __future__ import annotations

import argparse
import re
import ssl
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context


class _TpexSSLAdapter(HTTPAdapter):
    """關閉 ssl.VERIFY_X509_STRICT（Python 3.12+ 預設開啟，對櫃買憑證的
    Subject Key Identifier 檢查過嚴，本機 Windows 會拋 SSLCertVerificationError；
    雲端 Ubuntu 不受影響）。僅放寬這一項旗標，憑證本身仍正常驗證，非 verify=False。
    與 fetch_tpex_sector.py / fetch_stocks.py 的同名 adapter 同源，改一處記得
    三處同步。"""

    def init_poolmanager(self, *args, **kwargs):
        context = create_urllib3_context()
        if hasattr(ssl, "VERIFY_X509_STRICT"):
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        kwargs["ssl_context"] = context
        return super().init_poolmanager(*args, **kwargs)


_TPEX_SESSION = requests.Session()
_TPEX_SESSION.mount("https://www.tpex.org.tw/", _TpexSSLAdapter())

_TWSE_SESSION = requests.Session()

SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR / "data"
OUT_CSV_PATH = DATA_DIR / "dividend_events.csv"

TWSE_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT49U"
TPEX_URL = "https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ"

# 節流：證交所 >= 3.5 秒/請求、櫃買 >= 0.6 秒/請求（僅在需要分段多次呼叫
# 同一主機時才會用到 sleep；一次區間查詢通常單一 request 就能拿到全部資料）。
TWSE_INTERVAL_SEC = 3.5
TPEX_INTERVAL_SEC = 0.6

OUT_COLUMNS = ["date", "market", "code", "name", "before_price", "reference_price", "factor"]


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def parse_num(raw) -> float | None:
    """去千分位逗號並轉 float；'--'/'N/A'/空字串一律回 None。"""
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "")
    if s in ("", "--", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


_TWSE_DATE_RE = re.compile(r"(\d+)年(\d+)月(\d+)日")


def parse_roc_date_twse(s: str) -> str | None:
    """'114年01月02日' -> '2025-01-02'"""
    m = _TWSE_DATE_RE.match(s.strip())
    if not m:
        return None
    y, mo, d = m.groups()
    western_year = int(y) + 1911
    try:
        return date(western_year, int(mo), int(d)).isoformat()
    except ValueError:
        return None


def parse_roc_date_tpex(s: str) -> str | None:
    """'114/01/02' -> '2025-01-02'"""
    parts = s.strip().split("/")
    if len(parts) != 3:
        return None
    y, mo, d = parts
    western_year = int(y) + 1911
    try:
        return date(western_year, int(mo), int(d)).isoformat()
    except ValueError:
        return None


def fetch_twse_chunk(start: date, end: date) -> list[list]:
    """單次呼叫 TWT49U，回傳原始 data rows（list of list）。"""
    params = {
        "response": "json",
        "startDate": start.strftime("%Y%m%d"),
        "endDate": end.strftime("%Y%m%d"),
    }
    resp = _TWSE_SESSION.get(TWSE_URL, params=params, timeout=20)
    resp.raise_for_status()
    j = resp.json()
    if j.get("stat") != "OK":
        log(f"  TWSE stat={j.get('stat')!r}，視為無資料")
        return []
    return j.get("data") or []


def fetch_tpex_chunk(start: date, end: date) -> list[list]:
    """單次呼叫 bulletin/exDailyQ，回傳 tables[0]['data']（list of list）。
    日期參數務必用 YYYY/MM/DD 斜線格式，YYYYMMDD 會被忽略退回最近交易日
    （2026-08-05 實測踩過的坑，詳見檔頭）。"""
    params = {
        "response": "json",
        "startDate": start.strftime("%Y/%m/%d"),
        "endDate": end.strftime("%Y/%m/%d"),
    }
    resp = _TPEX_SESSION.get(TPEX_URL, params=params, timeout=20)
    resp.raise_for_status()
    j = resp.json()
    if j.get("stat") != "ok":
        log(f"  TPEx stat={j.get('stat')!r}，視為無資料")
        return []
    tables = j.get("tables") or []
    if not tables:
        return []
    return tables[0].get("data") or []


def _chunk_ranges(start: date, end: date, chunk_days: int = 366) -> list[tuple[date, date]]:
    """把 [start, end] 切成不超過 chunk_days 的區段，用來保守應付未知的
    伺服器端回應長度上限（實測 2025-01-01~2026-08-05 單次即可拿到全部資料，
    分段只是保險，區段之間仍會依各自主機節流間隔 sleep）。"""
    ranges = []
    cur = start
    one_day = timedelta(days=1)
    while cur <= end:
        chunk_end = min(cur + timedelta(days=chunk_days - 1), end)
        ranges.append((cur, chunk_end))
        cur = chunk_end + one_day
    return ranges


def fetch_twse_range(start: date, end: date) -> pd.DataFrame:
    rows: list[list] = []
    chunks = _chunk_ranges(start, end)
    for i, (cs, ce) in enumerate(chunks):
        log(f"TWSE 抓取 {cs.isoformat()} ~ {ce.isoformat()} ...")
        rows.extend(fetch_twse_chunk(cs, ce))
        if i < len(chunks) - 1:
            time.sleep(TWSE_INTERVAL_SEC)

    records = []
    for r in rows:
        if len(r) < 5:
            continue
        iso = parse_roc_date_twse(r[0])
        before = parse_num(r[3])
        ref = parse_num(r[4])
        if iso is None or before is None or ref is None or before <= 0 or ref <= 0:
            continue
        records.append({
            "date": iso,
            "market": "twse",
            "code": str(r[1]).strip(),
            "name": str(r[2]).strip(),
            "before_price": before,
            "reference_price": ref,
        })
    df = pd.DataFrame(records, columns=["date", "market", "code", "name", "before_price", "reference_price"])
    log(f"TWSE 解析出 {len(df)} 筆有效事件")
    return df


def fetch_tpex_range(start: date, end: date) -> pd.DataFrame:
    rows: list[list] = []
    chunks = _chunk_ranges(start, end)
    for i, (cs, ce) in enumerate(chunks):
        log(f"TPEx 抓取 {cs.isoformat()} ~ {ce.isoformat()} ...")
        rows.extend(fetch_tpex_chunk(cs, ce))
        if i < len(chunks) - 1:
            time.sleep(TPEX_INTERVAL_SEC)

    records = []
    for r in rows:
        if len(r) < 5:
            continue
        iso = parse_roc_date_tpex(r[0])
        before = parse_num(r[3])
        ref = parse_num(r[4])
        if iso is None or before is None or ref is None or before <= 0 or ref <= 0:
            continue
        records.append({
            "date": iso,
            "market": "tpex",
            "code": str(r[1]).strip(),
            "name": str(r[2]).strip(),
            "before_price": before,
            "reference_price": ref,
        })
    df = pd.DataFrame(records, columns=["date", "market", "code", "name", "before_price", "reference_price"])
    log(f"TPEx 解析出 {len(df)} 筆有效事件")
    return df


def load_existing() -> pd.DataFrame:
    if not OUT_CSV_PATH.exists():
        return pd.DataFrame(columns=OUT_COLUMNS)
    df = pd.read_csv(OUT_CSV_PATH, dtype={"code": str})
    return df


def save_events(df: pd.DataFrame) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    df = df.sort_values(["market", "code", "date"]).reset_index(drop=True)
    df.to_csv(OUT_CSV_PATH, index=False, encoding="utf-8")
    log(f"已寫入 {OUT_CSV_PATH}（{len(df)} 列）")


def merge_and_save(new_df: pd.DataFrame) -> pd.DataFrame:
    existing = load_existing()
    if new_df.empty and existing.empty:
        log("無新資料且無既有檔案，不寫檔")
        return existing

    new_df = new_df.copy()
    new_df["factor"] = new_df["reference_price"] / new_df["before_price"]
    new_df = new_df[OUT_COLUMNS]

    if existing.empty:
        combined = new_df
    else:
        existing = existing[OUT_COLUMNS]
        combined = pd.concat([existing, new_df], ignore_index=True)
        # 新抓的覆蓋舊的（keep='last'，new_df 排在後面）：因應官方偶爾更正
        # 除權息前收盤價/參考價的情況，同 (market, code, date) 以最新一次
        # 抓取結果為準。
        combined = combined.drop_duplicates(subset=["market", "code", "date"], keep="last")

    save_events(combined)
    return combined


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取上市/上櫃個股除權息事件（還原股價用）")
    parser.add_argument("--start", type=str, help="回補起始日 YYYY-MM-DD")
    parser.add_argument("--end", type=str, help="回補結束日 YYYY-MM-DD")
    parser.add_argument("--update", action="store_true", help="只抓最近幾天（含今天）")
    parser.add_argument("--update-lookback-days", type=int, default=10,
                         help="--update 模式往回看幾天（預設 10，涵蓋公告延遲/補登）")
    args = parser.parse_args()

    if args.update:
        end = date.today()
        start = end - timedelta(days=args.update_lookback_days)
    elif args.start and args.end:
        start = parse_date(args.start)
        end = parse_date(args.end)
        if start > end:
            print("錯誤: --start 不可晚於 --end", file=sys.stderr)
            return 1
    else:
        print("錯誤: 需指定 --update 或 (--start 與 --end)", file=sys.stderr)
        return 1

    twse_df = fetch_twse_range(start, end)
    time.sleep(TWSE_INTERVAL_SEC)
    tpex_df = fetch_tpex_range(start, end)

    new_df = pd.concat([twse_df, tpex_df], ignore_index=True)
    merge_and_save(new_df)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
