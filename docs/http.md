# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| POST | /v1/signings | 签发凭证：credential(或 notice)、permit、revision、hours、可选 desk；返回待复核总数与首通电话咨询号 |
| GET | /v1/signings?credential=PN-xx | 读回签发回执与各签发席经手记录；不带 credential 时列出全部经手记录 |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |

`POST /v1/signings` 按签发凭证幂等：同一凭证、同一签发内容（公告版号与归一化时段）的并发或重试只签发一次，各席拿到同一份回执并各自留下经手记录；同一凭证携带不同时段返回 409，先签回执保持有效。待复核总数为仍持该公告旧出处的不同团数，跨越多版不重复计数；`first_call_consultation` 按最早出发时间选出首通咨询号，无团待复核时为空字符串。

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。
