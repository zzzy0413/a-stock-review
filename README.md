# A 股短线复盘 Skill

一个 Codex Skill，用经过核验的行情、消息和公告制作日复盘或周复盘。输出十模块离线 HTML、可筛选的全市场逐股明细、板块接力、龙虎榜席位、公告原文、原始资料和实际使用的代码。

周报沿用最近完成版本的模块、表格、评分、信号灯和配套材料。模型提出新版时，先展示样例和差异，再由使用者决定是否启用。普通复盘输出在本地，以报告目录命名归档。

## 安装与使用

将本目录作为一个完整的 `a-stock-review` Skill 文件夹复制到项目的 `.agents/skills/`，或个人的 `~/.agents/skills/`。若宿主使用其他本地 Skill 目录，把整个文件夹放入宿主已配置的目录。确保 `SKILL.md` 位于 `a-stock-review` 文件夹第一层。

在 Codex 中发起任务，例如：

```text
用 $a-stock-review 做最近一个完整交易周的 A 股周复盘，保存到当前目录。
用 $a-stock-review 补做我指定交易日的盘后复盘，附逐股明细和公告原文。
用 $a-stock-review 配置北京时间工作日 20:00 的复盘任务，休市静默。
```

交易日和下一交易日通过深交所整月日历核验。用户明确指定输出目录时使用该目录。日复盘入口为 `打开复盘.html`，周复盘入口为 `打开周复盘.html`。双击即可离线阅读，迁移时请保留整个日期文件夹。

## 数据到报告

建议 Python 3.10 或更新。在 Skill 目录安装常用脚本依赖：

```sh
python -m pip install -r requirements.txt
```

以下为 CLI 顺序。将 `YYYY-MM-DD` 替换为实际起止日期，将 `REPORT` 替换为所选输出目录。行情、资金、新闻可各自归档，随后由 Codex 核对来源、填写评分和判断，再运行渲染。公告与宏观资料需要针对当期核实。

```sh
python scripts/market/collect.py --start YYYY-MM-DD --end YYYY-MM-DD --output "REPORT/数据与代码/market"
python scripts/market/summarize.py --input "REPORT/数据与代码/market" --details "REPORT/逐股明细"
python scripts/collect_flows.py --period "REPORT/数据与代码/market/period.json" --output "REPORT/数据与代码/flow"
python scripts/collect_news.py --start YYYY-MM-DD --end YYYY-MM-DD --output "REPORT"
python scripts/prepare_report.py --period "REPORT/数据与代码/market/period.json" --market "REPORT/数据与代码/market/市场摘要.json" --market-pages --kind weekly --output "REPORT/报告草稿.json"
python scripts/render_report.py "REPORT/报告草稿.json" --output "REPORT"
```

日复盘传 `--kind daily`，起止日期相同。`prepare_report.py` 预填量价、情绪分、指数、热点、连板和晋级记录。渲染前按 [复盘方法](references/review-method.md) 补充十个模块的人话总结和各项证据。板块持续性、宏观影响、公告核验和下一交易日计划由 Codex 结合当期数据完成。[报告输入格式](references/report-input.md) 说明单元格、子页与证据链接。用 `--help` 查看采集参数。

代表股要展示前 3–5 个交易日时，行情采集传 `--history-days 5`。全周成交比较使用 `--compare-week`。`--market-pages` 预填逐日涨跌停、晋级去向、主题时间轴与代表股。调用 `collect_news.py` 时，用 `--codes` 查询代表股和重点股票，再用 `--announcement-ids` 保存正文所用公告 PDF。`--cutoff` 可指定下一交易日前的北京时间消息截止时刻。

复放已有归档时，直接复用对应期的 `market/period.json` 和同目录的原始文件，从统计步骤运行。行情或资金采集返回状态码 `2` 时，先查相应采集日志。可以使用覆盖已核实的数据继续生成，并在报告列出缺项。行情日期校验与完整参数见 [行情脚本说明](scripts/market/USAGE.md)。

[数据源路由](references/data-sources.md) 指向包内 a-stock-data v3.10.0 的完整取数手册和备用源。手册中的扩展端点按需安装对应依赖。部分公开接口会变化。使用历史归档时应检查请求日期、回包日期与覆盖样本。接口缺数据时按报告口径标“数据缺失”。

## 上游与发布

本包的 `references/upstream/a-stock-data/` 内含 Simon Lin 的 a-stock-data v3.10.0，保留 Apache License 2.0、原署名及来源记录。取数手册的仓库与版本在 [上游目录](references/upstream/a-stock-data/) 可查。

发布时将本文件夹内容用作 GitHub 仓库根目录，保留 `SKILL.md` 与相对目录结构。运行产出如原始行情及公告 PDF 留在报告目录，发布源代码包无需附带个人报告。GitHub Releases 可附同一目录的 ZIP。上游许可证适用范围与本包新增文件的发布说明见 [NOTICE](NOTICE)。
