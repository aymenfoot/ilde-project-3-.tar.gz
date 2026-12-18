"""ILDE command line interface."""

from __future__ import annotations

import argparse
import asyncio
import inspect as inspect_mod
import json
import logging
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import Settings, load_policies
from .connectors import registered_connectors
from .messaging import create_bus
from .orchestrator import IldePipeline, build_pipeline
from .storage import Repository
from .storage.opensearch_store import create_search_index


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


def _print(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


async def _make(args: argparse.Namespace) -> tuple[Any, IldePipeline, Repository]:
    settings = Settings.from_env()
    policies = load_policies(settings.policies_dir or None)
    repo = Repository(settings.database_url)
    await repo.create_all()
    bus = create_bus(settings)
    await bus.start()
    index = create_search_index(settings)
    try:
        await index.ensure_index()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("ilde.cli").warning("Search index not ready: %s", exc)
    pipeline = build_pipeline(policies, settings, repo, bus=bus, search_index=index)
    if getattr(settings, "bus_mode", "memory") == "nats":
        await bus.subscribe("ilde.capture", pipeline.handle_event, durable="ilde-capture-worker")
    return settings, pipeline, repo


async def _close(pipeline: IldePipeline, repo: Repository) -> None:
    try:
        await pipeline.bus.close()
    except Exception:
        pass
    await pipeline.close()
    await repo.close()


async def cmd_init_db(args: argparse.Namespace) -> dict[str, Any]:
    settings = Settings.from_env()
    repo = Repository(settings.database_url)
    await repo.create_all()
    index = create_search_index(settings)
    try:
        await index.ensure_index()
        await index.close()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("ilde.cli").warning("Search index init skipped: %s", exc)
    stats = await repo.stats()
    await repo.close()
    return {"ok": True, "database": settings.database_url.split("@")[-1], "stats": stats}


async def cmd_discover(args: argparse.Namespace) -> dict[str, Any]:
    settings, pipeline, repo = await _make(args)
    try:
        stats = await pipeline.run_discovery_cycle(search=not args.no_search, common_crawl=args.common_crawl)
        return stats
    finally:
        await _close(pipeline, repo)


async def cmd_inspect(args: argparse.Namespace) -> dict[str, Any]:
    settings, pipeline, repo = await _make(args)
    try:
        return await pipeline.run_inspection_cycle(limit=args.limit)
    finally:
        await _close(pipeline, repo)


async def cmd_capture(args: argparse.Namespace) -> dict[str, Any]:
    settings, pipeline, repo = await _make(args)
    try:
        return await pipeline.run_capture_cycle(limit=args.limit)
    finally:
        await _close(pipeline, repo)


async def cmd_crawl(args: argparse.Namespace) -> dict[str, Any]:
    settings, pipeline, repo = await _make(args)
    try:
        return await pipeline.run_crawl_cycle(limit=args.limit)
    finally:
        await _close(pipeline, repo)


async def cmd_run_once(args: argparse.Namespace) -> dict[str, Any]:
    settings, pipeline, repo = await _make(args)
    try:
        return await pipeline.run_once(
            search=not args.no_search,
            common_crawl=args.common_crawl,
            inspect_limit=args.inspect_limit,
            capture_limit=args.capture_limit,
            crawl_limit=args.crawl_limit,
        )
    finally:
        await _close(pipeline, repo)


async def cmd_run_loop(args: argparse.Namespace) -> dict[str, Any]:
    settings, pipeline, repo = await _make(args)
    import signal as signal_mod

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal_mod.SIGINT, signal_mod.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - Windows
            pass
    iterations = 0
    try:
        while not stop.is_set():
            stats = await pipeline.run_once(
                search=not args.no_search,
                common_crawl=args.common_crawl,
                inspect_limit=args.inspect_limit,
                capture_limit=args.capture_limit,
                crawl_limit=args.crawl_limit,
            )
            iterations += 1
            logging.getLogger("ilde.cli").info("run %d finished: opportunities=%s", iterations, stats.get("db", {}).get("opportunities"))
            if args.once:
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=args.interval)
            except asyncio.TimeoutError:
                pass
        return {"ok": True, "iterations": iterations}
    finally:
        await _close(pipeline, repo)


async def cmd_telegram_test(args: argparse.Namespace) -> dict[str, Any]:
    from .notify import TelegramNotifier

    settings = Settings.from_env()
    notifier = TelegramNotifier(
        settings.telegram_bot_token,
        args.chat_id or settings.telegram_chat_id,
        api_base=settings.telegram_api_base,
    )
    if not notifier.token:
        return {"ok": False, "error": "ILDE_TELEGRAM_BOT_TOKEN is not set"}
    chats = await notifier.discover_chat_ids()
    if not notifier.chat_id:
        return {
            "ok": False,
            "error": "ILDE_TELEGRAM_CHAT_ID is not set; open a chat with the bot, send /start, then use one of the chat_id values below",
            "chats": chats,
        }
    result = await notifier.send_message(args.message or "✅ ILDE: اتصال تلجرام يعمل.")
    return {"ok": bool(result.get("ok")), "chat_id": notifier.chat_id, "chats": chats, "result": result}


async def cmd_report(args: argparse.Namespace) -> dict[str, Any]:
    """Write the local HTML report of opportunities (no Telegram token needed).

    By default the report shows QUALIFIED opportunities only. Use --status all
    or --status needs_review to include other statuses.
    """
    from .report import report_stats_from, write_report

    settings = Settings.from_env()
    repo = Repository(settings.database_url)
    await repo.create_all()
    status = (args.status or "qualified").strip().lower()
    only_qualified = status == "qualified"
    try:
        items = await repo.list_opportunities(status=None if status == "all" else status, limit=args.limit)
        stats = report_stats_from(await repo.stats(), qualified_fallback=len(items) if only_qualified else 0)
    finally:
        await repo.close()
    return write_report(
        args.output or settings.report_path,
        items,
        only_qualified=only_qualified,
        stats=stats,
        refresh_seconds=30,
    )


async def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run("ilde.api:app", host=args.host or settings.api_host, port=args.port or settings.api_port, log_level=settings.log_level.lower())


def cmd_connectors(args: argparse.Namespace) -> dict[str, Any]:
    return {"connectors": registered_connectors()}


def cmd_policies(args: argparse.Namespace) -> dict[str, Any]:
    settings = Settings.from_env()
    return load_policies(settings.policies_dir or None).summary()


def cmd_selfcheck(args: argparse.Namespace) -> dict[str, Any]:
    from .crawl import urlfrontier_pb2_grpc  # noqa: F401 - generated stubs present

    settings = Settings.from_env()
    policies = load_policies(settings.policies_dir or None)
    checks = {
        "version": __version__,
        "mode": settings.mode,
        "policies": True,
        "services": policies.service_ids,
        "excluded_source_domains": len(policies.excluded_source_domains),
        "connectors": sorted(registered_connectors()),
        "database_url": settings.database_url.split("@")[-1],
        "nats_url": settings.nats_url if settings.bus_mode == "nats" else None,
        "opensearch": bool(settings.opensearch_url),
        "searxng": bool(settings.searxng_url),
        "urlfrontier": settings.use_urlfrontier,
        "tika": bool(settings.tika_url),
        "rsshub": bool(settings.rsshub_url),
        "llm": bool(settings.llm_base_url),
        "reranker": bool(settings.reranker_base_url),
        "grpc_stubs": True,
    }
    return checks


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ilde", description="ILDE — Independent Lead Discovery Engine")
    parser.add_argument("--version", action="version", version=f"ilde {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="Create tables and search index mapping")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("discover", help="Run live search and optional Common Crawl discovery")
    p.add_argument("--no-search", action="store_true")
    p.add_argument("--common-crawl", action="store_true")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("inspect", help="Inspect pending origins and register branches/endpoints")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("capture", help="Run one endpoint capture cycle")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_capture)

    p = sub.add_parser("crawl", help="Lease queued URLs from the frontier and run the crawl cycle")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_crawl)

    p = sub.add_parser("run-once", help="Run discovery → inspection → capture → crawl once")
    p.add_argument("--no-search", action="store_true")
    p.add_argument("--common-crawl", action="store_true")
    p.add_argument("--inspect-limit", type=int, default=10)
    p.add_argument("--capture-limit", type=int, default=20)
    p.add_argument("--crawl-limit", type=int, default=None)
    p.set_defaults(func=cmd_run_once)

    p = sub.add_parser("run-loop", help="Run the pipeline continuously (worker service)")
    p.add_argument("--interval", type=int, default=300)
    p.add_argument("--once", action="store_true")
    p.add_argument("--no-search", action="store_true")
    p.add_argument("--common-crawl", action="store_true")
    p.add_argument("--inspect-limit", type=int, default=10)
    p.add_argument("--capture-limit", type=int, default=20)
    p.add_argument("--crawl-limit", type=int, default=None)
    p.set_defaults(func=cmd_run_loop)

    p = sub.add_parser("report", help="Write the local HTML report of opportunities (no token needed)")
    p.add_argument("--output", default="", help="Output HTML path (default: data/opportunities.html)")
    p.add_argument("--status", default="qualified", help="qualified (default), needs_review, or all")
    p.add_argument("--limit", type=int, default=200)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("telegram-test", help="Send a test Telegram message and list known chat ids")
    p.add_argument("--chat-id", default="")
    p.add_argument("--message", default="")
    p.set_defaults(func=cmd_telegram_test)

    p = sub.add_parser("serve", help="Run the HTTP API")
    p.add_argument("--host", default="")
    p.add_argument("--port", type=int, default=0)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("connectors", help="List registered connector families")
    p.set_defaults(func=cmd_connectors)

    p = sub.add_parser("policies", help="Print effective policy summary")
    p.set_defaults(func=cmd_policies)

    p = sub.add_parser("selfcheck", help="Print runtime configuration summary")
    p.set_defaults(func=cmd_selfcheck)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    _setup_logging(settings.log_level)
    if args.command == "serve":
        args.func(args)
        return 0
    if inspect_mod.iscoroutinefunction(args.func):
        result = asyncio.run(args.func(args))
    else:
        result = args.func(args)
    if result is not None:
        _print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
