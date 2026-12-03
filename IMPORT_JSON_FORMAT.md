# 预切分 JSON 导入格式

“导入并向量化”只读取预切分 JSON。管理台必须选择项目根目录内的导入目录和目标知识库；正式入库前会执行与“测试文件格式”相同的严格校验。

## 文件结构

```json
{
  "split": "external",
  "meta": {
    "scope": "financial_report",
    "doc_type": "filing",
    "title": "示例文档",
    "stock_name": "美的集团",
    "stock_code": "000333",
    "period": "2024",
    "published_on": "2024-03-30"
  },
  "chunks": [
    {
      "text": "经营讨论正文……",
      "section": "mda"
    },
    {
      "text": "财务报表正文……",
      "section": "financials",
      "entity": "consolidated"
    }
  ]
}
```

- 顶层必须包含非空 `split`、对象 `meta` 和非空数组 `chunks`。
- `meta.scope` 必须与目标知识库一致，`meta.doc_type` 必须属于该知识库。
- 每个 chunk 必须有非空 `text`；业务字段可写在 `meta`，也可由单个 chunk 覆盖。
- 必填字段出现空字符串，或必填整数字段为 `0`，都算缺失。
- 不属于任何知识库的未知字段会报错；属于其它知识库的已知字段会提示并忽略。

## 必填字段

| 目标知识库 | 文档类型 | 必填字段 |
|---|---|---|
| `financial_report` | `filing` | `stock_name`、`stock_code`、`period`、`section`、`published_on`；`section` 为 `financials/notes` 时还需 `entity` |
| `investor_materials` | 全部类型 | `stock_name`、`stock_code`、`year` |
| `knowledge` | `investment_theory` | `year`、`published_on`、`figure`、`occasion` |
| `knowledge` | `beginner` | `year`、`published_on`；`figure/occasion` 必须不出现或留空 |

字段类型、枚举、范围、正则和跨字段规则由 `schema.yaml` 决定。页面预检失败时，会显示目标知识库的完整 JSON 示例和按文档类型拆分的必填规则。

## 预检接口

```http
POST /api/ingest/precheck
Content-Type: application/json

{
  "directory": "corpus/03_splited/annual_reports",
  "knowledge_base": "financial_report"
}
```

内容不匹配时返回 HTTP 200 和 `ok: false`，其中 `errors` 给出文件、位置和原因，`contract` 给出格式示例与必填规则。目录不存在、越出项目根目录或知识库名称无效时返回 400。

任务接口的参数为：

```json
{
  "values": {
    "directory": "corpus/03_splited/annual_reports",
    "knowledge_base": "financial_report",
    "mode": "normal",
    "force": false
  }
}
```
