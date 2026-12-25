#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
daily_update_and_push.py — 產業輪動雷達每日盤後自動更新（本機排程主力）

一條龍：抓當日類股指數（上市/上櫃）＋個股日收盤 → 算雙強排行 → git commit＋push。
push 後 Streamlit Cloud 偵測新 commit 自動重新部署，股友端即更新。

設計為「本機 Windows 排程 16:45 執行」的主力，與 GitHub Actions cron（備援）並存；
git 冪等：若當日資料已被雲端備援 push 過，這裡 fetch 到同資料、無 diff 即不 commit。

非交易日：各 fetch 抓不到資料會自行略過，最終無 diff → 不 commit → 正常結束。
抓取窗口＝近 LOOKBACK_DAYS 個日曆日（不只今天），前幾天抓失敗的日子隔天會自動補回。
任一 fetch 失敗不中斷整體（記 log 續跑），只要有任何檔案更新就 commit push。
"""
from __future__ import annotations

import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PY = sys.executable
LOG_DIR = SCRIPT_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

# 2026-09-11：本排程由 pythonw.exe 執行（父行程沒有 console），此時 Windows 會
# 幫每個 console 子行程「另開一個新視窗」——於是每跑一輪就閃出 7 個 git.exe 黑視窗
# （fetch/reset/checkout/add/diff/commit/push），其中 fetch 與 push 是網路操作、
# timeout 300 秒，會停留數秒之久，使用者已實際截圖回報。
# CREATE_NO_WINDOW 只存在於 Windows，其他平台取 0（等於不帶旗標）。
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# 每日抓取回頭補洞的日曆日數（見 main() 步驟 1 的說明）
LOOKBACK_DAYS = 7


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG_DIR / f"daily_push_{datetime.now():%Y-%m-%d}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_step(desc: str, args: list[str]) -> bool:
    """跑一個子步驟，回傳成功與否；失敗不拋例外（記 log 續跑）。"""
    log(f"START: {desc}")
    try:
        r = subprocess.run([PY, *args], cwd=SCRIPT_DIR, capture_output=True,
                           text=True, encoding="utf-8", timeout=1800,
                           creationflags=NO_WINDOW)
        lines = (r.stdout or "").strip().splitlines()
        tail = "\n".join(lines[-2:])
        log(f"  {desc} exit={r.returncode} | {tail}")
        # 抓取失敗時各 fetch 腳本仍 exit 0，失敗訊息只在 stdout 中段——
        # 2026-12-01 上市資料就這樣漏掉且 log 看不出來。把抓取/補抓相關行另外記下。
        # 「raw 已存在，跳過」「已知非交易日，跳過」是回頭掃描的常態，不記。
        for ln in lines:
            if "跳過" in ln:
                continue
            if ("抓取中" in ln or "已存" in ln or "失敗" in ln or "giving up" in ln
                    or "非交易日" in ln or "異常" in ln):
                log(f"    {ln.strip()}")
        return r.returncode == 0
    except Exception as e:  # noqa: BLE001
        log(f"  {desc} 例外: {e}")
        return False


def git(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=SCRIPT_DIR, capture_output=True,
                          text=True, encoding="utf-8", timeout=300,
                          creationflags=NO_WINDOW)


def main() -> int:
    log("=== 每日盤後更新開始 ===")

    # 1. 抓資料（任一失敗不中斷）
    #    2026-12-02：原本用 --update（只抓今天），某天兩次連線都失敗時腳本只記
    #    「之後可重試」就 exit 0，但之後不會有人重試——2026-12-01 上市類股與個股
    #    就這樣永久缺一天，下游 XQ-AI神隊友 的 XS 指標快取因此落後。現在改成每天
    #    回頭掃近 LOOKBACK_DAYS 個日曆日：已有 raw 的日子、週末、已知非交易日都
    #    直接跳過，平常不會多打任何請求，只有真缺的日子才補抓。
    win = ["--start", f"{date.today() - timedelta(days=LOOKBACK_DAYS):%Y-%m-%d}",
           "--end", f"{date.today():%Y-%m-%d}"]
    run_step("上市類股", ["fetch_twse_sector.py", *win])
    run_step("上櫃類股", ["fetch_tpex_sector.py", *win])
    run_step("個股日收盤", ["fetch_stocks.py", *win])
    # 1b. 除權息事件（供細產業指數的除息還原用；不抓會讓還原因子靜靜過期，
    #     在除息旺季把高殖利率族群誤判為轉弱）
    run_step("除權息事件", ["fetch_dividends.py", "--update"])
    # 2. 算雙強排行（sector 的 rrg_data.js 是 Streamlit 動態算、不需在此產）
    run_step("雙強排行", ["compute_stocks.py"])
    # 2b. 算細產業 RRG 指數＋個股排行（本機私有跨專案介面 exports/，見其
    #     README.md；絕不進 git，故不出現在下方 git add 清單）
    run_step("細產業指數與排行", ["export_fine_sectors_daily.py"])

    # 3. push——「以遠端為基底重掛變更」策略，不用 rebase：
    #    fetch 後 git reset --soft origin/main 把 HEAD 對齊遠端、本次抓到的
    #    變更全數保留在暫存區，再 commit+push。不管雲端備援（Actions cron）
    #    有沒有先推過，都不會發生 rebase 衝突或 non-fast-forward 拒絕；
    #    若遠端已含相同資料，暫存 diff 為空自然跳過。
    #    （2026-07-21 事故教訓：pull --rebase 放在檔案已修改之後會被
    #    「unstaged changes」擋下，導致 push 失敗、資料卡本機。）
    log("START: git 同步與推送")
    fetch = git(["fetch", "origin"])
    if fetch.returncode != 0:
        log(f"  fetch 失敗: {fetch.stderr.strip()[-120:]}")

    # reset --mixed（不是 --soft！）：HEAD 與暫存區都對齊遠端，工作區保留本次抓的
    # 新資料。若用 --soft，暫存區會留著「舊基底的完整檔案樹」，commit 時會把遠端
    # 較新的檔案一起覆寫回舊版——2026-07-21 就是這樣把 cron 更新的全球資料
    # 從 7/20 回退成 7/17。
    reset = git(["reset", "--mixed", "origin/main"])
    if reset.returncode != 0:
        log(f"  reset --mixed 失敗: {reset.stderr.strip()[-120:]}")
        return 1

    # 雲端 Actions 負責的檔案（全球資產／市場輪動）本機不產生也不該提交：
    # 明確還原成遠端版本，杜絕本機殘留舊檔被夾帶進 commit。
    git(["checkout", "origin/main", "--", "data/global_prices.csv"])

    # 只暫存本機負責產生的檔案
    # 非交易日清單也要進版控，否則本機假日記錄的日期推不上去，
    # 之後回補會重打 API；但該檔只在非交易日才產生、本機可能還沒有，
    # git add 對不到檔案會整批失敗，所以只 add 實際存在的路徑。
    add_paths = ["data/sector_indices.csv", "data/tpex_indices.csv",
                 "data/stock_prices.csv", "data/stock_rankings.json",
                 "data/non_trading_days.json", "data/tpex_non_trading_days.json",
                 "data/raw", "data/raw_tpex"]
    git(["add", *[p for p in add_paths if (SCRIPT_DIR / p).exists()]])
    # 只看「已暫存」的變更——工作區的未追蹤檔（logs/ 等）不算數，
    # 否則非交易日也會誤判有變更、誤報「已推送」。
    staged = git(["diff", "--cached", "--quiet"])
    if staged.returncode == 0:
        log("  無資料變更（可能非交易日或雲端已更新），略過 commit。")
        log("=== 結束（無變更）===")
        return 0

    today = f"{datetime.now():%Y-%m-%d}"
    commit = git(["commit", "-m", f"chore: 每日資料自動更新 {today}（本機排程）"])
    log(f"  commit: {commit.stdout.strip().splitlines()[0] if commit.stdout.strip() else commit.stderr.strip()[:120]}")
    # 上傳量超過 http.postBuffer（預設 1MB）時 git 會改用分段上傳，2026-12-25 在
    # 那一步被 GitHub 回 401（登入本身有效）。加大緩衝讓它一次送完。
    push = git(["-c", "http.postBuffer=104857600", "push", "origin", "main"])
    ok = push.returncode == 0
    log(f"  push: {'成功' if ok else '失敗 ' + push.stderr.strip()[-160:]}")
    log(f"=== 結束（{'已推送' if ok else 'push 失敗'}）===")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
