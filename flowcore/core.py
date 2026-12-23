"""小狗自动化核心：工作流模型、执行引擎、触发器。纯标准库。"""
import ast, copy, csv, datetime, hashlib, io, ipaddress, json, os, re, shlex, socket, subprocess, time, urllib.parse, urllib.request, urllib.error, uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

VERSION = "1.3.0"
NODE_TYPES = {
    "set_var": "设置变量", "log": "写日志", "http": "HTTP 请求",
    "file_read": "读文件", "file_write": "写文件", "condition": "条件分支",
    "delay": "延时", "command": "运行命令（需确认）",
    "json": "JSON 解析/生成", "text": "文本处理",
    "csv_read": "读 CSV", "csv_write": "写 CSV",
    "switch": "条件多分支", "loop": "循环遍历列表", "expr": "计算表达式",
    "subworkflow": "子工作流", "merge": "合并汇总",
}
# GUI 节点面板分组（深浅主题共用同一分组结构）
NODE_GROUPS = [
    ("数据处理", ["set_var", "expr", "json", "text", "csv_read", "csv_write"]),
    ("流程控制", ["condition", "switch", "loop", "subworkflow", "merge", "delay"]),
    ("文件与网络", ["file_read", "file_write", "http"]),
    ("系统", ["log", "command"]),
]
TRIGGER_TYPES = {"manual": "手动", "schedule": "定时", "file_watch": "文件变化",
                 "webhook": "Webhook（仅本机）"}
_TPL = re.compile(r"\{\{(.*?)\}\}", re.S)

def render(template, variables):
    """{{变量}} / {{变量.子键}} 模板替换，缺失替换为空串；
    {{=表达式}} 走安全求值（无 eval，见 eval_expr），出错替换为空串。"""
    if not isinstance(template, str):
        return template
    def repl(m):
        inner = m.group(1).strip()
        if inner.startswith("="):
            try:
                v = eval_expr(inner[1:].strip(), variables)
            except Exception:
                return ""
            return "" if v is None else str(v)
        if not re.fullmatch(r"[\w.]+", inner):
            return m.group(0)
        cur = variables
        for part in inner.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return ""
        return "" if cur is None else str(cur)
    return _TPL.sub(repl, template)

_EXPR_FUNCS = {
    "len": len, "str": str, "int": int, "float": float, "round": round,
    "min": min, "max": max, "abs": abs,
    "upper": lambda x: str(x).upper(), "lower": lambda x: str(x).lower(),
    "trim": lambda x: str(x).strip(),
}

def eval_expr(expr, variables):
    """安全表达式求值：AST 白名单，绝不 eval/exec。
    支持算术/比较/布尔/三元、变量、字典与列表下标、字面量，
    以及 len/str/int/float/round/min/max/abs/upper/lower/trim。
    属性访问、任意函数调用、导入一律拒绝。"""
    tree = ast.parse(str(expr), mode="eval")
    def ev(n):
        if isinstance(n, ast.Constant):
            if isinstance(n.value, (int, float, str, bool)) or n.value is None:
                return n.value
            raise ValueError("不支持的字面量")
        if isinstance(n, ast.Name):
            if n.id in variables:
                return variables[n.id]
            raise ValueError(f"未知变量：{n.id}")
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            op = type(n.op)
            if op is ast.Pow and (not isinstance(b, (int, float)) or abs(b) > 64):
                raise ValueError("幂指数过大")
            if op is ast.Mult and isinstance(a, (str, list)) and isinstance(b, int) and b > 10000:
                raise ValueError("重复次数过大")
            fn = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b,
                  ast.Mult: lambda: a * b, ast.Div: lambda: a / b,
                  ast.FloorDiv: lambda: a // b, ast.Mod: lambda: a % b,
                  ast.Pow: lambda: a ** b}.get(op)
            if fn is None:
                raise ValueError("不支持的运算符")
            out = fn()
            if isinstance(out, (str, list)) and len(out) > 1_000_000:
                raise ValueError("表达式结果过大")
            return out
        if isinstance(n, ast.UnaryOp):
            v = ev(n.operand)
            if isinstance(n.op, ast.USub): return -v
            if isinstance(n.op, ast.UAdd): return +v
            if isinstance(n.op, ast.Not): return not v
            raise ValueError("不支持的一元运算符")
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.Compare):
            left, out = ev(n.left), True
            for op, comp in zip(n.ops, n.comparators):
                right = ev(comp)
                fn = {ast.Eq: lambda: left == right, ast.NotEq: lambda: left != right,
                      ast.Gt: lambda: left > right, ast.Lt: lambda: left < right,
                      ast.GtE: lambda: left >= right, ast.LtE: lambda: left <= right,
                      ast.In: lambda: left in right,
                      ast.NotIn: lambda: left not in right}.get(type(op))
                if fn is None:
                    raise ValueError("不支持的比较运算符")
                out = out and fn(); left = right
            return out
        if isinstance(n, ast.IfExp):
            return ev(n.body) if ev(n.test) else ev(n.orelse)
        if isinstance(n, ast.Subscript):
            base, key = ev(n.value), ev(n.slice)
            return base[key]
        if isinstance(n, (ast.List, ast.Tuple)):
            return [ev(e) for e in n.elts]
        if isinstance(n, ast.Dict):
            return {ev(k): ev(v) for k, v in zip(n.keys, n.values)}
        if isinstance(n, ast.Call):
            if not isinstance(n.func, ast.Name) or n.func.id not in _EXPR_FUNCS or n.keywords:
                raise ValueError("只允许白名单函数：" + "/".join(_EXPR_FUNCS))
            return _EXPR_FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ValueError(f"表达式不支持：{type(n).__name__}（属性访问/导入等一律拒绝）")
    return ev(tree.body)

def render_obj(obj, variables):
    if isinstance(obj, str):
        return render(obj, variables)
    if isinstance(obj, dict):
        return {k: render_obj(v, variables) for k, v in obj.items()}
    if isinstance(obj, list):
        return [render_obj(v, variables) for v in obj]
    return obj

def new_workflow(name="未命名工作流"):
    return {"name": name, "version": 1,
            "trigger": {"type": "manual", "interval_seconds": 60, "path": ""},
            "variables": {}, "nodes": [], "edges": []}

def validate(wf):
    """返回问题列表（空=合法）。"""
    problems = []
    if not isinstance(wf, dict):
        return ["工作流必须是 JSON 对象"]
    trig = wf.get("trigger") or {}
    if trig.get("type", "manual") not in TRIGGER_TYPES:
        problems.append(f"未知触发器类型：{trig.get('type')}")
    if trig.get("type") == "schedule":
        if trig.get("cron"):
            try:
                parse_cron(trig["cron"])
            except ValueError as e:
                problems.append(f"cron 表达式不合法：{e}")
        elif not (isinstance(trig.get("interval_seconds"), (int, float)) and trig["interval_seconds"] > 0):
            problems.append("定时触发器需要 interval_seconds > 0 或 cron 表达式")
    if trig.get("type") == "webhook":
        if not str(trig.get("path", "/hook")).startswith("/"):
            problems.append("Webhook 触发器 path 必须以 / 开头")
        port = trig.get("port", 8765)
        if not (isinstance(port, int) and 0 <= port <= 65535):
            problems.append("Webhook 触发器 port 必须是 0-65535 的整数")
    if trig.get("type") == "file_watch" and not trig.get("path"):
        problems.append("文件变化触发器需要 path")
    ids = set()
    for n in wf.get("nodes", []):
        nid = n.get("id")
        if not nid:
            problems.append("有节点缺 id"); continue
        if nid in ids:
            problems.append(f"节点 id 重复：{nid}")
        ids.add(nid)
        if n.get("type") not in NODE_TYPES:
            problems.append(f"节点 {nid} 类型未知：{n.get('type')}")
        cfg = n.get("config") or {}
        rt = cfg.get("retry_times", 0)
        if not (isinstance(rt, int) and 0 <= rt <= 5):
            problems.append(f"节点 {nid} retry_times 必须是 0-5 的整数")
        if n.get("type") == "subworkflow":
            if not (cfg.get("workflow") or cfg.get("workflow_name") or cfg.get("path")):
                problems.append(f"子工作流节点 {nid} 需要 workflow（内嵌）/"
                                "workflow_name（库中名字）/path（JSON 路径）之一")
            if cfg.get("workflow") is not None:
                if not isinstance(cfg["workflow"], dict):
                    problems.append(f"子工作流节点 {nid} 的 workflow 必须是对象")
                else:
                    for prob in validate(cfg["workflow"]):
                        problems.append(f"子工作流节点 {nid} 内嵌工作流：{prob}")
            for key in ("inputs", "outputs"):
                if cfg.get(key) is not None and not isinstance(cfg[key], dict):
                    problems.append(f"子工作流节点 {nid} 的 {key} 必须是对象（变量映射）")
        if n.get("type") == "switch":
            cases = cfg.get("cases") or []
            if not cases:
                problems.append(f"多分支节点 {nid} 需要 cases 列表")
            for c in cases:
                if not re.fullmatch(r"[A-Za-z0-9_\-]+", str(c.get("branch", ""))):
                    problems.append(f"多分支节点 {nid} 的 branch 名不合法：{c.get('branch')}")
    for e in wf.get("edges", []):
        if e.get("from") not in ids or e.get("to") not in ids:
            problems.append(f"连线指向不存在的节点：{e}")
        if e.get("branch") is not None and not re.fullmatch(r"[A-Za-z0-9_\-]+", str(e["branch"])):
            problems.append(f"连线 branch 名不合法（true/false/default 或多分支名）：{e}")
    # 环检测
    graph = {i: [] for i in ids}
    for e in wf.get("edges", []):
        if e.get("from") in graph and e.get("to") in ids:
            graph[e["from"]].append(e["to"])
    state = {}
    def dfs(u):
        state[u] = 1
        for v in graph.get(u, []):
            if state.get(v) == 1:
                return True
            if state.get(v, 0) == 0 and dfs(v):
                return True
        state[u] = 2
        return False
    if any(state.get(i, 0) == 0 and dfs(i) for i in list(ids)):
        problems.append("工作流有环（循环请用「循环遍历列表」节点，不支持连线成环）")
    return problems

def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None

def eval_condition(cfg, variables):
    left = render(str(cfg.get("left", "")), variables)
    op = cfg.get("op", "==")
    right = render(str(cfg.get("right", "")), variables)
    if op == "exists":
        return left != ""
    if op == "empty":
        return left == ""
    if op == "truthy":
        return left.lower() not in ("", "false", "0", "none", "no")
    if op == "contains":
        return right in left
    ln, rn = _num(left), _num(right)
    a, b = (ln, rn) if ln is not None and rn is not None else (left, right)
    return {"==": a == b, "!=": a != b, ">": a > b, "<": a < b,
            ">=": a >= b, "<=": a <= b}.get(op, False)

# ---------- cron 表达式（5 字段：分 时 日 月 周） ----------
_CRON_MONTHS = {m: i + 1 for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
_CRON_DOWS = {d: i for i, d in enumerate(["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"])}

def _cron_field(text, lo, hi, names=None):
    values = set()
    for part in str(text).split(","):
        part = part.strip().upper()
        if not part:
            raise ValueError("cron 字段为空")
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError("cron 步长必须 > 0")
        def num(x):
            if names and x in names:
                return names[x]
            return int(x)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1); a, b = num(x), num(y)
        else:
            a = b = num(part)
        if not (lo <= a <= hi and lo <= b <= hi and a <= b):
            raise ValueError(f"cron 值超出范围 {lo}-{hi}：{part}")
        values.update(range(a, b + 1, step))
    return values

def parse_cron(expr):
    """解析 5 字段 cron（分 时 日 月 周），支持 * 、*/n、a-b、a-b/n、逗号列表、
    JAN-DEC / SUN-SAT 名称；周日可写 0 或 7。返回 5 个集合。"""
    fields = str(expr).strip().split()
    if len(fields) != 5:
        raise ValueError("cron 需要 5 个字段：分 时 日 月 周")
    minute = _cron_field(fields[0], 0, 59)
    hour = _cron_field(fields[1], 0, 23)
    dom = _cron_field(fields[2], 1, 31)
    month = _cron_field(fields[3], 1, 12, _CRON_MONTHS)
    dow = {0 if v == 7 else v for v in _cron_field(fields[4], 0, 7, _CRON_DOWS)}
    return minute, hour, dom, month, dow

def cron_matches(expr, dt):
    minute, hour, dom, month, dow = parse_cron(expr)
    # 日与周都受限时按 cron 惯例取「或」；只有一个受限时只看那个
    dom_ok, dow_ok = dt.day in dom, (dt.weekday() + 1) % 7 in dow
    dom_restricted = len(dom) < 31; dow_restricted = len(dow) < 7
    day_ok = (dom_ok or dow_ok) if (dom_restricted and dow_restricted) else (dom_ok and dow_ok)
    return dt.minute in minute and dt.hour in hour and dt.month in month and day_ok

def next_cron(expr, after=None):
    """下一次触发时间（严格晚于 after，分钟粒度，本地时间）。"""
    parse_cron(expr)  # 先校验
    dt = (after or datetime.datetime.now()).replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    for _ in range(366 * 24 * 60 * 4):  # 最多找 4 年（如 2 月 29 日）
        if cron_matches(expr, dt):
            return dt
        dt += datetime.timedelta(minutes=1)
    raise ValueError("4 年内找不到 cron 触发时间")


class RunResult:
    def __init__(self, workflow_name="", trigger_source="manual"):
        self.id = uuid.uuid4().hex[:12]
        self.workflow_name = workflow_name
        self.trigger_source = trigger_source
        self.started_at = datetime.datetime.now().isoformat(timespec="seconds")
        self.finished_at = None
        self.status = "success"   # success / partial / failed
        self.logs = []            # {node, level, message, time}
        self.variables = {}
        self.executed, self.skipped, self.failed = [], [], []
        self._temp_vars = set()   # scope=temp 的变量，运行结束即清除
    def log(self, node, level, message):
        self.logs.append({"node": node, "level": level, "message": str(message),
                          "time": time.strftime("%H:%M:%S")})
    def to_dict(self):
        return {"id": self.id, "workflow_name": self.workflow_name,
                "trigger_source": self.trigger_source,
                "started_at": self.started_at, "finished_at": self.finished_at,
                "status": self.status, "executed": self.executed,
                "skipped": self.skipped, "failed": self.failed,
                "variables": self.variables, "logs": self.logs}

def _host_is_private(host):
    """主机名/IP 是否指向本机或内网（SSRF 防护）。解析失败按不安全处理。"""
    host = (host or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".local"):
        return True
    def bad(ip):
        return (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)
    try:
        return bad(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True
    return any(bad(ipaddress.ip_address(info[4][0])) for info in infos)

def check_url_allowed(url, allow_private=False):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"只支持 http/https：{url}")
    if not allow_private and _host_is_private(parsed.hostname):
        raise PermissionError(
            f"已拦截指向本机/内网的 HTTP 请求：{parsed.hostname}"
            "（确需访问内网时，在节点配置里显式设置 allow_private: true）")

class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private):
        self.allow_private = allow_private
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url_allowed(newurl, self.allow_private)  # 重定向也不能绕进内网
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def _dig(value, path):
    cur = value
    for part in str(path or "").split("."):
        if not part:
            continue
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(f"路径不存在：{path}（卡在 {part}）")
    return cur

_MISSING = object()

def _exec_node(node, variables, result, confirm, ctx=None):
    """执行单节点；condition 返回 True/False，switch 返回分支名，其余 None。失败抛异常。"""
    raw = node.get("config") or {}
    t, cfg = node["type"], render_obj(raw, variables)
    ctx = ctx or {}
    if ctx.get("dry_run") and t in ("file_write", "csv_write", "http",
                                    "command", "delay"):
        # 试运行（学 Huginn dry-run）：只报将做什么，绝不真写/真请求/真执行
        what = {"file_write": f"写文件 {cfg.get('path')}",
                "csv_write": f"写 CSV {cfg.get('path')}",
                "http": f"HTTP {cfg.get('method', 'GET')} {cfg.get('url')}",
                "command": f"运行命令 {cfg.get('command')}",
                "delay": f"延时 {cfg.get('seconds', 0)} 秒"}[t]
        result.log(node["id"], "info", f"[试运行] 将{what}（未真执行）")
        if t == "http":
            variables[cfg.get("output_var", "http_body")] = ""
            variables[cfg.get("status_var", "http_status")] = 0
        if t == "command":
            variables[cfg.get("output_var", "command_output")] = ""
            variables[cfg.get("exit_var", "command_exit")] = 0
        return None
    if t == "set_var":
        scope = cfg.get("scope", "run")
        if scope not in ("run", "temp"):
            raise ValueError(f"变量 scope 只能是 run/temp：{scope}")
        variables[cfg.get("var", "value")] = cfg.get("value", "")
        if scope == "temp":
            result._temp_vars.add(cfg.get("var", "value"))
        result.log(node["id"], "info", f"变量 {cfg.get('var')} = {cfg.get('value','')}（作用域 {scope}）")
    elif t == "log":
        result.log(node["id"], "info", cfg.get("message", ""))
    elif t == "delay":
        secs = min(max(float(cfg.get("seconds", 0) or 0), 0), 3600)
        result.log(node["id"], "info", f"延时 {secs} 秒")
        time.sleep(secs)
    elif t == "file_read":
        p = Path(cfg["path"]).expanduser()
        text = p.read_text(encoding=cfg.get("encoding", "utf-8"))
        variables[cfg.get("output_var", "file_text")] = text
        result.log(node["id"], "info", f"已读 {p}（{len(text)} 字）")
    elif t == "file_write":
        p = Path(cfg["path"]).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if cfg.get("append") else "w"
        with open(p, mode, encoding=cfg.get("encoding", "utf-8")) as f:
            f.write(str(cfg.get("content", "")))
        result.log(node["id"], "info", f"已{'追加' if mode=='a' else '写入'} {p}")
    elif t == "http":
        url = cfg["url"]
        allow_private = bool(raw.get("allow_private", False))
        check_url_allowed(url, allow_private)  # 默认拒绝本机/内网，显式开关才放行
        headers = cfg.get("headers") or {}
        if isinstance(headers, str):
            headers = json.loads(headers) if headers.strip() else {}
        body = cfg.get("body")
        data = body.encode("utf-8") if isinstance(body, str) and body else None
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method=(cfg.get("method") or "GET").upper())
        try:
            opener = urllib.request.build_opener(_GuardedRedirect(allow_private))
            with opener.open(req, timeout=float(cfg.get("timeout", 15))) as resp:
                status, text = resp.status, resp.read(200_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:  # 非 2xx 也拿到状态与正文，不直接崩
            status, text = e.code, e.read(200_000).decode("utf-8", "replace")
        variables[cfg.get("output_var", "http_body")] = text
        variables[cfg.get("status_var", "http_status")] = status
        result.log(node["id"], "info", f"HTTP {req.method} {url} → {status}（{len(text)} 字）")
        if cfg.get("fail_on_error_status") and status >= 400:
            raise RuntimeError(f"HTTP 状态 {status}")
    elif t == "expr":
        value = eval_expr(raw.get("expression", ""), variables)
        variables[cfg.get("output_var", "expr_result")] = value
        result.log(node["id"], "info", f"表达式 {raw.get('expression','')} = {value}")
    elif t == "json":
        mode = cfg.get("mode", "parse")
        if mode == "parse":
            src = variables[raw["input_var"]] if raw.get("input_var") else cfg.get("text", cfg.get("input", ""))
            data = src if isinstance(src, (dict, list)) else json.loads(src)
            value = _dig(data, cfg.get("path", ""))
            variables[cfg.get("output_var", "json_value")] = value
            result.log(node["id"], "info", f"JSON 解析完成 → {cfg.get('output_var','json_value')}"
                       f"（{type(value).__name__}）")
        elif mode == "stringify":
            src = variables[raw["input_var"]] if raw.get("input_var") else cfg.get("value", "")
            text = json.dumps(src, ensure_ascii=False,
                              indent=2 if cfg.get("pretty") else None)
            variables[cfg.get("output_var", "json_text")] = text
            result.log(node["id"], "info", f"JSON 生成完成（{len(text)} 字）")
        else:
            raise ValueError(f"JSON 节点 mode 只能是 parse/stringify：{mode}")
    elif t == "text":
        src = variables[raw["input_var"]] if raw.get("input_var") else cfg.get("input", cfg.get("text", ""))
        op = cfg.get("op", "trim")
        if op == "join":
            if not isinstance(src, list):
                raise ValueError("文本 join 需要列表输入（用 input_var 指向列表变量）")
            value = str(cfg.get("sep", ",")).join(str(x) for x in src)
        elif op == "split":
            sep = cfg.get("sep", ",")
            parts = str(src).split(sep) if sep else str(src).split()
            value = [x.strip() for x in parts if x.strip() != ""]
        elif op == "replace":
            value = str(src).replace(str(cfg.get("find", "")), str(cfg.get("replacement", "")))
        elif op == "substring":
            start = int(cfg.get("start", 0) or 0)
            end = cfg.get("end")
            value = str(src)[start:int(end) if end not in (None, "") else None]
        elif op == "length":
            value = len(src)
        elif op in ("upper", "lower", "title", "trim", "reverse"):
            value = {"upper": str(src).upper(), "lower": str(src).lower(),
                     "title": str(src).title(), "trim": str(src).strip(),
                     "reverse": str(src)[::-1]}[op]
        else:
            raise ValueError(f"未知文本操作：{op}")
        variables[cfg.get("output_var", "text_result")] = value
        result.log(node["id"], "info", f"文本 {op} → {cfg.get('output_var','text_result')}")
    elif t == "csv_read":
        p = Path(cfg["path"]).expanduser()
        with open(p, newline="", encoding=cfg.get("encoding", "utf-8-sig")) as f:
            reader = csv.reader(f, delimiter=cfg.get("delimiter", ",") or ",")
            rows = [r for r in reader if r]
        if cfg.get("has_header", True) and rows:
            header, data = rows[0], [dict(zip(rows[0], r)) for r in rows[1:]]
        else:
            header, data = [], rows
        variables[cfg.get("output_var", "csv_rows")] = data
        variables[cfg.get("count_var", "csv_count")] = len(data)
        result.log(node["id"], "info", f"已读 CSV {p}：{len(data)} 行，表头 {header}")
    elif t == "csv_write":
        rows = variables[raw["rows_var"]] if raw.get("rows_var") else json.loads(cfg.get("rows", "[]"))
        if not isinstance(rows, list):
            raise ValueError("写 CSV 需要列表数据（rows_var 指向列表变量）")
        p = Path(cfg["path"]).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = cfg.get("fieldnames") or (list(rows[0].keys()) if rows and isinstance(rows[0], dict) else None)
        append = bool(cfg.get("append")) and p.exists() and p.stat().st_size > 0
        with open(p, "a" if append else "w", newline="", encoding=cfg.get("encoding", "utf-8")) as f:
            if fieldnames:
                w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore",
                                   delimiter=cfg.get("delimiter", ",") or ",")
                if not append:
                    w.writeheader()
                w.writerows(rows)
            else:
                csv.writer(f, delimiter=cfg.get("delimiter", ",") or ",").writerows(rows)
        result.log(node["id"], "info", f"已{'追加' if append else '写入'} CSV {p}：{len(rows)} 行")
    elif t == "switch":
        for case in raw.get("cases") or []:
            if eval_condition(case, variables):
                branch = str(case["branch"])
                variables[cfg.get("output_var", "switch_branch")] = branch
                result.log(node["id"], "info", f"多分支命中：{branch}")
                return branch
        branch = str(cfg.get("default_branch", "default"))
        variables[cfg.get("output_var", "switch_branch")] = branch
        result.log(node["id"], "info", f"多分支无命中，走默认：{branch}")
        return branch
    elif t == "loop":
        if raw.get("items_var"):
            items = variables[raw["items_var"]]
        elif cfg.get("items"):
            try:
                items = json.loads(cfg["items"])
            except (ValueError, TypeError):
                items = [x.strip() for x in str(cfg["items"]).splitlines() if x.strip()]
        else:
            items = []
        if isinstance(items, str):
            items = [x.strip() for x in items.splitlines() if x.strip()]
        if not isinstance(items, list):
            raise ValueError("循环遍历需要列表（items_var 指向列表，或 items 写 JSON 数组/每行一项）")
        item_var, index_var = cfg.get("item_var", "item"), cfg.get("index_var", "index")
        saved = {k: variables.get(k, _MISSING) for k in (item_var, index_var)}
        collected = []
        try:
            for i, item in enumerate(items):
                variables[item_var], variables[index_var] = item, i
                collected.append(render(str(raw.get("template", "{{item}}")), variables))
        finally:  # 循环变量是局部作用域：结束后恢复原值，不污染外层
            for k, v in saved.items():
                if v is _MISSING:
                    variables.pop(k, None)
                else:
                    variables[k] = v
        variables[cfg.get("output_var", "loop_results")] = collected
        variables[cfg.get("output_text_var", "loop_text")] = str(cfg.get("sep", "\n")).join(collected)
        variables[cfg.get("count_var", "loop_count")] = len(collected)
        result.log(node["id"], "info", f"循环遍历 {len(collected)} 项 → {cfg.get('output_var','loop_results')}")
    elif t == "merge":
        # 合并汇总（学 n8n Merge）：等全部上游分支定局后（引擎保证），
        # 把指定变量收成一个 dict；未指定则收当前全部变量快照
        names = cfg.get("vars") or raw.get("vars") or []
        if isinstance(names, str):
            names = [x.strip() for x in names.split(",") if x.strip()]
        collected = ({k: copy.deepcopy(variables[k]) for k in names
                      if k in variables} if names
                     else copy.deepcopy(variables))
        variables[cfg.get("output_var", "merged")] = collected
        result.log(node["id"], "info",
                   f"合并汇总 {len(collected)} 个变量 → "
                   f"{cfg.get('output_var', 'merged')}：{sorted(collected)}")
    elif t == "subworkflow":
        # 子工作流（学 n8n Execute Sub-workflow / Node-RED subflow）：
        # 输入映射进子流程（隔离作用域），输出映射回父流程；防递归成环+限深
        depth = int(ctx.get("depth", 0))
        if depth >= 5:
            raise ValueError("子工作流嵌套超过 5 层，已拒绝（防无限递归）")
        if isinstance(raw.get("workflow"), dict):
            child = copy.deepcopy(raw["workflow"])
        elif raw.get("path"):
            child = import_json(render(str(raw["path"]), variables))
        else:
            name = render(str(raw.get("workflow_name", "")), variables)
            if name in (ctx.get("stack") or []):
                raise ValueError("子工作流递归成环："
                                 + " → ".join(list(ctx["stack"]) + [name]))
            child = WorkflowStore(ctx.get("store_root")).load(name)
        stack = list(ctx.get("stack") or [])
        if child.get("name") in stack:
            raise ValueError(f"子工作流递归成环：{' → '.join(stack + [child.get('name')])}")
        inputs = {}
        for k, v in (raw.get("inputs") or {}).items():
            inputs[k] = render(v, variables) if isinstance(v, str) else copy.deepcopy(v)
        result.log(node["id"], "info",
                   f"调用子工作流「{child.get('name')}」（输入 {sorted(inputs)}）")
        child_ctx = dict(ctx, depth=depth + 1, stack=stack + [child.get("name")])
        child_result = run_workflow(child, inputs, confirm,
                                    trigger_source="subworkflow",
                                    sleep=ctx.get("sleep", time.sleep),
                                    _ctx=child_ctx)
        for log in child_result.logs:
            result.log(node["id"], log["level"],
                       f"[{child.get('name')}] {log['message']}")
        if child_result.status == "failed":
            raise RuntimeError(f"子工作流「{child.get('name')}」运行失败"
                               f"（失败节点 {child_result.failed}）")
        outputs = raw.get("outputs") or {}
        if outputs:
            for parent_var, child_var in outputs.items():
                if child_var not in child_result.variables:
                    raise KeyError(f"子工作流没有输出变量 {child_var}")
                variables[parent_var] = copy.deepcopy(
                    child_result.variables[child_var])
        else:
            prefix = str(cfg.get("output_prefix", "sub_"))
            for k, v in child_result.variables.items():
                variables[prefix + k] = copy.deepcopy(v)
        result.log(node["id"], "info",
                   f"子工作流「{child.get('name')}」完成（{child_result.status}，"
                   f"执行 {len(child_result.executed)} 节点）")
    elif t == "condition":
        ok = eval_condition(node.get("config") or {}, variables)
        result.log(node["id"], "info", f"条件结果：{'真' if ok else '假'}")
        return ok
    elif t == "command":
        raw = (node.get("config") or {}).get("command", "")
        cmd_text = render(raw if isinstance(raw, str) else " ".join(map(str, raw)), variables)
        require = (node.get("config") or {}).get("require_confirm", True)
        if require:
            if confirm is None:
                result.log(node["id"], "warn", f"命令未执行（无确认回调，默认拒绝）：{cmd_text}")
                raise PermissionError("命令节点需要确认，但没有确认回调，已拒绝执行")
            if not confirm(cmd_text, node):
                result.log(node["id"], "warn", f"命令被用户拒绝：{cmd_text}")
                raise PermissionError("用户拒绝执行命令")
        argv = raw if isinstance(raw, list) else shlex.split(cmd_text)
        argv = [render(str(a), variables) for a in argv]
        if not argv:
            raise ValueError("命令为空")
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=float(cfg.get("timeout", 60)))
        variables[cfg.get("output_var", "command_output")] = proc.stdout.strip()
        variables[cfg.get("exit_var", "command_exit")] = proc.returncode
        result.log(node["id"], "info", f"命令退出码 {proc.returncode}：{cmd_text}")
        if proc.returncode != 0 and cfg.get("fail_on_nonzero", True):
            raise RuntimeError(f"命令失败（{proc.returncode}）：{proc.stderr.strip()[:300]}")
    return None

def run_workflow(wf, variables=None, confirm=None, trigger_source=None,
                 record_history=False, history_root=None, sleep=time.sleep,
                 dry_run=False, store_root=None, _ctx=None):
    """按连线拓扑执行；条件/多分支只走命中边；单节点失败隔离；
    节点可配 retry_times（0-5）+ retry_delay_seconds + retry_backoff 自动重试
    （命令被拒绝等 PermissionError 不重试）。record_history 时写入运行历史。"""
    problems = validate(wf)
    result = RunResult(wf.get("name", "") if isinstance(wf, dict) else "",
                       trigger_source or (wf.get("trigger") or {}).get("type", "manual")
                       if isinstance(wf, dict) else "manual")
    if problems:
        result.status = "failed"
        for p in problems:
            result.log("-", "error", p)
        return result
    result.variables = dict(wf.get("variables") or {})
    result.variables.update(variables or {})
    nodes = {n["id"]: n for n in wf.get("nodes", [])}
    edges = wf.get("edges", [])
    incoming = {i: [e for e in edges if e["to"] == i] for i in nodes}
    outgoing = {i: [e for e in edges if e["from"] == i] for i in nodes}
    # state: pending/done/failed/skipped/blocked-branch
    state, branch_ok = {}, {}
    ctx = dict(_ctx or {})
    ctx.setdefault("dry_run", dry_run)
    ctx.setdefault("store_root", store_root)
    ctx.setdefault("sleep", sleep)
    ctx.setdefault("stack", [wf.get("name")] if isinstance(wf, dict) else [])
    result.log("-", "info", f"开始运行：{wf.get('name','')}（触发：{TRIGGER_TYPES.get(result.trigger_source, result.trigger_source)}"
               + ("，试运行：不真写文件/请求/命令）" if ctx.get("dry_run") else "）"))
    remaining = list(nodes)
    while remaining:
        progressed = False
        for nid in list(remaining):
            inc = incoming[nid]
            if any(state.get(e["from"]) is None for e in inc):
                continue  # 上游还没定
            # 判断是否可达：无入边=入口；任一入边来自成功节点且分支匹配
            reachable = not inc
            for e in inc:
                src = e["from"]
                if state.get(src) == "done":
                    b, outcome = e.get("branch"), branch_ok.get(src)
                    if b is None or outcome is None:
                        reachable = True
                    elif isinstance(outcome, bool):
                        reachable = reachable or (b == "true") == outcome
                    else:  # 多分支：边名与命中分支名一致才走
                        reachable = reachable or b == outcome
                elif state.get(src) == "failed" and (nodes[src].get("config") or {}).get("continue_on_error"):
                    reachable = True
            remaining.remove(nid); progressed = True
            if not reachable:
                state[nid] = "skipped"; result.skipped.append(nid)
                result.log(nid, "info", "跳过（分支未命中或上游失败）")
                continue
            cfg = nodes[nid].get("config") or {}
            retries = int(cfg.get("retry_times", 0) or 0)
            delay = min(max(float(cfg.get("retry_delay_seconds", 1) or 0), 0), 60)
            backoff = float(cfg.get("retry_backoff", 1) or 1)
            attempt = 0
            while True:
                attempt += 1
                try:
                    branch_ok[nid] = _exec_node(nodes[nid], result.variables, result, confirm, ctx)
                    state[nid] = "done"; result.executed.append(nid)
                    if attempt > 1:
                        result.log(nid, "info", f"第 {attempt} 次尝试成功")
                    break
                except PermissionError as exc:  # 命令拒绝/内网拦截：重试也没用，不重试
                    state[nid] = "failed"; result.failed.append(nid)
                    result.log(nid, "error", f"失败：{exc}")
                    break
                except Exception as exc:  # 失败隔离：记录、继续其他分支
                    if attempt <= retries:
                        wait = min(delay * (backoff ** (attempt - 1)), 60)
                        result.log(nid, "warn",
                                   f"第 {attempt} 次失败（{exc}），{wait:g} 秒后重试（{attempt}/{retries}）")
                        if wait:
                            sleep(wait)
                        continue
                    state[nid] = "failed"; result.failed.append(nid)
                    result.log(nid, "error", f"失败：{exc}" + (f"（已重试 {retries} 次）" if retries else ""))
                    break
        if not progressed:  # 理论上环已被 validate 拦住，兜底
            for nid in remaining:
                state[nid] = "skipped"; result.skipped.append(nid)
            break
    if result.failed:
        result.status = "partial" if result.executed else "failed"
    for k in result._temp_vars:  # temp 作用域变量运行结束即清除
        result.variables.pop(k, None)
    result.finished_at = datetime.datetime.now().isoformat(timespec="seconds")
    result.log("-", "info", f"运行结束：{result.status}（执行 {len(result.executed)}，跳过 {len(result.skipped)}，失败 {len(result.failed)}）")
    if record_history and not ctx.get("dry_run"):
        try:
            save_history(result, wf, variables, history_root)
        except OSError as exc:
            result.log("-", "warn", f"运行历史写入失败：{exc}")
    return result

# ---------- 运行历史 ----------
def _redact(obj):
    """历史里脱敏：键名含 password/token/secret/key 的值打码。"""
    if isinstance(obj, dict):
        return {k: ("***" if re.search(r"password|token|secret|api_?key", str(k), re.I)
                    else _redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(v) for v in obj]
    return obj

def history_path(root=None):
    return (Path(root) if root else home_dir()) / "history.jsonl"

def save_history(result, wf, input_variables=None, root=None, keep=200):
    """把一次运行（含工作流快照，可据此重跑/失败重试）追加进历史，只留最近 keep 条。"""
    path = history_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = result.to_dict()
    entry["variables"] = _redact(entry["variables"])
    entry["input_variables"] = _redact(dict(input_variables or {}))
    entry["workflow"] = copy.deepcopy(wf)
    lines = []
    if path.exists():
        lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines.append(json.dumps(entry, ensure_ascii=False, default=str))
    path.write_text("\n".join(lines[-keep:]) + "\n", encoding="utf-8")
    return entry

def list_history(limit=20, root=None):
    path = history_path(root)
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

def load_history(run_id, root=None):
    for entry in list_history(limit=10000, root=root):
        if entry.get("id") == run_id:
            return entry
    raise KeyError(f"没有这条运行历史：{run_id}")

def rerun_history(run_id, confirm=None, root=None):
    """按历史里的工作流快照+输入变量重跑一次（失败重试）；命令节点仍需 confirm。"""
    entry = load_history(run_id, root)
    return run_workflow(entry["workflow"], entry.get("input_variables") or {},
                        confirm, trigger_source="rerun",
                        record_history=True, history_root=root)

# ---------- 触发器 ----------
def file_snapshot(path):
    p = Path(path).expanduser()
    if not p.exists():
        return None
    if p.is_dir():
        items = sorted((str(f.relative_to(p)), f.stat().st_mtime_ns, f.stat().st_size)
                       for f in p.rglob("*") if f.is_file())
        return hashlib.sha256(repr(items).encode()).hexdigest()
    st = p.stat()
    return (st.st_mtime_ns, st.st_size)

class FileWatcher:
    """轮询式文件变化检测（单次 check 可测）。"""
    def __init__(self, path):
        self.path = path
        self._snap = file_snapshot(path)
    def check(self):
        snap = file_snapshot(self.path)
        changed = snap != self._snap
        self._snap = snap
        return changed

def run_watch(wf, max_polls=None, interval=2.0, confirm=None, sleep=time.sleep, variables=None,
              record_history=False, history_root=None):
    """轮询文件变化，变化时运行工作流。max_polls 限定轮数（测试/演示用）。"""
    path = render((wf.get("trigger") or {}).get("path", ""), variables or {})
    watcher, results, polls = FileWatcher(path), [], 0
    while max_polls is None or polls < max_polls:
        sleep(interval); polls += 1
        if watcher.check():
            results.append(run_workflow(wf, variables, confirm, trigger_source="file_watch",
                                        record_history=record_history,
                                        history_root=history_root, sleep=sleep))
    return results

def run_schedule(wf, max_runs=None, confirm=None, sleep=time.sleep, variables=None,
                 now_fn=datetime.datetime.now, record_history=False, history_root=None):
    """定时运行：trigger 可用 interval_seconds（每隔 N 秒）或 cron 表达式
    （等到下一个 cron 时刻再跑）。程序需保持运行，不是系统级守护进程。"""
    trig = wf.get("trigger") or {}
    results, runs = [], 0
    while max_runs is None or runs < max_runs:
        if trig.get("cron"):
            wait = max((next_cron(trig["cron"], now_fn()) - now_fn()).total_seconds(), 0)
            sleep(wait)
        results.append(run_workflow(wf, variables, confirm, trigger_source="schedule",
                                    record_history=record_history,
                                    history_root=history_root, sleep=sleep))
        runs += 1
        if not trig.get("cron") and (max_runs is None or runs < max_runs):
            sleep(float(trig.get("interval_seconds", 60)))
    return results

# ---------- Webhook（仅本机、显式开启才监听） ----------
def serve_webhook(wf, port=None, path=None, max_requests=1, confirm=None,
                  token=None, variables=None, record_history=False,
                  history_root=None, ready_callback=None):
    """在本机 127.0.0.1 起 Webhook 接收端点：POST 到 path 触发一次运行，
    请求体 JSON 进入变量 webhook_payload，原文进 webhook_text，查询串进
    webhook_query。只绑回环地址、不对外暴露；设 token 时要求请求头
    X-Puppy-Token 一致。max_requests 次触发后自动退出。GET /health 探活。"""
    trig = wf.get("trigger") or {}
    port = int(trig.get("port", 8765) if port is None else port)
    path = path or trig.get("path", "/hook")
    token = token if token is not None else trig.get("token")
    results = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def _reply(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        def do_GET(self):
            if urllib.parse.urlparse(self.path).path == "/health":
                self._reply(200, {"ok": True, "service": "puppy-flow webhook"})
            else:
                self._reply(404, {"ok": False, "error": "not found"})
        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != path:
                return self._reply(404, {"ok": False, "error": "path not found"})
            if token and self.headers.get("X-Puppy-Token") != token:
                return self._reply(401, {"ok": False, "error": "bad token"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_000_000:
                return self._reply(413, {"ok": False, "error": "body too large"})
            raw_body = self.rfile.read(length) if length else b""
            text = raw_body.decode("utf-8", "replace")
            try:
                payload = json.loads(text) if text.strip() else {}
            except ValueError:
                payload = {}
            run_vars = dict(variables or {})
            run_vars.update({"webhook_payload": payload, "webhook_text": text,
                             "webhook_query": dict(urllib.parse.parse_qsl(parsed.query))})
            r = run_workflow(wf, run_vars, confirm, trigger_source="webhook",
                             record_history=record_history, history_root=history_root)
            results.append(r)
            self._reply(200, {"ok": r.status == "success", "run_id": r.id,
                              "status": r.status})
    server = HTTPServer(("127.0.0.1", port), Handler)  # 只绑本机回环，绝不 0.0.0.0
    if ready_callback:
        ready_callback(server.server_port)
    try:
        while max_requests is None or len(results) < max_requests:
            server.handle_request()
    finally:
        server.server_close()
    return results

# ---------- 存储 / 导入导出 / 示例 ----------
def home_dir():
    return Path(os.environ.get("PUPPY_FLOW_HOME", Path.home() / ".puppy-flow"))

class WorkflowStore:
    def __init__(self, root=None):
        self.dir = Path(root) if root else home_dir() / "workflows"
        self.dir.mkdir(parents=True, exist_ok=True)
    def _path(self, name):
        safe = re.sub(r"[^\w\- ]+", "_", name).strip() or "workflow"
        return self.dir / f"{safe}.json"
    def save(self, wf):
        p = self._path(wf.get("name", "workflow"))
        p.write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding="utf-8")
        return p
    def load(self, name):
        p = self._path(name)
        if not p.exists():
            raise KeyError(f"没有这个工作流：{name}")
        return json.loads(p.read_text(encoding="utf-8"))
    def list(self):
        out = []
        for p in sorted(self.dir.glob("*.json")):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")).get("name", p.stem))
            except Exception:
                out.append(p.stem)
        return out
    def delete(self, name):
        p = self._path(name)
        if p.exists():
            p.unlink(); return True
        return False

def export_json(wf, dest):
    p = Path(dest).expanduser()
    if p.is_dir() or str(dest).endswith(("/", "\\")):
        p = p / f"{re.sub(r'[^\w\- ]+', '_', wf.get('name','workflow'))}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding="utf-8")
    return p

def import_json(path):
    wf = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    problems = validate(wf)
    if problems:
        raise ValueError("导入的工作流不合法：" + "；".join(problems))
    return wf

def example_workflows(out_dir="puppy-flow-demo"):
    """内置示例（自己写的）。out_dir 为写文件示例的输出目录。"""
    hello = new_workflow("示例-写问候文件")
    hello["variables"] = {"name": "主人", "out_dir": out_dir}
    hello["nodes"] = [
        {"id": "n1", "type": "set_var", "name": "拼问候语", "x": 60, "y": 80,
         "config": {"var": "greeting", "value": "汪！{{name}}，这是小狗自动化写的问候。"}},
        {"id": "n2", "type": "file_write", "name": "写文件", "x": 300, "y": 80,
         "config": {"path": "{{out_dir}}/greeting.txt", "content": "{{greeting}}\n"}},
        {"id": "n3", "type": "log", "name": "完成日志", "x": 540, "y": 80,
         "config": {"message": "已写好：{{greeting}}"}},
    ]
    hello["edges"] = [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}]

    branch = new_workflow("示例-条件分支")
    branch["variables"] = {"score": "85", "out_dir": out_dir}
    branch["nodes"] = [
        {"id": "c1", "type": "condition", "name": "分数>=60？", "x": 60, "y": 120,
         "config": {"left": "{{score}}", "op": ">=", "right": "60"}},
        {"id": "c2", "type": "file_write", "name": "及格", "x": 320, "y": 60,
         "config": {"path": "{{out_dir}}/result.txt", "content": "及格：{{score}}\n"}},
        {"id": "c3", "type": "file_write", "name": "不及格", "x": 320, "y": 200,
         "config": {"path": "{{out_dir}}/result.txt", "content": "不及格：{{score}}\n"}},
    ]
    branch["edges"] = [{"from": "c1", "to": "c2", "branch": "true"},
                       {"from": "c1", "to": "c3", "branch": "false"}]

    watch = new_workflow("示例-文件变化提醒")
    watch["trigger"] = {"type": "file_watch", "path": "{{watch_path}}", "interval_seconds": 2}
    watch["variables"] = {"watch_path": "watched.txt", "out_dir": out_dir}
    watch["nodes"] = [
        {"id": "w1", "type": "log", "name": "变化日志", "x": 60, "y": 80,
         "config": {"message": "检测到文件变化：{{watch_path}}"}},
        {"id": "w2", "type": "file_write", "name": "记一笔", "x": 320, "y": 80,
         "config": {"path": "{{out_dir}}/watch.log", "content": "变化：{{watch_path}}\n", "append": True}},
    ]
    watch["edges"] = [{"from": "w1", "to": "w2"}]

    # ---- v1.1 新增自写模板 ----
    report = new_workflow("模板-JSON转CSV报表")
    report["variables"] = {"out_dir": out_dir,
        "data_json": '{"items": [{"名称": "苹果", "数量": 3}, {"名称": "香蕉", "数量": 5}]}'}
    report["nodes"] = [
        {"id": "j1", "type": "json", "name": "解析JSON取items", "x": 60, "y": 80,
         "config": {"mode": "parse", "input_var": "data_json", "path": "items",
                    "output_var": "rows"}},
        {"id": "j2", "type": "csv_write", "name": "写CSV", "x": 320, "y": 80,
         "config": {"path": "{{out_dir}}/report.csv", "rows_var": "rows"}},
        {"id": "j3", "type": "log", "name": "完成", "x": 560, "y": 80,
         "config": {"message": "报表已写：{{out_dir}}/report.csv"}},
    ]
    report["edges"] = [{"from": "j1", "to": "j2"}, {"from": "j2", "to": "j3"}]

    clean = new_workflow("模板-文本清洗汇总")
    clean["variables"] = {"out_dir": out_dir, "raw": " 苹果, 香蕉 ,, 橙子 "}
    clean["nodes"] = [
        {"id": "t1", "type": "text", "name": "按逗号拆分去空", "x": 60, "y": 80,
         "config": {"op": "split", "input_var": "raw", "sep": ",", "output_var": "fruits"}},
        {"id": "t2", "type": "loop", "name": "逐项加序号", "x": 300, "y": 80,
         "config": {"items_var": "fruits", "template": "{{=index+1}}. {{item}}",
                    "output_var": "lines", "output_text_var": "summary"}},
        {"id": "t3", "type": "file_write", "name": "写汇总", "x": 540, "y": 80,
         "config": {"path": "{{out_dir}}/summary.txt",
                    "content": "共 {{loop_count}} 项：\n{{summary}}\n"}},
    ]
    clean["edges"] = [{"from": "t1", "to": "t2"}, {"from": "t2", "to": "t3"}]

    grade = new_workflow("模板-成绩多分支")
    grade["variables"] = {"score": "92", "out_dir": out_dir}
    grade["nodes"] = [
        {"id": "s1", "type": "switch", "name": "按分数分级", "x": 60, "y": 140,
         "config": {"cases": [
             {"branch": "excellent", "left": "{{score}}", "op": ">=", "right": "90"},
             {"branch": "pass", "left": "{{score}}", "op": ">=", "right": "60"}],
             "default_branch": "fail"}},
        {"id": "s2", "type": "file_write", "name": "优秀", "x": 340, "y": 40,
         "config": {"path": "{{out_dir}}/grade.txt", "content": "优秀：{{score}}\n"}},
        {"id": "s3", "type": "file_write", "name": "及格", "x": 340, "y": 140,
         "config": {"path": "{{out_dir}}/grade.txt", "content": "及格：{{score}}\n"}},
        {"id": "s4", "type": "file_write", "name": "不及格", "x": 340, "y": 240,
         "config": {"path": "{{out_dir}}/grade.txt", "content": "不及格：{{score}}\n"}},
    ]
    grade["edges"] = [{"from": "s1", "to": "s2", "branch": "excellent"},
                      {"from": "s1", "to": "s3", "branch": "pass"},
                      {"from": "s1", "to": "s4", "branch": "fail"}]

    hook = new_workflow("模板-Webhook记日志")
    hook["trigger"] = {"type": "webhook", "path": "/hook", "port": 8765}
    hook["variables"] = {"out_dir": out_dir}
    hook["nodes"] = [
        {"id": "h1", "type": "file_write", "name": "追加日志", "x": 60, "y": 80,
         "config": {"path": "{{out_dir}}/webhook.log",
                    "content": "收到：{{webhook_text}}\n", "append": True}},
        {"id": "h2", "type": "log", "name": "完成", "x": 320, "y": 80,
         "config": {"message": "Webhook 已处理（仅本机 127.0.0.1）"}},
    ]
    hook["edges"] = [{"from": "h1", "to": "h2"}]

    daily = new_workflow("模板-工作日定时日报")
    daily["trigger"] = {"type": "schedule", "cron": "0 9 * * 1-5", "interval_seconds": 60}
    daily["variables"] = {"out_dir": out_dir, "done": "3", "total": "5"}
    daily["nodes"] = [
        {"id": "d1", "type": "expr", "name": "算完成率", "x": 60, "y": 80,
         "config": {"expression": "round(int(done) / int(total) * 100)",
                    "output_var": "percent"}},
        {"id": "d2", "type": "file_write", "name": "写日报", "x": 320, "y": 80,
         "config": {"path": "{{out_dir}}/daily.txt",
                    "content": "今日完成 {{done}}/{{total}}，完成率 {{percent}}%\n",
                    "append": True}},
    ]
    daily["edges"] = [{"from": "d1", "to": "d2"}]
    # ---- v1.2 新增自写模板：子工作流复用 + 合并汇总 ----
    child = new_workflow("子流程-算折扣")
    child["variables"] = {"price": "100"}
    child["nodes"] = [
        {"id": "k1", "type": "expr", "name": "打八折", "x": 60, "y": 80,
         "config": {"expression": "round(float(price) * 0.8, 2)",
                    "output_var": "discounted"}},
    ]
    sub = new_workflow("模板-子工作流复用")
    sub["variables"] = {"out_dir": out_dir, "price": "250"}
    sub["nodes"] = [
        {"id": "u1", "type": "subworkflow", "name": "调用算折扣", "x": 60, "y": 80,
         "config": {"workflow": child, "inputs": {"price": "{{price}}"},
                    "outputs": {"final_price": "discounted"}}},
        {"id": "u2", "type": "file_write", "name": "写结果", "x": 340, "y": 80,
         "config": {"path": "{{out_dir}}/price.txt",
                    "content": "原价 {{price}}，折后 {{final_price}}\n"}},
    ]
    sub["edges"] = [{"from": "u1", "to": "u2"}]

    merged = new_workflow("模板-合并汇总")
    merged["variables"] = {"out_dir": out_dir}
    merged["nodes"] = [
        {"id": "m1", "type": "set_var", "name": "分支A", "x": 60, "y": 60,
         "config": {"var": "a", "value": "苹果"}},
        {"id": "m2", "type": "set_var", "name": "分支B", "x": 60, "y": 200,
         "config": {"var": "b", "value": "香蕉"}},
        {"id": "m3", "type": "merge", "name": "合并", "x": 320, "y": 120,
         "config": {"vars": ["a", "b"], "output_var": "basket"}},
        {"id": "m4", "type": "json", "name": "转JSON", "x": 540, "y": 60,
         "config": {"mode": "stringify", "input_var": "basket",
                    "output_var": "basket_json"}},
        {"id": "m5", "type": "file_write", "name": "写汇总", "x": 540, "y": 200,
         "config": {"path": "{{out_dir}}/basket.json",
                    "content": "{{basket_json}}\n"}},
    ]
    merged["edges"] = [{"from": "m1", "to": "m3"}, {"from": "m2", "to": "m3"},
                       {"from": "m3", "to": "m4"}, {"from": "m4", "to": "m5"}]
    return [copy.deepcopy(w) for w in (hello, branch, watch, report, clean,
                                       grade, hook, daily, sub, merged)]

# 模板库别名（与示例同一套自写模板）
template_workflows = example_workflows
