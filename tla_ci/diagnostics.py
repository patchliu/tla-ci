"""Classify failures and compare cases against a completed baseline."""

import re

RULES = [
    (
        r"Timeout \(\d+:\d+:\d+\)!|timeout expired",
        "执行超时",
        "查看最后执行的用例和超时堆栈，检查设备健康状态。",
    ),
    (r"No space left|Disk quota", "磁盘空间不足", "检查失败主机的磁盘和用户配额。"),
    (
        r"Could not resolve|Connection (?:reset|refused|timed out)|Permission denied \(publickey|Broken pipe|kex_exchange",
        "连接失败",
        "检查网络、SSH 或 Git 服务连通性。",
    ),
    (
        r"SHA256 mismatch|: FAILED$|Wrong wheel",
        "制品校验失败",
        "比对 构建机 和设备上的 SHA256SUMS 及编译器加载路径。",
    ),
    (
        r"ModuleNotFoundError|ImportError|undefined symbol|cannot open shared object",
        "依赖或 ABI",
        "核对 wheel、Python、torch_npu 与 CANN 的版本和加载路径。",
    ),
    (
        r"out of memory|Killed signal|Killed process|Cannot allocate memory",
        "内存不足",
        "核对失败位置的主机内存或 HBM，检查并发数。",
    ),
    (
        r"NPU unavailable|NPU busy|ACL_ERROR|device.*(?:fault|error)|AICORE ERROR|EZ9999|PTA call acl api failed",
        "设备运行时",
        "检查设备健康状态、CANN 日志和首个失败算子。",
    ),
    (r"timed out|TimeoutError|timeout expired", "执行超时", "检查最后运行的用例和设备状态，单独复现。"),
    (
        r"not close|mismatched elements|allclose|exceeds tolerance|max.abs.diff|精度",
        "精度偏差",
        "固定输入与 dtype，比较参考输出和首个超差位置。",
    ),
    (
        r"\berror:|LLVM ERROR|failed to legalize|pass pipeline|Segmentation fault|bishengir-compile.*returned non-zero",
        "编译失败",
        "从首条编译错误定位算子或 Pass，保留 IR 并用同版编译器复现。",
    ),
    (
        r"CompilationError|AttributeError|TypeError|ValueError|NameError",
        "前端接口",
        "核对 TLA 接口签名、类型及 TA 和 NPU-IR 提交。",
    ),
    (r"AssertionError|assert ", "断言失败", "核对该断言的期望值与实际值，检查最近的契约变更。"),
]


def diagnose(log):
    caller = re.search(r"([\w.]+:\d+):\d+: note: .*?TritonOpBuilder::create<mlir::\w+::(\w+),", log)
    if caller and "no matching member function" in log:
        operation = caller[2]
        candidate = re.search(
            r"([\w.]+\.h\.inc:\d+):\d+: note: .*?requires (\d+) arguments, but (\d+) were provided\n"
            r".*?static "
            + re.escape(operation)
            + r" create\(.*?, (?:/\*optional\*/)?(?:[:\w]+::)?(\w+) (\w+)\);",
            log,
        )
        if candidate:
            file, required, actual, kind, name = candidate.groups()
            return dict(
                category="TA 与 NPU-IR 接口不匹配",
                evidence=f"{caller[1]} → {operation}::create 传入 {actual} 个参数，候选签名要求 {required} 个，末参为 {kind} {name}",
                hint=f"对照 {file}，检查构造调用的参数数量和类型。",
            )
    for pattern, category, hint in RULES:
        match = re.search(pattern, log, re.IGNORECASE | re.MULTILINE)
        if match:
            evidence = log[log.rfind("\n", 0, match.start()) + 1 :].splitlines()[0]
            return dict(category=category, hint=hint, evidence=evidence.strip()[:500])
    return dict(category="待定位", hint="查看详细日志和最后执行的阶段。", evidence=log.strip()[-350:])


def correlate(rows):
    """Keep raw outcomes, mark possible fallout within one pytest process."""
    first = {}
    for row in rows:
        if row["result"] not in ("failed", "error"):
            continue
        text = row.get("detail", "")
        suite = row.get("suite")
        if "507014" in text:
            if suite not in first:
                first[suite] = row["id"]
                row.update(
                    category="AI Core 超时",
                    hint="本进程首次出现 507014。检查对应 kernel 的同步、访存和设备日志。",
                )
            else:
                row.update(
                    category="疑似连带超时",
                    related=first[suite],
                    hint="同一进程之前已出现 507014，请用新进程复测。首次超时用例为 " + first[suite],
                )
        elif "PTA call acl api failed" in text:
            row.update(category="设备运行时", hint="检查当前运行时日志，异步报错的调用栈可能指向后续算子。")
        elif "missing standalone MMAD lowering" in text:
            row.update(
                category="MMAD lowering 断言",
                hint="对照用例期望和实际生成的 IR，核对独立 MMAD 的 lowering 路径。",
            )
    return rows


def changes(rows, previous):
    old = {r["id"]: r["result"] for r in correlate(previous) if not r.get("related")}
    for row in correlate(rows):
        prior = old.get(row["id"])
        if row.get("related"):
            row["change"] = "需独立复测"
        elif row["result"] in ("error", "failed"):
            row["change"] = (
                "新增失败"
                if prior == "passed"
                else "持续失败"
                if prior in ("failed", "error")
                else "无可比结果"
            )
        elif row["result"] == "passed" and prior in ("failed", "error"):
            row["change"] = "已恢复"
    return rows
