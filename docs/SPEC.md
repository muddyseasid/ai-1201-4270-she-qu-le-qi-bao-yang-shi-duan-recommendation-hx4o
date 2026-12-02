# 社区乐器保养时段推荐接口与数据契约

保养档期索引 → 合作站特征迁移 → 周转分和可约时窗 → 保养备选档期。同一查询固定读一个 SQLite 版本。配置表不变时，发布复用之前的模块版本；倒排只复制原有效切片并替换受影响的键。

## 业务请求

- `POST /api/book-bench` 接受 `query`、`scope`、`limit`、`facts` 及可选 `thread`。`query` 最长 480 个字符，结果量上限 20。样本业务字段为 `report_at`, `certification`, `appointment_at`, `turnover_bias`, `min_service_experience`, `max_missing_fields`, `expected_bore`。
- `POST /api/releases` 接受 `command`、`expected`、`reason`、按模块传递的 `operations`、`withdrawals` 或独立 `restore`。每项变更全量替换同键记录，`{"ref":"物料标识","delete":true}` 删除原记录。相同命令重试返回原回执；以同一标识提交不同内容返回 409。
- 返修率排序策略走独立的评审接口：`POST /api/strategy/proposals` 登记候选策略，`POST /api/strategy/evaluations` 用预约样例做隔离重放并给出可否接管的判定，`POST /api/strategy/grants` 仅在判定通过时登记批准，`POST /api/strategy/withdrawals` 撤回机台并让相关批准立即失效；`GET /api/strategy/status` 回看全部提案、评估与批准。重放只在冻结台账上计算，不推进发布版本，未获准或发布失败时旧策略继续返回预约首推。
- 重放打分启用报告时钟保护：`turnover_report.time` 晚于查询时刻的机台以 `future_turnover_report` 淘汰，晚于查询时刻的耗时报告不参与任何一路回放打分。冷门乐器由提案的 `minimum_coverage` 约束，候选策略少一个可用首推即判 `coverage_below_minimum`，不得接管。批准在预约查询（`POST /api/book-bench`）时按生效车道叠加到 `bench_turnover`，应答的 `context.strategy_grant` 记录生效批准；机台撤回后，引用该机台的批准随即失效，预约首推回退旧策略。
- `GET /api/status` 返回已提交的版本号、当前模块摘要和最近 15 次发布。每条查询也记录版本、请求者和结果数量。有效期及窗口为 `[starts, ends)`，时间字段按 UTC 秒处理，样本用独立重放时钟。
- 结果信用度与候选筛选属于业务规则。主要文本通道以标题、别名和原文的命中权重结合当前可见集合的逆文档频率打分；另一条按业务字段独立召回。秩融合对每路第 r 位累加 `权重 / (常数 + r)`，同分按记录号。窗口、权限、禁用和版本条件仍能淘汰命中项。

## 发布表字段

| 模块表 | 职责 | 字段 |
|---|---|---|
| `instrument_terms` | 组合词条按业务域和有效期解析，再沿别名展开。 | `form`, `expansions`, `scope`, `priority` |
| `bench_slots` | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `label`, `group`, `field`, `keywords`, `location_code`, `quality`, `turnover_report`, `certificates`, `return_ratio`, `booking_from`, `booking_until`, `bench_experience`, `bookings_wait`, `reachable_minutes`, `legacy_missing`, `station_clock_bias`, `observed_repairs`, `quality_band`, `reed_certs`, `valve_bore`, `pad_power`, `licensed_tenure`, `return_queue`, `closed_repairs`, `measured_ratio`, `turnaround_p75`, `sterilizers`, `unpack_time`, `standby_minutes`, `last_call_slack` |
| `booking_feature_map` | 将合作维修台分钟级周转兼容到现用小时值 | `canonical`, `legacy`, `factor`, `max_age`, `fallback`, `maximum` |
| `repair_skillband` | 不同管体和簧片维修证书限制预约台 | `offers`, `requires`, `unknown` |
| `bench_turnover` | 按闭合返修率与忙碌度校准推荐顺序 | `field`, `neutral`, `temperature`, `ceiling` |
| `capacity_calendar` | 剩余机台窗口须覆盖消毒及验收时长 | `start_field`, `end_field`, `span`, `cutoff` |
| `appointment_options` | 按交付门槛生成业务动作，附参考数据和诊断。 | `group_cap`, `min_score` |

## 异常与恢复

单行时间区间倒置、重复业务键、已删除记录重复删或同一作用域内规则重叠时，发布回执登记原因码，保留同批其他有效变更。
通过 `restore` 指向已提交版本，系统提交一个新的发布号。撤回登记及当前的权限或禁用表继续生效，可由发布者单独调整。
查询降级统一由相同业务路径输出。无匹配时 `result` 为空，`context.decision` 返回带 `no_action` 的结论。
