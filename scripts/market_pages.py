"""Prepare daily pool evidence and the data tables for each theme detail page."""

from market.summarize import load_day, promotion, seal_time, theme_pool

MISSING = '数据缺失'


def table(headers, rows, empty=MISSING):
    return {'type': 'table', 'headers': headers, 'rows': rows or [[empty] + ['—'] * (len(headers) - 1)]}


def section(title, *blocks):
    return {'type': 'panel', 'blocks': [{'type': 'heading', 'text': title}, *blocks]}


def expanded(title, *blocks):
    return {'type': 'details', 'title': title, 'blocks': list(blocks)}


def show(value, spec='.2f', suffix=''):
    return MISSING if value is None else format(value, spec) + suffix


def yi(value):
    return show(value / 1e8 if value is not None else None)


def label(code, data):
    quote = (data['prices'] or {}).get(code, {})
    name = quote.get('name') or (data['zt'] or {}).get(code, {}).get('n')
    return f'{name} {code}' if name else code


def timeline(pool, data):
    ordered = sorted(pool.values(), key=lambda q: (q.get('fbt') or 999999, q['c'])) if pool else []
    first = ordered[0].get('fbt') if ordered else None
    rows = []
    for q in ordered:
        seal = q.get('fbt')
        tags = (data['tags'] or {}).get(q['c'], {})
        board_type = tags.get('limit_up_type')
        if board_type != '一字板' and (q.get('zbc', 0) or 0) > 0:
            board_type = '回封板'
        if not board_type and seal:
            board_type = '尾盘板' if seal >= 143000 else '秒板' if 93000 <= seal <= 93100 else MISSING
        position = MISSING if not seal else '最早封板，带动待核' if seal == first else '尾盘补涨候选' if seal >= 143000 and q['lbc'] == 1 else '其后封板'
        rows.append(['⏰ ' + seal_time(seal) if seal_time(seal) else MISSING, seal_time(q.get('lbt')),
                     label(q['c'], data), q['lbc'], board_type, position, yi(q.get('fund')), q.get('zbc')])
    return table(['首封', '末封', '个股', '高度', '封板类型', '盘中位置', '封单（亿）', '开板次数'], rows,
                 '当日无符合样本' if pool == {} else MISSING)


def carry(pool, current):
    rows = []
    zt, zb = current['zt'], current['zb']
    for code, previous in (pool or {}).items():
        quote = (current['prices'] or {}).get(code, {})
        pct = quote.get('pct')
        renewed = code in zt if zt is not None else None
        broke = code in zb if zb is not None else None
        signal = '🟢 强承接' if renewed else '🔴 炸板／收跌' if broke or (pct is not None and pct < 0) else '🟡 未续板' if renewed is False else MISSING
        rows.append([label(code, current), previous['lbc'], quote.get('open'), quote.get('close'), show(pct, '+.2f', '%'),
                     None if renewed is None else '是' if renewed else '否',
                     None if broke is None else '是' if broke else '否', signal])
    return table(['前日涨停股', '前日高度', '开盘', '收盘', '涨跌幅', '是否晋级', '收盘是否炸板', '承接'], rows,
                 '前一交易日无涨停样本' if pool == {} else MISSING)


def pool_table(pool, today):
    return table(['股票', '行业', '涨跌幅', '成交（亿）'], [
        [label(code, today), q.get('hybk'), show(q.get('zdp'), '+.2f', '%'), yi(q.get('amount'))]
        for code, q in (pool or {}).items()
    ], '该池确认无样本' if pool == {} else MISSING)


def reps(pools):
    final = list((pools[-1] or {}).values())
    priority = sorted(final, key=lambda q: (-q['lbc'], q.get('fbt') or 999999))
    active = sorted(final, key=lambda q: -(q.get('amount') or 0))
    first = sorted((q for q in final if q['lbc'] == 1), key=lambda q: q.get('fbt') or 999999)
    history = [q for pool in reversed(pools[:-1]) for q in (pool or {}).values()]
    order = priority[:1] + active[:1] + first[:1] + priority + history
    return list(dict.fromkeys(q['c'] for q in order))[:3]


def stock_story(code, all_days, archive):
    rows = []
    for i, key in enumerate(all_days):
        day = archive[key]
        previous = archive[all_days[i - 1]] if i else None
        quote = (day['prices'] or {}).get(code, {})
        sealed = (day['zt'] or {}).get(code)
        broken = (day['zb'] or {}).get(code)
        pct = quote.get('pct')
        state = None
        if sealed:
            state = f'{sealed["lbc"]}板' if sealed['lbc'] > 1 else '首板'
        elif day['zt'] is not None:
            if previous and code in (previous['zt'] or {}):
                state = '断板'
            elif pct is not None:
                state = '收涨' if pct > 0 else '收跌' if pct < 0 else '平收'
        volume = quote.get('volume')
        rows.append([key, show(pct, '+.2f', '%'), state, show(volume / 1e4 if volume is not None else None),
                     show((sealed or broken or {}).get('hs'), '.2f', '%'),
                     seal_time(sealed.get('lbt')) if sealed else '收盘炸板' if broken else None, None,
                     (day['tags'] or {}).get(code, {}).get('reason_type')])
    return section(label(code, archive[all_days[-1]]), table(
        ['日期', '涨跌', '状态', '成交量（万股）', '换手率', '封板情况', '主力净流入（亿）', '当日涨停归因'], rows,
    ))


def add_market_pages(model, period, market, directory):
    keys = [day.replace('-', '') for day in period['trade_days']]
    base = period['baseline'].replace('-', '')
    history = [day.replace('-', '') for day in period.get('history_days', [])]
    all_days = sorted(set(history + [base] + keys))
    archive = {day: load_day(directory, day) for day in all_days}
    previous_keys = [base] + keys[:-1]
    index_rows = []
    for key, before in zip(keys, previous_keys):
        today = archive[key]
        path = f'逐股明细/{key}_涨跌停与晋级.html'
        model['pages'].append({'path': path, 'title': f'{key} 涨跌停与晋级', 'blocks': [
            section('收盘涨停', timeline(today['zt'], today)),
            section('收盘炸板', pool_table(today['zb'], today)),
            section('收盘跌停', pool_table(today['dt'], today)),
            section('前一交易日涨停股去向', carry(archive[before]['zt'], today)),
        ]})
        csv_file = f'逐股明细/{key}_全部股票.csv'
        csv_link = {'text': '全部股票 CSV', 'link': csv_file} if (directory.parent.parent / csv_file).is_file() else None
        index_rows.append([key, market.get('stockCounts', {}).get(key), csv_link, {'text': '涨跌停与晋级', 'link': path}])
    index_name = '逐股明细/五日逐股明细.html' if len(keys) == 5 else '逐股明细/逐日明细.html'
    model['pages'].append({'path': index_name, 'title': '逐日明细索引', 'blocks': [
        section('行情与承接资料', table(['交易日', '股票记录', '全市场行情', '资金接力'], index_rows)),
    ]})
    for module in (2, 6):
        model['modules'][module - 1]['blocks'].append({'type': 'note', 'text': {'text': '逐日行情、涨跌停及晋级', 'link': index_name}})
    rows_by_name = {row[0]: row for row in model['modules'][3]['blocks'][0]['rows']}
    for i, definition in enumerate(market.get('themeDefinitions', []), 1):
        name = definition['name']
        if name not in rows_by_name:
            continue
        terms = tuple(term.lower() for term in definition['tags'])
        pools = {key: theme_pool(archive[key], terms) for key in [base] + keys}
        if not any(pools[key] for key in keys):
            continue
        closing = pools[keys[-1]]
        present = list(closing.values()) if closing is not None else None
        previous = pools[previous_keys[-1]]
        result = promotion(archive[keys[-1]], previous.keys() if previous is not None else None)
        path = f'逐股明细/板块{i:02d}.html'
        rows_by_name[name][0] = {'text': name + ' · 逐股详解', 'link': path}
        details = [
            section('4.1 板块基础数据', table(['主题', '涨停', '首板', '连板', '板块涨跌', '成交额（亿）', '净流入（亿）', '强度'], [[
                name, len(present) if present is not None else None,
                sum(q['lbc'] == 1 for q in present) if present is not None else None,
                sum(q['lbc'] > 1 for q in present) if present is not None else None,
                None, None, None, market['themes'][name]['score'],
            ]])),
            section('4.2 涨停时间轴', *[expanded(key, timeline(pools[key], archive[key])) for key in reversed(keys)]),
            section('4.3 代表股逐日走势', *[stock_story(code, all_days[-6:], archive) for code in reps([pools[key] for key in keys])]),
            section('4.4 前一交易日涨停股承接', table(['末日晋级数', '前日样本', '晋级率', '断板率', '平均收盘溢价'], [[
                result['wins'], result['n'], show(result['rate'], '.2%'),
                show(1 - result['rate'] if result['rate'] is not None else None, '.2%'), show(result['avg'], '+.2f', '%'),
            ]]), *[expanded(key, carry(pools[before], archive[key])) for key, before in reversed(list(zip(keys, previous_keys)))]),
            section('4.5 接力阶段', table(['梯队', '环节缺口', '候选方向'], [[
                '、'.join(f'{height}板' for height in sorted({q['lbc'] for q in present})) if present else None, None, None,
            ]])),
            section('4.6 下一交易日观察', table(['维度', '判断', '置信度', '依据'], [[
                dim, None, None, None,
            ] for dim in ('题材', '高度股', '补涨', '切换', '情绪')])),
        ]
        model['pages'].append({'path': path, 'title': name + ' · 板块接力详解', 'blocks': details})
