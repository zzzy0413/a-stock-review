"""Archive public news, CNINFO disclosures and selected primary releases."""

import argparse
import json
import re
import time
import uuid
from datetime import date, datetime, time as clock, timedelta, timezone
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests


BEIJING = timezone(timedelta(hours=8))
CNINFO = 'https://www.cninfo.com.cn'
NEWS_URL = 'https://np-weblist.eastmoney.com/comm/web/getFastNewsList'
CNINFO_HEADERS = {'Referer': CNINFO + '/new/disclosure', 'Origin': CNINFO}
NEWS_HEADERS = {'Referer': 'https://kuaixun.eastmoney.com/'}


def now():
    return datetime.now(BEIJING)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def request(session, url, method='GET', **kwargs):
    """Retry transient failures once. Treat a denial as a failed source."""
    for attempt in range(2):
        try:
            response = session.request(method, url, timeout=(8, 20), **kwargs)
            if attempt == 0 and response.status_code in (429, 500, 502, 503, 504):
                time.sleep(3)
                continue
            response.raise_for_status()
            return response
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise
            time.sleep(2)


def archive_json(response, path, query=None):
    try:
        content = response.json()
    except ValueError:
        path.with_suffix('.response').write_bytes(response.content)
        write_json(path, {'url': response.url, 'fetched_at': now().isoformat(),
                          'query': query, 'error': '响应不是 JSON'})
        raise
    write_json(path, {'url': response.url, 'fetched_at': now().isoformat(),
                      'query': query, 'response': content})
    return content


def headlines(session, raw, start_at, cutoff, max_pages):
    selected = {}
    cursor = ''
    cursors = set()
    oldest = newest = None
    error = None
    page_count = 0
    try:
        for page in range(1, max_pages + 1):
            params = {'client': 'web', 'biz': 'web_724', 'fastColumn': '102',
                      'sortEnd': cursor, 'pageSize': '100', 'req_trace': str(uuid.uuid4())}
            response = request(session, NEWS_URL, params=params, headers=NEWS_HEADERS)
            content = archive_json(response, raw / f'快讯_{page:03d}.json')
            page_count = page
            data = content.get('data') or {}
            rows = data.get('fastNewsList')
            if not isinstance(rows, list) or not rows:
                raise ValueError('未返回有效快讯列表，窗口覆盖未确认')
            page_times = []
            for row in rows:
                published_at = datetime.fromisoformat(row['showTime'])
                if published_at.tzinfo is None:
                    published_at = published_at.replace(tzinfo=BEIJING)
                page_times.append(published_at)
                if start_at <= published_at <= cutoff:
                    selected[str(row['code'])] = row
            oldest = min(min(page_times), oldest or min(page_times))
            newest = max(max(page_times), newest or max(page_times))
            if oldest < start_at:
                break
            cursor = str(data.get('sortEnd') or '')
            if not cursor or cursor in cursors:
                raise ValueError('翻页游标缺失或重复，无法继续确认覆盖')
            cursors.add(cursor)
            time.sleep(1.1)
        else:
            error = '达到快讯页数上限，未追溯到目标起点'
    except (ValueError, KeyError, TypeError, AttributeError, requests.RequestException) as exc:
        error = str(exc)
    return {'status': '部分覆盖' if error and page_count else '数据缺失' if error else '已覆盖起点',
            'pages': page_count, 'oldest_fetched': oldest.isoformat() if oldest else None,
            'newest_fetched': newest.isoformat() if newest else None, 'error': error,
            'rows': sorted(selected.values(), key=lambda item: item['showTime'], reverse=True)}


def stock_mapping(session, raw):
    response = request(session, CNINFO + '/new/data/szse_stock.json', headers=CNINFO_HEADERS)
    content = archive_json(response, raw / '巨潮证券映射.json')
    mapping = {str(item['code']): str(item['orgId']) for item in content.get('stockList') or []
               if item.get('code') and item.get('orgId')}
    if not mapping:
        raise ValueError('巨潮证券映射为空')
    return mapping


def disclosure_date(row):
    stamped = row.get('announcementTime')
    if isinstance(stamped, (int, float)) and stamped:
        return datetime.fromtimestamp(stamped / 1000, BEIJING).date()
    return date.fromisoformat(str(stamped)[:10])


def announcements(session, raw, code, org_id, start, end, max_pages):
    collected = {}
    expected = None
    pages = 0
    error = None
    try:
        if org_id is None:
            raise ValueError('巨潮证券映射缺少 orgId，无法确认股票及零公告结论')
        for page in range(1, max_pages + 1):
            payload = {'stock': f'{code},{org_id}', 'tabName': 'fulltext', 'pageSize': '50',
                       'pageNum': str(page), 'seDate': f'{start}~{end}', 'column': '',
                       'category': '', 'plate': '', 'searchkey': '', 'secid': '',
                       'sortName': '', 'sortType': '', 'isHLtitle': 'true'}
            response = request(session, CNINFO + '/new/hisAnnouncement/query', method='POST',
                               data=payload, headers=CNINFO_HEADERS)
            content = archive_json(response, raw / f'公告_{code}_{page:03d}.json', query=payload)
            pages = page
            total = int(content['totalAnnouncement'])
            if total < 0 or (expected is not None and total != expected):
                raise ValueError('公告声明总数异常或分页中发生变化')
            expected = total
            entries = content.get('announcements')
            if entries is None and total == 0:
                entries = []
            if not isinstance(entries, list):
                raise ValueError('公告清单字段异常')
            previous_size = len(collected)
            for row in entries:
                if str(row['secCode']).zfill(6) != code:
                    raise ValueError('公告归属股票不符')
                disclosed_on = disclosure_date(row)
                if not start <= disclosed_on <= end:
                    raise ValueError('公告披露日超出所请求日期范围')
                item = dict(row, disclosure_date=disclosed_on.isoformat())
                collected[str(row['announcementId'])] = item
            if len(collected) == expected and not content.get('hasMore'):
                break
            if len(collected) == previous_size or len(collected) > expected:
                raise ValueError('公告页重复、异常空或记录多于声明总数')
            time.sleep(0.3)
        else:
            error = '达到公告页数上限，记录不完整'
    except (ValueError, KeyError, TypeError, AttributeError, requests.RequestException) as exc:
        error = str(exc)
    return {'status': '部分覆盖' if error and collected else '数据缺失' if error else '完成',
            'pages': pages, 'reported_total': expected, 'error': error, 'rows': list(collected.values())}


def save_pdf(session, root, item):
    raw_url = item.get('adjunctUrl') or ''
    url = urljoin('https://static.cninfo.com.cn/', raw_url)
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != 'static.cninfo.com.cn' or not parsed.path.lower().endswith('.pdf'):
        raise ValueError('公告附件没有可核验的巨潮 PDF 链接')
    code, announcement_id = str(item['secCode']).zfill(6), str(item['announcementId'])
    if not re.fullmatch(r'[0-9]{6}', code) or not re.fullmatch(r'[0-9]+', announcement_id):
        raise ValueError('公告代码或编号格式异常')
    response = request(session, url, headers=CNINFO_HEADERS)
    if not response.content.startswith(b'%PDF-'):
        raise ValueError('附件未返回 PDF 文件')
    papers = root / '公告原文'
    papers.mkdir(exist_ok=True)
    pdf = papers / f'{code}_{announcement_id}.pdf'
    pdf.write_bytes(response.content)
    result = {'status': '已保存原文', 'url': response.url, 'fetched_at': now().isoformat(),
              'file': pdf.relative_to(root).as_posix(), 'disclosure_date': item['disclosure_date']}
    try:
        from pypdf import PdfReader

        content = '\n'.join(page.extract_text() or '' for page in PdfReader(pdf).pages)
        if not content.strip():
            raise ValueError('PDF 无可提取文本，请读原件')
        extracted = pdf.with_suffix('.txt')
        extracted.write_text(content, encoding='utf-8')
        result['text_file'] = extracted.relative_to(root).as_posix()
    except Exception as exc:
        result['text_error'] = str(exc)
    return result


def save_primary(session, root, raw, number, name, url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('请传原发布方公开的 HTTP(S) URL')
    response = request(session, url)
    stem = raw / f'一手发布_{number:02d}'
    if response.content.startswith(b'%PDF-'):
        raw_file = stem.with_suffix('.pdf')
    elif 'text/html' in response.headers.get('Content-Type', '').lower():
        raw_file = stem.with_suffix('.html')
    else:
        raw_file = stem.with_suffix('.response')
    raw_file.write_bytes(response.content)
    result = {'status': '已归档待核对', 'name': name, 'requested_url': url,
              'url': response.url, 'fetched_at': now().isoformat(),
              'file': raw_file.relative_to(root).as_posix()}
    if raw_file.suffix == '.html':
        html_body = response.content.decode('utf-8-sig', errors='replace')
        if '\ufffd' in html_body:
            html_body = response.content.decode(response.apparent_encoding or 'utf-8', errors='replace')
        html_body = re.sub(r'<(script|style)\b[^>]*>.*?</\1>', ' ', html_body, flags=re.S | re.I)
        text = unescape(re.sub(r'<[^>]*>', ' ', html_body))
        text_file = stem.with_suffix('.txt')
        text_file.write_text(' '.join(text.split()), encoding='utf-8')
        result['text_file'] = text_file.relative_to(root).as_posix()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True, help='报告交易日范围的末日')
    parser.add_argument('--cutoff', type=datetime.fromisoformat, help='资讯截止时间，省略时取末日结束。无时区时按北京时间')
    parser.add_argument('--output', type=Path, required=True, help='报告根目录')
    parser.add_argument('--codes', nargs='+', default=[], help='需要检索公告的六位证券代码')
    parser.add_argument('--announcement-ids', nargs='+', default=[], help='需要保存原文的公告 ID')
    parser.add_argument('--macro', action='append', nargs=2, metavar=('NAME', 'URL'), default=[])
    parser.add_argument('--skip-headlines', action='store_true', help='仅处理公告和一手原文')
    parser.add_argument('--news-pages', type=int, default=60)
    parser.add_argument('--announcement-pages', type=int, default=100)
    args = parser.parse_args()
    if args.start > args.end or args.end > now().date():
        parser.error('需要有效的已发生日期范围')
    if args.news_pages < 1 or args.announcement_pages < 1:
        parser.error('页数上限至少为 1')
    if any(not re.fullmatch(r'[0-9]{6}', code) for code in args.codes):
        parser.error('证券代码应为六位数字，保留前导零')
    root = args.output.resolve()
    folder = root / '数据与代码' / 'news'
    index_file = folder / '新闻与公告索引.json'
    previous = json.loads(index_file.read_text(encoding='utf-8')) if index_file.exists() else {}
    previous_window = previous.get('window', {})
    same_period = (previous_window.get('start') == args.start.isoformat()
                   and previous_window.get('end') == args.end.isoformat())
    start_at = datetime.combine(args.start, clock.min, tzinfo=BEIJING)
    cutoff = args.cutoff
    if cutoff is None and args.skip_headlines and same_period:
        cutoff = datetime.fromisoformat(previous_window['cutoff'])
    cutoff = cutoff or datetime.combine(args.end, clock.max, tzinfo=BEIJING)
    cutoff = cutoff.astimezone(BEIJING) if cutoff.tzinfo else cutoff.replace(tzinfo=BEIJING)
    cutoff = min(cutoff, now())
    if cutoff.date() < args.end:
        parser.error('资讯截止日不能早于报告末日')

    raw = folder / '原始数据' / now().strftime('%Y%m%dT%H%M%S%f')
    raw.mkdir(parents=True)
    raw_directory = raw.relative_to(root).as_posix()
    window = {'start': args.start.isoformat(), 'end': args.end.isoformat(), 'cutoff': cutoff.isoformat()}
    if previous_window == window:
        index = previous
    else:
        index = {'window': window, 'announcements': {}, 'pdfs': {}, 'primary': [],
                 'disclosure_note': '巨潮日期字段按披露日处理。报告采用日内截点时，应另核查同日公告的公开时分和盘前盘后。'}
    index['latest_raw_directory'] = raw_directory

    with requests.Session() as session:
        session.headers['User-Agent'] = 'Mozilla/5.0'
        if not args.skip_headlines:
            index['headlines'] = headlines(session, raw, start_at, cutoff, args.news_pages)
            index['headlines']['raw_directory'] = raw_directory
        if args.codes:
            try:
                mapping = stock_mapping(session, raw)
            except (ValueError, AttributeError, requests.RequestException) as exc:
                mapping = {}
                index['mapping_error'] = str(exc)
            for code in dict.fromkeys(args.codes):
                index['announcements'][code] = announcements(
                    session, raw, code, mapping.get(code), args.start, cutoff.date(), args.announcement_pages)
                index['announcements'][code]['raw_directory'] = raw_directory
        hits = {str(item['announcementId']): item for data in index['announcements'].values()
                for item in data['rows']}
        for announcement_id in dict.fromkeys(args.announcement_ids):
            try:
                if announcement_id not in hits:
                    raise ValueError('该公告未出现在本窗口的索引。请同步传入对应证券代码。')
                index['pdfs'][announcement_id] = save_pdf(session, root, hits[announcement_id])
            except (ValueError, KeyError, requests.RequestException) as exc:
                index['pdfs'][announcement_id] = {'status': '数据缺失', 'error': str(exc)}
        for number, (name, url) in enumerate(args.macro, 1):
            try:
                index['primary'].append(save_primary(session, root, raw, number, name, url))
            except (ValueError, requests.RequestException) as exc:
                index['primary'].append({'name': name, 'requested_url': url, 'status': '数据缺失', 'error': str(exc)})

    write_json(index_file, index)
    print(index_file)
    print('有覆盖不足时，按索引所列来源与错误核对并降级。')


if __name__ == '__main__':
    main()
