"""Calculate reproducible market measures and write daily stock CSVs from archives."""

import argparse
import csv
import math
from statistics import mean
from pathlib import Path

from sources import TARGETS, pool_date_check, read_json, write_json


def ashares(quote):
    market, code = quote["market"], quote["code"]
    prefixes = {
        "sh": ("600", "601", "603", "605", "688", "689"),
        "sz": ("000", "001", "002", "003", "300", "301", "302"),
        "bj": ("43", "83", "87", "920"),
    }
    return code.isdigit() and len(code) == 6 and code.startswith(prefixes.get(market, ()))


def load_day(directory, day):
    def read(kind):
        path = directory / f"{day}_{kind}.json"
        return read_json(path) if path.is_file() else None

    quotes = read("tdx")
    ths_data = read("ths_pages")
    ths_first = ths_data[0] if ths_data else None
    pools = {}
    for kind in ("zt", "zb", "dt"):
        result = read(kind)
        if result is None:
            pools[kind] = None
            continue
        rows = result["pool"]
        if kind == "zt":
            merged = read("zt_merged")
            if merged is not None:
                rows = merged
        rows = {row["c"]: row for row in rows}
        valid_date = result.get("request_date") == day and result.get("date_verification")
        if not valid_date:
            valid_date = pool_date_check(day, kind, result["qdate"], rows, quotes, ths_first)
        if not valid_date or len(rows) != result["tc"]:
            pools[kind] = None
        else:
            pools[kind] = rows
    ths = read("ths")
    return {
        "indices": {code: quotes.get(code) for code in TARGETS} if quotes is not None else {},
        "prices": {quote["code"]: quote for quote in quotes.values() if ashares(quote)}
        if quotes is not None else None,
        "tags": {row["code"]: row for row in ths} if ths is not None else None,
        **pools,
    }


def promotion(day, previous_codes):
    if previous_codes is None:
        return {"wins": None, "n": None, "cov": None, "avg": None, "rate": None}
    prices = day["prices"]
    returns = None if prices is None else [
        prices[code]["pct"] for code in previous_codes
        if code in prices and prices[code].get("pct") is not None
    ]
    wins = len(previous_codes & day["zt"].keys()) if day["zt"] is not None else None
    return {
        "wins": wins,
        "n": len(previous_codes),
        "cov": len(returns) if returns is not None else None,
        "avg": mean(returns) if returns else None,
        "rate": wins / len(previous_codes) if previous_codes and wins is not None else None,
    }


def volume(day):
    indices = day["indices"]
    if not all(indices.get(code) for code in TARGETS[:2]):
        return None
    return sum(indices[code]["amount"] for code in TARGETS[:2]) / 1e8


def highest(pool):
    if pool is None:
        return None
    return max((row["lbc"] for row in pool.values()), default=0)


def inspect(day, previous):
    prices, sealed, broken, down = (day[name] for name in ("prices", "zt", "zb", "dt"))
    stocks = None if prices is None else [
        quote for quote in prices.values() if quote.get("pct") is not None and quote["volume"] > 0
    ]
    up = None if stocks is None else sum(quote["pct"] > .001 for quote in stocks)
    falling = None if stocks is None else sum(quote["pct"] < -.001 for quote in stocks)
    up_count = len(sealed) if sealed is not None else None
    broken_count = len(broken) if broken is not None else None
    covered = len(stocks) if stocks is not None else None
    height = highest(sealed)
    promot = promotion(day, previous["zt"].keys() if previous["zt"] is not None else None)
    seal = None
    if up_count is not None and broken_count is not None and up_count + broken_count:
        seal = up_count / (up_count + broken_count)
    score = None
    if covered and seal is not None and promot["rate"] is not None and height is not None:
        score = round(30 * up / covered + 25 * seal + 25 * promot["rate"] + 20 * min(height / 7, 1))
    today_volume = volume(day)
    previous_volume = volume(previous)
    return {
        "up": up,
        "down": falling,
        "flat": covered - up - falling if covered is not None else None,
        "covered": covered,
        "zt": up_count,
        "zb": broken_count,
        "dt": len(down) if down is not None else None,
        "h": height,
        "consecutive": sum(q["lbc"] > 1 for q in sealed.values()) if sealed is not None else None,
        "score": score,
        "seal": seal,
        "volume": today_volume,
        "deltaVolume": today_volume - previous_volume
        if today_volume is not None and previous_volume is not None else None,
        "pro": promot,
        "tagged": sum(bool((day["tags"].get(code) or {}).get("reason_type")) for code in sealed)
        if sealed is not None and day["tags"] is not None else None,
    }


def theme_pool(day, terms):
    if day["zt"] is None or day["tags"] is None:
        return None
    if day["zt"] and not any(day["tags"].get(code, {}).get("reason_type") for code in day["zt"]):
        return None
    result = {}
    for code, quote in day["zt"].items():
        reason = (day["tags"].get(code, {}).get("reason_type") or "").lower()
        if any(term in reason for term in terms):
            result[code] = quote
    return result


def theme_summary(theme, primary_days, previous, final_day):
    terms = tuple(term.lower() for term in theme["tags"])
    pools = [theme_pool(day, terms) for day in primary_days]
    counts = [len(pool) if pool is not None else None for pool in pools]
    prior = theme_pool(previous, terms)
    promotions = promotion(final_day, prior.keys() if prior is not None else None)
    leaders = None if pools[-1] is None else sorted(
        pools[-1].values(), key=lambda row: (-row["lbc"], row.get("fbt") or 999999, row["c"])
    )
    score = None
    if all(count is not None for count in counts) and prior is not None:
        # Only stocks with reported reasons enter the theme sample. Coverage is in stats.tagged.
        # Compare the last day's breadth and height with cross-session activity and promotion.
        score = round(
            4 * min(math.log2(1 + counts[-1]) / 7, 1)
            + 2 * sum(bool(count) for count in counts) / len(counts)
            + 2 * (promotions["rate"] or 0)
            + 2 * min((leaders[0]["lbc"] if leaders else 0) / 6, 1),
            1,
        )
    return {
        "counts": counts,
        "pro": promotions,
        "leader": [[row["c"], row["n"], row["lbc"]] for row in leaders[:4]]
        if leaders is not None else None,
        "score": score,
    }


def ladder(day):
    pool = day["zt"]
    if pool is None:
        return None
    return {
        str(height): [[row["c"], row["n"]] for row in pool.values() if row["lbc"] == height]
        for height in range(2, max(highest(pool), 6) + 1)
    }


def build_summary(period, data, definitions):
    day_keys = [day.replace("-", "") for day in period["trade_days"]]
    base_key = period["baseline"].replace("-", "")
    prev_keys = [base_key, *day_keys[:-1]]
    base, final = data[base_key], data[day_keys[-1]]
    stats = {day: inspect(data[day], data[previous]) for day, previous in zip(day_keys, prev_keys)}
    themes = {
        theme["name"]: theme_summary(theme, [data[day] for day in day_keys], data[prev_keys[-1]], final)
        for theme in definitions
    }
    indices = {}
    for key in TARGETS:
        first = base["indices"].get(key)
        last = final["indices"].get(key)
        indices[key] = 100 * (last["close"] / first["close"] - 1) if first and last and first["close"] else None
    amounts = [volume(data[day]) for day in day_keys]
    stock_counts = {
        day: None if data[day]["prices"] is None else len(data[day]["prices"])
        for day in day_keys
    }
    prior_dates = [day.replace("-", "") for day in period.get("history_days", [])]
    # Only a whole preceding calendar trading week is comparable with the current weekly total.
    comparison = [day.replace("-", "") for day in period.get("comparison_days", [])]
    previous_amounts = [volume(data[day]) if day in prior_dates else None for day in comparison]
    return {
        "period": period,
        "stats": stats,
        "themes": themes,
        "themeDefinitions": definitions,
        "indices": indices,
        "dailyIndices": {day: data[day]["indices"] for day in [base_key, *day_keys]},
        "ladder": ladder(final),
        "dailyLadder": {day: ladder(data[day]) for day in day_keys},
        "weeklyAmount": sum(amounts) if all(value is not None for value in amounts) else None,
        "priorWeeklyAmount": sum(previous_amounts)
        if previous_amounts and all(value is not None for value in previous_amounts) else None,
        "stockRows": sum(value for value in stock_counts.values() if value is not None),
        "stockCounts": stock_counts,
    }


def seal_time(value):
    if not isinstance(value, int) or not 0 < value < 240000:
        return ""
    hour, minute_second = divmod(value, 10000)
    minute, second = divmod(minute_second, 100)
    return f"{hour:02}:{minute:02}:{second:02}"


CSV_HEADERS = (
    "交易日", "市场", "代码", "名称", "昨收", "开", "高", "低", "收", "涨跌幅%",
    "成交量_股", "成交额_元", "池状态", "连板", "首封", "末封", "封单_元", "换手率%",
    "同花顺涨停原因",
)


def write_details(directory, day, data):
    prices = data["prices"]
    if prices is None:
        return
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"{day}_全部股票.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(CSV_HEADERS)
        for code, quote in sorted(prices.items(), key=lambda item: (item[1]["market"], item[0])):
            sealed = (data["zt"] or {}).get(code, {})
            broken = (data["zb"] or {}).get(code, {})
            down = (data["dt"] or {}).get(code, {})
            tag = (data["tags"] or {}).get(code, {})
            state = ""
            if sealed:
                state = "涨停"
            elif broken:
                state = "收盘炸板"
            elif down:
                state = "跌停"
            elif not quote["volume"]:
                state = "停牌或无成交"
            elif any(data[pool] is None for pool in ("zt", "zb", "dt")):
                state = "数据缺失"
            writer.writerow((
                day, quote["market"], code, quote["name"], quote["prev_close"],
                quote["open"], quote["high"], quote["low"], quote["close"],
                round(quote["pct"], 4) if quote.get("pct") is not None else "数据缺失",
                quote["volume"], round(quote["amount"], 2), state, sealed.get("lbc", ""),
                seal_time((sealed or broken).get("fbt")), seal_time(sealed.get("lbt")),
                sealed.get("fund", ""), (sealed or broken or down).get("hs", ""),
                tag.get("reason_type", "") or ("数据缺失" if sealed else ""),
            ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--details", type=Path)
    parser.add_argument(
        "--themes", type=Path, default=Path(__file__).with_name("themes.json"),
        help='题材定义 JSON 数组，元素含 "name" 和 "tags"，默认使用同目录 themes.json',
    )
    args = parser.parse_args()
    period = read_json(args.input / "period.json")
    if not period.get("trade_days"):
        parser.error("period.json 没有经过日历确认的交易日")
    definitions = read_json(args.themes)
    if not isinstance(definitions, list) or any(
        not isinstance(theme, dict) or not isinstance(theme.get("name"), str) or not theme["name"].strip()
        or not isinstance(theme.get("tags"), list) or not theme["tags"]
        or any(not isinstance(tag, str) or not tag.strip() for tag in theme["tags"])
        for theme in definitions
    ):
        parser.error("--themes 的每个项目须提供非空 name 和文本 tags 列表")
    days = dict.fromkeys([*period.get("history_days", []), period["baseline"], *period["trade_days"]])
    data = {day.replace("-", ""): load_day(args.input, day.replace("-", "")) for day in days}
    summary = build_summary(period, data, definitions)
    write_json(args.input / "市场摘要.json", summary)
    if args.details:
        for day in period["trade_days"]:
            key = day.replace("-", "")
            write_details(args.details, key, data[key])
    print(f"市场摘要：{len(period['trade_days'])} 个交易日，{summary['stockRows']} 条可用逐股记录。")


if __name__ == "__main__":
    main()
