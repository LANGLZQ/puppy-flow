import json, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from flowcore.core import (FileWatcher, WorkflowStore, eval_condition,
                           example_workflows, export_json, import_json,
                           new_workflow, render, run_schedule, run_watch,
                           run_workflow, validate)

def wf(nodes, edges, variables=None, trigger=None):
    w = new_workflow("t"); w["nodes"] = nodes; w["edges"] = edges
    w["variables"] = variables or {}
    if trigger: w["trigger"] = trigger
    return w

def node(nid, ntype, cfg=None):
    return {"id": nid, "type": ntype, "name": nid, "x": 0, "y": 0, "config": cfg or {}}

class TestTemplate(unittest.TestCase):
    def test_render(self):
        self.assertEqual(render("你好{{name}}", {"name": "主人"}), "你好主人")
    def test_render_nested_and_missing(self):
        self.assertEqual(render("{{a.b}}-{{nope}}", {"a": {"b": 3}}), "3-")
    def test_condition_ops(self):
        v = {"score": "85", "s": "hello"}
        self.assertTrue(eval_condition({"left": "{{score}}", "op": ">=", "right": "60"}, v))
        self.assertFalse(eval_condition({"left": "{{score}}", "op": "<", "right": "60"}, v))
        self.assertTrue(eval_condition({"left": "{{s}}", "op": "contains", "right": "ell"}, v))
        self.assertTrue(eval_condition({"left": "{{missing}}", "op": "empty"}, v))

class TestValidate(unittest.TestCase):
    def test_ok_and_cycle_and_bad_edge(self):
        good = wf([node("a", "log")], [])
        self.assertEqual(validate(good), [])
        cyc = wf([node("a", "log"), node("b", "log")],
                 [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}])
        self.assertTrue(any("环" in p for p in validate(cyc)))
        bad = wf([node("a", "log")], [{"from": "a", "to": "zzz"}])
        self.assertTrue(validate(bad))
        self.assertTrue(validate(wf([], [], trigger={"type": "file_watch", "path": ""})))
        self.assertTrue(validate(wf([node("a", "nope")], [])))

class TestRun(unittest.TestCase):
    def test_variable_passing_and_file_write(self):
        with tempfile.TemporaryDirectory() as d:
            w = wf([node("a", "set_var", {"var": "msg", "value": "汪{{name}}"}),
                    node("b", "file_write", {"path": f"{d}/out.txt", "content": "{{msg}}"})],
                   [{"from": "a", "to": "b"}], {"name": "主人"})
            r = run_workflow(w)
            self.assertEqual(r.status, "success")
            self.assertEqual(Path(d, "out.txt").read_text(encoding="utf-8"), "汪主人")

    def test_condition_branch_true_and_false(self):
        with tempfile.TemporaryDirectory() as d:
            def build(score):
                return wf([node("c", "condition", {"left": "{{score}}", "op": ">=", "right": "60"}),
                           node("p", "file_write", {"path": f"{d}/r.txt", "content": "及格"}),
                           node("f", "file_write", {"path": f"{d}/r.txt", "content": "不及格"})],
                          [{"from": "c", "to": "p", "branch": "true"},
                           {"from": "c", "to": "f", "branch": "false"}], {"score": score})
            r = run_workflow(build("85"))
            self.assertEqual(Path(d, "r.txt").read_text(encoding="utf-8"), "及格")
            self.assertIn("f", r.skipped)
            r = run_workflow(build("40"))
            self.assertEqual(Path(d, "r.txt").read_text(encoding="utf-8"), "不及格")
            self.assertIn("p", r.skipped)

    def test_failure_isolation(self):
        with tempfile.TemporaryDirectory() as d:
            w = wf([node("bad", "file_read", {"path": f"{d}/不存在.txt"}),
                    node("down", "log", {"message": "不该跑"}),
                    node("ok", "file_write", {"path": f"{d}/ok.txt", "content": "好"})],
                   [{"from": "bad", "to": "down"}])
            r = run_workflow(w)
            self.assertEqual(r.status, "partial")
            self.assertIn("bad", r.failed); self.assertIn("down", r.skipped)
            self.assertTrue(Path(d, "ok.txt").exists())

    def test_continue_on_error(self):
        w = wf([node("bad", "file_read", {"path": "/不存在/x.txt", "continue_on_error": True}),
                node("down", "log", {"message": "继续"})], [{"from": "bad", "to": "down"}])
        r = run_workflow(w)
        self.assertIn("down", r.executed)

    def test_command_requires_confirm(self):
        w = wf([node("cmd", "command", {"command": f"{sys.executable} -c \"print(42)\""})], [])
        r = run_workflow(w)  # 无确认回调 → 拒绝
        self.assertIn("cmd", r.failed)
        self.assertTrue(any("拒绝" in l["message"] for l in r.logs))
        r = run_workflow(w, confirm=lambda cmd, n: False)
        self.assertIn("cmd", r.failed)
        r = run_workflow(w, confirm=lambda cmd, n: True)
        self.assertEqual(r.status, "success")
        self.assertEqual(r.variables["command_output"], "42")

    def test_http_local_server(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"hello-flow"
                self.send_response(200); self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
            def log_message(self, *a): pass
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            w = wf([node("h", "http", {"url": f"http://127.0.0.1:{srv.server_port}/", "allow_private": True})], [])  # v1.1 默认防内网，本地测试显式放行
            r = run_workflow(w)
            self.assertEqual(r.status, "success")
            self.assertEqual(r.variables["http_body"], "hello-flow")
            self.assertEqual(r.variables["http_status"], 200)
        finally:
            srv.shutdown()

    def test_delay_and_log(self):
        r = run_workflow(wf([node("d", "delay", {"seconds": 0.01}),
                             node("l", "log", {"message": "hi"})], [{"from": "d", "to": "l"}]))
        self.assertEqual(r.status, "success")

class TestTriggers(unittest.TestCase):
    def test_file_watcher_single_check(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.txt"); p.write_text("1", encoding="utf-8")
            watcher = FileWatcher(str(p))
            self.assertFalse(watcher.check())
            p.write_text("22", encoding="utf-8")
            self.assertTrue(watcher.check())
            self.assertFalse(watcher.check())

    def test_run_watch_triggers_on_change(self):
        with tempfile.TemporaryDirectory() as d:
            watched = Path(d, "w.txt"); watched.write_text("1", encoding="utf-8")
            w = wf([node("l", "file_write", {"path": f"{d}/hit.txt", "content": "变了"})], [],
                   trigger={"type": "file_watch", "path": str(watched)})
            calls = {"n": 0}
            def fake_sleep(_):
                calls["n"] += 1
                if calls["n"] == 1:
                    watched.write_text("222", encoding="utf-8")
            results = run_watch(w, max_polls=2, interval=0, sleep=fake_sleep)
            self.assertEqual(len(results), 1)
            self.assertTrue(Path(d, "hit.txt").exists())

    def test_run_schedule(self):
        w = wf([node("l", "log", {"message": "tick"})], [],
               trigger={"type": "schedule", "interval_seconds": 5})
        sleeps = []
        results = run_schedule(w, max_runs=3, sleep=sleeps.append)
        self.assertEqual(len(results), 3); self.assertEqual(sleeps, [5.0, 5.0])

class TestStoreExamples(unittest.TestCase):
    def test_export_import_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            w = example_workflows(d)[0]
            p = export_json(w, d)
            self.assertEqual(import_json(p)["name"], w["name"])
            store = WorkflowStore(Path(d, "store"))
            store.save(w)
            self.assertIn(w["name"], store.list())
            self.assertEqual(store.load(w["name"])["name"], w["name"])
            self.assertTrue(store.delete(w["name"]))

    def test_examples_run(self):
        with tempfile.TemporaryDirectory() as d:
            hello, branch, watch = example_workflows(d)[:3]
            self.assertEqual(run_workflow(hello).status, "success")
            self.assertIn("主人", Path(d, "greeting.txt").read_text(encoding="utf-8"))
            self.assertEqual(run_workflow(branch).status, "success")
            self.assertIn("及格", Path(d, "result.txt").read_text(encoding="utf-8"))
            self.assertEqual(validate(watch), [])

    def test_import_rejects_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "bad.json"); p.write_text(json.dumps({"nodes": [{"id": "a", "type": "nope"}]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                import_json(p)

if __name__ == "__main__":
    unittest.main()
