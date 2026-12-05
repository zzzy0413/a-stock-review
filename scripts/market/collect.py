"""Collect market evidence for an explicit Beijing-date interval."""

import argparse
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zipfile import BadZipFile

from sources import BEIJING, TARGETS, Sources, now, parse_tdx, read_json, write_bytes, write_json


KINDS = {
    "prices": ("tdx",),
    "pools": ("zt", "zb", "dt"),
    "tags": ("ths",),
}


def requested_period(api, start, end, history_days, compare_week=False):
    months = {}

    def is_open(day):
        month = day.isoformat()[:7]
        if month not in months:
            months[month] = api.month(month)
        return any(
            row["jyrq"] == day.isoformat() and str(row["jybz"]) == "1"
            for row in months[month]["response"]["data"]
        )

    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    trade_days = [day for day in days if is_open(day)]
    if not trade_days:
        return None, months

    history = []
    day = trade_days[0]
    for _ in range(90):
        day -= timedelta(days=1)
        if is_open(day):
            history.append(day.isoformat())
        if len(history) == history_days:
            break
    if len(history) != history_days:
        raise ValueError("无法从深交所日历核实足够的基准和历史交易日")

    comparison_days = []
    if compare_week:
        monday = start - timedelta(days=start.weekday())
        comparison_days = [
            day.isoformat() for i in range(7)
            if is_open(day := monday - timedelta(days=7 - i))
        ]

    next_trade_day = None
    next_day_error = None
    for i in range(1, 32):
        day = trade_days[-1] + timedelta(days=i)
        try:
            if is_open(day):
                next_trade_day = day.isoformat()
                break
        except (ValueError, OSError) as exc:
            next_day_error = str(exc)
            break
    if next_trade_day is None and next_day_error is None:
        next_day_error = "已查询范围内未确认下一交易日"
    period = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "timezone": "Asia/Shanghai",
        "trade_days": [day.isoformat() for day in trade_days],
        "baseline": history[0],
        "history_days": sorted(set(history + comparison_days)),
        "comparison_days": comparison_days,
        "next_trade_day": next_trade_day,
        "next_trade_day_error": next_day_error,
    }
    return period, months


def collect_kind(api, day, kind, raw_dir, refresh):
    if kind == "tdx":
        package = raw_dir / f"{day}_tdx.zip"
        source = raw_dir / f"{day}_tdx_source.json"
        if not refresh and package.is_file() and source.is_file():
            try:
                return parse_tdx(package.read_bytes(), day)
            except (OSError, ValueError, KeyError, BadZipFile):
                pass
        content, metadata = api.quote_archive(day)
        data = parse_tdx(content, day)
        write_bytes(package, content)
        write_json(source, metadata)
        return data
    if kind == "ths":
        return api.ths_tags(day, raw_dir)
    quote_file = raw_dir.parent / f"{day}_tdx.json"
    tag_page = raw_dir / f"{day}_ths_1.json"
    quotes = read_json(quote_file) if quote_file.is_file() else None
    ths = read_json(tag_page)["response"].get("data") if tag_page.is_file() else None
    return api.eastmoney_pool(day, kind, raw_dir, quotes, ths)


def cached_archive(path, day, kind):
    if not path.is_file():
        return None
    try:
        value = read_json(path)
        if kind == "tdx":
            return value if all(key in value for key in TARGETS[:3]) else None
        if kind == "ths":
            return value if isinstance(value, list) and all("code" in row for row in value) else None
        rows = value["pool"]
        valid_date = str(value["qdate"]) == day or (
            value.get("request_date") == day and value.get("date_verification") is not None
        )
        if valid_date and len({row["c"] for row in rows}) == len(rows) == value["tc"]:
            return value
    except (OSError, TypeError, KeyError, ValueError):
        return None
    return None


def save_period(output, period, months):
    output.mkdir(parents=True, exist_ok=True)
    for month, reference in months.items():
        write_json(output / f"{month}_交易日历.json", reference)
    write_json(output / "period.json", period)


def collect(output, period, api, kinds, retries, refresh):
    raw_dir = output / "raw"
    raw_dir.mkdir(exist_ok=True)
    outcomes = {}
    for iso_day in period["history_days"] + period["trade_days"]:
        day = iso_day.replace("-", "")
        for kind in kinds:
            archive = output / f"{day}_{kind}.json"
            key = f"{day}_{kind}"
            cached = cached_archive(archive, day, kind)
            status = "cached" if cached is not None and not refresh else "missing"
            if status != "cached":
                attempts = []
                for attempt in range(retries):
                    try:
                        value = collect_kind(api, day, kind, raw_dir, refresh)
                        write_json(archive, value)
                        status = "ok"
                        break
                    except Exception as exc:
                        attempts.append(str(exc))
                        if attempt + 1 < retries:
                            time.sleep(1.5 * (attempt + 1))
                if status == "missing" and cached is not None:
                    status = "cached_after_retry"
                outcomes[key] = {"status": status, "errors": attempts}
            else:
                outcomes[key] = {"status": status}
            print(f"{key} {status}", flush=True)
    log_path = output / "采集日志.json"
    previous = read_json(log_path).get("items", {}) if log_path.is_file() else {}
    previous.update(outcomes)
    write_json(log_path, {"updated_at": now(), "items": previous})
    return all(item["status"] != "missing" for item in outcomes.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--history-days", type=int, default=1)
    parser.add_argument("--compare-week", action="store_true", help="同时采集前一自然周，用于周成交比较")
    parser.add_argument("--only", nargs="+", choices=KINDS, default=list(KINDS))
    parser.add_argument("--calendar-only", action="store_true")
    parser.add_argument("--retries", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--refresh", action="store_true", help="重新取数，失败时保留合格的既有归档")
    args = parser.parse_args()
    local_now = datetime.now(BEIJING)
    if not args.start <= args.end <= local_now.date():
        parser.error("日期必须为已到达的北京时间日期，且 --start 不晚于 --end")
    if not 1 <= args.history_days <= 30:
        parser.error("--history-days 必须在 1 至 30 之间")
    api = Sources()
    period, months = requested_period(api, args.start, args.end, args.history_days, args.compare_week)
    if period is None:
        print("休市：指定范围无交易日。")
        return 0
    if (
        not args.calendar_only
        and period["trade_days"][-1] == local_now.date().isoformat()
        and local_now.hour < 15
    ):
        parser.error("当日尚未收盘，请在北京时间15:00后取盘后数据")
    save_period(args.output, period, months)
    if args.calendar_only:
        return 0
    selected = {kind for group in args.only for kind in KINDS[group]}
    kinds = [kind for kind in ("tdx", "ths", "zt", "zb", "dt") if kind in selected]
    complete = collect(args.output, period, api, kinds, args.retries, args.refresh)
    return 0 if complete else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as error:
        sys.exit(f"数据缺失：{error}")
