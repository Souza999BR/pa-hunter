"""User-facing Telegram commands and private configuration flow."""

from __future__ import annotations

import logging
from datetime import datetime, time, timezone
from decimal import Decimal

from telegram import Update
from telegram.ext import ContextTypes

from autenticacao import (
    encrypt_value,
    expiry_has_passed,
    hash_access_code,
)
from config import Settings
from database import Database
from gestao_banca import parse_decimal
from termos import RISK_NOTICE, SUPPORT, USER_HELP
from usuarios import masked_login

logger = logging.getLogger(__name__)
CONFIG_STEPS = {
    "login": "config_login",
    "password": "config_password",
    "bank": "config_bank",
    "stop_win": "config_stop_win",
    "stop_loss": "config_stop_loss",
    "martingale_enabled": "config_martingale_enabled",
    "martingale_multiplier": "config_martingale_multiplier",
}


def _services(context: ContextTypes.DEFAULT_TYPE) -> tuple[Database, Settings]:
    return context.application.bot_data["database"], context.application.bot_data["settings"]


def _is_private(update: Update) -> bool:
    return bool(update.effective_chat and update.effective_chat.type == "private")


async def _private_required(update: Update) -> bool:
    if not _is_private(update):
        await update.effective_message.reply_text(
            "Use esse comando em conversa privada com o bot."
        )
        return False
    return True


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    context.user_data.pop("config_step", None)
    await update.effective_message.reply_text(
        "PA333 Bot\n\n"
        "Use /cadastro para solicitar acesso. Depois da aprovação, informe o código "
        "recebido com /senha CODIGO.\n\n"
        f"{SUPPORT}"
    )


async def cadastro_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    database, settings = _services(context)
    person = update.effective_user
    if not person:
        return
    if not settings.admin_ids:
        await update.effective_message.reply_text(
            "A configuração inicial ainda não tem administrador. "
            f"Seu ID é {person.id}. Informe esse número em ADMIN_IDS no Discloud e reinicie o bot."
        )
        return
    current = database.get_user(person.id)
    if current:
        if current["status"] == "active":
            await update.effective_message.reply_text("Seu cadastro já está ativo.")
        elif current["status"] == "blocked":
            await update.effective_message.reply_text(f"Seu acesso está bloqueado. {SUPPORT}")
        elif current["status"] == "approved":
            await update.effective_message.reply_text(
                "Seu cadastro já foi aprovado. Use /senha CODIGO com o código recebido."
            )
        else:
            await update.effective_message.reply_text("Seu cadastro já está aguardando aprovação.")
        return

    created = database.register_pending(
        person.id,
        person.username,
        person.full_name or person.first_name or "",
    )
    if created:
        database.update_user(
            person.id,
            stop_win_percent=database.get_setting(
                "default_stop_win",
                settings.default_stop_win_percent,
            ),
            stop_loss_percent=database.get_setting(
                "default_stop_loss",
                settings.default_stop_loss_percent,
            ),
        )
    for admin_id in context.application.bot_data["settings"].admin_ids:
        try:
            await context.bot.send_message(
                chat_id=admin_id,
                text=(
                    "Novo cadastro aguardando aprovação.\n"
                    f"ID: {person.id}\n"
                    f"Nome: {(person.full_name or person.first_name or 'sem nome')[:80]}"
                ),
            )
        except Exception:
            logger.info("Não foi possível notificar o administrador %s.", admin_id)
    await update.effective_message.reply_text(
        "Cadastro solicitado. Aguarde a aprovação do administrador."
    )


async def senha_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    database, _ = _services(context)
    person = update.effective_user
    if not person:
        return
    user = database.get_user(person.id)
    if not user:
        await update.effective_message.reply_text("Faça seu cadastro primeiro com /cadastro.")
        return
    if user["status"] == "blocked":
        await update.effective_message.reply_text(f"Seu acesso está bloqueado. {SUPPORT}")
        return
    if user["status"] == "active":
        await update.effective_message.reply_text("Seu acesso já está liberado.")
        return
    if user["status"] != "approved":
        await update.effective_message.reply_text("Seu cadastro ainda aguarda aprovação.")
        return
    code = context.args[0].strip() if context.args else ""
    if not code:
        await update.effective_message.reply_text("Use: /senha CODIGO")
        return
    if expiry_has_passed(user.get("access_code_expires")):
        await update.effective_message.reply_text(
            f"O código expirou. Peça uma nova senha ao suporte. {SUPPORT}"
        )
        return
    if hash_access_code(code) != user.get("access_code_hash"):
        await update.effective_message.reply_text("Código inválido.")
        return

    database.update_user(
        person.id,
        status="active",
        access_code_hash=None,
        access_code_expires=None,
    )
    await update.effective_message.reply_text(
        "Acesso liberado. Configure seus dados com /config.\n\n"
        + RISK_NOTICE
    )


async def config_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    database, settings = _services(context)
    person = update.effective_user
    if not person:
        return
    if person.id in settings.admin_ids:
        from administrador import config_command as admin_config_command

        await admin_config_command(update, context)
        return
    user = database.get_user(person.id)
    if not user or user["status"] != "active":
        await update.effective_message.reply_text("Seu acesso precisa estar aprovado antes de configurar.")
        return
    context.user_data["config_flow"] = "full"
    context.user_data["config_step"] = CONFIG_STEPS["login"]
    await update.effective_message.reply_text(
        "Vamos configurar sua conta em mensagens privadas.\n"
            "Envie o login da plataforma. A mensagem será apagada assim que possível."
    )


async def ajustaconfig_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    database, settings = _services(context)
    person = update.effective_user
    if not person:
        return
    user = database.get_user(person.id)
    if not user or user["status"] != "active":
        await update.effective_message.reply_text("Seu acesso precisa estar ativo.")
        return
    if not context.args:
        await update.effective_message.reply_text(
            "Ajuste um campo com:\n"
            "/ajustaconfig login\n"
            "/ajustaconfig senha\n"
            "/ajustaconfig banca 100\n"
            "/ajustaconfig stop_win 10\n"
            "/ajustaconfig stop_loss 5\n"
            "/ajustaconfig martingale\n"
            "/ajustaconfig automatico 08:00\n\n"
            "Login e senha são solicitados em mensagens privadas e criptografados no banco."
        )
        return

    key = context.args[0].strip().lower()
    if key in {"martingale", "martingale_enabled"}:
        context.user_data["config_flow"] = "martingale_adjustment"
        context.user_data["config_step"] = CONFIG_STEPS["martingale_enabled"]
        await update.effective_message.reply_text(
            "Deseja ativar o martingale? Responda sim ou não. "
            "Se ativar, você escolherá 1.0x ou 2.0x para uma única entrada após Loss."
        )
        return

    if key in {"login", "senha", "password"}:
        step = CONFIG_STEPS["login" if key == "login" else "password"]
        context.user_data["config_flow"] = "single"
        context.user_data["config_step"] = step
        prompt = "Envie o login novo. A mensagem será apagada assim que possível." if key == "login" else (
            "Envie a senha nova. A mensagem será apagada assim que possível."
        )
        await update.effective_message.reply_text(prompt)
        return

    if len(context.args) != 2:
        await update.effective_message.reply_text("Informe o valor. Exemplo: /ajustaconfig stop_win 10")
        return

    value_text = context.args[1]
    try:
        if key == "banca":
            amount = parse_decimal(value_text)
            if not Decimal("1") <= amount <= Decimal("10000000"):
                raise ValueError
            database.update_user(person.id, starting_bank=str(amount))
            message = f"Banca atualizada para R${amount:.2f}."
        elif key in {"automatico", "horario_automatico", "horário_automático"}:
            start_time = datetime.strptime(value_text, "%H:%M").strftime("%H:%M")
            database.update_user(person.id, auto_start_time=start_time)
            end_time = database.get_setting("end_time", settings.default_end_time)
            message = (
                f"Início automático atualizado para {start_time}. "
                f"O encerramento permanece às {end_time}."
            )
        elif key in {"stop_win", "stop_loss"}:
            percent = parse_decimal(value_text)
            limite = Decimal("1000") if key == "stop_win" else Decimal("100")
            if not Decimal("0.1") <= percent <= limite:
                raise ValueError
            field = "stop_win_percent" if key == "stop_win" else "stop_loss_percent"
            database.update_user(person.id, **{field: str(percent)})
            message = f"{'Stop win' if key == 'stop_win' else 'Stop loss'} atualizado para {percent}%."
        else:
            await update.effective_message.reply_text("Campo inválido. Use /ajustaconfig para ver opções.")
            return
    except (ValueError, ArithmeticError):
        if key in {"automatico", "horario_automatico", "horário_automático"}:
            message = "Horário inválido. Use HH:MM entre 00:00 e 23:59, por exemplo 08:00."
        else:
            message = "Valor inválido. Use um número positivo, como 10 ou 5,5."
        await update.effective_message.reply_text(message)
        return
    await update.effective_message.reply_text(message)


async def config_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_private(update) or not update.effective_message or not update.effective_message.text:
        return
    step = context.user_data.get("config_step")
    if not step:
        return
    database, settings = _services(context)
    person = update.effective_user
    if not person:
        context.user_data.pop("config_step", None)
        return
    user = database.get_user(person.id)
    if not user or user["status"] != "active":
        context.user_data.pop("config_step", None)
        await update.effective_message.reply_text("Seu acesso não está ativo.")
        return

    text = update.effective_message.text.strip()
    try:
        if step in {CONFIG_STEPS["login"], CONFIG_STEPS["password"]}:
            try:
                await update.effective_message.delete()
            except Exception:
                logger.info("Não foi possível apagar uma mensagem de configuração.")
            if len(text) < 1 or len(text) > 200:
                await context.bot.send_message(
                    chat_id=person.id,
                    text="O valor precisa ter até 200 caracteres. Envie novamente.",
                )
                return
            encrypted = encrypt_value(text, settings.credentials_encryption_key)
            if step == CONFIG_STEPS["login"]:
                database.update_user(person.id, platform_login_enc=encrypted)
                if context.user_data.get("config_flow") == "single":
                    context.user_data.pop("config_step", None)
                    context.user_data.pop("config_flow", None)
                    await context.bot.send_message(chat_id=person.id, text="Login atualizado e criptografado.")
                    return
                context.user_data["config_step"] = CONFIG_STEPS["password"]
                await context.bot.send_message(
                    chat_id=person.id,
                    text="Agora envie a senha da plataforma. A mensagem será apagada assim que possível.",
                )
                return
            database.update_user(person.id, platform_password_enc=encrypted)
            if context.user_data.get("config_flow") == "single":
                context.user_data.pop("config_step", None)
                context.user_data.pop("config_flow", None)
                await context.bot.send_message(chat_id=person.id, text="Senha atualizada e criptografada.")
                return
            context.user_data["config_step"] = CONFIG_STEPS["bank"]
            await context.bot.send_message(
                chat_id=person.id,
                text="Informe sua banca inicial em reais. Exemplo: 100",
            )
            return

        if step == CONFIG_STEPS["bank"]:
            amount = parse_decimal(text)
            if not Decimal("1") <= amount <= Decimal("10000000"):
                raise ValueError
            database.update_user(person.id, starting_bank=str(amount))
            context.user_data["config_step"] = CONFIG_STEPS["stop_win"]
            await update.effective_message.reply_text(
                f"Banca registrada: R${amount:.2f}. Informe o stop win em percentual "
                f"(padrão atual {user['stop_win_percent']})."
            )
            return

        if step in {CONFIG_STEPS["stop_win"], CONFIG_STEPS["stop_loss"]}:
            percent = parse_decimal(text)
            limite = Decimal("1000") if step == CONFIG_STEPS["stop_win"] else Decimal("100")
            if not Decimal("0.1") <= percent <= limite:
                raise ValueError
            if step == CONFIG_STEPS["stop_win"]:
                database.update_user(person.id, stop_win_percent=str(percent))
                context.user_data["config_step"] = CONFIG_STEPS["stop_loss"]
                await update.effective_message.reply_text(
                    f"Stop win configurado em {percent}%. Informe o stop loss em percentual "
                    f"(padrão atual {user['stop_loss_percent']})."
                )
                return
            database.update_user(person.id, stop_loss_percent=str(percent))
            context.user_data["config_step"] = CONFIG_STEPS["martingale_enabled"]
            await update.effective_message.reply_text(
                f"Stop loss configurado em {percent}%. Deseja ativar o martingale? "
                "Responda sim ou não. Se ativar, você escolherá 1.0x ou 2.0x "
                "para uma única entrada após Loss."
            )
            return

        if step == CONFIG_STEPS["martingale_enabled"]:
            answer = text.casefold()
            if answer in {"sim", "s"}:
                context.user_data["config_step"] = CONFIG_STEPS["martingale_multiplier"]
                await update.effective_message.reply_text(
                    "Escolha o multiplicador da próxima entrada após Loss: 1.0 ou 2.0."
                )
                return
            if answer not in {"não", "nao", "n"}:
                await update.effective_message.reply_text("Responda sim ou não.")
                return
            database.update_user(person.id, martingale_enabled=0)
            updated_user = database.get_user(person.id) or user
            context.user_data.pop("config_step", None)
            flow = context.user_data.pop("config_flow", None)
            if flow == "martingale_adjustment":
                await update.effective_message.reply_text("Martingale desativado.")
                return
            await update.effective_message.reply_text(
                f"Configuração concluída. Stop win: {updated_user['stop_win_percent']}%; "
                f"stop loss: {updated_user['stop_loss_percent']}%; martingale: desativado.\n"
                "Use /meusdados para conferir."
            )
            return

        if step == CONFIG_STEPS["martingale_multiplier"]:
            multiplier = parse_decimal(text)
            if multiplier not in {Decimal("1"), Decimal("2")}:
                raise ValueError
            database.update_user(
                person.id,
                martingale_enabled=1,
                martingale_multiplier=str(multiplier.quantize(Decimal("0.0"))),
            )
            updated_user = database.get_user(person.id) or user
            context.user_data.pop("config_step", None)
            flow = context.user_data.pop("config_flow", None)
            if flow == "martingale_adjustment":
                await update.effective_message.reply_text(
                    f"Martingale ativado: próxima entrada após Loss em "
                    f"{updated_user['martingale_multiplier']}x. Será feita somente uma "
                    "entrada de recuperação."
                )
                return
            await update.effective_message.reply_text(
                f"Configuração concluída. Stop win: {updated_user['stop_win_percent']}%; "
                f"stop loss: {updated_user['stop_loss_percent']}%; martingale: ativado "
                f"em {updated_user['martingale_multiplier']}x para uma entrada após Loss.\n"
                "Use /meusdados para conferir."
            )
            return
    except (ValueError, ArithmeticError):
        if step == CONFIG_STEPS["martingale_multiplier"]:
            message = "Multiplicador inválido. Informe 1.0 ou 2.0."
        else:
            message = "Valor inválido. Envie um número positivo, como 100, 10 ou 5,5."
        await update.effective_message.reply_text(message)


async def meusdados_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    database, settings = _services(context)
    person = update.effective_user
    user = database.get_user(person.id) if person else None
    if not user or user["status"] != "active":
        await update.effective_message.reply_text("Seu acesso não está ativo.")
        return
    manager = context.application.bot_data["operation_manager"]
    automatic_start = user.get("auto_start_time") or settings.default_start_time
    manual_start = database.get_setting("start_time", settings.default_start_time)
    end_time = database.get_setting("end_time", settings.default_end_time)
    mode = "REAL habilitado pelo administrador" if settings.real_operations_enabled else "Simulação"
    auto = "ativo" if manager.is_running(person.id) else "parado"
    login = masked_login(database, user, settings.credentials_encryption_key)
    schedule_status = "ativo" if user.get("auto_scheduled") else "não agendado"
    await update.effective_message.reply_text(
        "Suas configurações\n"
        f"Login da plataforma: {login}\n"
        f"Senha da plataforma: {'configurada' if user.get('platform_password_enc') else 'não configurada'}\n"
        f"Banca: {('R$' + user['starting_bank']) if user.get('starting_bank') else 'não configurada'}\n"
        f"Stop win: {user['stop_win_percent']}%\n"
        f"Stop loss: {user['stop_loss_percent']}%\n"
        f"Martingale: "
        f"{('ativado em ' + user['martingale_multiplier'] + 'x') if user.get('martingale_enabled') else 'desativado'}\n"
        f"Modo: {mode}\n"
        f"Operações: {auto}\n"
        f"Agendamento: "
        f"{schedule_status} (diariamente {automatic_start}–{end_time})\n"
        "Janela do /iniciar: 24 horas por dia (00:00–24:00)"
    )


async def iniciar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _start_operations(update, context, scheduled=False)


async def automatico_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _start_operations(update, context, scheduled=True)


async def _start_operations(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    scheduled: bool,
) -> None:
    if not await _private_required(update):
        return
    database, settings = _services(context)
    person = update.effective_user
    user = database.get_user(person.id) if person else None
    if not user or user["status"] != "active":
        await update.effective_message.reply_text("Seu acesso não está ativo.")
        return
    manager = context.application.bot_data["operation_manager"]
    _ok, message = manager.start_user(person.id, scheduled=scheduled)
    suffix = (
        "\nO modo real exige ENABLE_REAL_OPERATIONS=true no Discloud. "
        "Com essa opção desligada, nenhum clique de confirmação é enviado."
        if not settings.real_operations_enabled
        else ""
    )
    await update.effective_message.reply_text(message + suffix)


async def parar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    database, _ = _services(context)
    person = update.effective_user
    user = database.get_user(person.id) if person else None
    if not user or user["status"] != "active":
        await update.effective_message.reply_text("Seu acesso não está ativo.")
        return
    stopped = await context.application.bot_data["operation_manager"].stop_user_and_wait(person.id)
    if stopped:
        await update.effective_message.reply_text(
            "Operações paradas. O agendamento também foi desligado."
        )
    else:
        await update.effective_message.reply_text(
            "A parada foi solicitada e não serão iniciadas novas entradas. "
            "Uma ação já em andamento pode levar alguns segundos para terminar."
        )


async def historico_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    database, settings = _services(context)
    person = update.effective_user
    user = database.get_user(person.id) if person else None
    if not user or user["status"] != "active":
        await update.effective_message.reply_text("Seu acesso não está ativo.")
        return
    local_midnight = datetime.combine(
        datetime.now(settings.timezone).date(),
        time.min,
        tzinfo=settings.timezone,
    )
    utc_start = local_midnight.astimezone(timezone.utc).isoformat()
    operations = database.get_daily_operations(person.id, utc_start)
    if not operations:
        await update.effective_message.reply_text("Ainda não há operações registradas hoje.")
        return
    lines = ["Operações de hoje:"]
    for item in reversed(operations):
        numbers = ", ".join(str(number) for number in __import__("json").loads(item["predicted_numbers"]))
        created_at = datetime.fromisoformat(item["created_at"])
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        local_time = created_at.astimezone(settings.timezone).strftime("%H:%M")
        status = {
            "pending": "aguardando resultado",
            "placing": "confirmação em andamento",
            "uncertain": "confirmação incerta — confira a conta",
            "cancelled": "cancelada",
            "win": "WIN",
            "loss": "LOSS",
        }.get(item["status"], item["status"])
        lines.append(
            f"{local_time} | {item['predicted_color']} ({numbers}) | "
            f"R${Decimal(item['stake']):.0f} | {status} | {item['mode'].upper()}"
        )
    await update.effective_message.reply_text("\n".join(lines[-21:]))


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _private_required(update):
        return
    settings = context.application.bot_data["settings"]
    text = USER_HELP
    if update.effective_user and update.effective_user.id in settings.admin_ids:
        from termos import ADMIN_HELP

        text += "\n\n" + ADMIN_HELP
    await update.effective_message.reply_text(text)


async def meu_id_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_private(update) or not update.effective_user:
        await update.effective_message.reply_text("Use esse comando em conversa privada.")
        return
    await update.effective_message.reply_text(
        f"Seu ID do Telegram é {update.effective_user.id}. "
        "Use esse número em ADMIN_IDS no Discloud para configurar um administrador."
    )
