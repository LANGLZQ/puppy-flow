"""v1.3: 凭证保险箱/执行数据/错误工作流/模板扩充/定时预览。"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from flowcore import plus
from flowcore.cli import main
from flowcore.core import new_workflow, validate


def _wf(nodes, edges=None, variables=None):
    wf = new_workflow("测试流")
    wf["nodes"] = nodes
    wf["edges"] = edges or []
    wf["variables"] = variables or {}
    return wf


class TestPlus(unittest.TestCase):
    def test_vault_encrypt_roundtrip_wrong_passphrase(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cred.json"
            vault = plus.CredentialVault(path, "口令123")
            vault.set("my_api_key", "sk-secret-value")
            self.assertNotIn("sk-secret-value", path.read_text(encoding="utf-8"))
            self.assertEqual(vault.list_names(), ["my_api_key"])
            self.assertNotIn("sk-secret", repr(vault))
            again = plus.CredentialVault(path, "口令123")
            self.assertEqual(again.get("my_api_key"), "sk-secret-value")
            with self.assertRaises(ValueError):
                plus.CredentialVault(path, "错口令")
            self.assertTrue(again.delete("my_api_key"))

    def test_credential_ref_injection_not_in_workflow(self):
        with tempfile.TemporaryDirectory() as td:
            vault = plus.CredentialVault(Path(td) / "c.json", "pw")
            vault.set("token_x", "abc123")
            wf = _wf([{"id": "n1", "type": "set_var",
                       "config": {"var": "auth", "value": "Bearer {{cred:token_x}}"}}])
            self.assertEqual(plus.credential_refs(wf), ["token_x"])
            out = plus.run_with_execution(wf, vault=vault)
            self.assertEqual(out["result"].variables["auth"], "Bearer abc123")
            self.assertIn("{{cred:token_x}}", json.dumps(wf))  # 原工作流无明文

    def test_execution_records_node_io_redacted(self):
        wf = _wf([
            {"id": "n1", "type": "set_var",
             "config": {"var": "api_token", "value": "should-redact"}},
            {"id": "n2", "type": "expr",
             "config": {"expression": "1+2", "output_var": "total"}},
        ], edges=[{"from": "n1", "to": "n2"}])
        out = plus.run_with_execution(wf)
        nodes = out["execution"]["nodes"]
        self.assertEqual([n["node_id"] for n in nodes], ["n1", "n2"])
        self.assertEqual(nodes[1]["output_changes"]["total"], 3)
        blob = json.dumps(out["execution"], ensure_ascii=False)
        self.assertNotIn("should-redact", blob)  # 敏感键打码
        self.assertIn("n2", plus.format_execution(out["execution"]))
        with tempfile.TemporaryDirectory() as td:
            plus.save_execution(out["execution"], root=td)
            self.assertEqual(len(plus.load_executions(root=td)), 1)

    def test_error_workflow_runs_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            bad = _wf([{"id": "n1", "type": "file_read",
                        "config": {"path": str(Path(td) / "不存在.txt")}}])
            alert = [t for t in plus.extra_templates(td)
                     if t["workflow"]["name"] == "模板-错误告警记录"][0]["workflow"]
            out = plus.run_with_execution(bad, error_workflow=alert)
            self.assertEqual(out["result"].status, "failed")
            self.assertIsNotNone(out["error_result"])
            self.assertEqual(out["error_result"].status, "success")
            self.assertTrue((Path(td) / "alerts.log").exists())
            ok = _wf([{"id": "n1", "type": "log", "config": {"message": "hi"}}])
            out2 = plus.run_with_execution(ok, error_workflow=alert)
            self.assertIsNone(out2["error_result"])  # 成功不触发

    def test_templates_valid_and_searchable(self):
        rows = plus.list_templates()
        self.assertEqual(len(rows), 16)  # 基础10 + 扩充6
        for t in plus.extra_templates():
            self.assertEqual(validate(t["workflow"]), [], t["workflow"]["name"])
        self.assertTrue(plus.list_templates(query="凭证"))
        self.assertTrue(plus.list_templates(query="可靠性"))

    def test_schedule_preview_and_cli(self):
        runs = plus.next_runs("0 9 * * 1-5", 3)
        self.assertEqual(len(runs), 3)
        self.assertTrue(all(r.hour == 9 for r in runs))
        wf = _wf([])
        wf["trigger"] = {"type": "schedule", "cron": "30 22 * * *"}
        self.assertEqual(len(plus.schedule_preview(wf)["next_runs"]), 5)
        self.assertTrue(plus.make_webhook_token())
        with tempfile.TemporaryDirectory() as td:
            os.environ["PUPPY_FLOW_HOME"] = td
            os.environ["PUPPY_FLOW_PASSPHRASE"] = "pw-test"
            try:
                self.assertEqual(main(["templates-search", "凭证"]), 0)
                self.assertEqual(main(["cred-list"]), 0)
                self.assertEqual(main(["executions"]), 0)
            finally:
                os.environ.pop("PUPPY_FLOW_HOME", None)
                os.environ.pop("PUPPY_FLOW_PASSPHRASE", None)


if __name__ == "__main__":
    unittest.main()
