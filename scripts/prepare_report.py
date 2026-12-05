"""Create an editable ten-module report skeleton from an archived trading calendar."""

import argparse
import json
from datetime import date
from pathlib import Path

MISSING = '数据缺失'
TABLES = (
    ['消息', '类型', '影响方向／信号', '力度0–10', '影响板块', '性质与持续时间', '证据'],
    ['日期', '涨／跌／平', '沪深成交（亿）', '比上日（亿）', '涨停／跌停', '炸板', '炸板率／封板率', '连板／高度', '昨日涨停平均溢价', '情绪／100'],
    ['主题', '行情参照板块', '阶段涨跌', '涨停数', '最高板示例', '主力净流入（亿）', '强度／10', '阶段与持续性'],
    ['板块与明细', '晋级（续／原）', '晋级率', '平均溢价', '阶段', '观察分', '下一交易日观察'],
    ['个股', '上榜原因', '买五席类型及买额', '榜单买额', '卖五席类型及卖额', '榜单卖额', '榜单净额', '承接分', '信号'],
    ['高度', '个股／题材', '表现', '下一交易日晋级概率', '风险', '龙头地位'],
    ['名次', '净流入行业', '净流入（亿元）', '净流出行业', '净流出（亿元）'],
    ['个股／原文／披露日', '类型', '内容摘要', '影响方向／信号', '力度0–10', '是否影响短线', '事实性质'],
    ['维度', '现状', '评分／10', '趋势', '信号'],
    ['行动', '题材／标的', '依据与催化', '观察分／10', '执行条件'],
)
CARD = ('宏观环境', '情绪分与周期', '主线题材与最高板', '龙虎榜承接', '接力阶段', '公告最大变量', '下一交易日定调')


def number(value, spec='.2f', suffix=''):
    return MISSING if value is None else format(value, spec) + suffix


def joined(*values):
    return ' / '.join(MISSING if value is None else str(value) for value in values)


def add_market(model, market):
    days = [day.replace('-', '') for day in model['trade_days']]
    stats = market['stats']
    last = stats[days[-1]]
    weekly = model['kind'] == 'weekly'
    liquidity = market.get('weeklyAmount') if weekly else last.get('volume')
    prior = market.get('priorWeeklyAmount')
    compared = number(liquidity / prior - 1, '+.2%') if weekly and prior and liquidity is not None else MISSING
    liquidity_note = f'较前一交易周 {compared}' if weekly else f'较前一交易日 {number(last.get("deltaVolume"), "+,.2f", "亿元")}'
    score = last['score']
    signal = MISSING if score is None else '🟢 火热' if score >= 70 else '🟡 中性' if score >= 40 else '🔴 冰点'
    model['metrics'] = [
        ['全周沪深成交' if weekly else '沪深成交', number(liquidity, ',.2f', '亿元'), liquidity_note],
        ['末日短线情绪' if weekly else '短线情绪', number(score, 'd', ' / 100'), signal],
        ['末日涨停／跌停' if weekly else '涨停／跌停', joined(last['zt'], last['dt']),
         f'炸板 {number(last["zb"], "d")}，最高 {number(last["h"], "d", "板")}'],
        ['前日涨停晋级', number(last['pro']['rate'], '.2%'), joined(last['pro']['wins'], last['pro']['n'])],
    ]
    market_rows = []
    promotions = []
    for key in days:
        row, stamp = stats[key], f'{key[4:6]}/{key[6:]}'
        seal = row['seal']
        broken = 1 - seal if seal is not None else None
        market_rows.append([
            stamp, joined(row['up'], row['down'], row['flat']), number(row['volume'], ',.2f'),
            number(row['deltaVolume'], '+,.2f'), joined(row['zt'], row['dt']), row['zb'],
            joined(number(broken, '.2%'), number(seal, '.2%')),
            joined(row['consecutive'], number(row['h'], 'd', '板')), number(row['pro']['avg'], '+.2f', '%'),
            {'text': number(row['score'], 'd'), 'bold': True},
        ])
        promotion = row['pro']
        rate = promotion['rate']
        promotions.append([stamp, joined(promotion['wins'], promotion['n']), number(rate, '.2%'),
                           number(1 - rate if rate is not None else None, '.2%'),
                           number(promotion['avg'], '+.2f', '%'), joined(promotion['cov'], promotion['n'])])
    index_rows = []
    quotes = market.get('dailyIndices', {})
    for key in days:
        for ticker, label in [('sh000001', '上证综指'), ('sz399001', '深证成指'),
                              ('sz399006', '创业板指'), ('bj899050', '北证50')]:
            quote = quotes.get(key, {}).get(ticker) or {}
            amount = quote.get('amount')
            period_return = market.get('indices', {}).get(ticker)
            index_rows.append([f'{key[4:6]}/{key[6:]}', label, number(quote.get('close')),
                               number(quote.get('pct'), '+.2f', '%'), number(amount / 1e8 if amount is not None else None),
                               number(period_return, '+.2f', '%') if key == days[-1] else '—'])
    market_module = model['modules'][1]
    market_module['blocks'][0]['rows'] = market_rows
    market_module['blocks'].append({
        'type': 'details', 'title': '展开四大指数逐日记录', 'blocks': [{
            'type': 'table', 'headers': ['日期', '指数', '收盘', '当日涨跌', '成交额（亿）', '区间涨跌'], 'rows': index_rows,
        }],
    })
    market_module['blocks'].append({
        'type': 'note', 'text': '沪深成交为上证综指和深证成指的成交额相加。创业板已含在深市。涨跌家数取可计算涨跌幅且有成交的沪深北股票。封板率＝涨停数/（涨停数＋收盘炸板数）。情绪分＝上涨占比×30＋封板率×25＋昨涨停晋级率×25＋min(最高板/7,1)×20。',
    })
    ladder = market.get('ladder')
    if ladder:
        rows = []
        for height in sorted(ladder, key=int, reverse=True):
            stocks = ladder[height]
            names = '、'.join(f'{name} {code}' for code, name in stocks)
            rows.append([f'{height}板', names or '空档', MISSING if stocks else '无当日样本', None, None, None])
        model['modules'][5]['blocks'][0]['rows'] = rows
    model['modules'][5]['blocks'].append({
        'type': 'table', 'headers': ['日期', '晋级数／原样本', '晋级率', '断板率', '平均收盘溢价', '溢价覆盖／原样本'],
        'rows': promotions,
    })
    themes = market.get('themes') or {}
    if themes:
        rank = sorted(themes, key=lambda name: themes[name]['score'] if themes[name]['score'] is not None else -1, reverse=True)
        model['modules'][2]['blocks'][0]['rows'] = [[
            name, None, None, ' → '.join(number(count, 'd') for count in themes[name]['counts']),
            '、'.join(f'{stock} {code}（{height}板）' for code, stock, height in themes[name]['leader'] or []) or None,
            None, {'text': number(themes[name]['score'], '.1f'), 'bold': True}, None,
        ] for name in rank]
        model['modules'][3]['blocks'][0]['rows'] = [[
            name, joined(themes[name]['pro']['wins'], themes[name]['pro']['n']),
            number(themes[name]['pro']['rate'], '.2%'), number(themes[name]['pro']['avg'], '+.2f', '%'), None, None, None,
        ] for name in rank]
    model['sources'].append(['市场汇总', {'text': '市场摘要与统计口径', 'link': '数据与代码/market/市场摘要.json'}])


def skeleton(period, kind):
    days = period['trade_days']
    if not days:
        raise ValueError('所选范围无交易日')
    if kind == 'daily' and len(days) != 1:
        raise ValueError('日复盘需要恰好一个交易日')
    sources = [
        ['交易日', {'text': '官方日历与核验区间', 'link': '数据与代码/market/period.json'}],
        ['前一交易日', period.get('baseline') or MISSING],
        ['下一交易日', period.get('next_trade_day') or MISSING],
        ['行情、涨停与资金口径', MISSING],
        ['公告与盘后消息截点', MISSING],
    ]
    metrics = [
        ['沪深成交' if kind == 'daily' else '全周沪深成交', MISSING, '按同口径比较成交'],
        ['短线情绪', MISSING, '按封板率、晋级率和市场宽度评分'],
        ['涨停／跌停', MISSING, '同时核对炸板与最高板'],
        ['昨日涨停晋级', MISSING, '以前一交易日涨停池为样本'],
    ]
    return {
        'kind': kind, 'trade_days': days, 'lead': '等待依据已归档资料完成复盘。',
        'metrics': metrics, 'card': [[title, MISSING] for title in CARD], 'sources': sources,
        'modules': [
            {'id': i, 'summary': '现有资料尚不足以形成判断。',
             'blocks': [{'type': 'table', 'headers': columns, 'rows': [[None for _ in columns]]}]}
            for i, columns in enumerate(TABLES, 1)
        ], 'pages': [],
    }


def folder_name(period, kind):
    first, last = [date.fromisoformat(period['trade_days'][i]) for i in (0, -1)]
    start = first.strftime('%Y年%m月%d日')
    if kind == 'daily':
        return start + '的A股复盘'
    end = last.strftime('%m月%d日' if first.year == last.year else '%Y年%m月%d日')
    return start + '至' + end + '的A股周复盘'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--period', type=Path, required=True)
    parser.add_argument('--kind', choices=('daily', 'weekly'), required=True)
    parser.add_argument('--output', type=Path, required=True, help='JSON 文件路径')
    parser.add_argument('--market', type=Path, help='已生成的市场摘要 JSON，预填统计及热点样本')
    parser.add_argument('--market-pages', action='store_true', help='从同一市场目录补齐时间轴、逐日行情和板块明细表')
    args = parser.parse_args()
    try:
        period = json.loads(args.period.read_text(encoding='utf-8-sig'))
        model = skeleton(period, args.kind)
        if args.market:
            market = json.loads(args.market.read_text(encoding='utf-8-sig'))
            if market.get('period', {}).get('trade_days') != period['trade_days']:
                raise ValueError('市场摘要和日历的交易日不一致')
            add_market(model, market)
            if args.market_pages:
                import sys

                sys.path.insert(0, str(Path(__file__).resolve().parent / 'market'))
                from market_pages import add_market_pages

                add_market_pages(model, period, market, args.market.parent)
        elif args.market_pages:
            raise ValueError('--market-pages 需要提供 --market')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open('x', encoding='utf-8') as handle:
            json.dump(model, handle, ensure_ascii=False, indent=2)
        print(f'按实际交易日起止的报告目录名为 {folder_name(period, args.kind)}。')
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, f'无法创建报告草稿：{error}\n')


if __name__ == '__main__':
    main()
