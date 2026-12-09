import json
import math
import os
import sys
from datetime import date, datetime, timezone
import requests

GENESIS_DATE = date(2009, 1, 3)
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")


def fetch_coinmetrics_history(start_time="2018-01-01"):
    """从 CoinMetrics 免费社区 API 拉取 BTC 日线价格、已实现市值、流通量、MVRV"""
    url = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
    params = {
        "assets": "btc",
        "metrics": "PriceUSD,CapRealUSD,SplyCur,CapMVRVCur",
        "frequency": "1d",
        "start_time": start_time,
        "page_size": 10000,
    }
    resp = requests.get(url, params=params, timeout=30)
    resp.raise_for_status()
    rows = resp.json().get("data", [])
    if len(rows) < 250:
        raise ValueError(f"CoinMetrics 返回数据条数异常: {len(rows)}")
    return rows


def fetch_fear_and_greed():
    """拉取恐慌与贪婪指数（免费公开接口）"""
    try:
        resp = requests.get("https://api.alternative.me/fng/?limit=1", timeout=15)
        resp.raise_for_status()
        item = resp.json()["data"][0]
        return {
            "value": int(item["value"]),
            "classification": item["value_classification"],
        }
    except Exception as e:
        print(f"[WARN] Fear & Greed 获取失败: {e}")
        return {"value": None, "classification": "N/A"}


def calc_exp_valuation(day_str: str) -> float:
    """AHR999 指数增长拟合估值: 10^(5.84 * log10(币龄天数) - 17.01)"""
    d = date.fromisoformat(day_str)
    coin_age = (d - GENESIS_DATE).days
    return 10 ** (5.84 * math.log10(coin_age) - 17.01)


def get_cycle_signal(price: float, realized_price: float, ahr999: float, mvrv: float) -> dict:
    """基于核心指标生成自动化周期定位判断"""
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

    rows = fetch_coinmetrics_history("2018-01-01")
    fng = fetch_fear_and_greed()

    prices = []
    history = []

    for r in rows:
        day_str = r["time"][:10]
        if not all(r.get(k) for k in ("PriceUSD", "CapRealUSD", "SplyCur", "CapMVRVCur")):
            continue

        price = float(r["PriceUSD"])
        cap_real = float(r["CapRealUSD"])
        supply = float(r["SplyCur"])
        mvrv = float(r["CapMVRVCur"])
        realized_price = cap_real / supply if supply > 0 else 0.0

        prices.append(price)

        # 凑齐 200 日收盘价后开始计算 AHR999
        if len(prices) >= 200:
            window_200 = prices[-200:]
            geo_mean_200 = math.exp(sum(math.log(p) for p in window_200) / 200.0)
            exp_val = calc_exp_valuation(day_str)
            ahr999 = (price / geo_mean_200) * (price / exp_val)

            # 精简数组格式: [日期, 价格, RealizedPrice, AHR999, MVRV, 200日定投成本]
            history.append([
                day_str,
                round(price, 2),
                round(realized_price, 2),
                round(ahr999, 4),
                round(mvrv, 3),
                round(geo_mean_200, 2),
            ])

    if not history:
        print("[ERROR] 计算后的历史数据为空，终止写入。")
        sys.exit(1)

    last = history[-1]
    prev = history[-2] if len(history) >= 2 else last
    last_exp_val = calc_exp_valuation(last[0])

    # 简单校验防止异常 0 值写入
    if last[1] <= 0 or last[2] <= 0:
        print("[ERROR] 最新数据包含非法数值，终止写入。")
        sys.exit(1)

    latest_payload = {
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "data_date": last[0],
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

    print(f"[OK] 成功更新至 {last[0]} | BTC: ${last[1]} | Realized: ${last[2]} | AHR999: {last[3]} | MVRV: {last[4]}")


if __name__ == "__main__":
    main()
