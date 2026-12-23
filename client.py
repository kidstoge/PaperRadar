#!/usr/bin/env python
"""PaperRadar 桌面客户端。

直接运行（或打包后的 exe）会启动一个原生窗口，内部加载本机的 Flask 应用，
不使用外部浏览器、不出现地址栏或标签页。
带 `--run` 参数时作为后台抓取任务运行，供 Windows 计划任务调用。
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import socket
import sys
import threading
import time
from pathlib import Path


def _ensure_stdio() -> None:
    """窗口模式 exe 没有控制台，标准流重定向到日志文件，避免 logging/print 报错。"""
    try:
        base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
        log_dir = base / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        if sys.stdout is None:
            sys.stdout = open(log_dir / "client_stdout.log", "a", encoding="utf-8", buffering=1)
        if sys.stderr is None:
            sys.stderr = open(log_dir / "client_stderr.log", "a", encoding="utf-8", buffering=1)
    except Exception:
        pass


def _setup_logging(log_name: str, *, console: bool = True) -> None:
    from radar.config import LOG_DIR

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(
            LOG_DIR / log_name, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
    ]
    if console and sys.stderr is not None:
        try:
            handlers.append(logging.StreamHandler(sys.stderr))
        except Exception:
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _show_error(title: str, message: str) -> None:
    logging.error("%s: %s", title, message)
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
            return
        except Exception:
            pass
    try:
        print(f"{title}: {message}", file=sys.stderr)
    except Exception:
        pass


def _choose_port() -> int:
    for port in range(8765, 8780):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def run_gui() -> int:
    server = None
    try:
        from radar.config import DATA_DIR, STATIC_DIR, ensure_dirs

        ensure_dirs()
        _setup_logging("client.log", console=not getattr(sys, "frozen", False))
        from radar.web import create_app

        app = create_app()
        from werkzeug.serving import make_server

        port = _choose_port()
        server = make_server("127.0.0.1", port, app, threaded=True)
        server_thread = threading.Thread(target=server.serve_forever, name="paperradar-web", daemon=True)
        server_thread.start()
        logging.info("PaperRadar client server started on http://127.0.0.1:%s", port)

        try:
            import webview
        except Exception as exc:
            _show_error(
                "PaperRadar 启动失败",
                "当前系统无法加载 WebView2 组件。\n\n请安装 Microsoft Edge WebView2 Runtime 后重试。\n\n"
                f"错误信息：{exc}",
            )
            return 1

        window = webview.create_window(
            "PaperRadar",
            f"http://127.0.0.1:{port}/",
            width=1360,
            height=900,
            min_size=(1040, 680),
            background_color="#f4f6f9",
            text_select=True,
        )
        # 仅用于自动化冒烟测试：环境变量设置后窗口若干秒自动关闭
        smoke_seconds = os.environ.get("PAPERRADAR_CLIENT_SMOKE_SECONDS", "").strip()
        if smoke_seconds:
            try:
                delay = max(0.5, float(smoke_seconds))
                threading.Thread(
                    target=lambda: (time.sleep(delay), window.destroy()),
                    name="paperradar-smoke-close",
                    daemon=True,
                ).start()
            except Exception:
                pass

        storage = DATA_DIR / "webview"
        storage.mkdir(parents=True, exist_ok=True)
        icon_path = STATIC_DIR / "icon.ico"
        webview.start(
            icon=str(icon_path) if icon_path.exists() else None,
            debug=False,
            private_mode=True,
            storage_path=str(storage),
        )
        logging.info("PaperRadar client window closed")
        # 关窗后让已开始的任务正常收尾；重新打开可通过 SQLite 查看同一任务。
        server.shutdown()
        server.server_close()
        server = None
        app.extensions["radar_runs"].wait_for_completion()
        return 0
    except Exception as exc:
        logging.exception("PaperRadar client failed")
        _show_error("PaperRadar 启动失败", f"PaperRadar 客户端启动失败：\n\n{exc}")
        return 1
    finally:
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass


def run_headless(args: argparse.Namespace) -> int:
    from radar.pipeline import Pipeline

    _setup_logging("radar.log", console=not getattr(sys, "frozen", False))
    only = {x.strip() for x in (args.only or "").split(",") if x.strip()} or None
    try:
        pipeline = Pipeline()
        stats = pipeline.run(
            days=args.days,
            only=only,
            no_downloads=args.no_downloads,
            limit_articles=args.limit,
            use_llm=not args.no_llm,
        )
    except Exception as exc:
        logging.error("后台抓取失败: %s", type(exc).__name__)
        return 1
    logging.info(
        "后台抓取 %s：新增分析 %s 条，新增入选 %s 条，下载 %s 个资源，日报日期 %s",
        stats["outcome"],
        stats.get("processed", 0),
        stats.get("qualified", 0),
        stats.get("downloads", 0),
        stats.get("digest_date", ""),
    )
    for item in stats.get("source_errors") or []:
        logging.warning("源 %s: %s", item.get("source"), item.get("error"))
    if not args.quiet:
        try:
            print(
                f"[PaperRadar] 分析 {stats.get('processed', 0)} 条，入选 {stats.get('qualified', 0)} 条，"
                f"下载 {stats.get('downloads', 0)} 个资源"
            )
        except Exception:
            pass
    return int(stats["outcome"] == "failed")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="PaperRadar", description="PaperRadar 桌面客户端 / 后台抓取")
    parser.add_argument("--run", action="store_true", help="以后台模式抓取并生成日报，不打开窗口")
    parser.add_argument("--days", type=float, default=None, help="后台模式回看天数")
    parser.add_argument("--only", default="", help="只抓取指定公众号 id，逗号分隔")
    parser.add_argument("--limit", type=int, default=None, help="本次最多分析几篇文章")
    parser.add_argument("--no-downloads", action="store_true", help="本次不下载 PDF/ZIP")
    parser.add_argument("--no-llm", action="store_true", help="本次不使用大模型摘要")
    parser.add_argument("--quiet", action="store_true", help="后台模式不向标准输出打印摘要")
    return parser


def main() -> int:
    _ensure_stdio()
    args = build_parser().parse_args()
    if args.run:
        return run_headless(args)
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
