"""逐源运行结果。旧版 runs 只记录总数及失败源，不能还原逐源条数。"""
from collections import Counter
from typing import Any

LABELS = {
    "ok": "抓取成功", "empty": "无新文章", "login": "等待登录", "unbound": "尚未绑定",
    "limited": "已限频", "failed": "连接或解析失败", "partial": "部分文章处理失败",
    "content": "部分正文不可用", "blocked": "正文访问受限",
}
SUCCESS = {"ok", "empty", "partial", "content", "blocked"}


def failure_code(message: str) -> str:
    if any(word in message for word in ("限频", "429", "频繁", "风控")):
        return "limited"
    if "绑定" in message:
        return "unbound"
    if "登录" in message or "扫码" in message or "认证" in message:
        return "login"
    return "failed"


def summarize_run(stats: dict[str, Any]) -> dict[str, Any]:
    results = stats.get("source_results") or {}
    total = stats.get("sources", 0)
    if results:
        counts = Counter(row["status"] for row in results.values())
        successful = sum(counts[k] for k in SUCCESS)
    else:
        errors = {e.get("source"): failure_code(e.get("error") or "")
                  for e in stats.get("source_errors") or []}
        counts = Counter(errors.values())
        successful = max(0, total - len(errors))
    issues = [f"{LABELS[k]} {n}" for k, n in counts.items() if k not in {"ok", "empty"} and n]
    outcome = "failed" if total and not successful else "partial" if issues else "ok"
    return {"successful": successful, "total": total, "issues": issues, "outcome": outcome}


def completed_snapshot(stats, *, failed=False):
    health = summarize_run(stats)
    outcome = "failed" if failed else health["outcome"]
    label = {"ok": "更新成功", "partial": "部分成功", "failed": "更新失败"}[outcome]
    summary = (f"{label} · 抓取成功 {health['successful']}/{health['total']} 个源"
               f" · 新增分析 {stats.get('processed', 0)} 篇 · 入选 {stats.get('qualified', 0)} 篇"
               f" · 下载 {stats.get('downloads', 0)} 个")
    health["outcome"] = outcome
    if failed and (health["successful"] or not health["total"] or stats.get("error")):
        summary = "更新失败，请检查本地运行日志"
    return {"running": False, "status": {"ok": "success", "partial": "partial", "failed": "error"}[outcome],
            "message": summary, "health": health, "stats": stats}


def source_labels(stats, accounts):
    results = stats.get("source_results") or {}
    if results:
        return {key: LABELS[row["status"]] + f" · 取到 {row['entries']} 条 · 新增 {row['processed']} 条"
                if row["status"] in SUCCESS else LABELS[row["status"]]
                for key, row in results.items()}
    errors = {e.get("source"): failure_code(e.get("error") or "")
              for e in stats.get("source_errors") or []}
    full = stats.get("sources") == sum(a.enabled for a in accounts)
    return {a.id: LABELS[errors[a.name]] if a.name in errors else "无报错记录（旧版）"
            for a in accounts if a.name in errors or (full and a.enabled)}
