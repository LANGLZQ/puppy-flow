import argparse, getpass, json, os, sys
from pathlib import Path
from .core import (VERSION, WorkflowStore, eval_expr, example_workflows,
                   export_json, import_json, list_history, load_history,
                   next_cron, rerun_history, run_schedule, run_watch,
                   run_workflow, serve_webhook, validate)

def _vars(pairs):
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise ValueError(f"变量格式应为 名字=值：{p}")
        k, v = p.split("=", 1); out[k] = v
    return out

def _load_ref(store, ref):
    p = Path(ref).expanduser()
    return import_json(p) if p.exists() else store.load(ref)

def _print_result(r):
    for log in r.logs:
        print(f"[{log['time']}] [{log['level']}] {log['node']}: {log['message']}")
    print(f"状态：{r.status}  运行ID：{r.id}  变量：{json.dumps(r.variables, ensure_ascii=False, default=str)}")
    return 0 if r.status == "success" else 1

def main(argv=None):
    p = argparse.ArgumentParser(prog="puppy-flow", description="小狗自动化：拖拽连线工作流")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("gui"); sub.add_parser("list"); sub.add_parser("examples")
    sub.add_parser("templates"); sub.add_parser("version")
    h = sub.add_parser("history"); h.add_argument("--limit", type=int, default=20)
    h.add_argument("--show", default=None, help="按运行ID看详情")
    rr = sub.add_parser("rerun"); rr.add_argument("run_id")
    rr.add_argument("--yes", action="store_true", help="确认执行命令节点")
    cn = sub.add_parser("cron-next"); cn.add_argument("expr")
    ex = sub.add_parser("expr"); ex.add_argument("expression")
    ex.add_argument("--var", action="append", default=[])
    wh = sub.add_parser("webhook"); wh.add_argument("ref")
    wh.add_argument("--port", type=int, default=None)
    wh.add_argument("--path", default=None)
    wh.add_argument("--max-requests", type=int, default=1)
    wh.add_argument("--token", default=None)
    wh.add_argument("--var", action="append", default=[])
    wh.add_argument("--yes", action="store_true", help="确认执行命令节点")
    wh.add_argument("--require-token", action="store_true",
                    help="强制 token（未给 --token 则自动生成并打印；仅127.0.0.1）")
    for name in ("run", "validate", "watch", "schedule"):
        q = sub.add_parser(name); q.add_argument("ref")
        q.add_argument("--var", action="append", default=[])
        q.add_argument("--yes", action="store_true", help="确认执行命令节点（默认逐个询问/拒绝）")
        if name == "run":
            q.add_argument("--dry-run", action="store_true",
                           help="试运行：不真写文件/请求/执行命令，只报将做什么")
        if name == "watch":
            q.add_argument("--once", action="store_true", help="只检查一次文件是否变化")
            q.add_argument("--polls", type=int, default=5)
            q.add_argument("--interval", type=float, default=1.0)
        if name == "schedule":
            q.add_argument("--max-runs", type=int, default=1)
    d = sub.add_parser("demo"); d.add_argument("--dir", default="puppy-flow-demo")
    e = sub.add_parser("export"); e.add_argument("ref"); e.add_argument("dest")
    i = sub.add_parser("import"); i.add_argument("path")
    s = sub.add_parser("seed-examples"); s.add_argument("--dir", default="puppy-flow-demo")
    cs = sub.add_parser("cred-set", help="存凭证到本地加密库（口令走环境变量或交互输入）")
    cs.add_argument("name"); cs.add_argument("--vault", default="")
    cl = sub.add_parser("cred-list", help="列凭证名（不显示值）"); cl.add_argument("--vault", default="")
    cd = sub.add_parser("cred-delete", help="删凭证"); cd.add_argument("name"); cd.add_argument("--vault", default="")
    tm = sub.add_parser("templates-search", help="模板市场搜索（基础+v1.3扩充）")
    tm.add_argument("query", nargs="?", default="")
    ex2 = sub.add_parser("executions", help="执行数据：每节点输入/输出回放")
    ex2.add_argument("--limit", type=int, default=5); ex2.add_argument("--show", default="")
    sp = sub.add_parser("schedule-preview", help="定时预览接下来N次运行")
    sp.add_argument("ref"); sp.add_argument("-n", type=int, default=5)
    # run 增强参数（加在 run 子命令上需单独处理，见下方 run-plus）
    rp = sub.add_parser("run-plus", help="运行+执行数据+凭证注入+错误工作流")
    rp.add_argument("ref"); rp.add_argument("--var", action="append", default=[])
    rp.add_argument("--yes", action="store_true"); rp.add_argument("--vault", default="")
    rp.add_argument("--error-workflow", default="", help="失败时运行的错误工作流名/路径")
    a = p.parse_args(argv)
    store = WorkflowStore()
    try:
        if a.cmd in (None, "gui"):
            from .gui import run_gui; return run_gui(store)
        if a.cmd == "version":
            print(f"puppy-flow {VERSION}")
        elif a.cmd == "list":
            print("\n".join(store.list()) or "（还没有保存的工作流，先跑 seed-examples）")
        elif a.cmd in ("examples", "templates"):
            for w in example_workflows():
                print(f"{w['name']}  触发={w['trigger']['type']}  节点={len(w['nodes'])}")
        elif a.cmd == "seed-examples":
            for w in example_workflows(a.dir):
                print("已保存", store.save(w))
        elif a.cmd == "demo":
            rc = 0
            for w in example_workflows(a.dir):
                if w["trigger"]["type"] != "manual":
                    continue
                print(f"=== {w['name']} ===")
                rc |= _print_result(run_workflow(w, record_history=True))
            print(f"演示文件在：{Path(a.dir).resolve()}")
            return rc
        elif a.cmd == "validate":
            wf = _load_ref(store, a.ref); problems = validate(wf)
            print("合法 ✓" if not problems else "\n".join(problems))
            return 0 if not problems else 1
        elif a.cmd in ("run", "watch", "schedule"):
            wf = _load_ref(store, a.ref); variables = _vars(a.var)
            confirm = (lambda cmd, node: True) if a.yes else None
            if a.cmd == "run":
                return _print_result(run_workflow(
                    wf, variables, confirm, record_history=True,
                    dry_run=getattr(a, "dry_run", False)))
            if a.cmd == "schedule":
                trig = wf.get("trigger") or {}
                if trig.get("cron"):
                    print(f"cron {trig['cron']}，下次运行：{next_cron(trig['cron'])}"
                          "（程序需保持运行，Ctrl+C 退出）")
                return max([_print_result(r) for r in
                            run_schedule(wf, a.max_runs, confirm, variables=variables,
                                         record_history=True)] or [0])
            # watch
            from .core import FileWatcher, render
            path = render((wf.get("trigger") or {}).get("path", ""), {**wf.get("variables", {}), **variables})
            if a.once:
                print(f"监听文件：{path}（基线已记录，本次检查无变化即正常）")
                print("变化：", FileWatcher(path).check())
                return 0
            results = run_watch(wf, a.polls, a.interval, confirm, variables=variables,
                                record_history=True)
            print(f"轮询 {a.polls} 次，触发运行 {len(results)} 次")
            return max([_print_result(r) for r in results] or [0])
        elif a.cmd == "history":
            if a.show:
                e = load_history(a.show)
                print(json.dumps({k: v for k, v in e.items() if k != "workflow"},
                                 ensure_ascii=False, indent=2, default=str))
            else:
                rows = list_history(a.limit)
                for e in rows:
                    print(f"{e['id']}  {e.get('started_at','')}  {e.get('workflow_name','')}"
                          f"  {e.get('status','')}  触发={e.get('trigger_source','')}"
                          f"  失败节点={e.get('failed',[])}")
                if not rows:
                    print("（还没有运行历史，先 run 一次）")
        elif a.cmd == "rerun":
            confirm = (lambda cmd, node: True) if a.yes else None
            return _print_result(rerun_history(a.run_id, confirm))
        elif a.cmd == "cron-next":
            print(next_cron(a.expr))
        elif a.cmd == "expr":
            def _coerce(v):
                try: return int(v)
                except ValueError:
                    try: return float(v)
                    except ValueError: return v
            print(eval_expr(a.expression,
                            {k: _coerce(v) for k, v in _vars(a.var).items()}))
        elif a.cmd == "webhook":
            wf = _load_ref(store, a.ref)
            confirm = (lambda cmd, node: True) if a.yes else None
            trig = wf.get("trigger") or {}
            port = a.port if a.port is not None else trig.get("port", 8765)
            path = a.path or trig.get("path", "/hook")
            from . import plus as _plus
            if a.require_token and not a.token:
                a.token = _plus.make_webhook_token()
                print(f"已生成 token（请求头 X-Puppy-Token）：{a.token}")
            print(f"Webhook 已显式开启：http://127.0.0.1:{port}{path}"
                  f"（仅本机，收到 {a.max_requests} 次后退出，Ctrl+C 中止）")
            results = serve_webhook(wf, port=a.port, path=a.path,
                                    max_requests=a.max_requests, confirm=confirm,
                                    token=a.token, variables=_vars(a.var),
                                    record_history=True)
            return max([_print_result(r) for r in results] or [0])
        elif a.cmd == "export":
            print("已导出", export_json(_load_ref(store, a.ref), a.dest))
        elif a.cmd == "import":
            wf = import_json(a.path); print("已导入并保存", store.save(wf))
        elif a.cmd in ("cred-set", "cred-list", "cred-delete", "templates-search",
                       "executions", "schedule-preview", "run-plus"):
            from . import plus as _plus
            if a.cmd.startswith("cred-"):
                pw = os.environ.get("PUPPY_FLOW_PASSPHRASE") or getpass.getpass("凭证库口令：")
                vault = _plus.CredentialVault(a.vault or None, pw)
                if a.cmd == "cred-set":
                    value = getpass.getpass(f"凭证 {a.name} 的值（不回显）：")
                    vault.set(a.name, value); print(f"已加密存入凭证 {a.name}（值不显示）")
                elif a.cmd == "cred-list":
                    print("\n".join(vault.list_names()) or "（无凭证）")
                else:
                    print("已删除" if vault.delete(a.name) else "凭证不存在")
            elif a.cmd == "templates-search":
                for t in _plus.list_templates(query=a.query):
                    print(f"[{t['category']}] {t['name']} 触发={t['trigger']} 节点={t['nodes']} {t['desc']}")
            elif a.cmd == "executions":
                rows = _plus.load_executions(a.limit)
                if a.show:
                    match = [r for r in _plus.load_executions(1000) if r["run_id"] == a.show]
                    print(_plus.format_execution(match[0]) if match else "无此执行记录")
                else:
                    for r in rows:
                        print(f"{r['run_id']} 《{r['workflow_name']}》 {r['status']} 节点记录{len(r['nodes'])}")
                    if not rows: print("（还没有执行数据，先 run-plus 一次）")
            elif a.cmd == "schedule-preview":
                print(json.dumps(_plus.schedule_preview(_load_ref(store, a.ref), a.n),
                                 ensure_ascii=False, indent=2))
            elif a.cmd == "run-plus":
                wf = _load_ref(store, a.ref)
                vault = None
                if _plus.credential_refs(wf) or a.vault:
                    pw = os.environ.get("PUPPY_FLOW_PASSPHRASE") or getpass.getpass("凭证库口令：")
                    vault = _plus.CredentialVault(a.vault or None, pw)
                err_wf = _load_ref(store, a.error_workflow) if a.error_workflow else None
                confirm = (lambda cmd, node: True) if a.yes else None
                out = _plus.run_with_execution(wf, _vars(a.var), confirm,
                                               vault=vault, error_workflow=err_wf)
                _plus.save_execution(out["execution"])
                print(_plus.format_execution(out["execution"]))
                return 0 if out["result"].status == "success" else 1
    except (ValueError, KeyError, OSError, TypeError, SyntaxError) as e:
        print("错误：", e, file=sys.stderr); return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
