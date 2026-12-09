import json
import math
import os
import sys
from datetime import date, datetime, timezone
from html.parser import HTMLParser
import requests

GENESIS_DATE = date(2009, 1, 3)
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json,text/html,*/*",
}


class SimpleTableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_td = False
        self.rows = []
        self.cur_row = []
        self.cur_cell = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.cur_row = []
        elif tag in ("td", "th"):
            self.in_td = True
            self.cur_cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.in_td:
            self.in_td = False
            self.cur_row.append("".join(self.cur_cell).strip())
        elif tag == "tr" and self.cur_row:
            self.rows.append(self.cur_row)

    def handle_data(self, data):
        if self.in_td:
            self.cur_cell.append(data)


def parse_flow_number(text: str):
    s = text.replace(",", "").replace("$", "").strip()
    if not s or s in ("-", "—", "N/A"):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    try:
        val = float(s)
        return -abs(val) if neg else val
    except ValueError:
        return None


def fetch_bgeometrics_series(endpoint: str) -> dict:
    """使用官方免费版 /v1/ 路径拉取日线序列"""
    url = f"https://bitcoin-data.com/v1/{endpoint}"
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    rows = resp.json()
    result = {}
    for row in rows:
        day_str = row.get("d")
        if not day_str:
            continue
        for k, v in row.items():
            if k not in ("d", "unixTs") and v is not None:
                try:
                    result[day_str[:10]] = float(v)
                    break
                except (ValueError, TypeError):
                    continue
    return result


def fetch_etf_flows() -> list:
    """合并 BGeometrics（历史）与 Farside Investors（最新交易日），单位：百万美元"""
    merged = {}

    # 1. 先拉 BGeometrics 作为基础历史
    try:
        resp = requests.get("https://bitcoin-data.com/v1/etf-flow-btc", headers=HEADERS, timeout=25)
        if resp.status_code == 200:
            rows = resp.json()
            total_keys = {"etfflow", "etf_flow", "total", "netflow", "net_flow", "flow", "etfFlow"}
            ignore_keys = {"d", "unixTs", "unixts", "price", "btcPrice", "btc_price"}
            for row in rows:
                day_str = row.get("d")
                if not day_str:
                    continue
                val = None
                for k, v in row.items():
                    if k.lower() in total_keys and v is not None:
                        try:
                            val = float(v)
                            break
                        except (ValueError, TypeError):
                            pass
                if val is None:
                    nums = []
                    for k, v in row.items():
                        if k not in ignore_keys and v is not None:
                            try:
                                nums.append(float(v))
                            except (ValueError, TypeError):
                                pass
                    if nums:
                        val = sum(nums)
                if val is not None:
                    if abs(val) > 100000:
                        val = val / 1e6
                    merged[day_str[:10]] = round(val, 2)
    except Exception as e:
        print(f"[WARN] BGeometrics ETF 跳过: {e}")

    # 2. 用 cloudscraper 拉取 Farside Investors 覆盖最新交易日
    try:
        import cloudscraper
        scraper = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "mobile": False})
        resp = scraper.get("https://farside.co.uk/btc/", timeout=25)
        print(f"[INFO] Farside 状态码: {resp.status_code}")
        if resp.status_code == 200:
            parser = SimpleTableParser()
            parser.feed(resp.text)
            farside_count = 0
            for r in parser.rows:
                if len(r) < 3:
                    continue
                day_str = None
                for fmt in ("%d %b %Y", "%Y-%m-%d", "%d %B %Y"):
                    try:
                        day_str = datetime.strptime(r[0], fmt).strftime("%Y-%m-%d")
                        break
                    except ValueError:
                        continue
                if not day_str:
                    continue
                total_val = parse_flow_number(r[-1])
                if total_val is not None:
                    merged[day_str] = round(total_val, 2)
                    farside_count += 1
            print(f"[OK] Farside 成功补齐 {farside_count} 个交易日")
    except Exception as e:
        print(f"[WARN] Farside 抓取失败: {e}")

    flows = sorted([[d, v] for d, v in merged.items()], key=lambda x: x[0])
    if flows:
        print(f"[OK] ETF 合并完成，最新日期: {flows[-1]}")
    return flows


def fetch_binance_recent_daily(limit: int = 365) -> dict:
    url = "https://data-api.binance.vision/api/v3/klines"
    params = {"symbol": "BTCUSDT", "interval": "1d", "limit": limit}
    resp = requests.get(url, params=params, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    result = {}
    for k in resp.json():
        day_str = datetime.fromtimestamp(k[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        result[day_str] = float(k[4])
    return result


def fetch_fear_and_greed():
    try:
        resp = requests.get("https://api.alternative.me/fng/?limit=1", headers=HEADERS, timeout=15)
        resp.raise_for_status()
        item = resp.json()["data"][0]
        return {"
