# 更新日志


## v1.3.0（2026-12-23 助手四D组）
- n8n式增强（独立模块 flowcore/plus.py）：凭证保险箱（PBKDF2+HMAC流加密+完整性MAC，文件0600，{{cred:name}}引用注入、工作流不落明文、列表不显示值）、执行数据（每节点输入快照/输出变化/耗时/状态，敏感键打码，executions 回放）、错误工作流（失败注入 error_* 变量走备用流程，不递归）、模板市场扩充至16个（+凭证API/错误告警/定时备份/Webhook带Token/CSV统计/备用分支，可搜索）、定时预览 schedule-preview（下N次cron）、webhook --require-token（仅127.0.0.1自动生成token）。
- CLI: cred-set/list/delete、templates-search、executions、schedule-preview、run-plus；GUI 模板库含扩充+「执行数据」。测试 42→48 全过。

## v1.2.0（2026-12-23）
子工作流节点（学 n8n Execute Sub-workflow / Node-RED subflow）：内嵌
工作流/库中名字/JSON 路径三种引用，inputs/outputs 变量映射、隔离
作用域（内部变量不外泄，未映射按 sub_ 前缀带回）、子流程日志并入
父日志、命令确认透传、子流程失败向父传播、递归成环与 5 层嵌套
上限拦截，validate 递归校验内嵌子流程。
合并汇总节点（学 n8n Merge / Make 聚合）：等全部上游分支定局后把
指定变量收成 dict。试运行 dry-run（学 Huginn）：CLI `run --dry-run`
与 GUI「试运行」，副作用节点只报告不真执行，不写入运行历史。
模板库扩至 10 个（+子工作流复用/合并汇总）。测试 34→42 个全过。

## v1.1.0（2026-12-22）
新节点：JSON 解析/生成（路径提取）、文本处理（拆分/合并/替换/截取/大小写/长度）、
CSV 读/写、条件多分支 switch（命名分支+默认）、循环遍历列表（逐项模板收集、
item/index 局部作用域）、计算表达式（AST 白名单安全求值，无 eval，`{{=表达式}}` 模板可用）。
可靠性：节点级自动重试（retry_times/延时/退避，命令拒绝与内网拦截不重试）、
运行历史（~/.puppy-flow/history.jsonl，最近 200 条，敏感键打码）+ rerun 按快照失败重跑。
触发器：定时支持 cron 表达式（5 字段，含名称/步长/范围，cron-next 查下次）；
Webhook 本机接收端点（显式开启、仅绑 127.0.0.1、可选 token、1MB 上限）。
安全：HTTP 节点默认拒绝本机/内网（含重定向），allow_private 显式开关才放行；
命令节点确认不变。变量作用域：set_var scope=temp 运行后清除。
模板库扩至 8 个自写模板（新增 JSON转CSV/文本清洗汇总/成绩多分支/Webhook记日志/
工作日定时日报）；GUI 节点分组、深浅主题、模板库与运行历史入口。
测试 34 个全过（原 17 + 新增 17）。诚实短板见 README。

## v1.0.0（2026-12-22）
首版：拖拽连线画布（tkinter）、触发器（手动/定时/文件变化轮询）、
节点（设置变量/日志/HTTP/读文件/写文件/条件分支/延时/命令需确认）、
{{变量}} 模板传递、运行日志与失败隔离、工作流 JSON 导入导出、
示例工作流、CLI（run/demo/watch/schedule/validate/export/import）。
纯标准库，无广告无会员无弹窗（命令确认弹窗是安全确认，非广告）。

路线：v1.1 Webhook 触发+循环节点；v1.2 更多集成节点与凭据保险箱；
v1.3 子工作流/并行汇合。诚实短板见 README。
