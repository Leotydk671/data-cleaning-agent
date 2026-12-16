# 第 10 组课程项目 · 数据处理智能体

## 源码和依赖

- [Python 清洗内核](../src/dq_core)、[智能体宿主与 CLI](../agent/src)、[数据污染与固定清洗脚本](../evaluation-data/scripts)、[实验评分脚本](../scripts)
- Python 3.12 依赖见 [pyproject.toml](../pyproject.toml)，Node.js 22.18 或以上版本依赖见 [package-lock.json](../agent/package-lock.json)。

在仓库根目录执行以下命令。两个评测脚本均可离线运行。

```shell
python -m pip install -e ".[evaluation,test]"
python scripts/adult_classification.py --run-dir .tmp/course-adult --out-dir .tmp/course-adult-scores
python scripts/cleaning_grid_analysis.py --mode all --out-dir .tmp/course-grid
```

第一条评测命令重建污染输入并计算 A、B、C 三组。D 组采用正式运行的 [候选表](runs/formal/candidate.csv) 和 [已记录的分类结果](adult-classification/classification-results.csv)。第二条评测命令重跑四个数据集的固定清洗对照，耗时较长。模型服务的配置和交互运行方式见[命令行说明](../docs/operations/cli.md)和[模型配置](../docs/operations/model-config.md)。

## 数据和结果

- [原始数据](../evaluation-data/data)来自 UCI Machine Learning Repository 的 [Adult](https://archive.ics.uci.edu/dataset/2/adult)、[Dry Bean](https://archive.ics.uci.edu/dataset/602/dry+bean+dataset)、[Statlog Landsat Satellite](https://archive.ics.uci.edu/dataset/146/statlog+landsat+satellite) 和 [Pen-Based Recognition of Handwritten Digits](https://archive.ics.uci.edu/dataset/81/pen+based+recognition+of+handwritten+digits)。
- [正式实验](runs/formal)保存冻结输入、智能体清洗结果、清洗前后指标和输入构造清单。四组训练表在同一份 Adult 官方测试集上评分，见[分类对照](adult-classification/classification-results.csv)。
- [固定清洗对照](fixed-cleaning)保存污染强度、种子、清洗参数、分类与聚类结果。其他固定清洗后的训练表可由上述脚本及[数据组脚本](../evaluation-data/scripts)按同一设置构造。
- [五行订单](orders-demo)保存演示输入、输出和修改记录。

## 智能体运行记录

[系统提示词](../agent/src/system-prompt.md)与[正式任务提示词](runs/formal/task.txt)随仓库保存。正式实验使用 DeepSeek Flash，逐次审批，预算上限为 25 分钟活跃时间、50 万非缓存 token 和 50 次响应。[运行摘要](runs/formal/run-summary.json)记录用量，[工具调用](runs/formal/tool-calls.jsonl)保留调用顺序、报错和提交事件。

正式实验记录 19 次模型响应、44 次工具调用和 4 次获批提交。类别规范化提案遗漏了末尾带空格的缺失标记，返回 `evidence_mismatch` 后补查再提交。向操作者提问时引用了错误的编号，返回 `unknown_checked_call` 后改用本轮工具调用编号。操作者决定保留缺失值，候选表由 42,980 行减至 40,271 行。运行共计 870,026 token，含缓存读取 788,736 token。实际扣费未记录。

[早期试验](runs/shadow-pilot)和 [M6](runs/m6)体现了重复增加和预算截止的问题。两者使用[同一份输入](runs/m6/input.csv)，均未进入正式分类评分。

## 成员分工

刘添毅、胡文博负责智能体设计、搭建与测试，李奕博、张晟祺负责数据清洗方法和评测对照。刘添毅、李奕博负责课堂汇报，胡文博、张晟祺撰写报告。
