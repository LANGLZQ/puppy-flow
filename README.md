# 小狗自动化 puppy-flow v1.3.0

拖拽连线做自动化：触发器（手动/定时 cron/文件变化/Webhook 仅本机）→ 节点连成流程，
变量用 `{{变量}}` 在节点间传递，`{{=表达式}}` 可做安全计算。
无广告、无账号、数据全在本机，纯标准库。

## 用法
```bash
python puppy_flow.py                 # 图形界面（画布拖拽连线，节点分组+深浅主题）
python puppy_flow.py demo --dir ./demo-out   # 跑全部手动模板
python puppy_flow.py templates       # 模板库（8 个自写模板）
python puppy_flow.py seed-examples   # 把模板存进工作流库
python puppy_flow.py list
python puppy_flow.py run 示例-写问候文件 --var name=小明
python puppy_flow.py run ./my-flow.json --yes   # --yes 才允许命令节点执行
python puppy_flow.py validate ./my-flow.json
python puppy_flow.py export 示例-条件分支 ./out.json
python puppy_flow.py import ./out.json
python puppy_flow.py watch 示例-文件变化提醒 --polls 10 --interval 1
python puppy_flow.py schedule ./my-flow.json --max-runs 3   # interval 或 cron 触发
python puppy_flow.py cron-next "0 9 * * 1-5"                # 看 cron 下次触发
python puppy_flow.py webhook 模板-Webhook记日志 --port 8765 # 显式开启，仅 127.0.0.1
python puppy_flow.py history                 # 运行历史（最近 200 条）
python puppy_flow.py history --show <运行ID>
python puppy_flow.py rerun <运行ID> --yes    # 按历史快照重跑（失败重试）
python puppy_flow.py expr "score*2+1" --var score=21
python puppy_flow.py run ./my-flow.json --dry-run   # v1.2 试运行：不真写/请求/命令
```
工作流库：`~/.puppy-flow/workflows/`，运行历史：`~/.puppy-flow/history.jsonl`
（环境变量 `PUPPY_FLOW_HOME` 可改）。工作流就是一份 JSON，可导入导出、放进 Git。

## 节点（GUI 按组排列）
- 数据处理：设置变量 / 计算表达式 / JSON 解析·生成 / 文本处理（大小写/拆分/合并/替换/截取/长度）/ 读 CSV / 写 CSV
- 流程控制：条件分支（真/假）/ 条件多分支（switch，多个命名分支+默认）/ 循环遍历列表 / 子工作流（内嵌/库名/路径，输入输出映射，隔离作用域，防递归）/ 合并汇总（等全部分支定局收 dict）/ 延时
- 文件与网络：读文件 / 写文件（可追加）/ HTTP 请求
- 系统：写日志 / 运行命令（需确认）

## 变量与表达式
- `{{变量}}`、`{{变量.子键}}` 模板；`{{=score*2+len(name)}}` 安全表达式
  （AST 白名单求值，无 eval：支持算术/比较/布尔/三元/下标与
  len/str/int/float/round/min/max/abs/upper/lower/trim，属性访问与任意调用一律拒绝）。
- 作用域：设置变量可 `scope: temp`（运行结束清除）；循环的 item/index 是局部作用域，
  结束后恢复外层原值，不污染。

## 可靠性与安全
- **节点重试**：任意节点可配 `retry_times`（0-5）+ `retry_delay_seconds` + `retry_backoff`；
  命令被拒绝、内网拦截这类 PermissionError 不重试。
- **失败隔离**：节点失败记日志、下游跳过、独立分支照跑，状态 partial；
  `continue_on_error: true` 时下游继续。失败的运行可用 `rerun <运行ID>` 按快照重跑。
- **运行历史**：每次运行记录 ID/时间/触发来源/状态/日志/工作流快照；
  键名含 password/token/secret/key 的变量值在历史里自动打码。
- **命令节点默认需要确认**：GUI 弹窗；CLI 需 `--yes`；无确认回调一律拒绝。
- **HTTP 防内网**：默认拒绝指向本机/内网/链路本地的请求（含重定向跳转），
  确需访问时节点显式 `allow_private: true`。
- **Webhook 仅本机**：必须显式运行 `webhook` 命令才监听，只绑 127.0.0.1，
  可设 `--token`（请求头 `X-Puppy-Token`），请求体上限 1MB；
  JSON 体进 `webhook_payload`，原文进 `webhook_text`。

## 定时 cron
触发器 `{"type":"schedule","cron":"0 9 * * 1-5"}`：5 字段（分 时 日 月 周），
支持 `*`、`*/n`、`a-b`、`a-b/n`、逗号列表、`JAN-DEC`/`SUN-SAT` 名称，周日 0 或 7；
日与周都受限时按 cron 惯例取「或」。不用 cron 时仍可用 `interval_seconds`。

## 短板（诚实）
本地单机：无第三方应用集成（只有通用 HTTP）、循环是节点内遍历收集
（不能对下游子图逐项执行）、子工作流为同步等待（无异步不等待模式）、
并行是逻辑汇合非真多线程、文件变化是轮询不是系统事件、
定时与 Webhook 需程序保持运行（不是系统级守护进程）、Webhook 不对外暴露
（外网回调需自己做内网穿透并自担风险）、HTTP 防内网是解析时检查
（挡不住 DNS rebinding 的解析-连接竞态）、凭证保险箱为标准库自写加密构造（未经审计，高价值密钥建议系统钥匙串）；
GUI 未在真机逐平台验证（Xvfb 冒烟通过）。调研与取舍见 RESEARCH.md。

## v1.3 新增
- 凭证：`PUPPY_FLOW_PASSPHRASE=口令 python puppy_flow.py cred-set my_api_key`（值交互不回显），工作流里写 `{{cred:my_api_key}}`，`run-plus 工作流` 注入运行；`cred-list` 只列名。
- 执行数据：`run-plus` 记录每节点输入/输出变化，`executions --show <run_id>` 回放（敏感键打码）。
- 错误工作流：`run-plus 主流程 --error-workflow 模板-错误告警记录`；模板搜索 `templates-search 凭证`（共16个）。
- 定时预览 `schedule-preview 工作流 -n 5`；Webhook 强制 token：`webhook 工作流 --require-token`（仅127.0.0.1）。
