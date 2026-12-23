"""自动化增强（v1.3 新增，独立模块，对标 n8n）。

学 n8n 的 Credentials（凭证与工作流分离、加密存储、引用使用）、
Executions（每节点输入/输出回放）、Error Workflow（失败走备用
流程）、模板库与 Schedule Trigger 的公开功能概念，全部自写。
诚实标注：
- 凭证加密是标准库自写构造（PBKDF2 派生 + HMAC 流加密 +
  encrypt-then-MAC 完整性），未经审计；高价值密钥建议系统钥匙串。
  明文只在内存解锁期间存在，绝不写日志/历史（执行数据自动打码）。
- Webhook 仍仅 127.0.0.1；本模块提供强制 token 入口。
- 危险操作（命令节点）确认机制不变，透传 core。
"""
from __future__ import annotations

import base64
import copy
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path

from . import core
from .core import example_workflows, home_dir, new_workflow, next_cron, validate

_CRED_REF = re.compile(r"\{\{\s*cred:([\w.\-]+)\s*\}\}")


# ---------------- 凭证保险箱 ----------------
def _keystream(key, nonce, length):
    out, counter = b"", 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(4, "big"),
                        hashlib.sha256).digest()
        counter += 1
    return out[:length]


class CredentialVault:
    """本地加密凭证库：passphrase 解锁，文件 0600，只存密文。

    用法：vault = CredentialVault(path, passphrase); vault.set("api", "…")
    工作流里写 {{cred:api}} 引用，运行时 resolve_credentials 注入，
    工作流 JSON 本身不落明文。
    """

    def __init__(self, path=None, passphrase=""):
        if not passphrase:
            raise ValueError("凭证库需要口令（passphrase），不存明文")
        self.path = Path(path) if path else home_dir() / "credentials.json"
        self._passphrase = passphrase
        self._data = self._load()

    def _derive(self, salt):
        return hashlib.pbkdf2_hmac("sha256", self._passphrase.encode("utf-8"),
                                   salt, 200_000, dklen=32)

    def _load(self):
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        salt = base64.b64decode(raw["salt"])
        key = self._derive(salt)
        blob = base64.b64decode(raw["blob"])
        mac = raw["mac"]
        expect = hmac.new(key, salt + blob, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, expect):
            raise ValueError("凭证库口令错误或文件已损坏（完整性校验失败）")
        nonce, cipher = blob[:16], blob[16:]
        plain = bytes(a ^ b for a, b in zip(cipher, _keystream(key, nonce, len(cipher))))
        return json.loads(plain.decode("utf-8"))

    def _save(self):
        salt = os.urandom(16)
        key = self._derive(salt)
        nonce = os.urandom(16)
        plain = json.dumps(self._data, ensure_ascii=False).encode("utf-8")
        cipher = bytes(a ^ b for a, b in zip(plain, _keystream(key, nonce, len(plain))))
        blob = nonce + cipher
        payload = {"version": 1, "kdf": "pbkdf2-sha256-200k",
                   "salt": base64.b64encode(salt).decode(),
                   "blob": base64.b64encode(blob).decode(),
                   "mac": hmac.new(key, salt + blob, hashlib.sha256).hexdigest()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def set(self, name, value):
        if not re.fullmatch(r"[\w.\-]+", str(name)):
            raise ValueError("凭证名只能含字母/数字/下划线/点/连字符")
        self._data[str(name)] = str(value)
        self._save()
        return name

    def get(self, name):
        if name not in self._data:
            raise KeyError(f"凭证不存在：{name}（先 cred-set 存入）")
        return self._data[name]

    def list_names(self):
        """只列名字，永不返回明文。"""
        return sorted(self._data)

    def delete(self, name):
        existed = self._data.pop(name, None) is not None
        if existed:
            self._save()
        return existed

    def __repr__(self):
        return f"CredentialVault({self.path}, {len(self._data)} 条凭证，值不显示)"


def resolve_credentials(obj, vault):
    """把 {{cred:name}} 引用替换为凭证值（深拷贝，不改原工作流）。"""
    obj = copy.deepcopy(obj)

    def walk(value):
        if isinstance(value, str):
            return _CRED_REF.sub(lambda m: vault.get(m.group(1)), value)
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value

    return walk(obj)


def credential_refs(obj):
    return sorted(set(_CRED_REF.findall(json.dumps(obj, ensure_ascii=False))))


# ---------------- 执行数据（每节点输入/输出回放） ----------------
def _snapshot(variables):
    return core._redact(copy.deepcopy(
        {k: v for k, v in variables.items()
         if isinstance(v, (str, int, float, bool, list, dict)) or v is None}))


def run_with_execution(wf, variables=None, confirm=None, vault=None,
                       error_workflow=None, **run_kw):
    """运行并记录每节点输入变量快照/输出变化/状态/耗时（敏感键打码）。

    vault 给定时先注入 {{cred:}} 引用（原工作流不落明文）；
    error_workflow 给定时主流程失败/部分失败后运行错误工作流，
    注入 error_status/error_failed_nodes/error_summary 变量，
    错误工作流自身失败不再递归触发。
    返回 {result, execution:{run_id,nodes:[...]}, error_result|None}。
    """
    run_wf = resolve_credentials(wf, vault) if vault else wf
    records = []
    original = core._exec_node

    def instrumented(node, variables_, result, confirm_, ctx=None):
        before = _snapshot(variables_)
        start = time.monotonic()
        rec = {"node_id": node.get("id"), "node_type": node.get("type"),
               "node_name": node.get("name", ""), "input": before,
               "status": "done", "error": ""}
        try:
            outcome = original(node, variables_, result, confirm_, ctx)
            rec["branch"] = outcome if isinstance(outcome, (bool, str)) else None
            return outcome
        except Exception as exc:
            rec["status"] = "failed"
            rec["error"] = str(exc)
            raise
        finally:
            after = _snapshot(variables_)
            rec["output_changes"] = {k: v for k, v in after.items()
                                     if before.get(k) != v}
            rec["duration_ms"] = round((time.monotonic() - start) * 1000, 1)
            records.append(rec)

    core._exec_node = instrumented
    try:
        result = core.run_workflow(run_wf, variables, confirm, **run_kw)
    finally:
        core._exec_node = original
    execution = {"run_id": result.id, "workflow_name": result.workflow_name,
                 "status": result.status, "started_at": result.started_at,
                 "finished_at": result.finished_at, "nodes": records,
                 "executed": result.executed, "skipped": result.skipped,
                 "failed": result.failed}
    error_result = None
    if error_workflow is not None and result.status in ("failed", "partial"):
        err_vars = {
            "error_status": result.status,
            "error_failed_nodes": ",".join(result.failed),
            "error_workflow_name": result.workflow_name,
            "error_run_id": result.id,
            "error_summary": "；".join(
                f"{log['node']}: {log['message']}" for log in result.logs
                if log["level"] == "error")[:2000],
        }
        err_wf = resolve_credentials(error_workflow, vault) if vault else error_workflow
        error_result = core.run_workflow(err_wf, err_vars, confirm,
                                         trigger_source="error_workflow")
        execution["error_workflow"] = {
            "status": error_result.status, "run_id": error_result.id,
            "variables": _snapshot(err_vars)}
    return {"result": result, "execution": execution,
            "error_result": error_result}


def save_execution(execution, root=None, keep=100):
    path = (Path(root) if root else home_dir()) / "executions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    if path.exists():
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    lines.append(json.dumps(execution, ensure_ascii=False, default=str))
    path.write_text("\n".join(lines[-keep:]) + "\n", encoding="utf-8")
    return path


def load_executions(limit=20, root=None):
    path = (Path(root) if root else home_dir()) / "executions.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return list(reversed(out))[:limit]


def format_execution(execution):
    lines = [f"运行 {execution['run_id']} 《{execution['workflow_name']}》"
             f" 状态 {execution['status']}"]
    for rec in execution["nodes"]:
        lines.append(f"- [{rec['status']}] {rec['node_id']} ({rec['node_type']})"
                     f" {rec['duration_ms']}ms 输入:{json.dumps(rec['input'], ensure_ascii=False, default=str)[:200]}"
                     f" 输出变化:{json.dumps(rec['output_changes'], ensure_ascii=False, default=str)[:200]}"
                     + (f" 错误:{rec['error']}" if rec["error"] else ""))
    if execution.get("error_workflow"):
        lines.append(f"错误工作流已运行：{execution['error_workflow']['status']}")
    return "\n".join(lines)


# ---------------- 模板库扩充 ----------------
def extra_templates(out_dir="puppy-flow-demo"):
    """v1.3 新增自写模板（节点市场式扩充）：凭证/错误告警/定时/数据。"""
    templates = []

    cred_http = new_workflow("模板-凭证引用调API")
    cred_http["variables"] = {"out_dir": out_dir, "api_url": "https://example.com/api"}
    cred_http["nodes"] = [
        {"id": "a1", "type": "http", "name": "带凭证请求", "x": 60, "y": 80,
         "config": {"url": "{{api_url}}",
                    "headers": {"Authorization": "Bearer {{cred:my_api_key}}"},
                    "output_var": "api_body", "status_var": "api_status"}},
        {"id": "a2", "type": "file_write", "name": "存响应", "x": 340, "y": 80,
         "config": {"path": "{{out_dir}}/api-response.txt",
                    "content": "状态 {{api_status}}\n{{api_body}}\n"}},
    ]
    cred_http["edges"] = [{"from": "a1", "to": "a2"}]
    templates.append(("集成", cred_http,
                      "凭证用 {{cred:my_api_key}} 引用，工作流 JSON 不落明文；先 cred-set 存入。"))

    alert = new_workflow("模板-错误告警记录")
    alert["variables"] = {"out_dir": out_dir}
    alert["nodes"] = [
        {"id": "e1", "type": "file_write", "name": "记告警", "x": 60, "y": 80,
         "config": {"path": "{{out_dir}}/alerts.log", "append": True,
                    "content": "失败流程 {{error_workflow_name}} 状态 {{error_status}} "
                               "节点 {{error_failed_nodes}}：{{error_summary}}\n"}},
        {"id": "e2", "type": "log", "name": "告警日志", "x": 340, "y": 80,
         "config": {"message": "已记录告警（可改成 HTTP 通知节点）"}},
    ]
    alert["edges"] = [{"from": "e1", "to": "e2"}]
    templates.append(("可靠性", alert,
                      "作 error workflow 使用：主流程失败自动注入 error_* 变量后运行。"))

    backup = new_workflow("模板-定时备份笔记")
    backup["trigger"] = {"type": "schedule", "cron": "30 22 * * *",
                         "interval_seconds": 60}
    backup["variables"] = {"out_dir": out_dir, "note_path": "notes.txt"}
    backup["nodes"] = [
        {"id": "b1", "type": "file_read", "name": "读笔记", "x": 60, "y": 80,
         "config": {"path": "{{note_path}}", "output_var": "note_text"}},
        {"id": "b2", "type": "file_write", "name": "追加备份", "x": 340, "y": 80,
         "config": {"path": "{{out_dir}}/notes-backup.txt", "append": True,
                    "content": "---备份---\n{{note_text}}\n"}},
    ]
    backup["edges"] = [{"from": "b1", "to": "b2"}]
    templates.append(("定时", backup, "每晚 22:30 cron 定时备份（程序需保持运行）。"))

    webhook_secure = new_workflow("模板-Webhook带Token记日志")
    webhook_secure["trigger"] = {"type": "webhook", "path": "/hook", "port": 8765}
    webhook_secure["variables"] = {"out_dir": out_dir}
    webhook_secure["nodes"] = [
        {"id": "w1", "type": "file_write", "name": "追加日志", "x": 60, "y": 80,
         "config": {"path": "{{out_dir}}/webhook-secure.log", "append": True,
                    "content": "收到：{{webhook_text}}\n"}},
    ]
    webhook_secure["edges"] = []
    templates.append(("触发器", webhook_secure,
                      "webhook --require-token 开启：仅 127.0.0.1 + X-Puppy-Token。"))

    stats = new_workflow("模板-CSV统计汇总")
    stats["variables"] = {"out_dir": out_dir,
                          "data_json": '{"items": [{"名称": "苹果", "数量": 3}, {"名称": "香蕉", "数量": 5}]}'}
    stats["nodes"] = [
        {"id": "s1", "type": "json", "name": "解析", "x": 60, "y": 80,
         "config": {"mode": "parse", "input_var": "data_json", "path": "items",
                    "output_var": "rows"}},
        {"id": "s2", "type": "expr", "name": "计数", "x": 300, "y": 80,
         "config": {"expression": "len(rows)", "output_var": "row_count"}},
        {"id": "s3", "type": "file_write", "name": "写统计", "x": 540, "y": 80,
         "config": {"path": "{{out_dir}}/stats.txt",
                    "content": "共 {{row_count}} 行\n"}},
    ]
    stats["edges"] = [{"from": "s1", "to": "s2"}, {"from": "s2", "to": "s3"}]
    templates.append(("数据", stats, "JSON 解析→表达式计数→写统计文件。"))

    retry_demo = new_workflow("模板-失败重试与备用分支")
    retry_demo["variables"] = {"out_dir": out_dir, "score": "45"}
    retry_demo["nodes"] = [
        {"id": "r1", "type": "condition", "name": "达标？", "x": 60, "y": 120,
         "config": {"left": "{{score}}", "op": ">=", "right": "60"}},
        {"id": "r2", "type": "log", "name": "达标", "x": 340, "y": 60,
         "config": {"message": "达标：{{score}}"}},
        {"id": "r3", "type": "file_write", "name": "备用处理", "x": 340, "y": 200,
         "config": {"path": "{{out_dir}}/fallback.txt",
                    "content": "未达标走备用分支：{{score}}\n"}},
    ]
    retry_demo["edges"] = [{"from": "r1", "to": "r2", "branch": "true"},
                           {"from": "r1", "to": "r3", "branch": "false"}]
    templates.append(("可靠性", retry_demo,
                      "条件备用分支；节点另可配 retry_times 自动重试。"))
    return [{"category": cat, "workflow": copy.deepcopy(wf), "desc": desc}
            for cat, wf, desc in templates]


def list_templates(out_dir="puppy-flow-demo", query=""):
    """模板市场式列表：原有模板 + v1.3 扩充，可按关键词/分类搜。"""
    rows = [{"category": "基础", "name": wf["name"],
             "trigger": wf["trigger"]["type"], "nodes": len(wf["nodes"]),
             "desc": "", "workflow": wf}
            for wf in example_workflows(out_dir)]
    rows += [{"category": t["category"], "name": t["workflow"]["name"],
              "trigger": t["workflow"]["trigger"]["type"],
              "nodes": len(t["workflow"]["nodes"]), "desc": t["desc"],
              "workflow": t["workflow"]} for t in extra_templates(out_dir)]
    if query:
        q = query.lower()
        rows = [r for r in rows if q in r["name"].lower()
                or q in r["category"].lower() or q in r["desc"].lower()]
    return rows


# ---------------- 定时完善 ----------------
def next_runs(cron_expr, count=5, after=None):
    """预览接下来 N 次 cron 触发时刻（本地时间）。"""
    out, cursor = [], after
    for _ in range(max(1, int(count))):
        nxt = next_cron(cron_expr, cursor)
        out.append(nxt)
        cursor = nxt
    return out


def schedule_preview(wf, count=5):
    trig = wf.get("trigger") or {}
    if trig.get("type") != "schedule":
        return {"type": trig.get("type", "manual"),
                "note": "非定时触发器，无下次运行预览。"}
    if trig.get("cron"):
        return {"type": "schedule", "cron": trig["cron"],
                "next_runs": [d.isoformat(timespec="minutes")
                              for d in next_runs(trig["cron"], count)],
                "note": "本地时间；程序需保持运行，不是系统级守护进程。"}
    return {"type": "schedule",
            "interval_seconds": trig.get("interval_seconds"),
            "note": "间隔触发：启动后立即跑一次，之后每 interval 秒。"}


def make_webhook_token():
    return secrets.token_urlsafe(24)
