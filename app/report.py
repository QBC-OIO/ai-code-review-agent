"""Self-contained downloadable run reports."""

from html import escape

from .evaluation import classify


def display_verdict(run: dict) -> dict:
    if run.get("mode") == "review_cycle":
        states = {"ready_review": "待复评", "needs_response": "待开发回应",
                  "no_findings": "本轮无新意见", "limit_reached": "已达评审轮次上限"}
        return {"code": "review_cycle", "label": states.get(run.get("state"), "评审中"),
                "detail": f"已记录 {len(run.get('rounds', []))} 轮；评审意见和测试证据需要人工核验。"}
    verdict = run.get("classification") or classify(run)
    if (verdict.get("code") == "agent_error" and
            verdict.get("detail", "").startswith("无法下载 x86 评测镜像")):
        return {**verdict, "label": "环境准备失败"}
    return verdict


def render_run(run: dict) -> str:
    verdict = display_verdict(run)
    metrics = run.get("model_metrics") or {}
    def value(item):
        return escape(str(item if item is not None else "未记录"))
    def section(title, body):
        return f"<section><h2>{escape(title)}</h2><pre>{escape(str(body or '—'))}</pre></section>"
    before = run.get("test_before") or run.get("before") or {}
    after = run.get("test_after") or run.get("after") or {}
    rows = [
        ("任务", run.get("project_name") or run.get("task_id")),
        ("来源", {"example": "内置参考补丁", "benchmark": "手动提交的真实仓库补丁",
                "benchmark_agent": "Agent 自动生成", "imported_model": "已上传项目的模型补丁",
                "model": "模型生成"}.get(run.get("mode"), "模型生成")),
        ("结果", verdict["label"]), ("原因", verdict["detail"]),
        ("模型", metrics.get("model")),
        ("检索模式", (run.get("retrieval") or {}).get("mode") if run.get("retrieval") else
         ("未使用 RAG" if run.get("mode") == "benchmark_agent" else "未记录")),
        ("模型耗时", f"{metrics['duration_ms']} ms" if metrics.get("duration_ms") is not None else None),
        ("模型调用次数", metrics.get("api_calls")),
        ("输入 / 输出 token", f"{metrics.get('input_tokens', '—')} / {metrics.get('output_tokens', '—')}"),
        ("估算费用", f"${metrics['cost_usd']}" if metrics.get("cost_usd") is not None else "未估算"),
        ("修复前测试耗时", f"{before['duration_ms']} ms" if before.get("duration_ms") is not None else None),
        ("修复后测试耗时", f"{after['duration_ms']} ms" if after.get("duration_ms") is not None else None),
        ("补丁范围", run.get("source_path") or "任务指定文件"),
    ]
    items = "".join(f"<dt>{escape(name)}</dt><dd>{value(detail)}</dd>" for name, detail in rows)
    retrieval = run.get("retrieval") or {}
    evidence = "\n\n".join(f"{hit['path']}:{hit['start_line']}-{hit['end_line']} ({hit['symbol']})\n{hit['content']}"
                            for hit in retrieval.get("hits", []))
    knowledge = run.get("error_knowledge") or run.get("knowledge") or {}
    cases = "\n\n".join(
        f"{item['title']}（{'已验证' if item['verified'] else '未验证'}）\n"
        f"错误特征：{item['error_pattern']}\n原因：{item['cause']}\n"
        f"处理方法：{item['solution']}\n来源：{item['source']}"
        for item in knowledge.get("hits", []))
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>代码修复评测报告</title>
<style>body{{font:15px/1.6 system-ui,-apple-system,sans-serif;max-width:1000px;margin:36px auto;padding:0 20px;color:#183039}}
h1{{font-size:26px}}h2{{font-size:17px;margin:32px 0 8px}}dl{{display:grid;grid-template-columns:170px 1fr;border:1px solid #dce6e8}}
dt,dd{{margin:0;padding:10px 14px;border-bottom:1px solid #e4ecee}}dt{{background:#f3f7f7;font-weight:700}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#12232b;color:#e7f3f3;padding:15px;border-radius:8px;font-size:12px}}</style></head>
<body><h1>AI 代码修复评测报告</h1><p>记录 ID：{value(run.get('id'))} · {value(run.get('created_at'))}</p>
<dl>{items}</dl>{section('代码改动 Diff', run.get('diff') or run.get('proposal'))}
{section('检索证据：文件、行号与片段', evidence) if evidence else ''}
{section('报错经验案例：仅供排查，需核对', cases) if cases else ''}
{section('修复前测试日志', before.get('output'))}{section('修复后测试日志', after.get('output'))}
<p>说明：测试通过只代表当前测试集通过；语法检查不能证明功能正确。费用为估算，以服务账单为准。</p></body></html>"""


def render_summary(runs: list[dict]) -> str:
    rows = []
    for run in runs:
        verdict = display_verdict(run)
        metrics = run.get("model_metrics") or {}
        before = run.get("test_before") or run.get("before") or {}
        after = run.get("test_after") or run.get("after") or {}
        total_ms = sum(value for value in (metrics.get("duration_ms"), before.get("duration_ms"),
                                            after.get("duration_ms")) if isinstance(value, (int, float)))
        cells = [run.get("created_at", "")[:19], run.get("project_name") or run.get("task_id", ""),
                 run.get("mode", ""), (run.get("retrieval") or {}).get("mode", "无"),
                 verdict["label"], f"{total_ms} ms" if total_ms else "—",
                 str(metrics.get("input_tokens") or "—"), str(metrics.get("output_tokens") or "—"),
                 f"${metrics['cost_usd']}" if metrics.get("cost_usd") is not None else "未估算"]
        rows.append("<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in cells) + "</tr>")
    headers = "".join(f"<th>{escape(name)}</th>" for name in
                      ("时间 UTC", "任务/项目", "模式", "检索", "结论", "已记录耗时", "输入 token", "输出 token", "估算费用"))
    tested = sum(1 for run in runs if (run.get("test_after") or
                                        (run.get("mode") in {"example", "model", "benchmark", "benchmark_agent"}
                                         and run.get("after"))))
    passed = sum(1 for run in runs if (run.get("classification") or classify(run))["code"] in {"fixed", "resolved"})
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>AI 代码评测汇总报告</title>
<style>body{{font:14px/1.5 system-ui,-apple-system,sans-serif;max-width:1200px;margin:32px auto;padding:0 20px;color:#183039}}
table{{border-collapse:collapse;width:100%}}th,td{{padding:9px;border:1px solid #dce6e8;text-align:left;vertical-align:top;overflow-wrap:anywhere}}
th{{background:#eaf5f3}}tr:nth-child(even){{background:#f8fbfb}}</style></head><body><h1>AI 代码修复评测汇总报告</h1>
<p>最近 {len(runs)} 条记录；其中已执行测试 {tested} 条、目标测试通过或官方判定解决 {passed} 条。</p>
<table><thead><tr>{headers}</tr></thead><tbody>{''.join(rows)}</tbody></table>
<p>说明：不同任务和测试集的通过率不可直接比较；费用来自用户配置的单价或 Agent 运行记录中的估算值，以云服务账单为准。未执行测试的记录不计入“已执行测试”。</p></body></html>"""
