import argparse
import asyncio
import contextlib
import logging
import signal

from keypal.config import settings


async def _run_all(channels: list[str]) -> None:
    logger = logging.getLogger(__name__)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    tg_app = None
    line_task = None
    scheduler = None

    try:
        if "telegram" in channels:
            from keypal.channels.telegram.app import create_telegram_app

            tg_app = create_telegram_app()
            await tg_app.initialize()
            await tg_app.start()
            await tg_app.updater.start_polling(drop_pending_updates=True)
            logger.info("Telegram channel started.")

        if "line" in channels:
            from keypal.channels.line.app import run_line_channel

            line_task = asyncio.create_task(run_line_channel())
            logger.info("LINE channel started.")

        from keypal.services.outbox import get_outbox
        from keypal.services.scheduler import Scheduler

        scheduler = Scheduler(get_outbox())

        if tg_app is not None:
            from keypal.channels.telegram.handlers.messages import run_scheduled_prompt as tg_run_scheduled_prompt
            from keypal.channels.telegram.sender import TelegramSender

            scheduler.register_sender("telegram", TelegramSender(tg_app.bot))
            scheduler.register_runner("telegram", tg_run_scheduled_prompt)

        if line_task is not None:
            from keypal.channels.line.handlers.messages import run_scheduled_prompt as line_run_scheduled_prompt
            from keypal.channels.line.sender import LineSender

            scheduler.register_sender("line", LineSender())
            scheduler.register_runner("line", line_run_scheduled_prompt)

        await scheduler.start()
        logger.info("Scheduler started.")

        await stop_event.wait()

    finally:
        if scheduler is not None:
            await scheduler.stop()

        if line_task is not None:
            line_task.cancel()
            try:
                await line_task
            except (asyncio.CancelledError, Exception) as exc:
                if not isinstance(exc, asyncio.CancelledError):
                    logger.error("LINE channel stopped with error: %s", exc)

        if tg_app is not None:
            with contextlib.suppress(RuntimeError):
                await tg_app.updater.stop()
            with contextlib.suppress(RuntimeError):
                await tg_app.stop()
            with contextlib.suppress(RuntimeError):
                await tg_app.shutdown()

        logger.info("All channels stopped.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Keypal — your AI confidant")
    parser.add_argument(
        "--channel",
        choices=["telegram", "line", "all"],
        default="all",
        help="Which channel to run (default: all)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=settings.log_level, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    # httpx logs the full Telegram request URL at INFO, which includes the bot
    # token. Keep HTTP client logs quiet so credentials never reach log files.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    if args.channel == "all":
        channels = ["telegram"]
        if settings.enable_line:
            channels.append("line")
    else:
        channels = [args.channel]

    asyncio.run(_run_all(channels))


if __name__ == "__main__":
    main()
