# 社区乐器保养时段推荐运行手册

## 重放和核对

初次投入时运行 `seed`，随后查看 `status`。运行 `demo` 会自动重复这两个环节并另外处理一次更新。
如果需要按步骤交接，将样本事件文件中 `seed`、`change`、`restore` 分别提取为 JSON，供 `publish` 使用。
依次核对第一次检索、`change.rejected`、第二次检索、回滚版本和复查结果。完整样本位于 `sample_data/reed_bench_availability.json`。

## 值守动作

在 `status` 确认待回退版本，再用单独的发布请求写入 `restore` 及当前 `expected`。命令失败时先读回状态，确认原因码，再决定重试原请求或登记一条新的发布。
文件库使用 WAL。拷贝正在运行的数据库时使用 SQLite 的备份接口，备份内带发布记录、撤回状态与曝光回执。
`docker compose down` 会保留数据卷，下次启动可继续查询；临时重放库由 `demo` 管理。

## 返修率排序策略接管

1. 用 `strategy-propose` 登记候选 `bench_turnover` 策略，标注车道、乐器和 `minimum_coverage`。
2. 用 `strategy-evaluate` 传入预约样例请求做重放；应答给出 `baseline` 与 `candidate` 的首推、覆盖量、`future_reports_ignored` 以及 `verdict`。重放不产生发布号。
3. 仅当 `verdict.approvable=true` 时 `strategy-grant` 才成功；否则保留旧策略，`book-bench` 照常返回旧首推。
4. 批准后 `book-bench` 的 `context.strategy_grant` 标识生效策略。机台撤回后相关批准失效，该字段消失并回退旧策略。
5. `strategy-status` 回看提案、评估和批准（含失效原因），用于交接核对。
