"""Archive Eastmoney disclosure and flow data and HKEX turnover for a verified period."""

import argparse
import json
import math
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests

from market.sources import BEIJING, Sources, now, read_json, write_json


DATACENTER = "https://datacenter-web.eastmoney.com/api/data/v1/get"
BOARD_SNAPSHOT = "https://82.push2.eastmoney.com/api/qt/clist/get"
BOARD_HISTORY = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
HKEX_STATS = "https://www.hkex.com.hk/Mutual-Market/Stock-Connect/Statistics/Historical-Daily?sc_lang=en"
HKEX_DAILY = "https://www.hkex.com.hk/chi/csm/DailyStat/data_tab_daily_{day}c.js"
NORTHBOUND = {"SSE Northbound", "SZSE Northbound"}
INDUSTRIES = (
    "农林牧渔 基础化工 钢铁 有色金属 电子 家用电器 食品饮料 纺织服饰 轻工制造 "
    "医药生物 公用事业 交通运输 房地产 商贸零售 社会服务 综合 建筑材料 建筑装饰 "
    "电力设备 国防军工 计算机 传媒 通信 银行 非银金融 汽车 机械设备 煤炭 石油石化 环保 美容护理"
).split()
BILLBOARD_REPORTS = {
    "榜单": ("RPT_DAILYBILLBOARD_DETAILSNEW", "TRADE_DATE,SECURITY_CODE,EXPLANATION"),
    "买席": ("RPT_BILLBOARD_DAILYDETAILSBUY", "TRADE_DATE,SECURITY_CODE,BUY"),
    "卖席": ("RPT_BILLBOARD_DAILYDETAILSSELL", "TRADE_DATE,SECURITY_CODE,SELL"),
}
COLLECT_ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError)


def parse_period(path):
    period = read_json(path)
    days = period["trade_days"]
    if not isinstance(days, list) or not days:
        raise ValueError("period.json 缺少已核验的交易日")
    normalized = [date.fromisoformat(day).isoformat() for day in days]
    if days != sorted(set(normalized)):
        raise ValueError("交易日必须为升序、不重复的 YYYY-MM-DD")
    return days


def dc_data(document):
    if document.get("success") is not True:
        raise ValueError("东财数据中心未确认查询成功")
    item = document["result"]
    count, pages = int(item["count"]), int(item["pages"])
    rows = item.get("data")
    if rows is None and count == 0:
        rows = []
    if count < 0 or pages < 0 or not isinstance(rows, list) or (count > 0 and not pages):
        raise ValueError("龙虎榜分页结构异常")
    return count, pages, rows


def push_data(document):
    if document.get("rc") != 0 or not isinstance(document.get("data"), dict):
        raise ValueError("东财行情接口未返回有效数据")
    return document["data"]


def snapshot_date(row):
    stamp = row.get("f124")
    if type(stamp) not in (int, float) or stamp <= 0:
        return None
    return datetime.fromtimestamp(stamp, BEIJING).date().isoformat()


def parse_hkex_daily(text, day):
    if not re.match(r"^\s*(?:var\s+)?tabData\s*=", text):
        raise ValueError("未找到港交所每日数据")
    doc = json.loads(re.sub(r"^\s*(?:var\s+)?tabData\s*=\s*", "", text).strip().rstrip(";"))
    sections = [entry for entry in doc if entry.get("market") in NORTHBOUND]
    if (
        len(sections) != 2
        or {s["market"] for s in sections} != NORTHBOUND
        or not all(s.get("date") == day and str(s.get("tradingDay")) == "1" for s in sections)
    ):
        raise ValueError("港交所北向数据日期、市别或交易标志不匹配")
    totals = {}
    for market in sections:
        table = market["content"][0]["table"]
        fields = dict(zip(table["schema"][0], [row["td"][0][0] for row in table["tr"]]))
        value = float(str(fields["Total Turnover"]).replace(",", ""))
        if value < 0 or not math.isfinite(value):
            raise ValueError("港交所成交额无效")
        totals[market["market"]] = value / 100
    return totals


class FlowCollector:
    def __init__(self, days, output, market, retries, refresh, cached_only):
        self.days = days
        self.output = output
        self.market = market
        self.raw = output / "raw"
        self.raw.mkdir(parents=True, exist_ok=True)
        self.api = Sources()
        self.retries = retries
        self.refresh = refresh
        self.cached_only = cached_only
        self.window = f"{days[0]}_{days[-1]}"
        self.status = {}
        self.denied_hosts = set()

    def fetch(self, key, url, params, parser, *, source):
        cache = self.raw / f"{self.window}_{key}.json"
        eastmoney = source == "eastmoney"
        host = urlsplit(url).netloc
        referer = "https://data.eastmoney.com/" if eastmoney else "https://www.hkex.com.hk/"
        if cache.is_file() and not self.refresh:
            try:
                entry = read_json(cache)
                if entry["request"] == {"url": url, "params": params}:
                    return parser(entry["response"])
            except COLLECT_ERRORS:
                if self.cached_only:
                    raise
        if self.cached_only:
            raise ValueError(f"缺少对应缓存 {cache.name}")
        if host in self.denied_hosts:
            raise ValueError(f"{host} 本轮已返回 HTTP 403，需核实备用源")
        failures = []
        for attempt in range(self.retries):
            try:
                response = self.api.get(url, params, referer=referer, eastmoney=eastmoney, timeout=18)
                payload = response.json() if eastmoney else response.content.decode("utf-8-sig")
                write_json(cache, {
                    "request": {"url": url, "params": params},
                    "url": response.url,
                    "fetched_at": now(),
                    "response": payload,
                })
                return parser(payload)
            except COLLECT_ERRORS as exc:
                failures.append(str(exc))
                if isinstance(exc, requests.HTTPError) and exc.response is not None:
                    if exc.response.status_code == 403:
                        self.denied_hosts.add(host)
                        break
                if attempt + 1 < self.retries:
                    time.sleep(1.5 * (attempt + 1))
        raise ValueError("；".join(failures))

    def save(self, name, result, *, status="ok", **metadata):
        write_json(self.output / f"{name}.json", result)
        self.status[name] = {"status": status, **metadata}
        print(f"{name} {status}", flush=True)

    def collect(self, name, function, *args):
        try:
            function(*args)
        except COLLECT_ERRORS as exc:
            self.save(name, None, status="missing", error=str(exc))

    def billboard(self, label, report, order):
        rows = []
        expected_count = expected_pages = None
        page = 1
        while page == 1 or page <= expected_pages:
            params = {
                "reportName": report,
                "columns": "ALL",
                "filter": f"(TRADE_DATE>='{self.days[0]}')(TRADE_DATE<='{self.days[-1]}')",
                "sortColumns": order,
                "sortTypes": ",".join("1" for _ in order.split(",")),
                "pageSize": 500,
                "pageNumber": page,
                "source": "WEB",
                "client": "WEB",
            }
            count, pages, items = self.fetch(
                f"{label}_{page}", DATACENTER, params, dc_data, source="eastmoney"
            )
            if page == 1:
                expected_count, expected_pages = count, pages
            if (count, pages) != (expected_count, expected_pages):
                raise ValueError("龙虎榜分页总数变化，不能确认完整性")
            rows.extend(items)
            page += 1
        if len(rows) != expected_count:
            raise ValueError(f"龙虎榜声称 {expected_count} 条，实际 {len(rows)} 条")
        unexpected = sorted({x["TRADE_DATE"][:10] for x in rows} - set(self.days))
        if unexpected:
            raise ValueError(f"龙虎榜出现目标交易日以外的记录 {unexpected}")
        exact_identities = {json.dumps(x, sort_keys=True, ensure_ascii=False) for x in rows}
        if len(exact_identities) != len(rows):
            raise ValueError("龙虎榜分页出现完全重复记录，需重新核对覆盖")
        if label == "榜单":
            rows = [
                {k: v for k, v in row.items() if not re.match(r"^D\d+_", k)}
                for row in rows if row.get("SECURITY_TYPE_CODE") == "058001001"
            ]
        else:
            # The seat endpoints cover additional security types. Match by disclosure ID later.
            rows = [
                {k: v for k, v in row.items() if k != "RISE_PROBABILITY_3DAY"}
                for row in rows
            ]
        coverage = {day: sum(r["TRADE_DATE"][:10] == day for r in rows) for day in self.days}
        self.save(label, rows, claimed_raw_count=expected_count, rows_by_day=coverage)

    def boards(self, label, kind):
        rows = {}
        issues = []
        page = 1
        total = None
        dated_rows = []
        while page == 1 or page <= math.ceil(total / 100):
            params = {
                "pz": 100, "pn": page, "po": 1, "np": 1, "fltt": 2, "invt": 2,
                "fid": "f12", "fs": f"m:90+t:{kind}",
                "fields": "f12,f14,f3,f6,f62,f184,f164,f165,f109,f124",
            }
            try:
                data = self.fetch(
                    f"{label}_{page}", BOARD_SNAPSHOT, params, push_data, source="eastmoney"
                )
                batch, declared = data["diff"], int(data["total"])
                if not isinstance(batch, list) or declared <= 0 or not batch:
                    raise ValueError("板块分页结构或总数异常")
                if total is None:
                    total = declared
                elif total != declared:
                    raise ValueError("板块分页声明总数发生变化")
                for row in batch:
                    code = row["f12"]
                    if code in rows:
                        issues.append(f"分页重复板块 {code}")
                    else:
                        rows[code] = row
                if label == "概念" and page == 1:
                    if not any(snapshot_date(row) == self.days[-1] for row in batch):
                        issues.append("当前概念快照与目标交易日不符")
                        break
            except COLLECT_ERRORS as exc:
                issues.append(str(exc))
                break
            page += 1
        for row in rows.values():
            if snapshot_date(row) == self.days[-1]:
                dated_rows.append(row)
        snapshot_matches = not issues and total is not None and len(dated_rows) == total
        source_dates = sorted({day for row in rows.values() if (day := snapshot_date(row))})
        if dated_rows:
            self.save(
                label, dated_rows, status="ok" if snapshot_matches else "partial",
                expected=total, verified=len(dated_rows), source_dates=source_dates, errors=issues,
                five_session_fields_scope="截至目标日的近五个交易日",
            )
        else:
            self.save(
                label, None, status="missing", expected=total, verified=0, source_dates=source_dates,
                errors=issues + ["未获得日期匹配的板块快照"],
            )
        if label == "行业":
            self.industry_history(rows.values())

    def industry_history(self, catalog):
        codes = {entry["f14"]: entry["f12"] for entry in catalog}
        daily = {}
        failures = {}
        for name in INDUSTRIES:
            board = codes.get(name)
            if not board:
                failures[name] = "未取得同层级行业代码"
                continue
            parameters = {
                "lmt": 120, "klt": 101, "secid": f"90.{board}",
                "fields1": "f1,f2,f3,f7", "fields2": "f51,f52,f53,f54,f55,f56", "rtntype": 6,
            }
            try:
                response = self.fetch(
                    f"日资金_{board}", BOARD_HISTORY, parameters, push_data, source="eastmoney"
                )
                if response["code"] != board:
                    raise ValueError("历史资金返回的板块代码不符")
                values = {}
                for line in response["klines"]:
                    record = line.split(",")
                    day = record[0]
                    if day in self.days:
                        amount = float(record[1])
                        if day in values or not math.isfinite(amount):
                            raise ValueError("历史资金日期重复或数值无效")
                        values[day] = amount
                if values:
                    daily[name] = values
                if set(values) != set(self.days):
                    failures[name] = {"缺失交易日": sorted(set(self.days) - set(values))}
            except COLLECT_ERRORS as exc:
                failures[name] = str(exc)
        self.save(
            "行业逐日", daily or None, status="partial" if daily and failures else "ok" if daily else "missing",
            coverage_by_day={day: sum(day in values for values in daily.values()) for day in self.days},
            industry_count=len(INDUSTRIES), errors=failures,
            mapping_scope="当前行业名称与代码映射，历史数值逐日验证。需留意历史分类变更。",
        )

    def turnover(self):
        def verify_unit(document):
            marker = re.search(r'<input[^>]+id="hidTurnoverBuySellRMB"[^>]+>', document)
            if not marker or "RMB mil" not in marker.group():
                raise ValueError("未确认港交所北向交易金额单位")
            return marker.group()

        self.fetch("港交所成交额单位", HKEX_STATS, {}, verify_unit, source="hkex")
        rows = {}
        failures = {}
        for day in self.days:
            url = HKEX_DAILY.format(day=day.replace("-", ""))
            try:
                totals = self.fetch(
                    f"港交所_{day}", url, {},
                    lambda text: parse_hkex_daily(text, day), source="hkex",
                )
                rows[day] = {"url": url, "turnover_cny_100m": totals, "net_cny_100m": None}
            except COLLECT_ERRORS as exc:
                failures[day] = str(exc)
        self.save(
            "北向", rows or None, status="partial" if rows and failures else "ok" if rows else "missing",
            errors=failures, note="成交额为买卖总成交，北向净额数据缺失。",
        )

    def heights(self):
        daily = {}
        failures = {}
        for day in self.days:
            compact = day.replace("-", "")
            try:
                pool = read_json(self.market / f"{compact}_zt.json")
                heights = {row["c"]: row["lbc"] for row in pool["pool"]}
                if str(pool["qdate"]) != compact or len(heights) != len(pool["pool"]) or len(heights) != pool["tc"]:
                    raise ValueError("涨停池日期、去重或总数核验失败")
                daily[day] = heights
            except COLLECT_ERRORS as exc:
                failures[day] = str(exc)
        self.save(
            "高度", daily or None, status="partial" if daily and failures else "ok" if daily else "missing",
            errors=failures,
        )

    def run(self):
        for label, (report, order) in BILLBOARD_REPORTS.items():
            self.collect(label, self.billboard, label, report, order)
        self.collect("行业", self.boards, "行业", 2)
        self.collect("概念", self.boards, "概念", 3)
        self.collect("北向", self.turnover)
        self.heights()
        write_json(self.output / "采集日志.json", {
            "trade_days": self.days,
            "updated_at": now(),
            "items": self.status,
        })
        return all(item["status"] == "ok" for item in self.status.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", type=Path, required=True, help="市场采集生成的 period.json")
    parser.add_argument("--output", type=Path, required=True, help="报告的资金数据目录")
    parser.add_argument("--retries", type=int, default=2)
    cache = parser.add_mutually_exclusive_group()
    cache.add_argument("--refresh", action="store_true", help="重新请求原始数据")
    cache.add_argument("--cached-only", action="store_true", help="只读目标目录的已有原始缓存")
    args = parser.parse_args()
    if not 1 <= args.retries <= 3:
        parser.error("--retries 需在 1 至 3 之间")
    try:
        days = parse_period(args.period)
    except COLLECT_ERRORS as exc:
        parser.error(str(exc))
    collector = FlowCollector(
        days, args.output, args.period.parent, args.retries, args.refresh, args.cached_only,
    )
    return 0 if collector.run() else 2


if __name__ == "__main__":
    sys.exit(main())

