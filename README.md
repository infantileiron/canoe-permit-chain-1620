# 芦荡桨友站·静水独木舟领证问路

芦荡的 5 位接待队员在小团领证前逐轮核对落水点、时段和船只数。自然保护处保留按组签发的代办说明，申请人只能看到自己获授权的渠道。

交接结果为含分段适用条件、禁止原因和公开办理出处的咨询答复。

## 本地运行

使用 Python 3.11.2。应用只依赖标准库，SQLite 以 WAL 模式保存状态。
在新数据文件上运行演示。命令接受 JSON 文件，也可使用 `-` 从标准输入读取。

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app demo
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app --actor demo-viewer --role viewer search examples/after-query.json
python3 -m app deltas --limit 4
python3 -m app recheck-demo
python3 -m app sign examples/signing.json --desk desk-1
python3 -m unittest
```

正常样例首条结果为 `CP-TEAM`。异常样例命令报告结构化输入错误。
可在已配置 pytest 的测试环境中运行 `pytest -q`。

## 闸南公告换版复核回执

签发公告新版（`replace_permit` 或 `sign`）时，回执中的 `threads_for_recheck`
（别名 `pending_recheck`）统计**仍持有本公告旧版出处的不同团**：引用版号不超过
本次换版前现行版号的咨询都计入，同一团连续跨越多个版次也只占一个名额；团续谈后
改领湾口出处（证据改指 `CP-BAY`）即不再计入。回执的 `first_call_consultation`
给出首通电话应拨打的咨询号，按码头“先拦最早下水船”排序（出发分钟升序，同刻船多
优先，咨询号兜底）；没有待复核团时为空字符串。

早班四个签发席并发办理同一张签发凭证时，`app/signing.py` 的凭证台账保证只签发一次：
各席返回同一份回执并各留一条 `sign_handlings` 经手记录；断线隔一版换人用原凭证重试
读回原回执；同凭证写不同时段返回 409，先签回执仍然有效。`python3 -m app recheck-demo`
用 1000 份咨询、八次换版和四席并发完整演示该场景（含第 95 百分位等候时间）。

## 业务流程

- 08:30 接收闸南落水点的普通访问。
- 08:35 顾客补充为三船和午前出发。
- 08:40 核对本团代办出处。
- 09:10 区段午前维护发出新版公告。
- 09:15 缓存里原段规则不再作为领证凭据。
- 09:20 从公众候补落水点重新发起咨询。

## HTTP 服务

通过环境变量传入三枚不同、长度至少 24 位的 ASCII 令牌。
`viewer` 可查询和反馈，`editor` 可导入和预演，`publisher` 可发布、回滚和审计。
`CATALOG_DB` 指定本地 SQLite 文件。`CATALOG_PORT` 可覆盖 Compose 的宿主机端口。

```sh
export CATALOG_VIEWER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_EDITOR_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_PUBLISHER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
docker compose up --build -d
```

默认 Compose 端口为 19857，健康检查为 `/healthz`。本地可运行 `python3 -m app serve --seed`。
可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。

## 目录结构

```text
app/                  Python 应用入口、命令和 HTTP 服务
  access.py           三角色授权与请求身份
  cli*.py             JSON 子命令、输入解析和错误退出
  http_api.py         ThreadingHTTPServer 与请求并发上限
  protocol.py         版本化 HTTP 路由及 JSON 请求边界
  db.py / schema.py   SQLite WAL 初始化、事务和表约束
  inventory.py        有序输入、软撤回与草稿快照
  postings.py         版本化倒排词项及增量更新
  releases.py         发布代次、校验与回滚
  release_checks.py   样例预演及校验签名
  search.py           请求读取固定代次并分发给领域引擎
  mutations.py        在同一事务内执行领域操作和重新发布
  feedback.py        曝光与反馈登记
  journal.py         幂等回执和审计事件
  signing.py         签发凭证台账、四席并发幂等回执与经手记录
  recheck_demo.py    闸南十点钟复核场景的端到端演示
  domain/            本业务查询、写入规则与演示数据
    contracts.py    项目约定、演示数据和可用操作
    engine.py       在线检索、推荐或答案选择
    workflow.py     业务变更校验及生成记录变更
    recheck.py      旧出处团去重计数与首通咨询号排序
    eligibility.py   查询和写入共用的业务规则
tests/               unittest 业务规则、并发、发布与端到端测试
examples/            正常查询、异常查询和上线操作 JSON
docs/                HTTP 合约和发布运行说明
Dockerfile           固定到 Python 3.11.2 的基础镜像
compose.yaml         API 服务和 SQLite 命名卷
requirements.txt     空依赖清单
pyproject.toml       工程元数据和可选 pytest 发现配置
```
