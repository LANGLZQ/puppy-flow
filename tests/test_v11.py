import datetime, json, sys, tempfile, threading, unittest, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from flowcore.core import (check_url_allowed, cron_matches, eval_expr,
                           example_workflows, list_history, load_history,
                           new_workflow, next_cron, parse_cron, render,
                           rerun_history, run_schedule, run_workflow,
                           serve_webhook, validate)

def wf(nodes, edges, variables=None, trigger=None):
    w = new_workflow("t"); w["nodes"] = nodes; w["edges"] = edges
    w["variables"] = variables or {}
    if trigger: w["trigger"] = trigger
    return w

def node(nid, ntype, cfg=None):
    return {"id": nid, "type": ntype, "name": nid, "x": 0, "y": 0, "config": cfg or {}}

class TestExpr(unittest.TestCase):
    def test_arithmetic_and_funcs(self):
        v = {"score": 85, "name": "abc", "items": [1, 2, 3]}
        self.assertEqual(eval_expr("score * 2 + 1", v), 171)
        self.assertEqual(eval_expr("len(name) + items[1]", v), 5)
        self.assertEqual(eval_expr("'及格' if score >= 60 else '不及格'", v), "及格")
        self.assertEqual(eval_expr("upper(name)", v), "ABC")
        self.assertTrue(eval_expr("score >= 60 and len(items) == 3", v))
    def test_no_eval_escape(self):
        for bad in ("__import__('os')", "().__class__", "open('/etc/passwd')",
                    "score.__class__", "[x for x in items]"):
            with self.assertRaises(Exception, msg=bad):
                eval_expr(bad, {"score": 1, "items": [1]})
    def test_template_expression(self):
        self.assertEqual(render("共{{=a+b}}", {"a": 2, "b": 3}), "共5")
        self.assertEqual(render("{{=不存在+1}}", {}), "")
    def test_expr_node_and_temp_scope(self):
        w = wf([node("a", "set_var", {"var": "tmp", "value": "9", "scope": "temp"}),
                node("b", "expr", {"expression": "int(tmp) * 2", "output_var": "out"})],
               [{"from": "a", "to": "b"}])
        r = run_workflow(w)
        self.assertEqual(r.variables["out"], 18)
        self.assertNotIn("tmp", r.variables)  # temp 作用域运行后清除

class TestNewNodes(unittest.TestCase):
    def test_json_parse_path_and_stringify(self):
        w = wf([node("j", "json", {"mode": "parse", "input_var": "data",
                                    "path": "items.1.name", "output_var": "name"}),
                node("s", "json", {"mode": "stringify", "input_var": "data",
                                   "output_var": "text"})],
               [{"from": "j", "to": "s"}],
               {"data": '{"items": [{"name": "甲"}, {"name": "乙"}]}'})
        r = run_workflow(w)
        self.assertEqual(r.status, "success")
        self.assertEqual(r.variables["name"], "乙")
        self.assertIn("甲", r.variables["text"])
    def test_text_ops(self):
        w = wf([node("a", "text", {"op": "split", "input": " 苹果, 香蕉,,橙子 ",
                                    "sep": ",", "output_var": "parts"}),
                node("b", "text", {"op": "join", "input_var": "parts", "sep": "|",
                                   "output_var": "joined"}),
                node("c", "text", {"op": "replace", "input": "hello world",
                                   "find": "world", "replacement": "主人",
                                   "output_var": "greet"})],
               [{"from": "a", "to": "b"}])
        r = run_workflow(w)
        self.assertEqual(r.variables["parts"], ["苹果", "香蕉", "橙子"])
        self.assertEqual(r.variables["joined"], "苹果|香蕉|橙子")
        self.assertEqual(r.variables["greet"], "hello 主人")
    def test_csv_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = f"{d}/data.csv"
            w = wf([node("w", "csv_write", {"path": p, "rows_var": "rows"}),
                    node("r", "csv_read", {"path": p, "output_var": "back"})],
                   [{"from": "w", "to": "r"}],
                   {"rows": [{"名称": "苹果", "数量": 3}, {"名称": "香蕉", "数量": 5}]})
            r = run_workflow(w)
            self.assertEqual(r.status, "success")
            self.assertEqual(r.variables["back"][1], {"名称": "香蕉", "数量": "5"})
            self.assertEqual(r.variables["csv_count"], 2)
    def test_switch_multi_branch(self):
        def build(score):
            return wf([node("s", "switch", {"cases": [
                            {"branch": "excellent", "left": "{{score}}", "op": ">=", "right": "90"},
                            {"branch": "pass", "left": "{{score}}", "op": ">=", "right": "60"}],
                            "default_branch": "fail"}),
                       node("a", "log", {"message": "优"}),
                       node("b", "log", {"message": "及"}),
                       node("c", "log", {"message": "挂"})],
                      [{"from": "s", "to": "a", "branch": "excellent"},
                       {"from": "s", "to": "b", "branch": "pass"},
                       {"from": "s", "to": "c", "branch": "fail"}], {"score": score})
        for score, hit in (("95", "a"), ("70", "b"), ("10", "c")):
            r = run_workflow(build(score))
            self.assertIn(hit, r.executed)
            self.assertEqual(len([x for x in "abc" if x in r.executed]), 1)
    def test_loop_collect_and_scope_restore(self):
        w = wf([node("l", "loop", {"items_var": "fruits",
                                    "template": "{{=index+1}}:{{item}}",
                                    "output_var": "lines", "output_text_var": "text"})],
               [], {"fruits": ["苹果", "香蕉"], "item": "外层原值"})
        r = run_workflow(w)
        self.assertEqual(r.variables["lines"], ["1:苹果", "2:香蕉"])
        self.assertEqual(r.variables["loop_count"], 2)
        self.assertEqual(r.variables["item"], "外层原值")  # 循环变量不污染外层

class TestRetryHistory(unittest.TestCase):
    def test_node_retry_recovers(self):
        calls = {"n": 0}
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                calls["n"] += 1
                code = 500 if calls["n"] < 3 else 200
                body = b"ok" if code == 200 else b"err"
                self.send_response(code); self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
            def log_message(self, *a): pass
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            w = wf([node("h", "http", {"url": f"http://127.0.0.1:{srv.server_port}/",
                                        "allow_private": True, "fail_on_error_status": True,
                                        "retry_times": 3, "retry_delay_seconds": 0})], [])
            r = run_workflow(w)
            self.assertEqual(r.status, "success")
            self.assertEqual(calls["n"], 3)
            self.assertTrue(any("重试" in l["message"] for l in r.logs))
        finally:
            srv.shutdown()
    def test_retry_exhausted_and_no_retry_on_reject(self):
        w = wf([node("bad", "file_read", {"path": "/不存在/x.txt", "retry_times": 2,
                                          "retry_delay_seconds": 0})], [])
        r = run_workflow(w)
        self.assertIn("bad", r.failed)
        self.assertTrue(any("已重试 2 次" in l["message"] for l in r.logs))
        w2 = wf([node("cmd", "command", {"command": "echo hi", "retry_times": 3,
                                         "retry_delay_seconds": 0})], [])
        r2 = run_workflow(w2)  # 无确认 → 拒绝且不重试
        self.assertIn("cmd", r2.failed)
        self.assertFalse(any("秒后重试" in l["message"] for l in r2.logs))
    def test_history_and_rerun(self):
        with tempfile.TemporaryDirectory() as d:
            w = wf([node("l", "log", {"message": "hi {{name}}"})], [], {"name": "主人"})
            w["name"] = "历史测试"
            r = run_workflow(w, {"api_token": "should-not-leak"},
                             record_history=True, history_root=d)
            rows = list_history(root=d)
            self.assertEqual(rows[0]["id"], r.id)
            self.assertEqual(rows[0]["input_variables"]["api_token"], "***")  # 脱敏
            self.assertEqual(load_history(r.id, root=d)["status"], "success")
            r2 = rerun_history(r.id, root=d)
            self.assertEqual(r2.status, "success")
            self.assertEqual(len(list_history(root=d)), 2)

class TestCronWebhookHttpGuard(unittest.TestCase):
    def test_cron_parse_match_next(self):
        self.assertTrue(cron_matches("0 9 * * 1-5", datetime.datetime(2026, 12, 22, 9, 0)))  # 周二
        self.assertFalse(cron_matches("0 9 * * 1-5", datetime.datetime(2026, 12, 26, 9, 0)))  # 周六
        self.assertEqual(next_cron("*/15 * * * *", datetime.datetime(2026, 1, 1, 10, 7)),
                         datetime.datetime(2026, 1, 1, 10, 15))
        self.assertEqual(next_cron("0 9 1 JAN *", datetime.datetime(2026, 6, 1)),
                         datetime.datetime(2027, 1, 1, 9, 0))
        with self.assertRaises(ValueError):
            parse_cron("99 * * * *")
        with self.assertRaises(ValueError):
            parse_cron("* * * *")
    def test_schedule_cron_waits(self):
        w = wf([node("l", "log", {"message": "tick"})], [],
               trigger={"type": "schedule", "cron": "*/10 * * * *"})
        waits = []
        results = run_schedule(w, max_runs=1, sleep=waits.append,
                               now_fn=lambda: datetime.datetime(2026, 1, 1, 10, 3))
        self.assertEqual(len(results), 1)
        self.assertEqual(waits, [420.0])
    def test_webhook_local_only_and_token(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "hook.log")
            w = wf([node("w", "file_write", {"path": str(out),
                                             "content": "{{webhook_payload.msg}}",
                                             "append": True})], [],
                   trigger={"type": "webhook", "path": "/hook", "port": 0})
            ready = {}
            t = threading.Thread(target=lambda: serve_webhook(
                w, port=0, max_requests=1, token="t123",
                ready_callback=lambda port: ready.update(port=port)), daemon=True)
            t.start()
            for _ in range(100):
                if "port" in ready: break
                threading.Event().wait(0.05)
            url = f"http://127.0.0.1:{ready['port']}/hook"
            bad = urllib.request.Request(url, data=b'{"msg":"x"}', method="POST")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(bad, timeout=5)
            self.assertEqual(cm.exception.code, 401)
            req = urllib.request.Request(url, data='{"msg":"汪"}'.encode(), method="POST",
                                         headers={"X-Puppy-Token": "t123"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(json.loads(resp.read())["status"], "success")
            t.join(timeout=5)
            self.assertEqual(out.read_text(encoding="utf-8"), "汪")
    def test_http_private_blocked_by_default(self):
        for url in ("http://127.0.0.1:8080/", "http://10.0.0.5/", "http://192.168.1.1/",
                    "http://localhost/", "http://[::1]/"):
            with self.assertRaises(PermissionError, msg=url):
                check_url_allowed(url)
        check_url_allowed("http://127.0.0.1:8080/", allow_private=True)  # 显式开关放行
        w = wf([node("h", "http", {"url": "http://127.0.0.1:9/"})], [])
        r = run_workflow(w)
        self.assertIn("h", r.failed)
        self.assertTrue(any("内网" in l["message"] for l in r.logs))

class TestTemplatesV11(unittest.TestCase):
    def test_all_templates_valid_and_manual_run(self):
        with tempfile.TemporaryDirectory() as d:
            templates = example_workflows(d)
            self.assertGreaterEqual(len(templates), 8)
            for w in templates:
                self.assertEqual(validate(w), [], w["name"])
                if w["trigger"]["type"] == "manual":
                    self.assertEqual(run_workflow(w).status, "success", w["name"])
            self.assertIn("1. 苹果", Path(d, "summary.txt").read_text(encoding="utf-8"))
            self.assertIn("优秀", Path(d, "grade.txt").read_text(encoding="utf-8"))
            self.assertIn("苹果,3", Path(d, "report.csv").read_text(encoding="utf-8"))

if __name__ == "__main__":
    unittest.main()
