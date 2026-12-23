"""v1.2.0：子工作流 / 合并汇总 / 试运行 dry-run。"""
import json, tempfile, unittest
from pathlib import Path
from flowcore.core import (WorkflowStore, example_workflows, new_workflow,
                           run_workflow, validate)
from flowcore.cli import main as cli_main

def wf_of(name, nodes, edges, variables=None):
    wf = new_workflow(name)
    wf["nodes"], wf["edges"] = nodes, edges
    wf["variables"] = variables or {}
    return wf

class TestSubworkflow(unittest.TestCase):
    def test_embedded_inputs_outputs_isolation(self):
        child = wf_of("子-加倍", [
            {"id": "c1", "type": "expr",
             "config": {"expression": "int(n) * 2", "output_var": "doubled"}},
            {"id": "c2", "type": "set_var",
             "config": {"var": "secret_inner", "value": "不应外泄"}},
        ], [{"from": "c1", "to": "c2"}], {"n": "1"})
        parent = wf_of("父", [
            {"id": "p1", "type": "subworkflow",
             "config": {"workflow": child, "inputs": {"n": "{{n}}"},
                        "outputs": {"result": "doubled"}}},
        ], [], {"n": "21"})
        r = run_workflow(parent)
        self.assertEqual(r.status, "success", r.logs)
        self.assertEqual(r.variables["result"], 42)
        self.assertNotIn("secret_inner", r.variables)  # 隔离作用域
        self.assertNotIn("doubled", r.variables)

    def test_by_name_from_store_and_prefix_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            store = WorkflowStore(Path(d, "wfs"))
            store.save(wf_of("子-问候", [
                {"id": "c1", "type": "set_var",
                 "config": {"var": "greeting", "value": "汪 {{who}}"}},
            ], [], {"who": "主人"}))
            parent = wf_of("父", [
                {"id": "p1", "type": "subworkflow",
                 "config": {"workflow_name": "子-问候",
                            "inputs": {"who": "小明"}}},
            ], [])
            r = run_workflow(parent, store_root=Path(d, "wfs"))
            self.assertEqual(r.status, "success", r.logs)
            self.assertEqual(r.variables["sub_greeting"], "汪 小明")

    def test_recursion_and_depth_rejected(self):
        inner = wf_of("环", [
            {"id": "x", "type": "subworkflow",
             "config": {"workflow_name": "环"}},
        ], [])
        r = run_workflow(inner)
        self.assertNotEqual(r.status, "success")
        self.assertTrue(any("递归成环" in l["message"] for l in r.logs))

    def test_child_failure_propagates_and_validate(self):
        child = wf_of("子-失败", [
            {"id": "c1", "type": "file_read",
             "config": {"path": "/nonexistent-xyz.txt"}},
        ], [])
        parent = wf_of("父", [
            {"id": "p1", "type": "subworkflow", "config": {"workflow": child}},
            {"id": "p2", "type": "log", "config": {"message": "下游"}},
        ], [{"from": "p1", "to": "p2"}])
        r = run_workflow(parent)
        self.assertIn("p1", r.failed); self.assertIn("p2", r.skipped)
        bad = wf_of("坏", [{"id": "p1", "type": "subworkflow", "config": {}}], [])
        self.assertTrue(any("子工作流" in p for p in validate(bad)))

    def test_command_confirm_propagates(self):
        child = wf_of("子-命令", [
            {"id": "c1", "type": "command",
             "config": {"command": "echo hi"}},
        ], [])
        parent = wf_of("父", [
            {"id": "p1", "type": "subworkflow", "config": {"workflow": child}},
        ], [])
        r = run_workflow(parent)  # 无确认回调 -> 子流程命令也被拒绝
        self.assertNotEqual(r.status, "success")

class TestMergeAndDryRun(unittest.TestCase):
    def test_merge_waits_all_branches(self):
        wf = wf_of("合并", [
            {"id": "a", "type": "set_var", "config": {"var": "x", "value": "1"}},
            {"id": "b", "type": "set_var", "config": {"var": "y", "value": "2"}},
            {"id": "m", "type": "merge",
             "config": {"vars": "x,y", "output_var": "both"}},
        ], [{"from": "a", "to": "m"}, {"from": "b", "to": "m"}])
        r = run_workflow(wf)
        self.assertEqual(r.variables["both"], {"x": "1", "y": "2"})

    def test_dry_run_no_side_effects(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "should-not-exist.txt")
            wf = wf_of("试运行", [
                {"id": "w", "type": "file_write",
                 "config": {"path": str(out), "content": "x"}},
                {"id": "c", "type": "command",
                 "config": {"command": "echo boom"}},
                {"id": "h", "type": "http",
                 "config": {"url": "https://example.com/"}},
                {"id": "l", "type": "log", "config": {"message": "done"}},
            ], [{"from": "w", "to": "c"}, {"from": "c", "to": "h"},
                {"from": "h", "to": "l"}])
            r = run_workflow(wf, dry_run=True)
            self.assertEqual(r.status, "success", r.logs)
            self.assertFalse(out.exists())
            self.assertTrue(any("[试运行]" in l["message"] for l in r.logs))
            # CLI --dry-run 同样不落盘
            src = Path(d, "wf.json"); src.write_text(json.dumps(wf), encoding="utf-8")
            self.assertEqual(cli_main(["run", str(src), "--dry-run"]), 0)
            self.assertFalse(out.exists())

    def test_templates_v12(self):
        templates = example_workflows("/tmp/pf-tpl")
        self.assertGreaterEqual(len(templates), 10)
        for w in templates:
            self.assertEqual(validate(w), [], w["name"])
        names = [w["name"] for w in templates]
        self.assertIn("模板-子工作流复用", names)
        self.assertIn("模板-合并汇总", names)

if __name__ == "__main__":
    unittest.main()
