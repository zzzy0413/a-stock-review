"""Render the approved ten-module report and local evidence pages from JSON."""

import argparse
import csv
import json
import os
import re
import shutil
import tempfile
from datetime import date
from html import escape
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

SKILL = Path(__file__).resolve().parents[1]
MODULES = (
    '宏观消息', '市场温度', '热点地图', '板块接力', '龙虎榜承接',
    '连板梯队', '资金流向', '公告与消息', '情绪周期', '下周计划',
)
MISSING = '数据缺失'
FORBIDDEN = re.compile(r'\*\*|[\u2580-\u259f]')
STOCK_FIELDS = (
    '交易日', '代码', '名称', '收', '涨跌幅%', '成交额_元', '池状态', '连板', '同花顺涨停原因',
)


def as_text(value):
    value = MISSING if value is None or value == '' else str(value)
    if FORBIDDEN.search(value):
        raise ValueError('正文包含星号加粗标记或字符块，请使用 bold、表格或数值。')
    return escape(value).replace('\n', '<br>')


def target_path(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or '..' in path.parts or any(ch in value for ch in ':\\?#'):
        raise ValueError(f'链接需为报告目录内的相对路径：{value}')
    return path.as_posix()


def relative_link(current, target, label):
    relative = os.path.relpath(target, PurePosixPath(current).parent).replace('\\', '/')
    return f'<a href="{quote(relative, safe="/")}">{label}</a>'


def cell(value, current):
    if isinstance(value, list):
        return ' '.join(cell(part, current) for part in value)
    if not isinstance(value, dict):
        return as_text(value)
    text = as_text(value.get('text'))
    if value.get('bold'):
        text = f'<strong>{text}</strong>'
    tone = value.get('tone')
    if tone in ('pos', 'neg', 'neutral'):
        text = f'<span class="{tone}">{text}</span>'
    if 'link' in value:
        text = relative_link(current, target_path(value['link']), text)
    return text


def table(headers, rows, current):
    if not headers or any(len(row) != len(headers) for row in rows):
        raise ValueError(f'表格列数有误：{headers}')
    head = ''.join(f'<th scope="col">{as_text(h)}</th>' for h in headers)
    body = ''.join(
        '<tr>' + ''.join(f'<td>{cell(v, current)}</td>' for v in row) + '</tr>' for row in rows
    )
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def blocks(items, current):
    rendered = []
    for item in items:
        kind = item['type']
        if kind == 'table':
            rendered.append(table(item['headers'], item['rows'], current))
        elif kind == 'details':
            title = as_text(item['title'])
            rendered.append(f'<details><summary>{title}</summary>{blocks(item["blocks"], current)}</details>')
        elif kind == 'panel':
            rendered.append(f'<section class="panel">{blocks(item["blocks"], current)}</section>')
        elif kind in ('heading', 'subheading', 'text', 'note'):
            tag = {'heading': 'h3', 'subheading': 'h4', 'text': 'p', 'note': 'p class="note"'}[kind]
            rendered.append(f'<{tag}>{cell(item["text"], current)}</{tag.split()[0]}>')
        else:
            raise ValueError(f'未知区块类型：{kind}')
    return ''.join(rendered)


def new_page(title, edition, lead, links, body, css):
    hero = f'<p>{as_text(lead)}</p>' if lead else ''
    navigation = ' '.join(links)
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{as_text(title)}｜{as_text(edition)}</title><style>{css}</style></head><body id="top">'
        f'<header><div class="inside"><div class="edition">{as_text(edition)}</div>'
        f'<div class="hero-grid"><div><h1>{as_text(title)}</h1>{hero}</div>'
        f'<div class="hero-links">{navigation}</div></div></div></header><main>{body}</main>'
        f'<footer>{as_text(edition)} <a class="top" href="#top">返回页首 ↑</a></footer></body></html>'
    )


def stock_page(root, edition, entry, css, detail_pages, trade_days):
    archives = sorted((root / '逐股明细').glob('????????_全部股票.csv'), reverse=True)
    records = []
    for path in archives:
        if path.name[:8] not in trade_days:
            continue
        with path.open(encoding='utf-8-sig', newline='') as handle:
            reader = csv.DictReader(handle)
            missing = set(STOCK_FIELDS) - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f'{path.name} 缺字段：{", ".join(sorted(missing))}')
            records.extend([[row[k] or '' for k in STOCK_FIELDS] for row in reader if row['交易日'] in trade_days])
    days = sorted({row[0] for row in records})
    options = ''.join(f'<option value="{escape(d, quote=True)}">{as_text(d)}</option>' for d in days)
    downloads = ''.join(
        f'<p>{relative_link("全部逐股明细.html", p.relative_to(root).as_posix(), as_text(p.name))}</p>'
        for p in archives if p.name[:8] in trade_days
    )
    for index in ('逐股明细/五日逐股明细.html', '逐股明细/逐日明细.html'):
        if index in detail_pages or (root / index).is_file():
            downloads += '<p>' + relative_link('全部逐股明细.html', index, '逐日行情与涨跌停附件') + '</p>'
            break
    encoded = json.dumps(records, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
    headings = ''.join(f'<th scope="col">{x}</th>' for x in (
        '日期', '代码', '股票', '收盘价（元）', '涨跌幅', '成交额（亿元）', '当日池状态', '连板', '同花顺涨停原因',
    ))
    body = (
        '<section class="panel" style="margin-top:18px"><label for="query">代码或名称 </label>'
        '<input id="query" type="search" style="font:inherit;max-width:100%">　'
        '<label for="day">日期 </label><select id="day"><option value="">全部日期</option>'
        f'{options}</select><p id="count" aria-live="polite"></p><div class="scroll">'
        f'<table><thead><tr>{headings}</tr></thead><tbody id="grid"></tbody></table></div>'
        '<button id="prev">上一页</button> <button id="next">下一页</button></section>'
        f'<section class="panel"><h2>逐日完整字段</h2>{downloads or MISSING}</section>'
        f'<script type="application/json" id="records">{encoded}</script>'
        '<script>' + (SKILL / 'assets/stock-search.js').read_text(encoding='utf-8') + '</script>'
    )
    return new_page('全部逐股明细', edition, '按代码、名称和日期浏览全市场收盘记录。',
                    [relative_link('全部逐股明细.html', entry, '返回复盘')], body, css)


def sources_page(root, edition, entry, spec, css):
    current = '来源与资料.html'
    body = '<section class="panel"><h2>来源与口径</h2>'
    body += table(['项目', '本期口径'], spec['sources'], current) + '</section>'
    for name in ('数据与代码', '公告原文', '逐股明细'):
        folder = root / name
        links = []
        for path in sorted(folder.rglob('*')):
            suffix = path.suffix.lower()
            if not path.is_file() or '__pycache__' in path.parts or any(p.startswith('.') for p in path.relative_to(folder).parts):
                continue
            if suffix not in {'.json', '.jsonl', '.csv', '.html', '.pdf', '.txt', '.md', '.py', '.css', '.js', '.cjs', '.zip', '.bin', '.xml'}:
                continue
            if not path.resolve().is_relative_to(root):
                continue
            links.append(relative_link(current, path.relative_to(root).as_posix(), as_text(path.relative_to(folder))))
        listing = '<ul>' + ''.join(f'<li>{link}</li>' for link in links) + '</ul>' if links else MISSING
        body += f'<section class="panel"><h2>{name}</h2><details><summary>展开 {len(links)} 份资料</summary>{listing}</details></section>'
    return new_page('原始资料与核验口径', edition, None, [relative_link(current, entry, '返回复盘')], body, css)


def file_verifier(html, current, root, pages):
    for url in re.findall(r'<a\b[^>]*\bhref="([^"]+)"', html):
        if url.startswith('#'):
            if f'id="{url[1:]}"' not in html:
                raise ValueError(f'{current} 缺少锚点 {url}')
            continue
        absolute = (root / PurePosixPath(current).parent / unquote(url)).resolve()
        if not absolute.is_relative_to(root):
            raise ValueError(f'{current} 链接超出报告目录：{url}')
        if absolute.relative_to(root).as_posix() in pages:
            continue
        if not absolute.is_file():
            raise ValueError(f'{current} 链接不存在：{url}')
        if absolute.suffix.lower() == '.pdf':
            with absolute.open('rb') as file:
                if file.read(5) != b'%PDF-':
                    raise ValueError(f'附件不是有效 PDF 文件：{absolute.name}')


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
        file.write(content)
    temporary = Path(file.name)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def render(spec_file, root, css_file, replace=False):
    root = root.resolve()
    spec = json.loads(spec_file.read_text(encoding='utf-8-sig'))
    kind = spec['kind']
    if kind not in ('daily', 'weekly'):
        raise ValueError('kind 须为 daily 或 weekly')
    days = [date.fromisoformat(day) for day in spec['trade_days']]
    if not days or days != sorted(set(days)) or (kind == 'daily' and len(days) != 1):
        raise ValueError('trade_days 须为已核验、顺序排列且不重复的 ISO 日期。日复盘仅一天。')
    modules = spec['modules']
    if [item['id'] for item in modules] != list(range(1, 11)):
        raise ValueError('modules 须按 1 至 10 顺序各含一个模块')
    if len(spec['metrics']) != 4 or len(spec['card']) != 7:
        raise ValueError('沿用模板的四个摘要指标和七项速览')
    entry = '打开复盘.html' if kind == 'daily' else '打开周复盘.html'
    if (root / entry).exists() and not replace:
        raise ValueError(f'已有 {entry}。确认更新同一期后使用 --replace。')
    css = css_file.read_text(encoding='utf-8-sig')
    if re.search(r'@import|url\s*\(|</style', css, re.IGNORECASE):
        raise ValueError('CSS 须为无外部请求的内联样式')
    edition = days[0].strftime('%Y年%m月%d日')
    if days[-1] != days[0]:
        edition += '—' + days[-1].strftime('%m月%d日' if days[-1].year == days[0].year else '%Y年%m月%d日')
    edition += f'　/　{len(days)}个交易日'
    title = 'A股短线盘后复盘' if kind == 'daily' else 'A股短线周复盘'
    names = MODULES[:-1] + (('明日计划',) if kind == 'daily' else MODULES[-1:])
    metrics = ''.join(f'<div class="metric"><small>{as_text(a)}</small><strong>{as_text(b)}</strong><span>{as_text(c)}</span></div>'
                      for a, b, c in spec['metrics'])
    body = f'<div class="metrics">{metrics}</div><nav class="sections" aria-label="模块目录">'
    body += ''.join(f'<a href="#m{i}">{i:02d} {name}</a>' for i, name in enumerate(names, 1))
    body += '<a href="#card">速览卡</a></nav>'
    for module, name in zip(modules, names):
        i = module['id']
        content = blocks(module['blocks'], entry)
        if '<table>' not in content or not str(module.get('summary') or '').strip():
            raise ValueError(f'模块{i}须有表格和人话总结')
        body += (f'<section class="module" id="m{i}"><h2><span class="modnum">{i:02d}</span>{name}</h2>'
                 f'{content}<p class="human"><strong>人话总结</strong>　{as_text(module["summary"])}</p></section>')
    card = table(['观察项', '复盘结论'], [[a, {'text': b, 'bold': True}] for a, b in spec['card']], entry)
    navigation = [relative_link(entry, '全部逐股明细.html', '逐股明细 ↗'),
                  relative_link(entry, '来源与资料.html', '来源与原文 ↗')]
    body += f'<section class="panel" id="card"><h2>复盘速览卡</h2>{card}{"　".join(navigation)}</section>'
    pages = {entry: new_page(title, edition, spec['lead'], navigation, body, css)}
    for subpage in spec.get('pages', []):
        path = target_path(subpage['path'])
        if path in pages or path in ('全部逐股明细.html', '来源与资料.html') or not path.endswith('.html'):
            raise ValueError(f'子页路径重复或非 HTML：{path}')
        pages[path] = new_page(subpage['title'], edition, None, [relative_link(path, entry, '← 返回复盘')],
                               blocks(subpage['blocks'], path), css)
    days_compact = {day.strftime('%Y%m%d') for day in days}
    pages['全部逐股明细.html'] = stock_page(root, edition, entry, css, pages, days_compact)
    # Validate before replacing an existing report. Reserve paths for the generator's own attachments.
    archive = root / '数据与代码' / '生成'
    output_paths = set(pages) | {'来源与资料.html'}
    for path, html in pages.items():
        if not (root / path).resolve().is_relative_to(root):
            raise ValueError(f'页面路径超出报告目录：{path}')
        file_verifier(html, path, root, output_paths)
    atomic_write(archive / '报告输入.json', spec_file.read_text(encoding='utf-8-sig'))
    atomic_write(archive / '报告样式.css', css)
    # Preserve the renderer's original layout so the archived generator can run on its own.
    copied = archive / 'renderer'
    for source in (SKILL / 'scripts/render_report.py', SKILL / 'assets/report.css', SKILL / 'assets/stock-search.js'):
        destination = copied / source.relative_to(SKILL)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.resolve() != destination.resolve():
            shutil.copyfile(source, destination)
    for path, html in pages.items():
        if path != entry:
            atomic_write(root / path, html)
    sources = sources_page(root, edition, entry, spec, css)
    file_verifier(sources, '来源与资料.html', root, pages)
    atomic_write(root / '来源与资料.html', sources)
    atomic_write(root / entry, pages[entry])
    return root / entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--style', type=Path, default=SKILL / 'assets/report.css')
    parser.add_argument('--replace', action='store_true', help='更新同一期已存在的报告')
    args = parser.parse_args()
    try:
        print(render(args.input, args.output, args.style, args.replace))
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.exit(1, f'生成失败：{error}\n')


if __name__ == '__main__':
    main()
