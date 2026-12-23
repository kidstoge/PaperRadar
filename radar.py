#!/usr/bin/env python
"""PaperRadar 命令行入口。"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"


def _ensure_stdio() -> None:
    """pythonw 启动时标准流为 None，重定向到日志文件，避免 print/logging 报错。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None:
        sys.stdout = open(LOG_DIR / "stdout.log", "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = open(LOG_DIR / "stderr.log", "a", encoding="utf-8", buffering=1)


def setup_logging(file_only: bool = False) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(
            LOG_DIR / "radar.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
    ]
    if not file_only and sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _load_port_settings() -> tuple[str, int]:
    from radar.config import load_global_config

    app = load_global_config().get("app", {}) or {}
    host = str(app.get("host") or "127.0.0.1")
    port = int(app.get("port") or 8765)
    return host, port


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.7):
            return True
    except OSError:
        return False


def cmd_init(_args: argparse.Namespace) -> int:
    from radar.config import ensure_dirs, load_accounts
    from radar.db import Database

    ensure_dirs()
    db = Database()
    logging.info("初始化完成：%s 个公众号，数据库 %s", len(load_accounts()), db.path)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from radar.pipeline import Pipeline
    from radar.util import local_now

    only = {x.strip() for x in (args.only or "").split(",") if x.strip()} or None
    pipeline = Pipeline()
    try:
        stats = pipeline.run(
            days=args.days,
            only=only,
            no_downloads=args.no_downloads,
            limit_articles=args.limit,
            use_llm=not args.no_llm,
        )
    except Exception as exc:
        logging.error("运行失败: %s", type(exc).__name__)
        return 1
    logging.info(
        "运行 %s：分析 %s 条，入选 %s 条，下载 %s 个资源，LLM 更新 %s 条，用时 %ss",
        stats["outcome"], stats.get("processed", 0),
        stats.get("qualified", 0),
        stats.get("downloads", 0),
        (stats.get("llm") or {}).get("updated", 0),
        stats.get("elapsed_seconds", 0),
    )
    if stats.get("source_errors"):
        for item in stats["source_errors"]:
            logging.warning("源 %s: %s", item.get("source"), item.get("error"))
    if not args.quiet:
        try:
            print(
                f"[{local_now().strftime('%Y-%m-%d %H:%M')}] 分析 {stats.get('processed', 0)} 条，"
                f"入选 {stats.get('qualified', 0)} 条，下载 {stats.get('downloads', 0)} 个，"
                f"日报：{stats.get('digest_files', [''])[0] if stats.get('digest_files') else '无'}"
            )
        except Exception:
            pass
    return int(stats["outcome"] == "failed")


def cmd_serve(args: argparse.Namespace) -> int:
    from radar.web import create_app

    host, configured_port = _load_port_settings()
    host = args.host or host
    port = args.port or configured_port
    url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"
    if _port_open(host if host != "0.0.0.0" else "127.0.0.1", port):
        logging.info("PaperRadar 已经在 %s 运行，直接打开浏览器", url)
        if args.open:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        return 0
    app = create_app()
    logging.info("PaperRadar Web 启动：%s", url)
    if args.open:
        def _open() -> None:
            time.sleep(1.0)
            try:
                webbrowser.open(url)
            except Exception:
                logging.exception("打开浏览器失败")

        threading.Thread(target=_open, daemon=True).start()
    app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    from radar.config import load_accounts
    from radar.db import Database
    from radar.llm import settings_for_ui
    from radar.weread import stored_credentials_info

    accounts = load_accounts()
    db = Database()
    creds = stored_credentials_info()
    llm = settings_for_ui()
    lines = [
        f"公众号总数：{len(accounts)}，启用：{sum(1 for a in accounts if a.enabled)}",
        f"公开 RSS：{sum(1 for a in accounts if a.provider == 'rss')}，微信读书：{sum(1 for a in accounts if a.provider == 'weread')}",
        f"已绑定微信读书：{sum(1 for a in accounts if a.provider == 'weread' and a.weread_book_id)}",
        f"微信读书登录：{'已登录' if creds else '未登录'}",
        f"大模型摘要：{'已就绪' if llm.get('ready') else '未启用或缺少 Key'}（{llm.get('protocol_label')}）",
        f"数据库文章：{db.count_articles()}，今日入选：{db.count_qualifying()}",
    ]
    try:
        print("\n".join(lines))
    except Exception:
        logging.info("\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="radar.py", description="PaperRadar 公众号与开源项目雷达")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="初始化目录与数据库")
    p_init.set_defaults(func=cmd_init)

    p_run = sub.add_parser("run", help="抓取并生成日报")
    p_run.add_argument("--days", type=float, default=None, help="回看天数；留空则首次 7 天、之后 48 小时")
    p_run.add_argument("--only", default="", help="只抓取指定公众号 id，逗号分隔")
    p_run.add_argument("--limit", type=int, default=None, help="本次最多分析几篇文章")
    p_run.add_argument("--no-downloads", action="store_true", help="只解析元数据，不下载 PDF/ZIP")
    p_run.add_argument("--no-llm", action="store_true", help="本次不使用大模型 API")
    p_run.add_argument("--quiet", action="store_true", help="不向标准输出打印摘要")
    p_run.set_defaults(func=cmd_run)

    p_serve = sub.add_parser("serve", help="启动本地 Web 界面")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--open", action="store_true", help="启动后打开默认浏览器")
    p_serve.set_defaults(func=cmd_serve)

    p_status = sub.add_parser("status", help="显示当前配置与运行状态")
    p_status.set_defaults(func=cmd_status)
    return parser


def main() -> int:
    _ensure_stdio()
    parser = build_parser()
    args = parser.parse_args()
    setup_logging()
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
