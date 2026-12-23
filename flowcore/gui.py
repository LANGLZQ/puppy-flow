"""小狗自动化 GUI：tkinter 画布拖拽连线（中文、清爽配色）。"""
import copy, json, threading, uuid

# 深浅两套主题：同一套分组/布局，只换配色，保证深浅一致
THEMES = {
    "light": {"bg": "#f4f7f5", "panel": "#ffffff", "accent": "#2e9e6b",
              "node": "#ffffff", "node_sel": "#dff3e8", "canvas": "#eef3f0",
              "text": "#1d2b22", "muted": "#5a6b60", "warn": "#d97706"},
    "dark": {"bg": "#161c19", "panel": "#212925", "accent": "#3fbf82",
             "node": "#26312b", "node_sel": "#1e4633", "canvas": "#1b231f",
             "text": "#e6f0ea", "muted": "#9db3a6", "warn": "#f0a24a"},
}
BG, PANEL, ACCENT = THEMES["light"]["bg"], THEMES["light"]["panel"], THEMES["light"]["accent"]
DEFAULT_CONFIG = {
    "set_var": {"var": "value", "value": ""}, "log": {"message": "{{value}}"},
    "http": {"method": "GET", "url": "https://example.com", "output_var": "http_body"},
    "file_read": {"path": "", "output_var": "file_text"},
    "file_write": {"path": "", "content": "{{value}}"},
    "condition": {"left": "{{value}}", "op": "==", "right": ""},
    "delay": {"seconds": 1},
    "command": {"command": "", "require_confirm": True, "output_var": "command_output"},
    "json": {"mode": "parse", "text": "{}", "path": "", "output_var": "json_value"},
    "text": {"op": "trim", "input": "{{value}}", "output_var": "text_result"},
    "csv_read": {"path": "", "output_var": "csv_rows"},
    "csv_write": {"path": "", "rows_var": "csv_rows"},
    "switch": {"cases": [{"branch": "case1", "left": "{{value}}", "op": "==", "right": ""}],
               "default_branch": "default"},
    "loop": {"items_var": "items", "template": "{{item}}", "output_var": "loop_results"},
    "expr": {"expression": "1 + 1", "output_var": "expr_result"},
}

def run_gui(store=None):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from .core import (NODE_GROUPS, NODE_TYPES, VERSION, WorkflowStore,
                       example_workflows, export_json, import_json,
                       list_history, new_workflow, run_workflow, validate)
    store = store or WorkflowStore()
    root = tk.Tk(); root.title(f"小狗自动化 puppy-flow v{VERSION}"); root.geometry("1180x720")
    root.configure(bg=BG)
    wf = example_workflows()[0]
    selected = {"id": None}; connect_from = {"id": None}; drag = {}
    theme = {"name": "light"}
    themed = []  # (控件, 角色) 角色: bg/panel/canvas/text/muted

    def C(role):
        return THEMES[theme["name"]][role]

    def reg(widget, bg_role=None, fg_role=None):
        themed.append((widget, bg_role, fg_role)); return widget

    def apply_theme():
        for w, bg_role, fg_role in themed:
            kw = {}
            if bg_role: kw["bg"] = C(bg_role)
            if fg_role: kw["fg"] = C(fg_role)
            if kw:
                try: w.configure(**kw)
                except Exception: pass
        redraw()

    reg(root, "bg")
    top = reg(tk.Frame(root, bg=BG), "bg"); top.pack(fill="x", padx=10, pady=8)
    reg(tk.Label(top, text="🐶 小狗自动化", font=("", 16, "bold"), bg=BG), "bg", "text").pack(side="left")
    name_var = tk.StringVar(value=wf["name"])
    tk.Entry(top, textvariable=name_var, width=26).pack(side="left", padx=8)
    status = tk.StringVar(value="就绪：拖动节点移动位置；点「连线模式」后依次点两个节点连线。")
    body = reg(tk.Frame(root, bg=BG), "bg"); body.pack(fill="both", expand=True, padx=10)
    palette = reg(tk.Frame(body, bg=PANEL, width=170), "panel"); palette.pack(side="left", fill="y", padx=(0, 8))
    reg(tk.Label(palette, text="节点（点击添加）", bg=PANEL, font=("", 11, "bold")), "panel", "text").pack(pady=6)
    canvas = reg(tk.Canvas(body, bg="#eef3f0", highlightthickness=1, highlightbackground="#cfe0d6"), "canvas")
    canvas.pack(side="left", fill="both", expand=True)
    side = reg(tk.Frame(body, bg=PANEL, width=300), "panel"); side.pack(side="left", fill="y", padx=(8, 0))
    reg(tk.Label(side, text="选中节点配置（JSON）", bg=PANEL, font=("", 11, "bold")), "panel", "text").pack(pady=6)
    cfg_text = tk.Text(side, width=36, height=14); cfg_text.pack(padx=8)
    reg(tk.Label(side, text="运行日志 / 历史", bg=PANEL, font=("", 11, "bold")), "panel", "text").pack(pady=(10, 4))
    log_text = tk.Text(side, width=36, height=16, state="disabled"); log_text.pack(padx=8, pady=(0, 8))
    reg(tk.Label(root, textvariable=status, bg=BG, anchor="w"), "bg", "muted").pack(fill="x", padx=10, pady=6)

    def node_by_id(nid):
        return next((n for n in wf["nodes"] if n["id"] == nid), None)

    def redraw():
        canvas.delete("all")
        pos = {n["id"]: (n.get("x", 60), n.get("y", 60)) for n in wf["nodes"]}
        for e in wf["edges"]:
            if e["from"] in pos and e["to"] in pos:
                x1, y1 = pos[e["from"]]; x2, y2 = pos[e["to"]]
                color = C("accent") if e.get("branch") not in ("false", "fail") else C("warn")
                canvas.create_line(x1 + 150, y1 + 26, x2, y2 + 26, fill=color, width=2, arrow="last")
                if e.get("branch"):
                    canvas.create_text((x1 + 150 + x2) / 2, (y1 + y2) / 2 + 16,
                                       text={"true": "真", "false": "假"}.get(e["branch"], e["branch"]), fill=color)
        for n in wf["nodes"]:
            x, y = pos[n["id"]]
            fill = C("node_sel") if n["id"] == selected["id"] else C("node")
            canvas.create_rectangle(x, y, x + 150, y + 52, fill=fill, outline=C("accent"), width=2,
                                    tags=(f"node:{n['id']}",))
            canvas.create_text(x + 75, y + 18, text=n.get("name") or NODE_TYPES[n["type"]],
                               font=("", 11, "bold"), fill=C("text"), tags=(f"node:{n['id']}",))
            canvas.create_text(x + 75, y + 38, text=NODE_TYPES[n["type"]], fill=C("muted"),
                               tags=(f"node:{n['id']}",))

    def select(nid):
        selected["id"] = nid
        n = node_by_id(nid)
        cfg_text.delete("1.0", "end")
        if n:
            cfg_text.insert("1.0", json.dumps({"name": n.get("name", ""), "config": n.get("config", {})},
                                              ensure_ascii=False, indent=2))
            status.set(f"已选中：{n.get('name')}（{NODE_TYPES[n['type']]}），改完点「应用配置」。")
        redraw()

    def add_node(ntype):
        nid = "n" + uuid.uuid4().hex[:6]
        wf["nodes"].append({"id": nid, "type": ntype, "name": NODE_TYPES[ntype],
                            "x": 80 + 30 * (len(wf["nodes"]) % 5), "y": 80 + 70 * (len(wf["nodes"]) % 6),
                            "config": copy.deepcopy(DEFAULT_CONFIG[ntype])})
        select(nid); status.set(f"已添加节点：{NODE_TYPES[ntype]}")

    for group_name, types in NODE_GROUPS:
        reg(tk.Label(palette, text=group_name, bg=PANEL, font=("", 10, "bold")),
            "panel", "muted").pack(anchor="w", padx=8, pady=(8, 2))
        for t in types:
            reg(tk.Button(palette, text=NODE_TYPES[t],
                          command=lambda t=t: add_node(t)), "panel", "text"
                ).pack(fill="x", padx=8, pady=2)

    def hit(event):
        for n in reversed(wf["nodes"]):
            x, y = n.get("x", 60), n.get("y", 60)
            if x <= event.x <= x + 150 and y <= event.y <= y + 52:
                return n["id"]
        return None

    def on_press(event):
        nid = hit(event)
        if connect_from["id"] is not None:
            if nid and nid != connect_from["id"]:
                src = node_by_id(connect_from["id"])
                branch = None
                if src and src["type"] == "condition":
                    branch = "true" if messagebox.askyesno("条件分支", "这条线走「真」分支吗？\n（选否=假分支）") else "false"
                elif src and src["type"] == "switch":
                    from tkinter import simpledialog
                    names = [c.get("branch") for c in (src.get("config") or {}).get("cases", [])]
                    names.append((src.get("config") or {}).get("default_branch", "default"))
                    branch = simpledialog.askstring(
                        "多分支", "这条线走哪个分支？可选：" + " / ".join(map(str, names)),
                        initialvalue=names[0] if names else "default") or "default"
                wf["edges"].append({"from": connect_from["id"], "to": nid, "branch": branch})
                status.set("连线完成。")
            connect_from["id"] = None; redraw(); return
        if nid:
            select(nid)
            n = node_by_id(nid); drag.update(id=nid, dx=event.x - n["x"], dy=event.y - n["y"])

    def on_drag(event):
        if drag.get("id"):
            n = node_by_id(drag["id"])
            n["x"], n["y"] = max(0, event.x - drag["dx"]), max(0, event.y - drag["dy"])
            redraw()

    canvas.bind("<Button-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", lambda e: drag.clear())

    def apply_cfg():
        n = node_by_id(selected["id"] or "")
        if not n:
            status.set("先选中一个节点。"); return
        try:
            data = json.loads(cfg_text.get("1.0", "end"))
            n["name"], n["config"] = data.get("name", n["name"]), data.get("config", {})
            status.set("配置已应用。"); redraw()
        except Exception as exc:
            messagebox.showerror("配置错误", f"JSON 不合法：{exc}")

    def delete_node():
        nid = selected["id"]
        if nid:
            wf["nodes"] = [n for n in wf["nodes"] if n["id"] != nid]
            wf["edges"] = [e for e in wf["edges"] if e["from"] != nid and e["to"] != nid]
            selected["id"] = None; redraw(); status.set("节点已删除。")

    def log_lines(lines):
        log_text.configure(state="normal"); log_text.delete("1.0", "end")
        log_text.insert("1.0", "\n".join(lines)); log_text.configure(state="disabled")

    def do_run(dry_run=False):
        wf["name"] = name_var.get().strip() or wf["name"]
        problems = validate(wf)
        if problems:
            messagebox.showerror("工作流不合法", "\n".join(problems)); return
        status.set("运行中…")
        def confirm(cmd, node):  # 命令节点：弹窗确认（在主线程外用事件同步）
            box = {}
            def ask():
                box["ok"] = messagebox.askyesno("确认运行命令", f"允许执行这条命令吗？\n\n{cmd}")
                box["done"].set()
            box["done"] = threading.Event(); root.after(0, ask); box["done"].wait()
            return box.get("ok", False)
        def work():
            r = run_workflow(copy.deepcopy(wf), confirm=confirm,
                             record_history=True, dry_run=dry_run)
            lines = [f"[{l['level']}] {l['node']}: {l['message']}" for l in r.logs]
            root.after(0, lambda: (log_lines(lines), status.set(f"运行结束：{r.status}")))
        threading.Thread(target=work, daemon=True).start()

    def load_wf(new_wf):
        nonlocal wf
        wf = new_wf; name_var.set(wf.get("name", "")); selected["id"] = None
        redraw(); status.set(f"已载入：{wf.get('name')}")

    def show_templates():
        from .plus import list_templates
        templates = [t["workflow"] for t in list_templates()]
        win = tk.Toplevel(root); win.title("模板库（自写）"); win.configure(bg=C("bg"))
        lb = tk.Listbox(win, width=44, height=len(templates))
        for w in templates:
            lb.insert("end", f"{w['name']}（触发：{w['trigger']['type']}）")
        lb.pack(padx=10, pady=10)
        def pick():
            sel = lb.curselection()
            if sel:
                load_wf(copy.deepcopy(templates[sel[0]])); win.destroy()
        tk.Button(win, text="载入所选模板", command=pick).pack(pady=(0, 10))

    def show_executions():
        from .plus import format_execution, load_executions
        rows = load_executions(5)
        log_lines([format_execution(r) for r in rows] or ["（还没有执行数据，CLI run-plus 后查看）"])
        status.set(f"执行数据 {len(rows)} 条（每节点输入/输出，敏感键打码）")

    def show_history():
        rows = list_history(20)
        lines = [f"{e['id']}  {e.get('started_at','')}  {e.get('workflow_name','')}"
                 f"  {e.get('status','')}  触发={e.get('trigger_source','')}"
                 for e in rows] or ["（还没有运行历史，先运行一次）"]
        log_lines(lines); status.set(f"运行历史 {len(rows)} 条（CLI 用 rerun <ID> 可重跑）")

    def toggle_theme():
        theme["name"] = "dark" if theme["name"] == "light" else "light"
        apply_theme()
        status.set("已切换到" + ("深色" if theme["name"] == "dark" else "浅色") + "主题。")

    bar = reg(tk.Frame(root, bg=BG), "bg"); bar.pack(fill="x", padx=10, pady=(0, 4))
    buttons = [
        ("▶ 运行", lambda: do_run(False)),
        ("试运行", lambda: do_run(True)), ("连线模式", lambda: (connect_from.update(id=selected["id"]),
            status.set("连线模式：先选中源节点，再点目标节点。" if selected["id"] else "先选中源节点，再点连线模式。"))),
        ("应用配置", apply_cfg), ("删除节点", delete_node),
        ("新建", lambda: load_wf(new_workflow())),
        ("模板库", show_templates),
        ("运行历史", show_history), ("执行数据", show_executions),
        ("深/浅主题", toggle_theme),
        ("保存", lambda: (wf.update(name=name_var.get().strip() or wf["name"]),
                          status.set(f"已保存到 {store.save(wf)}"))),
        ("导出 JSON", lambda: (lambda p: p and status.set(f"已导出 {export_json(wf, p)}"))(
            filedialog.asksaveasfilename(defaultextension=".json"))),
        ("导入 JSON", lambda: (lambda p: p and load_wf(import_json(p)))(
            filedialog.askopenfilename(filetypes=[("JSON", "*.json")]))),
    ]
    for label, cmd in buttons:
        reg(tk.Button(bar, text=label, command=cmd), "panel", "text").pack(side="left", padx=3)
    redraw()
    root.mainloop()
    return 0

if __name__ == "__main__":
    raise SystemExit(run_gui())
