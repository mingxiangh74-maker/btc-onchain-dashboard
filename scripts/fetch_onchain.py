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
    """拉取美国比特币现货 ETF 每日净流向（单位：百万美元）"""
    # 方案 1：BGeometrics 官方免费接口 /v1/etf-flow-btc
    try:
        url = "https://bitcoin-data.com/v1/etf-flow-btc"
        resp = requests.get(url, headers=HEADERS, timeout=25)
        print(f"[INFO] BGeometrics ETF 状态码: {resp.status_code}")
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list) and rows:
                print(f"[INFO] ETF 返回字段示例: {list(rows[-1].keys())}")
                flows = []
                total_keys = {"etfflow", "etf_flow", "total", "netflow", "net_flow", "flow", "etfFlow"}
                ignore_keys = {"d", "unixTs", "unixts", "price", "btcPrice", "btc_price"}

                for row in rows:
                    day_str = row.get("d")
                    if not day_str:
                        continue

                    val = None
                    # 1) 优先查找总净流向字段
                    for k, v in row.items():
                        if k.lower() in total_keys and v is not None:
                            try:
                                val = float(v)
                                break
                            except (ValueError, TypeError):
                                pass

                    # 2) 若返回的是各机构明细（如 IBIT/FBTC/GBTC），自动求和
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
                        # 若接口返回的是原始美元金额（如 539200000），自动换算为百万美元
                        if abs(val) > 100000:
                            val = val / 1e6
                        flows.append([day_str[:10], round(val, 2)])

                if flows:
                    flows.sort(key=lambda x: x[0])
                    print(f"[OK] ETF 数据来自 BGeometrics，共 {len(flows)} 条，最新: {flows[-1]}")
                    return flows
    except Exception as e:
        print(f"[WARN] BGeometrics ETF 拉取异常: {e}")

    # 方案 2：Farside Investors 兜底
    try:
        resp = requests.get("https://farside.co.uk/btc/", headers=HEADERS, timeout=25)
        print(f"[INFO] Farside 状态码: {resp.status_code}")
        resp.raise_for_status()
        parser = SimpleTableParser()
        parser.feed(resp.text)

        flows = []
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
                flows.append([day_str, round(total_val, 2)])

        if flows:
            flows.sort(key=lambda x: x[0])
            print(f"[OK] ETF 数据来自 Farside，共 {len(flows)} 条，最新: {flows[-1]}")
            return flows
    except Exception as e:
        print(f"[WARN] Farside 兜底跳过: {e}")

    return []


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
        return {"value": int(item["value"]), "classification": item["value_classification"]}
    except Exception:
        return {"value": None, "classification": "N/A"}


def calc_exp_valuation(day_str: str) -> float:
    d = date.fromisoformat(day_str)
    coin_age = (d - GENESIS_DATE).days
    return 10 ** (5.84 * math.log10(coin_age) - 17.01)


def get_cycle_signal(price: float, realized_price: float, ahr999: float, mvrv: float) -> dict:
    if ahr999 < 0.30 or mvrv < 0.90:
        return {
            "stage": "极端低估 / 深熊走廊",
            "level": "extreme_undervalued",
            "summary": "价格跌破全网持仓成本或进入跨周期极端低估带，适合分批左侧观察。",
        }
    elif ahr999 < 0.45 or mvrv < 1.05:
        return {
            "stage": "左侧抄底观察带",
            "level": "undervalued",
            "summary": "AHR999 低于 0.45 或逼近全网 UTXO 均价，盈亏比逐步显现。",
        }
    elif ahr999 < 1.20:
        return {
            "stage": "常规定投区间",
            "level": "dca",
            "summary": "估值处于历史中低分位，适合按纪律执行定期定额配置。",
        }
    elif mvrv < 2.80:
        return {
            "stage": "牛市中继 / 持仓观察",
            "level": "neutral",
            "summary": "市场处于趋势扩张期，停止盲目追高，关注筹码获利派发节奏。",
        }
    else:
        return {
            "stage": "过热风险带",
            "level": "overheated",
            "summary": "MVRV 处于高位，全网浮盈丰厚，需警惕阶段性派发与去杠杆回撤。",
        }


def main():
    os.makedirs(DATA_DIR, exist_ok=True)

    # 仅请求 3 个 BGeometrics 接口（MVRV 本地用 price/realized_price 计算，节省配额）
    price_map = fetch_bgeometrics_series("btc-price")
    realized_map = fetch_bgeometrics_series("realized-price")
    etf_flows = fetch_etf_flows()

    binance_prices = fetch_binance_recent_daily(365)
    fng = fetch_fear_and_greed()

    price_map.update(binance_prices)
    all_dates = sorted(d for d in price_map.keys() if d >= "2018-01-01")
    if len(all_dates) < 250:
        print("[ERROR] 有效价格日期不足")
        sys.exit(1)

    prices = []
    history = []
    last_known_realized = None
    last_onchain_date = None

    for day_str in all_dates:
        price = price_map[day_str]
        if price <= 0:
            continue

        if day_str in realized_map and realized_map[day_str] > 0:
            last_known_realized = realized_map[day_str]
            last_onchain_date = day_str

        if last_known_realized is None:
            continue

        mvrv = price / last_known_realized
        prices.append(price)

        if len(prices) >= 200:
            window_200 = prices[-200:]
            geo_mean_200 = math.exp(sum(math.log(p) for p in window_200) / 200.0)
            exp_val = calc_exp_valuation(day_str)
            ahr999 = (price / geo_mean_200) * (price / exp_val)

            history.append([
                day_str,
                round(price, 2),
                round(last_known_realized, 2),
                round(ahr999, 4),
                round(mvrv, 3),
                round(geo_mean_200, 2),
            ])

    if not history:
        sys.exit(1)

    last = history[-1]
    prev = history[-2] if len(history) >= 2 else last
    last_exp_val = calc_exp_valuation(last[0])

    etf_recent_30d = etf_flows[-30:] if etf_flows else []
    etf_latest_date = etf_recent_30d[-1][0] if etf_recent_30d else None
    etf_latest_flow_m = etf_recent_30d[-1][1] if etf_recent_30d else None
    etf_7d_flow_m = round(sum(x[1] for x in etf_flows[-7:]), 2) if etf_flows else None

    latest_payload = {
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "data_date": last[0],
        "onchain_sync_date": last_onchain_date,
        "metrics": {
            "price_usd": last[1],
            "price_change_1d_pct": round((last[1] - prev[1]) / prev[1] * 100, 2),
            "realized_price": last[2],
            "ahr999": last[3],
            "mvrv": last[4],
            "dca_200d_cost": last[5],
            "exp_valuation": round(last_exp_val, 2),
            "fear_greed_value": fng["value"],
            "fear_greed_label": fng["classification"],
            "etf_latest_date": etf_latest_date,
            "etf_latest_flow_m": etf_latest_flow_m,
            "etf_7d_flow_m": etf_7d_flow_m,
        },
        "etf_recent_30d": etf_recent_30d,
        "signal": get_cycle_signal(last[1], last[2], last[3], last[4]),
    }

    with open(os.path.join(DATA_DIR, "latest.json"), "w", encoding="utf-8") as f:
        json.dump(latest_payload, f, ensure_ascii=False, indent=2)

    with open(os.path.join(DATA_DIR, "history.json"), "w", encoding="utf-8") as f:
        json.dump(history, f, separators=(",", ":"))

    print(f"[OK] 更新至 {last[0]} | BTC: ${last[1]} | ETF({etf_latest_date}): {etf_latest_flow_m}M")


if __name__ == "__main__":
    main()
