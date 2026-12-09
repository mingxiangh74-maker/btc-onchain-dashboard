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
    """从 BGeometrics (bitcoin-data.com) 免费公开接口拉取日线序列，返回 {日期: 数值}"""
    url = f"https://bitcoin-data.com/api/v1/{endpoint}"
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list) or len(rows) < 250:
        raise ValueError(f"{endpoint} 返回数据异常: {len(rows) if isinstance(rows, list) else type(rows)}")

    result = {}
    for row in rows:
        day_str = row.get("d")
        if not day_str:
            continue
        # 自动提取除日期与时间戳外的指标数值字段
        val = None
        for k, v in row.items():
            if k not in ("d", "unixTs") and v is not None:
                try:
                    val = float(v)
                    break
                except (ValueError, TypeError):
                    continue
        if val is not None:
            result[day_str[:10]] = val
    return result


def fetch_fear_and_greed():
    """拉取恐慌与贪婪指数（免费公开接口）"""
    try:
        resp = requests.get("https://api.alternative.me/fng/?limit=1", headers=HEADERS, timeout=15)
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

    print("正在拉取 BGeometrics 链上日线数据...")
    price_map = fetch_bgeometrics_series("btc-price")
    realized_map = fetch_bgeometrics_series("realized-price")
    mvrv_map = fetch_bgeometrics_series("mvrv")
    fng = fetch_fear_and_greed()

    # 取三个序列共有的日期，从 2018-01-01 开始按时间排序
    common_dates = sorted(
        d for d in (price_map.keys() & realized_map.keys() & mvrv_map.keys())
        if d >= "2018-01-01"
    )

    if len(common_dates) < 250:
        print(f"[ERROR] 合并后的有效日期不足: {len(common_dates)}")
        sys.exit(1)

    prices = []
    history = []

    for day_str in common_dates:
        price = price_map[day_str]
        realized_price = realized_map[day_str]
        mvrv = mvrv_map[day_str]
        if price <= 0 or realized_price <= 0:
            continue

        prices.append(price)

        if len(prices) >= 200:
            window_200 = prices[-200:]
            geo_mean_200 = math.exp(sum(math.log(p) for p in window_200) / 200.0)
            exp_val = calc_exp_valuation(day_str)
            ahr999 = (price / geo_mean_200) * (price / exp_val)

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
