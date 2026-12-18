"""Administrator-only Telegram commands."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

from telegram import Update
from telegram.ext import ContextTypes

from autenticacao import (
    access_code_expiry,
    generate_access_code,
    hash_access_code,
    is_admin,
)
from config import Settings
from database import Database
from termos import ADMIN_HELP

ALLOWED_SETTINGS = {
    "default_stop_win",
    "default_stop_loss",
    "confidence",
    "start_time",
    "end_time",
    "strategy_reset_hours",
}


def _services(context: ContextTypes.DEFAULT_TYPE) -> tuple[Database, Settings]:
    return context.application.bot_data["database"], context.application.bot_data["settings"]


async def _admin_required(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    _, settings = _services(context)
    if not update.effective_user or not is_admin(update.effective_user.id, settings.admin_ids):
        await update.effective_message.reply_text("Comando disponível apenas para administradores.")
        return False
    if not update.effective_chat or update.effective_chat.type != "private":
        await update.effective_message.reply_text("Use comandos administrativos em conversa privada.")
        return False
    return True


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _admin_required(update, context):
        await update.effective_message.reply_text(ADMIN_HELP)


async def usuarios_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    database, _ = _services(context)
    users = database.list_users(limit=100)
    if not users:
        await update.effective_message.reply_text("Ainda não há cadastros.")
        return
    lines = ["Usuários cadastrados (máximo 100):"]
    for user in users:
        name = (user["first_name"] or user["username"] or "sem nome").replace("\n", " ")[:40]
        lines.append(f"{user['user_id']} | {name} | {user['status']}")
    await update.effective_message.reply_text("\n".join(lines))


async def pendentes_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    database, _ = _services(context)
    users = database.list_users(status="pending", limit=100)
    if not users:
        await update.effective_message.reply_text("Não há cadastros aguardando aprovação.")
        return
    lines = ["Cadastros aguardando aprovação:"]
    lines.extend(
        f"{user['user_id']} | {(user['first_name'] or user['username'] or 'sem nome')[:50]}"
        for user in users
    )
    lines.append("\nUse /aprovar ID para liberar.")
    await update.effective_message.reply_text("\n".join(lines))


async def aprovar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("Uso: /aprovar ID")
        return
    database, _ = _services(context)
    admin_id = update.effective_user.id
    user_id = int(context.args[0])
    user = database.get_user(user_id)
    if not user:
        await update.effective_message.reply_text("Cadastro não encontrado.")
        return
    if user["status"] == "blocked":
        await update.effective_message.reply_text("Desbloqueie o usuário antes de aprovar.")
        return
    code = generate_access_code()
    database.update_user(
        user_id,
        status="approved",
        approved_at=datetime.now(timezone.utc).isoformat(),
        approved_by=admin_id,
        access_code_hash=hash_access_code(code),
        access_code_expires=access_code_expiry(),
        auto_enabled=0,
        auto_scheduled=0,
    )
    database.add_admin_event(admin_id, "aprovar", user_id)
    try:
        await context.bot.send_message(
            chat_id=user_id,
            text=f"Seu cadastro foi aprovado. Ative o acesso com /senha {code} (válido por 24 horas).",
        )
        sent = True
    except Exception:
        sent = False
    if sent:
        await update.effective_message.reply_text("Cadastro aprovado. O código foi enviado em privado.")
    else:
        await update.effective_message.reply_text(
            f"Não consegui enviar mensagem ao usuário. Envie este código em privado: {code}"
        )


async def bloquear_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    user_id = _target_id(context.args, update)
    if not user_id:
        await update.effective_message.reply_text("Uso: /bloquear ID")
        return
    database, _ = _services(context)
    user = database.get_user(user_id)
    if not user:
        await update.effective_message.reply_text("Cadastro não encontrado.")
        return
    stopped = await context.application.bot_data["operation_manager"].stop_user_and_wait(user_id)
    previous = user["status"] if user["status"] != "blocked" else (user.get("previous_status") or "active")
    database.update_user(
        user_id,
        previous_status=previous,
        status="blocked",
        auto_enabled=0,
        auto_scheduled=0,
    )
    database.add_admin_event(update.effective_user.id, "bloquear", user_id)
    suffix = "" if stopped else " Uma ação que já estava em andamento pode levar alguns segundos para concluir."
    await update.effective_message.reply_text(
        f"Acesso do usuário {user_id} bloqueado; não serão iniciadas novas operações.{suffix}"
    )


async def desbloquear_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    user_id = _target_id(context.args, update)
    if not user_id:
        await update.effective_message.reply_text("Uso: /desbloquear ID")
        return
    database, _ = _services(context)
    user = database.get_user(user_id)
    if not user:
        await update.effective_message.reply_text("Cadastro não encontrado.")
        return
    if user["status"] != "blocked":
        await update.effective_message.reply_text("Esse usuário não está bloqueado.")
        return
    restored = user.get("previous_status") or "active"
    if restored == "blocked":
        restored = "active"
    database.update_user(user_id, status=restored, previous_status=None)
    database.add_admin_event(update.effective_user.id, "desbloquear", user_id)
    await update.effective_message.reply_text(
        f"Acesso reativado para {user_id} como {restored}. "
        "Use /automatico ou /iniciar para iniciar novamente."
    )


async def nova_senha_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    user_id = _target_id(context.args, update)
    if not user_id:
        await update.effective_message.reply_text("Uso: /nova_senha ID")
        return
    database, _ = _services(context)
    user = database.get_user(user_id)
    if not user:
        await update.effective_message.reply_text("Cadastro não encontrado.")
        return
    if user["status"] == "blocked":
        await update.effective_message.reply_text("Desbloqueie o usuário antes de gerar novo código.")
        return
    stopped = await context.application.bot_data["operation_manager"].stop_user_and_wait(user_id)
    if not stopped:
        await update.effective_message.reply_text(
            "A parada foi solicitada, mas a sessão ainda está encerrando. "
            "Tente /nova_senha novamente em alguns segundos."
        )
        return
    code = generate_access_code()
    database.update_user(
        user_id,
        status="approved",
        access_code_hash=hash_access_code(code),
        access_code_expires=access_code_expiry(),
        auto_enabled=0,
        auto_scheduled=0,
    )
    database.add_admin_event(update.effective_user.id, "nova_senha", user_id)
    try:
        await context.bot.send_message(
            chat_id=user_id,
            text=f"Foi gerado um novo código de acesso. Use /senha {code} em até 24 horas.",
        )
        await update.effective_message.reply_text("Novo código enviado ao usuário em privado.")
    except Exception:
        await update.effective_message.reply_text(
            f"Não consegui enviar mensagem ao usuário. Entregue este código em privado: {code}"
        )


async def remover_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    if len(context.args) != 2 or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "Uso: /remover ID CONFIRMAR\n"
            "A confirmação apaga o cadastro, as credenciais criptografadas e o histórico desse usuário."
        )
        return
    if context.args[1].upper() != "CONFIRMAR":
        await update.effective_message.reply_text("Nada foi removido. Para confirmar, use /remover ID CONFIRMAR.")
        return
    database, _ = _services(context)
    user_id = int(context.args[0])
    if not database.get_user(user_id):
        await update.effective_message.reply_text("Cadastro não encontrado.")
        return
    stopped = await context.application.bot_data["operation_manager"].stop_user_and_wait(user_id)
    if not stopped:
        await update.effective_message.reply_text(
            "A parada foi solicitada, mas a sessão ainda está encerrando. "
            "Tente /remover novamente em alguns segundos."
        )
        return
    database.anonymize_admin_events_for_target(user_id)
    database.add_admin_event(update.effective_user.id, "remover")
    database.remove_user(user_id)
    await update.effective_message.reply_text(
        f"Cadastro, credenciais e histórico de {user_id} removidos."
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    database, settings = _services(context)
    collector = context.application.bot_data["collector"]
    manager = context.application.bot_data["operation_manager"]
    latest = database.get_latest_result()
    result_text = (
        f"Nº {latest['result_number']} ({latest['result_color']}) em {latest['result_at']}"
        if latest
        else "nenhum resultado coletado"
    )
    api_text = (
        f"último sucesso {collector.last_success_at}"
        if collector.last_success_at
        else f"sem sucesso ({collector.last_error_type or 'aguardando primeiro retorno'})"
    )
    await update.effective_message.reply_text(
        "Funcionamento\n"
        f"Bot: online\n"
        f"Coletor: {api_text}\n"
        f"Último resultado: {result_text}\n"
        f"Usuários com operações ativas: {database.count_active_users()}\n"
        f"Processos em execução: {manager.running_count()}\n"
        f"Modo real permitido pelo ambiente: {'sim' if settings.real_operations_enabled else 'não'}"
    )


async def config_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    database, settings = _services(context)
    current = {
        "default_stop_win": database.get_setting(
            "default_stop_win",
            settings.default_stop_win_percent,
        ),
        "default_stop_loss": database.get_setting(
            "default_stop_loss",
            settings.default_stop_loss_percent,
        ),
        "confidence": database.get_setting("confidence", settings.default_confidence),
        "start_time": database.get_setting("start_time", settings.default_start_time),
        "end_time": database.get_setting("end_time", settings.default_end_time),
        "strategy_reset_hours": database.get_setting(
            "strategy_reset_hours", str(settings.strategy_reset_hours)
        ),
    }
    if len(context.args) == 2:
        key = context.args[0].strip().lower()
        value = context.args[1].strip()
        if key not in ALLOWED_SETTINGS:
            await update.effective_message.reply_text("Chave inválida. Use /config para ver as opções.")
            return
        try:
            if key in {"default_stop_win", "default_stop_loss"}:
                percent = Decimal(value.replace(",", "."))
                limite = Decimal("1000") if key == "default_stop_win" else Decimal("100")
                if not Decimal("0.1") <= percent <= limite:
                    raise ValueError
                value = str(percent)
            elif key == "confidence":
                confidence = Decimal(value.replace(",", "."))
                if not Decimal("1") <= confidence <= Decimal("100"):
                    raise ValueError
                value = str(confidence)
            elif key == "strategy_reset_hours":
                interval = int(value)
                if interval not in {1, 2, 3, 4, 6, 8, 12, 24}:
                    raise ValueError
                value = str(interval)
            else:
                parsed = time.fromisoformat(value)
                value = parsed.strftime("%H:%M")
                start_value = (
                    value
                    if key == "start_time"
                    else database.get_setting("start_time", settings.default_start_time)
                )
                end_value = (
                    value
                    if key == "end_time"
                    else database.get_setting("end_time", settings.default_end_time)
                )
                if time.fromisoformat(start_value) >= time.fromisoformat(end_value):
                    raise ValueError
            database.set_setting(key, value)
            database.add_admin_event(update.effective_user.id, f"config:{key}")
            await update.effective_message.reply_text(f"{key} atualizado para {value}.")
            return
        except (ValueError, ArithmeticError):
            await update.effective_message.reply_text("Valor inválido. Confira o formato indicado em /config.")
            return
    if context.args:
        await update.effective_message.reply_text("Uso: /config CHAVE VALOR")
        return
    await update.effective_message.reply_text(
        "Configurações globais (padrões para novas configurações):\n"
        + "\n".join(f"{key}: {value}" for key, value in current.items())
        + "\n\nExemplos:\n/config default_stop_win 10\n"
        "/config default_stop_loss 5\n/config confidence 65\n"
        "/config start_time 08:00\n/config end_time 22:59\n"
        "/config strategy_reset_hours 2 (horas)"
    )


async def estatisticas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _admin_required(update, context):
        return
    database, settings = _services(context)
    now_local = datetime.now(settings.timezone)
    local_midnight = datetime.combine(
        now_local.date(), time.min, tzinfo=settings.timezone
    )
    # Semana estatística: segunda-feira 00:00 até o momento atual.
    week_date = now_local.date() - timedelta(days=now_local.weekday())
    local_week_start = datetime.combine(
        week_date, time.min, tzinfo=settings.timezone
    )
    stats = database.get_global_statistics(
        local_midnight.astimezone(timezone.utc).isoformat(),
        local_week_start.astimezone(timezone.utc).isoformat(),
    )
    users = stats["users"]
    today = stats["today"]
    weekly = stats["weekly"]
    await update.effective_message.reply_text(
        "Estatísticas gerais\n"
        f"Usuários: {users['total'] or 0} | ativos: {users['active'] or 0} | "
        f"pendentes: {users['pending'] or 0}\n\n"
        f"Hoje: {today['total'] or 0} operações registradas | "
        f"WIN {today['wins'] or 0} | LOSS {today['losses'] or 0} | "
        f"resultado R${Decimal(str(today['profit'] or 0)):.2f}\n"
        f"Total semanal: {weekly['total'] or 0} operações | "
        f"WIN {weekly['wins'] or 0} | LOSS {weekly['losses'] or 0} | "
        f"resultado R${Decimal(str(weekly['profit'] or 0)):.2f}"
    )


def _target_id(args: list[str], update: Update) -> int | None:
    if len(args) != 1 or not args[0].isdigit():
        return None
    target = int(args[0])
    if update.effective_user and target == update.effective_user.id:
        return None
    return target
