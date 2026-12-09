import json
import math
import os
import sys
from datetime import date, datetime, timezone
import requests

GENESIS_DATE = date(2009, 1, 3)
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; BTCOnchainDashboard/1.0)",
    "Accept": "application/json",
}


def fetch_bgeometrics_series(endpoint: str) -> dict:
    """从 BGeometrics 拉取历史链上序列，返回 {日期: 数值}"""
    url = f"https://bitcoin-data.com/api/v1/{endpoint}"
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


def fetch_binance_recent_daily(limit: int = 365) -> dict:
    """从 Binance 公开镜像拉取最近日线收盘价，确保日期永远最新"""
    url = "https://data-api.binance.vision/api/v3/klines"
    params = {"symbol": "BTCUSDT", "interval": "1d", "limit": limit}
    resp = requests.get(url, params=params, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    result = {}
    for k in resp.json():
        day_str = datetime.fromtimestamp(k[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        result[day_str] = float(k[4])  # 收盘价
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

    price_map = fetch_bgeometrics_series("btc-price")
    realized_map = fetch_bgeometrics_series("realized-price")
    mvrv_map = fetch_bgeometrics_series("mvrv")
    binance_prices = fetch_binance_recent_daily(365)
    fng = fetch_fear_and_greed()

    # 用 Binance 最新日线覆盖并补齐最近日期的收盘价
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

        # 优先使用接口 MVRV，滞后日期用 最新价 / 最新 Realized Price 动态估算
        mvrv = mvrv_map.get(day_str) or (price / last_known_realized)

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
        },
        "signal": get_cycle_signal(last[1], last[2], last[3], last[4]),
    }

    with open(os.path.join(DATA_DIR, "latest.json"), "w", encoding="utf-8") as f:
        json.dump(latest_payload, f, ensure_ascii=False, indent=2)

    with open(os.path.join(DATA_DIR, "history.json"), "w", encoding="utf-8") as f:
        json.dump(history, f, separators=(",", ":"))

    print(f"[OK] 日线已更新至 {last[0]} (链上基准: {last_onchain_date}) | BTC: ${last[1]} | AHR999: {last[3]}")


if __name__ == "__main__":
    main()
