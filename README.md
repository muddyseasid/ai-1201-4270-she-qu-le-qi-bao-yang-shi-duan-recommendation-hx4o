> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 社区乐器保养时段推荐

社区乐器保养接待员用它处理管乐返保档期申请，输出兼容合作站数据后的可预约时段。合作站字段变更，保持可预约时段并给出降级原因。

## 终端演示

```sh
PYTHONPATH=src python3 -m reedservice demo
python3 -m unittest -v
PYTHONPATH=src python3 -m reedservice seed
PYTHONPATH=src python3 -m reedservice book-bench sample_data/request.json
PYTHONPATH=src python3 -m reedservice status
```

`demo` 在临时库跑完初始发布、增量、降级、回滚和复查。`seed`、`publish`、`book-bench` 与 `status` 则共享 `--db` 所指的 SQLite 台账，进程重启可继续使用。首次样本发布的预期版本为 0；同一个导入命令可以重复执行。

## 本机 API

```sh
docker compose up -d --build --wait
docker compose exec -T app python3 -m reedservice seed
curl -s http://127.0.0.1:18369/healthz
curl -s http://127.0.0.1:18369/routes
curl -s http://127.0.0.1:18369/api/book-bench \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer reedservice-replay-local' \
  --data-binary @sample_data/request.json
docker compose down
```

如需更换本机监听端口，启动 Compose 时设置 `HTTP_PORT`。CLI 可用 `--db` 指定台账位置。

`sample_data/reed_bench_availability.json` 保存可重放的台账变更和查询请求。服务应答包含发布版本、各模块所用配置、结果和降级原因。业务字段见 [接口与数据契约](docs/SPEC.md)，业务规则与单独的回归测试见 [规则和回归索引](docs/DEPTH.md)。

## 返修率排序策略评审

新排序策略不直接改台账，先提案、再用预约样例隔离重放，判定通过并获批后才在预约查询中接管：

```sh
PYTHONPATH=src python3 -m reedservice --db state/reedservice.sqlite3 strategy-propose proposal.json
PYTHONPATH=src python3 -m reedservice --db state/reedservice.sqlite3 strategy-evaluate evaluation.json
PYTHONPATH=src python3 -m reedservice --db state/reedservice.sqlite3 strategy-grant grant.json
PYTHONPATH=src python3 -m reedservice --db state/reedservice.sqlite3 strategy-status
PYTHONPATH=src python3 -m reedservice --db state/reedservice.sqlite3 strategy-withdraw withdrawal.json
```

- `strategy-evaluate` 的 `demand` 是一次 `book-bench` 请求；晚于其 `at` 的 `turnover_report` 不参与重放打分，并在 `future_reports_ignored` 中列出。
- 候选策略让冷门乐器少一个可用首推（低于提案 `minimum_coverage`）时 `verdict.approvable=false`，`strategy-grant` 会被拒绝，预约首推继续走旧策略。
- 机台撤回（专用接口或随 `releases` 的 `withdrawals`）会让引用该机台的批准立即失效；失效后 `book-bench` 应答不再带 `context.strategy_grant`。
- HTTP 对应路由为 `/api/strategy/proposals`、`/api/strategy/evaluations`、`/api/strategy/grants`、`/api/strategy/withdrawals` 与 `/api/strategy/status`，均需发布者凭据。
