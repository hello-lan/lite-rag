# 财报 RAG（BM25 + 向量 + RRF）

本地查询定期报告、投资者材料和投资通识。向量放在 Chroma，chunk 原文和元信息放在同一份 sqlite（按 scope 分表），BM25 也按 scope 分开。BM25 负责年份、科目、指标名这类字面匹配，BGE-M3 负责语义，两路结果用 RRF 合并。查某一家公司或某一类材料时，两路使用同一套筛选条件。

换 embedding 模型时只重算向量，不用重新解析 PDF，也不用重建 BM25。

## 目录

```
corpus/02_processed/financial_report/filing/           年报、半年报、季报
corpus/02_processed/investor_materials/ir_qa/          互动易、上证 e 互动
corpus/02_processed/investor_materials/ir_activities/  投资者关系活动记录
corpus/02_processed/investor_materials/research/       研报
corpus/02_processed/investor_materials/news/           新闻
corpus/02_processed/knowledge/investment_theory/       投资理论
corpus/02_processed/knowledge/beginner/                投资入门答疑
corpus/raw/sse、corpus/raw/irm       采集脚本的默认输出，入库时用 --dir 或改 --output
corpus/03_splited/                  已经切好的 JSON，入库时只做嵌入
corpus/tangchao/               唐朝书房原文
corpus/BRK-Annual-Meeting/     伯克希尔股东大会记录
models/bge-m3/               本地 BGE-M3 模型
data/                        入库生成的产物：meta.db（三套 chunks 表）、三套 BM25、chroma/
data/runs/index.jsonl        任务运行记录，Web 与 CLI 共用，重启不丢
config.yaml                  模型、召回条数、运行时路径、大模型
schema.yaml                  知识库定义：每套语料的字段与去向（唯一来源）
tasks.yaml                   任务：采集 / 切分 / 导入 / 重算，一条任务一条命令
tasks.local.yaml             管理台新建的脚本任务，加载时叠加在 tasks.yaml 之上
main.py                      命令行入口：schema、task、status、ingest-split、query-*、reembed、serve
app/                         服务：查询接口、任务接口、库内检视、管理页面
  api/                       query、pipeline、data、pages 四组路由
  services/                  上传与只读浏览（下载/切分/导入已迁到 scripts + tasks.yaml）
  templates/ static/         Jinja2 页面、原生 JS 和 CSS
workflow/                    项目工作流层；可依赖 lite_rag，反向不成立
  tasks.py                   tasks.yaml 的加载、argv 构建、子进程与内置动作
  runner.py                  任务队列、进度、取消、运行记录
  status.py                  流水线状态聚合（由 tasks.yaml 的 inputs/outputs 驱动）
lite_rag/                    知识库、检索、回答；只导入已切分 JSON
  schema.py                  schema.yaml 的加载、校验、DDL 差异
common/                      公共基础：项目配置、脚本与查询服务共用的大模型调用封装
  config.py                  config.yaml、.env、日志和相对路径解析
scripts/                     切分、抽取、采集（年报/互动易等）
  task_template.py           标准单文件任务的最小示例
```

`corpus/02_processed/` 放加工中的原文或中间结果；入库只认 `corpus/03_splited/` 里的预切分 JSON。JSON 的 `meta` 决定公司、年份、章节等字段。

## 环境

需要 Python 3.10 及以上。终端里如果 `python` 不可用，用 [uv](https://docs.astral.sh/uv/) 即可：

```powershell
uv python install 3.12
uv venv .venv --python 3.12
uv pip install --python .venv -r requirements.txt
.\.venv\Scripts\Activate.ps1
```

已经装好 Python 时：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

默认从项目里的 `models/bge-m3` 加载模型。如果改回 Hub 名 `BAAI/bge-m3`，第一次入库会下载模型（大约 2GB）。国内网络可以先指定镜像：

```powershell
$env:HF_ENDPOINT="https://hf-mirror.com"
```

只想确认预切分 JSON 能不能读入、暂时不下载模型：

```powershell
python main.py ingest-split --check
```

内存紧张时，把 `config.yaml` 里的 `embedding.model_name` 临时改成 `BAAI/bge-small-zh-v1.5`，确认流程后再换回 `BAAI/bge-m3`，并执行 `python main.py reembed`。

## 知识库定义（`schema.yaml`）

改一个字段不用再动五六处：表、collection、BM25 文件名、可筛选字段、索引和正文列全部从 `schema.yaml` 推导。文件里只写每套语料的字段和去向（`role`）：

- `embed`：正文。存 sqlite，并编码成向量。每套语料恰好一个。
- `meta`：元数据。存 sqlite，并写一份进 Chroma metadata，因此可被筛选。
- `sqlite`：只存 sqlite。能出现在命中和浏览里，但不能筛选。

表名固定是 `<语料>_chunks`、BM25 是 `data/<语料>_bm25.pkl`、collection 是语料名；`id`、`source_doc_id`、`chunk_idx`、`doc_type`、`title` 这类引擎字段不用写。

加一个字段就加一行：

```yaml
    isin: {label: ISIN, role: meta}
```

改完先看差异，再应用：

```powershell
python main.py schema check          # 只打印 DDL 差异
python main.py schema apply          # 纯加列会 ALTER TABLE，不重嵌入
python main.py schema apply --reset  # 删列、改类型、改正文列名时必须显式确认
```

`schema apply` 之后如果新增了 `role: meta` 字段，再跑一次 `python main.py ingest-split` 会给旧 chunk 补齐 Chroma metadata（只写元数据，不重算向量）。加一整套语料就复制一块改键名，再加一条 `tasks.yaml` 和脚本，不需要改 Python 业务代码。

管理台「知识库定义」页每次打开都会重新比对文件：改完 `schema.yaml` 直接回来点「重新检查」就能看到差异，不用重启服务。表结构、BM25、collection、导入和检索都按新文件走。唯一要重启的是查询接口的请求 / 响应模型——`/financial_report/query` 这类接口的字段校验和 `/docs` 在服务启动时按 `schema.yaml` 生成，加字段或加语料后页面会提示重启（`python -m app`）；重启前新字段不会出现在筛选控件里，也不会被接口接受。

## 任务（`tasks.yaml`）

语料准备和向量化入库使用声明式任务。推荐把任务写成“单文件处理器”：脚本处理一个输入文件，
平台负责目录发现、逐个调用、进度和结果统计。一条年报任务可以这样声明：

```yaml
tasks:
  - id: split_annual_reports
    stage: prepare
    label: 年报切分
    command: [scripts/split_annual_reports.py]
    input_extensions: [.pdf]
    dedupe_inputs: false
    params:
      input:         {label: 年报 PDF 文件或目录, type: path, flag: --input, required: true}
      output:        {label: JSON 输出目录, type: directory_path, flag: --output, required: true}
      dump_segments: {label: 导出中间段, type: bool, flag: --dump-segments}
      outline_strategy: {label: 目录定位策略, type: enum, flag: --outline-strategy,
                         values: [auto, bookmark, toc, search], default: auto}
      outline_only:  {label: 只检查目录, type: bool, flag: --outline-only}
      llm:           {label: 用模型补标题, type: bool, flag: --llm}
      allow_fulltext_fallback: {label: 允许全文回退, type: bool, flag: --allow-fulltext-fallback}
      force:         {label: 强制重跑, type: bool, flag: --force}
    inputs:  [corpus/01_raw/annual_reports/**/*.pdf]
    outputs: [corpus/03_splited/annual_reports/**/*.json]
```

当任务同时包含名为 `input` 的 `path` 参数和名为 `output` 的 `directory_path` 参数时，
平台会自动启用逐文件模式。脚本只需要实现最小约定：

```powershell
python scripts/task_template.py --input <单个文件> --output <输出目录>
```

脚本不需要导入平台代码，也不需要报告进度。选择单个文件时脚本执行一次；选择目录时平台递归展开文件，
按 `input_extensions` 筛选，逐个传绝对路径给 `--input`。每份文件处理前后比较输出目录：有文件新增或更新算成功，
没有变化算跳过，脚本报错算失败。`dedupe_inputs: true` 会按 SHA-256 跳过内容重复的文件。

页面的任务完成状态和文件结果分开显示：顶部只显示“已完成”，下面显示总数、成功、失败和跳过；
失败文件会列出文件名和业务错误原因，不展示子进程退出码。

`command` 永远是 argv 列表，不经过 shell；可执行文件限定在 `scripts/`、`tools/` 下。参数类型支持
`text`、`int`、`float`、`bool`、`codes`、`enum`、`file_path`、`directory_path`、`path`，
`required` / `min` / `max` / `values` 会同时用于页面表单和 CLI 校验。
`kind: builtin` 的任务由程序实现：`upload`、`ingest`、`reembed`、`schema_apply`。

不使用标准输入输出约定的旧脚本仍然可以整体执行，并可选输出：

```
@@PROGRESS 0.42 正在处理
@@RESULT {"documents": 10}
```

取消逐文件任务时会终止当前脚本并停止后续文件。运行记录写到 `data/runs/index.jsonl`，Web 与 CLI 共用。

```powershell
python main.py task list
python main.py task run split_annual_reports --input=corpus/01_raw/annual_reports --output=corpus/03_splited/annual_reports
python main.py task run split_annual_reports --input=corpus/01_raw/annual_reports/000333/000333_2025年年度报告_2025.pdf --output=corpus/03_splited/annual_reports
python main.py task run ingest --mode=bm25_only
python main.py status --json
```

参数的写法是 `--key=value` 或 `--key value`；不认识的参数、超出范围的值会直接报错，不会拼出意外的命令。

### 页面配置任务（`tasks.local.yaml`）

管理台可以在页面上新建、修改、删除**脚本任务**，写入项目根目录的 `tasks.local.yaml`，不需要再手改 `tasks.yaml`：

- 加载时先读 `tasks.yaml`，再叠加 `tasks.local.yaml`；同名 id 的脚本任务会被本地版本覆盖，`ingest`、`reembed`、`schema_apply`、`upload` 等内置任务不能覆盖。
- 保存前会走和 `tasks.yaml` 同一套校验：`command` 只能指向 `scripts/`、`tools/` 下的文件，参数类型、范围、必填项照常检查，写文件用临时文件 + `os.replace`，不会留下半截配置。
- 页面上「扫描参数并预填」用 AST 静态解析脚本里的 `add_argument`，把 `type`、`choices`、`action="store_true"`、`required`、`default`、`help` 映射成参数定义。它不会执行脚本，循环或变量拼出来的参数读不到，会提示手动补充。
- 脚本同时暴露 `--input` 和 `--output` 时，输入会自动识别为“文件或文件夹”，输出识别为文件夹；高级设置还可以限制目录内扩展名和是否按内容去重。
- 参数仍以手动声明为准：扫描只填空缺项，不覆盖已填内容。保存后 `tasks.yaml` 的注释和格式完全不动；删掉最后一条本地任务时 `tasks.local.yaml` 会一并移除。
- 参数行按类型收拢字段：只有「枚举」才有枚举值，只有「整数/小数」才有 min/max，只有「代码列表」才有「重复传参」，「开关」不接取值。保存时也只写与类型相关的键，不会留下 `min: null` 这类无用配置。
- 「类型」和「命令行参数（flag）」是两件事：类型决定值怎么带，flag 决定命令里那个开关叫什么。每一行下面都会实时显示拼接结果，例如 `--stock 600519,000001`、勾选重复后 `--code 600519 --code 000001`、开关类型只拼 `--dump-segments`。

页面写入的是脚本任务的声明，不改变执行链路：Web 点「运行」和 `python main.py task run <id>` 仍然走同一条 argv。想把任务配置只留在本机，把 `tasks.local.yaml` 加进 `.gitignore` 即可。

## 采集

问答先写成 Markdown，再由业务脚本切成 JSON 后 `ingest-split`。`scripts/crawl_qa.py` 按代码自动分流（0/3→互动易，6→上证e互动），默认分别写到 `corpus/raw/irm` 和 `corpus/raw/sse`；也可用 `--output` 指到 `corpus/02_processed/investor_materials/ir_qa`。

```powershell
python scripts/crawl_qa.py --code 600519
python scripts/crawl_qa.py --code 000001
python scripts/crawl_qa.py --code 600519 --output corpus/02_processed/investor_materials/ir_qa
```

## 年报 PDF 预切割

年报脚本先按 PDF 书签定位；书签缺失或不完整时，再融合目录页的 GOTO 链接和正文标题搜索。`auto` 会合并所有本地证据，`bookmark`、`toc`、`search` 可分别强制单一策略。

```powershell
# 只生成目录清单，不写正式切分 JSON
python scripts/split_annual_reports.py `
  --input corpus/01_raw/annual_reports/600519/600519_2025年年度报告_2025.pdf `
  --output corpus/03_splited/annual_reports `
  --outline-only --dump-segments

# 目录信息不足时，只把本地候选标题行交给模型
python scripts/split_annual_reports.py `
  --input corpus/01_raw/annual_reports/600519/600519_2025年年度报告_2025.pdf `
  --output corpus/03_splited/annual_reports `
  --llm
```

每份 PDF 的中间目录会生成 `outline.json`，其中每个锚点都有页码、起止行号、标题路径、识别来源和置信度。使用 `--outline-only` 或 `--dump-segments` 时还会生成 `lines.jsonl`，可按全文行号检查标题。正式切分仍写到 `corpus/03_splited/annual_reports/`，JSON 字段不变；split 标记升级为 `annual-outline-v6`，重跑后需要执行 `ingest-split`。

默认严格模式下列表覆盖不足、标题冲突或一级章节无法映射时不会覆盖已有正式 JSON，而会写到 `outline.error.json` 供排查。可在 `<年报名>/outline.override.yaml` 中放人工锚点，也可用 `--override` 指定文件：

```yaml
anchors:
  - title: 第三节 管理层讨论与分析
    level: 1
    page: 24
    y: 78
  - title: 一、主营业务分析
    level: 2
    line: 1320
```

页码和行号都是 1-based。只有显式传 `--allow-fulltext-fallback` 才会在目录完全不可用时整篇滑窗；扫描版 PDF 当前不做 OCR。

脚本会把 PDF SHA-256、override、目录策略和切分参数写入 `outline.json`。输入和产物未变化时直接跳过；
需要强制重建时传 `--force`。目录任务中如有字节完全相同的 PDF，可在任务高级设置里开启“相同内容只处理第一份”。

## 入库（只导入已切分 JSON）

`lite_rag` 不再切分文档。PDF / Markdown 的切分由业务脚本完成（如 `scripts/split_annual_reports.py`、`scripts/split_tangshufang.py`），写出到 `corpus/03_splited/`，再由 `ingest-split` 嵌入入库。首次入库前先建表：

```powershell
python main.py schema apply     # 按 schema.yaml 建表、建索引
python main.py init-index       # 建表 + 建 collection + 初始化 BM25
```

`ingest-split` 不再隐式建表；结构对不上时先用 `schema check` 看差异。

一个 JSON 文件对应一份逻辑文档，可以放在 `corpus/03_splited/` 的任意子目录里。类型以文件里的 `meta` 为准，不看子目录名字。

`meta` 里 `scope` 和 `doc_type` 必填，其余可以不写。单条 chunk 可以改自己的年份、日期或其他字段，没写的继承文档级 `meta`。`split` 用来标记这套切分；不写时记为 `external`。切分参数在业务脚本里（如 `CHUNK_SIZE`），改完后需重跑对应脚本再 `ingest-split`。

`scope` 只能是 `financial_report`、`investor_materials` 或 `knowledge`。

| scope | doc_type |
|-------|----------|
| `financial_report` | `filing` |
| `investor_materials` | `ir_qa`、`ir_activities`、`research`、`news` |
| `knowledge` | `investment_theory`、`beginner` |

`investment_theory` 还要写 `figure` 和 `occasion`：`figure` 是 `唐朝`、`buffett`（巴菲特）、`munger`（芒格）；`occasion` 是 `letter`（致投资者的信）、`meeting`（股东大会）、`speech`（演讲）、`article`（文章）。

财报向量只写非空的 `stock_name`、`stock_code`、`period`、`section`、`entity`，不写 `year`。`section` 可以是 `profile`、`mda`、`material`、`governance`、`financials`、`notes`、`other`。`entity` 只在 `financials` 或 `notes` 上使用，取 `consolidated` 或 `parent`。查财报用 `period`，不要用 `year`。

投资者材料向量写非空的 `doc_type`、`stock_name`、`stock_code`、`year`；没有 `published_on` / `period` / `section` / `entity`。通识侧用 `year` 筛选；投资者材料也用 `year`。

```json
{
  "split": "qa-pair-v1",
  "meta": {
    "scope": "investor_materials",
    "doc_type": "ir_qa",
    "title": "贵州茅台互动问答",
    "stock_name": "贵州茅台",
    "stock_code": "600519",
    "year": 2025
  },
  "chunks": [
    {"text": "问：……\n答：……", "year": 2025}
  ]
}
```

`chunks` 不能为空，`text` 必须是非空字符串。字段不认识、年份和报告期对不上时，会报出文件路径并停下。

```powershell
python main.py ingest-split --check      # 只校验 JSON
python main.py ingest-split              # 嵌入并写入
python main.py ingest-split --force      # 即使没变也重新嵌入
python main.py ingest-split --bm25-only  # 只按 sqlite 重建 BM25
```

不传 `--dir` 时读取 `paths.split_dir`，默认是 `corpus/03_splited`。相对路径相对项目根目录。`ingest-split` 只删除本次扫描范围内已经不见的 JSON 对应 chunk。`python main.py reembed` 会按 sqlite 里的全部原文重算向量。

## 查询

```powershell
python main.py query-financial-report 2025年毛利率是多少
python main.py query-financial-report 公司主要风险有哪些 --mode vector
python main.py query-financial-report 分红方案 --mode bm25 --code 600519 --doc-type filing
python main.py query-financial-report 2025年资本开支是多少 --mode hybrid --top-k 4 --stock-name 贵州茅台 --period 2025 --section financials --entity consolidated
python main.py query-investor-materials 管理层怎么看竞争格局 --doc-type ir_activities --code 000333 --year 2024
python main.py query-investor-materials 机构怎么看分众 --doc-type research --code 002027
python main.py query-knowledge 什么是安全边际 --doc-type investment_theory --figure 唐朝 --occasion article --year 2018
```

三套命令分别查定期报告、投资者材料和投资通识，筛选参数不共用。都支持 `--mode`、`--top-k`、`--output`；`--mode` 不写时使用 `config.yaml` 的 `retrieval.mode`。

`query-financial-report` 可选 `--doc-type`（`filing`）、`--stock-name`、`--code`、`--period`、`--section`、`--entity`。传入公司或代码后，向量和 BM25 都只保留这家公司。报告期用 `--period`，不要用 `--year`。

`query-investor-materials` 可选 `--doc-type`（`ir_qa`、`ir_activities`、`research`、`news`）、`--stock-name`、`--code`、`--year`。

`query-knowledge` 可选 `--doc-type`（`investment_theory`、`beginner`）、`--figure`、`--occasion`、`--year`。`--figure` 和 `--occasion` 只用于 `investment_theory`。

不传上述筛选时，在该命令范围内搜索全部材料。程序不会从问题文本里猜测公司和类型。

混合检索时，BM25 和向量各取 `candidate_k` 条（默认 10），再按 RRF 截到 `top_k` 条（默认 4）。RRF 只看名次：`1 / (60 + rank + 1)`，不会把两种分数直接相加。

要生成回答，配置一个 OpenAI 兼容接口。默认是 DeepSeek：

```powershell
$env:DEEPSEEK_API_KEY="你的密钥"
python main.py query-financial-report 2025年毛利率是多少 --output both
```

`--output` 可以是 `hits`（只打印命中）、`answer`（只打印回答）或 `both`。不传时看 `config.yaml` 里的 `llm.enabled`：`true` 相当于 `both`，`false` 相当于 `hits`。

## 查询接口

```powershell
python -m app
python -m app --host 127.0.0.1 --port 8100
python main.py serve
python main.py serve --host 127.0.0.1 --port 8100
```

`python -m app` 和 `python main.py serve` 启动的是同一个服务：查询接口 + 管理台。

`embedding.keep_in_memory` 控制向量模型是否常驻。设为 `true` 时，服务启动就加载模型，后续请求直接编码；设为 `false` 时，每次向量检索临时加载，请求结束后释放。启动参数可以覆盖配置：`python main.py serve --keep-model` 或 `python main.py serve --no-keep-model`。`GET /health` 会返回 `keep_in_memory` 和 `model_loaded`。

开发时加 `--reload`（`python -m app --reload` 或 `python main.py serve --reload`），改完 Python 文件后 uvicorn 会自动重启。重启会重新导入应用，`--keep-model` 的覆盖值会一起保留；因此 keep_model 为 `true` 时每次重启都会重新加载向量模型。

默认只监听本机的 `8100` 端口。knowledge、financial_report、investor_materials 是三套接口，路径已经分开，请求体里不再传 `collection`。把另一套的筛选字段写进来会返回 422。

`POST /knowledge/retrieve` 和 `POST /knowledge/query` 只查投资通识。可选筛选是 `doc_type`、`figure`、`occasion` 和 `year`。目前 `doc_type` 只有 `investment_theory`。`figure` 是 `唐朝`、`buffett`、`munger`；`occasion` 是 `letter`、`meeting`、`speech`、`article`。不传表示该层不限制。

`POST /financial_report/retrieve` 和 `POST /financial_report/query` 只查定期报告。可选筛选是 `stock_name`、`stock_code`、`period`、`section` 和 `entity`。`section` 是 `profile`、`mda`、`material`、`governance`、`financials`、`notes`、`other`；`entity` 是 `consolidated` 或 `parent`，只用于财务报表和附注。`period` 写成 `2024`、`2024Q1` 或 `2024H1`，格式不对返回 400。

`POST /investor_materials/retrieve` 和 `POST /investor_materials/query` 只查投资者材料。可选筛选是 `doc_type`、`stock_name`、`stock_code` 和 `year`。`doc_type` 是 `ir_qa`、`ir_activities`、`research`、`news`。

`question` 必填且不能为空白。`mode` 只能是 `hybrid`、`bm25` 或 `vector`，`top_k` 必须是大于 0 的整数。不传时分别使用 `retrieval.mode` 和 `retrieval.top_k`。管理台侧边栏「查询接口」页提供字段说明、代码示例和在线调试；FastAPI 自带的完整路由文档仍在 `/docs` 可直接访问。`GET /health` 返回服务是否在运行，以及库文件是否存在。

各语料的 `/retrieve` 只返回命中，不调用大模型。对应的 `/query` 用 `output` 选择返回内容：`hits` 只返回命中，`answer` 只返回回答，`both` 两者都返回。不传 `output` 时看 `llm.enabled`：`true` 相当于 `both`，`false` 相当于 `hits`。

可选 `hit_fields` 由客户端决定每条 hit 返回哪些键：不传则返回该语料全部 hit 字段；传入非空数组则只保留名单中的键（去重、保序）。字段名必须属于对应语料的 hit 模型，否则 422。只裁剪 `hits[]`，顶层 `question` / `collection` / `mode` / `output` / `answer` 不受影响。

```powershell
$body = @{ question = "2025年毛利率是多少"; stock_code = "600519"; period = "2025"; hit_fields = @("rank", "title", "chunk_text") } | ConvertTo-Json -Compress
Invoke-RestMethod http://127.0.0.1:8100/financial_report/retrieve -Method Post -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
```

接口都返回 `question`、`collection` 和 `mode`。`collection` 由路径决定，是 `knowledge`、`financial_report` 或 `investor_materials`。`retrieve` 带 `hits`。`query` 再带实际采用的 `output`：`hits` 和 `both` 带 `hits`，`answer` 和 `both` 带 `answer`。大模型失败时返回 502，并带上已经检索到的 `hits`（同样受 `hit_fields` 约束）。三套命中字段分开维护：knowledge 带 `year`、`figure`、`occasion`；financial_report 带 `stock_name`、`stock_code`、`period`、`published_on`、`section`、`entity`；investor_materials 带 `stock_name`、`stock_code`、`year`。共用字段是 `scope`、`doc_type`、`title` 以及检索本身的 `rank`、`id`、`source_*`、`chunk_*`、`score`。投资理论的展示名来自 `figure`。要让其他机器访问，把 `--host` 改成 `0.0.0.0`。

## 管理台

浏览器打开 `http://127.0.0.1:8100/`，页面和命令行做同一件事。侧边栏只有一层：「概览 → 知识库定义 → 语料准备 → 向量化入库 → 库内检视 → RAG 问答 → 查询接口」。路由路径与 `app/templates/` 下的模板同名（概览占根路径）。

| 页面 | 路径 | 作用 |
|------|------|------|
| 概览 | `/` | 流水线驾驶舱：知识库定义 / 语料准备 / 向量化入库 / 检索验证四阶段进度、下一步建议、待处理清单、关键指标和最近任务；技术明细折叠在「知识库明细」里 |
| 知识库定义 | `/knowledge-base` | 概览三套语料、字段用途与可筛选能力；展示配置与数据库的结构差异，改完文件点「重新检查」即可，不用重启；「同步到数据库」与「重建知识库」分别对应 `schema apply` 和 `--reset` |
| 语料准备 | `/corpus-prepare` | 本阶段概览与语料资产（PDF → JSON 是否就绪 / 过期）、`stage: prepare` 的任务卡片（含内置的上传 PDF），以及页面上新建 / 编辑任务 |
| 向量化入库 | `/index-build` | 引导式导入：选择目录与目标知识库、格式预检、向量化入库；右侧展示索引健康与向量重算，下方按知识库展示文档 / chunk / 向量 / BM25 / 模型状态 |
| 库内检视 | `/store-inspect` | 只读查看文档、sqlite chunk 原文与元信息、Chroma 向量条目；可从文档跳到对应 chunk |
| RAG 问答 | `/rag-qa` | 选语料和筛选条件提问，调用对应的 `/query` 接口；筛选控件由 `/api/schema` 生成 |
| 查询接口 | `/query-api` | 面向外部调用方展示 `/retrieve` 与 `/query` 协议、当前生效字段、状态码和代码示例，并提供可编辑 Base URL 的在线调试；不展示管理台内部接口 |

旧路径不再保留。

打开概览就能看到当前卡在哪一步：结构有差异（或还没建表）时引导去应用结构；没有 PDF 时引导去准备；有 PDF 但缺 JSON 时引导去切分；有 JSON 未入库、BM25 缺失、向量条数或 embedding 模型不一致时引导去入库；都就绪后引导去库内检视看数据、到 RAG 问答验证效果。

下载、切分、导入、重算向量、应用结构都放进后台任务队列，串行执行。任务发起处、页面顶部的任务横幅和右下角详情面板会同步显示确定百分比或不定进度、当前阶段和日志，可以取消；离开页面任务会继续跑。任务运行记录写在 `data/runs/index.jsonl`，服务重启后仍能看到历史。

导入或重算向量期间查询接口返回 503（detail 为「向量化入库正在进行…」），避免 BM25 / Chroma 正在重写时并发读取。`GET /health` 的 `index_busy` 和 `active_job` 可以判断当前状态。

上传的文件放到 `corpus/01_raw/annual_reports/<代码>/`，文件名建议 `<代码>_<标题>_<年份>.pdf`；切分脚本从目录和文件名推断股票代码与报告期。同名文件默认拒绝，勾选覆盖才会替换。

页面调用的 JSON 接口：

- `GET /api/pipeline/status`（`?refresh=1` 跳过 4 秒缓存）
- `POST /financial_report/query`、`POST /investor_materials/query`、`POST /knowledge/query`（RAG 问答页使用）
- `GET /api/tasks`、`POST /api/tasks/{task_id}`（body 为 `{"values": {...}}`）
- `POST /api/tasks`、`PUT /api/tasks/{task_id}`、`DELETE /api/tasks/{task_id}`（页面配置 `tasks.local.yaml` 里的脚本任务）
- `GET /api/scripts`、`POST /api/scripts/inspect`（列出脚本、静态扫描 argparse 参数，不执行脚本）
- `GET /api/schema`（字段元数据、表 / collection / BM25 推导结果、DDL 差异；每次都重新比对 `schema.yaml`，`models_stale` 表示查询接口模型还是启动时的版本）
- `POST /api/upload`
- `POST /api/ingest/precheck`（按目录和目标知识库校验预切分 JSON；格式见 `IMPORT_JSON_FORMAT.md`）
- `GET /api/jobs`、`GET /api/jobs/{id}?since=`、`POST /api/jobs/{id}/cancel`
- `GET /api/runs`
- `GET /api/stats`、`GET /api/options`、`GET /api/sources`、`GET /api/uploads`
- `GET /api/sqlite/stats`、`GET /api/sqlite/rows`、`GET /api/sqlite/docs`
- `GET /api/chroma/collections`、`GET /api/chroma/collections/{name}/items`

`/api/pipeline/status` 返回四个阶段的状态和数量、`next_step`、`todo`、`counts` 和 `index` 明细，供概览、流程条和导入预检共用；阶段由 `tasks.yaml` 的 `inputs` / `outputs` 通配计数生成，新增任务不用改代码。它只读文件与元信息，不加载 embedding 模型。`/api/stats` 的每个 `db.scopes[scope]` 还包含对应的 Chroma collection、向量条数、计数是否未知，以及 sqlite 中记录的 embedding 模型列表。

`/api/tasks/{task_id}` 提交的任务和 `python main.py task run <id>` 走同一条 argv；上传只写 `corpus/`，内置的 `ingest`、`reembed`、`schema_apply` 会改 sqlite / Chroma / BM25。任务快照在 `progress` 之外还包含 `progress_mode`：`determinate` 表示百分比可信，`indeterminate` 表示界面应显示不定进度。

`config.yaml` 里的 `paths.raw_annual_dir`、`paths.split_annual_dir`、`paths.segments_annual_dir` 决定三个目录，`app.max_upload_mb` 和 `app.page_size` 决定上传上限与默认分页条数。表名、BM25 文件名和 collection 名不再写进 `config.yaml`，由 `schema.yaml` 推导。

## 更换 embedding

1. 修改 `config.yaml` 的 `embedding.model_name`（以及需要区分的 `embedding.version`）。
2. 执行 `python main.py reembed`。

脚本会读出 sqlite 里的全部 `chunk_text`，清空 Chroma 后写入新向量，并更新 `embed_model_name`。BM25 不重建。

改切分参数后，先重跑对应业务切分脚本更新 `corpus/03_splited/` 的 JSON，再执行 `python main.py ingest-split`。BM25 会随原文变化一起重建。

## 边界

几十到上百份文档可以在单机上跑。这个结构不面向百万级文档，也不面向高并发在线服务。Chroma 存向量和同一套元信息；回答和重算向量都以 sqlite 里的原文为准。

管理台没有鉴权，只适合本机或内网使用，默认只监听 `127.0.0.1`。语料准备、导入、重算与结构应用串行执行，只有一个工作线程；运行中的任务在内存里，历史记录追加到 `data/runs/index.jsonl`。
