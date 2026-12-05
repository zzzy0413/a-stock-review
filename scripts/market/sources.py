"""Public market data endpoints used by the A-share review."""

import calendar
import json
import math
import struct
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import requests


BEIJING = timezone(timedelta(hours=8))
CALENDAR_URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"
EASTMONEY_POOL_URL = "https://push2ex.eastmoney.com/"
THS_POOL_URL = "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool"
TARGETS = ("sh000001", "sz399001", "sz399006", "bj899050")
POOL_ENDPOINTS = {
    "zt": ("getTopicZTPool", "fbt:asc"),
    "zb": ("getTopicZBPool", "fbt:asc"),
    "dt": ("getTopicDTPool", "fund:asc"),
}


def now():
    return datetime.now(BEIJING).isoformat(timespec="seconds")


def write_bytes(path, data):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, data):
    write_bytes(
        path,
        json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"),
    )


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class Sources:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "Mozilla/5.0"
        self.last_eastmoney = 0.0

    def get(self, url, params=None, *, referer=None, eastmoney=False, timeout=26):
        if eastmoney:
            time.sleep(max(0, 1.2 - (time.monotonic() - self.last_eastmoney)))
        try:
            response = self.session.get(
                url,
                params=params,
                timeout=timeout,
                headers={"Referer": referer} if referer else None,
            )
            response.raise_for_status()
            return response
        finally:
            if eastmoney:
                self.last_eastmoney = time.monotonic()

    def month(self, month):
        response = self.get(
            CALENDAR_URL, {"month": month}, referer="https://www.szse.cn/"
        )
        obj = response.json()
        rows = obj.get("data")
        if not isinstance(rows, list):
            raise ValueError(f"深交所 {month} 交易日历没有日记录")
        year, number = map(int, month.split("-"))
        days = calendar.monthrange(year, number)[1]
        expected = {f"{month}-{i:02}" for i in range(1, days + 1)}
        if len(rows) != days or {r.get("jyrq") for r in rows} != expected:
            raise ValueError(f"深交所 {month} 交易日历日期不完整")
        if any(str(row.get("jybz")) not in {"0", "1"} for row in rows):
            raise ValueError(f"深交所 {month} 交易状态异常")
        return {"url": response.url, "fetched_at": now(), "response": obj}

    def quote_archive(self, date):
        url = f"https://www.tdx.com.cn/products/data/data/g4day/{date}.zip"
        response = self.get(url, referer="https://www.tdx.com.cn/", timeout=90)
        return response.content, {"url": response.url, "fetched_at": now()}

    def eastmoney_pool(self, date, kind, raw_dir, quotes=None, ths=None):
        endpoint, default_order = POOL_ENDPOINTS[kind]
        rows = {}
        expected = None
        for page_index, order in enumerate((default_order, "amount:desc", "ltsz:asc", "fbt:desc")):
            params = {
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 10000,
                "sort": order,
                "date": date,
            }
            response = self.get(
                EASTMONEY_POOL_URL + endpoint,
                params,
                referer="https://quote.eastmoney.com/",
                eastmoney=True,
            )
            raw = response.json()
            write_json(
                raw_dir / f"{date}_{kind}_{page_index}.json",
                {"url": response.url, "fetched_at": now(), "response": raw},
            )
            data = raw.get("data") or {}
            count = data.get("tc")
            pool = data.get("pool")
            if (
                raw.get("rc") != 0 or not str(data.get("qdate")).isdigit()
                or not isinstance(count, int) or count < 0
                or not isinstance(pool, list)
            ):
                raise ValueError(f"东财 {kind} {date} 未返回匹配日期的有效池")
            if expected is not None and count != expected:
                raise ValueError(f"东财 {kind} {date} 切换排序后总数发生变化")
            expected = count
            for row in pool:
                code = row.get("c")
                if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
                    raise ValueError(f"东财 {kind} {date} 含无效代码")
                if kind == "zt" and (not isinstance(row.get("lbc"), int) or row["lbc"] < 1):
                    raise ValueError(f"东财涨停池 {date} 缺少有效连板高度")
                rows.setdefault(code, row)
            if len(rows) == expected:
                verification = pool_date_check(date, kind, data["qdate"], rows, quotes, ths)
                if verification is None:
                    raise ValueError(f"东财 {kind} {date} 未能交叉核实历史池日期")
                return {
                    "qdate": data["qdate"], "request_date": date, "date_verification": verification,
                    "tc": expected, "pool": list(rows.values()),
                }
            if len(rows) > expected:
                break
        raise ValueError(f"东财 {kind} {date} 去重后 {len(rows)} 条，与接口总数 {expected} 不符")

    def ths_tags(self, date, raw_dir):
        params = {
            "page": 1,
            "limit": 200,
            "date": date,
            "field": "199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004",
            "filter": "HS,GEM2STAR",
            "order_field": "330324",
            "order_type": 0,
        }
        rows = []
        expected = None
        while params["page"] <= 30:
            response = self.get(THS_POOL_URL, params, referer="https://data.10jqka.com.cn/")
            raw = response.json()
            write_json(
                raw_dir / f"{date}_ths_{params['page']}.json",
                {"url": response.url, "fetched_at": now(), "response": raw},
            )
            data = raw.get("data") or {}
            page = data.get("page") or {}
            info = data.get("info")
            count = page.get("total")
            page_count = page.get("count")
            if (
                str(data.get("date")) != date or page.get("page") != params["page"]
                or not isinstance(info, list) or not isinstance(count, int)
                or not isinstance(page_count, int) or not 0 <= page_count <= 30
            ):
                raise ValueError(f"同花顺 {date} 日期、分页或响应格式异常")
            if expected is not None and expected != count:
                raise ValueError(f"同花顺 {date} 分页总数变化")
            expected = count
            rows.extend(info)
            if params["page"] >= page_count:
                if len(rows) != expected or len({row["code"] for row in rows}) != expected:
                    raise ValueError(f"同花顺 {date} 标签缺页或重复")
                return rows
            params["page"] += 1
        raise ValueError(f"同花顺 {date} 超出最大分页范围")


def parse_tdx(raw, date):
    """Decode the vendor daily package and verify that the trading date matches its file names."""
    quotes = {}
    with ZipFile(BytesIO(raw)) as archive:
        for market in ("sh", "sz", "bj"):
            stem = f"{market}{date[2:]}"
            # Older daily packages can predate a dedicated Beijing quote block.
            if market == "bj" and not {f"{stem}.cod", f"{stem}.md1"}.intersection(archive.namelist()):
                continue
            codes = archive.read(f"{stem}.cod")
            quotes_binary = archive.read(f"{stem}.md1")
            if len(codes) % 150 or len(quotes_binary) % 512 or len(codes) // 150 != len(quotes_binary) // 512:
                raise ValueError(f"通达信 {date} {market} 数据块长度不匹配")
            for offset in range(0, len(codes), 150):
                record = codes[offset:offset + 150]
                code = record[:6].decode("ascii")
                index, = struct.unpack_from("<H", record, 32)
                if index >= len(quotes_binary) // 512:
                    raise ValueError(f"通达信 {date} {market} 证券记录越界")
                quote_offset = index * 512
                previous, opening, high, low, close = struct.unpack_from(
                    "<5d", quotes_binary, quote_offset + 4
                )
                volume, = struct.unpack_from("<Q", quotes_binary, quote_offset + 56)
                amount, = struct.unpack_from("<d", quotes_binary, quote_offset + 72)
                if not all(math.isfinite(v) for v in (previous, opening, high, low, close, amount)) or close <= 0:
                    continue
                name = record[40:72].split(b"\0")[0].decode("gbk", errors="replace").strip()
                quotes[market + code] = {
                    "code": code, "market": market, "name": name, "prev_close": previous,
                    "open": opening, "high": high, "low": low, "close": close, "volume": volume,
                    "amount": amount, "pct": 100 * (close / previous - 1) if previous > 0 else None,
                }
    if not all(key in quotes for key in TARGETS[:3]):
        raise ValueError(f"通达信 {date} 缺沪深必需指数")
    return quotes


def pool_date_check(date, kind, provider_date, rows, quotes, ths):
    """For date-filtered history the provider may report its latest date in qdate."""
    if str(provider_date) == date:
        return {"method": "qdate"}
    if rows and quotes:
        compared = 0
        matched = 0
        by_code = {
            row["code"]: row for key, row in quotes.items() if key not in TARGETS
        }
        for code, row in rows.items():
            quote = by_code.get(code)
            if quote is None:
                continue
            close = row.get("p")
            pct = row.get("zdp")
            if not isinstance(close, (float, int)) or not isinstance(pct, (float, int)) or quote.get("pct") is None:
                continue
            compared += 1
            if abs(close / 1000 - quote["close"]) <= .0051 and abs(pct - quote["pct"]) <= .015:
                matched += 1
        if compared >= .8 * len(rows) and compared and matched == compared:
            return {"method": "tdx_close_and_return", "compared": compared, "matched": matched}
    if not rows and ths and str(ths.get("date")) == date:
        count_key = "limit_down_count" if kind == "dt" else "limit_up_count"
        field = "open_num" if kind == "zb" else "num"
        if (ths.get(count_key) or {}).get("today", {}).get(field) == 0:
            return {"method": "ths_zero_count", "field": f"{count_key}.today.{field}"}
    return None
