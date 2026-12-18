"""Telegram command routing and process lifecycle."""

from __future__ import annotations

import asyncio
import logging

from telegram import Update
from telegram.ext import Application, ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.error import NetworkError, TimedOut

import administrador
import cadastro
from automacao_jogo import OperationManager
from coletor_api import GameResultCollector
from config import Settings
from database import Database

logger = logging.getLogger(__name__)


async def _post_init(application: Application) -> None:
    settings: Settings = application.bot_data["settings"]
    database: Database = application.bot_data["database"]
    event_loop = asyncio.get_running_loop()

    def notifier(user_id: int, text: str) -> None:
        future = asyncio.run_coroutine_threadsafe(
            application.bot.send_message(chat_id=user_id, text=text),
            event_loop,
        )
        # Consume background errors without blocking the automation thread.
        def report_delivery(result) -> None:
            try:
                error = result.exception()
            except Exception:
                logger.warning("Não foi possível confirmar a entrega da notificação.", exc_info=True)
                return
            if error is None:
                logger.info("Notificação concluída: True")
            else:
                logger.warning(
                    "Falha temporária ao enviar notificação Telegram (%s): %s",
                    type(error).__name__,
                    error,
                )

        future.add_done_callback(report_delivery)

    collector = GameResultCollector(
        database=database,
        api_url=settings.game_api_url,
        poll_seconds=settings.result_poll_seconds,
        timeout_seconds=settings.api_timeout_seconds,
    )
    manager = OperationManager(database, settings, notifier)
    application.bot_data["collector"] = collector
    application.bot_data["operation_manager"] = manager
    collector.start()
    manager.restore_enabled_users()
    logger.info("Bot Telegram iniciado; modo real permitido: %s", settings.real_operations_enabled)


async def _post_shutdown(application: Application) -> None:
    collector = application.bot_data.get("collector")
    manager = application.bot_data.get("operation_manager")
    if manager:
        manager.stop_all()
    if collector:
        collector.stop()
    logger.info("Bot encerrado.")


async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    if isinstance(error, (NetworkError, TimedOut)):
        logger.warning(
            "Falha temporária de rede no Telegram (%s): %s. O polling continuará tentando.",
            type(error).__name__,
            error,
            exc_info=True,
        )
        return
    logger.error(
        "Falha ao processar atualização (%s): %s",
        type(error).__name__,
        error,
        exc_info=(type(error), error, error.__traceback__) if error else None,
    )
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "Não consegui concluir esse comando. Confira os dados e tente novamente."
            )
        except Exception:
            pass


def build_application(settings: Settings, database: Database) -> Application:
    application = (
        ApplicationBuilder()
        .token(settings.telegram_token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    application.bot_data["settings"] = settings
    application.bot_data["database"] = database

    commands = [
        ("start", cadastro.start_command),
        ("cadastro", cadastro.cadastro_command),
        ("senha", cadastro.senha_command),
        ("config", cadastro.config_command),
        ("ajustaconfig", cadastro.ajustaconfig_command),
        ("iniciar", cadastro.iniciar_command),
        ("automatico", cadastro.automatico_command),
        ("parar", cadastro.parar_command),
        ("historico", cadastro.historico_command),
        ("meusdados", cadastro.meusdados_command),
        ("help", cadastro.help_command),
        ("meuid", cadastro.meu_id_command),
        ("admin", administrador.admin_command),
        ("usuarios", administrador.usuarios_command),
        ("pendentes", administrador.pendentes_command),
        ("aprovar", administrador.aprovar_command),
        ("bloquear", administrador.bloquear_command),
        ("desbloquear", administrador.desbloquear_command),
        ("nova_senha", administrador.nova_senha_command),
        ("remover", administrador.remover_command),
        ("status", administrador.status_command),
        ("estatisticas", administrador.estatisticas_command),
    ]
    for name, handler in commands:
        application.add_handler(CommandHandler(name, handler))
    application.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
            cadastro.config_input,
        )
    )
    application.add_error_handler(_error_handler)
    return application
