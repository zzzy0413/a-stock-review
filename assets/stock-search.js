const recordElement = document.getElementById('records');
const dataset = JSON.parse(recordElement.textContent);
const element = id => document.getElementById(id);
const rowsPerPage = 80;
let matches = dataset;
let page = 0;

function formatNumber(value, divisor, suffix = '', showSign = false) {
    if (value === '' || value === '数据缺失' || !Number.isFinite(Number(value))) return '数据缺失';
    const number = Number(value) / divisor;
    return (showSign && number > 0 ? '+' : '') + number.toFixed(2) + suffix;
}

function draw() {
    const start = page * rowsPerPage;
    const stop = Math.min(start + rowsPerPage, matches.length);
    const result = document.createDocumentFragment();
    for (const row of matches.slice(start, stop)) {
        const tr = document.createElement('tr');
        const values = [row[0], row[1], row[2], row[3] || '数据缺失', formatNumber(row[4], 1, '%', true),
            formatNumber(row[5], 1e8), row[6] || '未入池', row[7] || '—', row[8] || '—'];
        for (const value of values) {
            const td = document.createElement('td');
            td.textContent = value;
            tr.append(td);
        }
        result.append(tr);
    }
    element('grid').replaceChildren(result);
    element('count').textContent = '共 ' + matches.length.toLocaleString('zh-CN') + ' 条' +
        (matches.length ? `，显示第 ${start + 1} 至 ${stop} 条。` : '。');
    element('prev').disabled = page === 0;
    element('next').disabled = stop >= matches.length;
}

function filter() {
    const key = element('query').value.trim().toLowerCase();
    const day = element('day').value;
    matches = dataset.filter(row => (!day || row[0] === day) &&
        (row[1].includes(key) || row[2].toLowerCase().includes(key)));
    page = 0;
    draw();
}

element('query').addEventListener('input', filter);
element('day').addEventListener('change', filter);
element('prev').onclick = () => { page--; draw(); };
element('next').onclick = () => { page++; draw(); };
draw();
