"""Telegram commands, manual access approval, and alert delivery."""

from __future__ import annotations

import logging
from collections.abc import Callable

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from database.live_store import LiveStore

logger = logging.getLogger(__name__)


def _render_report(report: dict) -> str:
    text = (
        f"{report['index_name']} — {report['bias']}\n"
        f"15-minute analysis · informational only\n"
        f"Underlying: ₹{report['price']:.2f}\n"
        f"EMA 9 / 21: ₹{report['ema9']:.2f} / ₹{report['ema21']:.2f}\n"
        f"RSI 14: {report['rsi']:.1f} | Score: {report['score']:+d}/4\n"
        f"Data: {'FRESH' if report.get('data_fresh') else 'STALE / UNCONFIRMED'} · "
        f"{report.get('candle_time_ist', 'time unavailable')}\n"
    )
    return text + (
        f"PCR: {report['pcr']:.3f}"
        if report.get("pcr") is not None else "PCR: unavailable"
    )


def _is_admin(update: Update, admin_id: str) -> bool:
    return bool(update.effective_user and str(update.effective_user.id) == admin_id)


def build_application(
    token: str,
    store: LiveStore,
    admin_id: str,
    status_provider: Callable[[], str],
) -> Application:
    application = Application.builder().token(token).build()

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message, chat, user = update.effective_message, update.effective_chat, update.effective_user
        if not message or not chat or not user:
            return
        if chat.type != "private":
            await message.reply_text("Please message this bot privately to request access.")
            return
        status = store.register_user(
            str(chat.id), user.username, user.first_name,
            approved=str(user.id) == admin_id,
        )
        if status == "APPROVED":
            await message.reply_text("Access approved. Use /market for the latest analysis.")
            return
        await message.reply_text("Access request recorded as PENDING. The administrator will review it.")
        try:
            await context.bot.send_message(
                chat_id=admin_id,
                text=f"New Telegram access request: user ID {user.id}, username @{user.username or 'none'}.",
            )
        except Exception as error:
            logger.warning("Could not notify admin (%s).", type(error).__name__)

    async def market(
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        index_filter: str | None = None,
    ) -> None:
        message, chat = update.effective_message, update.effective_chat
        if not message or not chat:
            return
        if store.user_status(str(chat.id)) != "APPROVED":
            await message.reply_text("Access is not approved. Use /start to request access.")
            return
        reports = store.get_latest_reports(10)
        selected_filter = index_filter or (context.args[0].lower() if context.args else None)
        selected = [r for r in reports if not selected_filter or r["index_name"].lower() == selected_filter]
        if not selected:
            await message.reply_text("No market reports are available yet.")
            return
        await message.reply_text("\n\n".join(_render_report(report) for report in selected))

    async def nifty(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await market(update, context, "nifty")

    async def banknifty(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await market(update, context, "banknifty")

    async def signals(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message, chat = update.effective_message, update.effective_chat
        if not message or not chat:
            return
        if store.user_status(str(chat.id)) != "APPROVED":
            await message.reply_text("Access is not approved. Use /start to request access.")
            return
        reports = store.get_latest_reports(20)
        qualifying = [r for r in reports if r["bias"] != "NEUTRAL / MIXED"]
        await message.reply_text(
            "\n\n".join(_render_report(r) for r in qualifying[:5])
            if qualifying else "No directional assessments in recent reports."
        )

    async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message, chat = update.effective_message, update.effective_chat
        if not message:
            return
        if chat and store.user_status(str(chat.id)) == "APPROVED":
            await message.reply_text(status_provider())
        else:
            await message.reply_text("Access is not approved. Use /start to request access.")

    async def admin_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message:
            await message.reply_text(
                "/pending — pending requests\n/users — registered users\n"
                "/approve ID — approve\n/reject ID — reject\n/revoke ID — revoke access"
                if _is_admin(update, admin_id) else "Administrator only."
            )

    async def list_users(update: Update, wanted: str | None) -> None:
        message = update.effective_message
        if not message:
            return
        if not _is_admin(update, admin_id):
            await message.reply_text("Administrator only.")
            return
        rows = store.list_users(wanted)
        await message.reply_text(
            "\n".join(f"{u['chat_id']} @{u['username'] or 'none'} — {u['status']}" for u in rows)
            if rows else "No users found."
        )

    async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await list_users(update, "PENDING")

    async def users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await list_users(update, None)

    async def set_access(update: Update, context: ContextTypes.DEFAULT_TYPE, new_status: str) -> None:
        message = update.effective_message
        if not message:
            return
        if not _is_admin(update, admin_id):
            await message.reply_text("Administrator only.")
            return
        if not context.args:
            await message.reply_text("Usage: /command TELEGRAM_USER_ID")
            return
        if context.args[0] == admin_id:
            await message.reply_text("The configured administrator cannot be revoked or changed here.")
            return
        changed = store.set_user_status(context.args[0], new_status)
        await message.reply_text("Access updated." if changed else "User ID not found.")

    async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await set_access(update, context, "APPROVED")

    async def reject(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await set_access(update, context, "REJECTED")

    async def revoke(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await set_access(update, context, "REJECTED")

    handlers = (
        ("start", start), ("market", market), ("nifty", nifty),
        ("banknifty", banknifty), ("signals", signals), ("status", status),
        ("admin", admin_help), ("pending", pending), ("users", users),
        ("approve", approve), ("reject", reject), ("revoke", revoke),
    )
    for command, handler in handlers:
        application.add_handler(CommandHandler(command, handler))
    return application


async def deliver_pending_alerts(application: Application, store: LiveStore) -> None:
    """Retry pending per-user deliveries; Telegram sendMessage is at-least-once."""
    for alert in store.pending_alerts():
        recipients = [user["chat_id"] for user in store.list_users("APPROVED")]
        if recipients:
            store.prepare_alert_deliveries(alert["id"], recipients)
    for delivery in store.pending_deliveries():
        try:
            await application.bot.send_message(
                chat_id=delivery["chat_id"], text=delivery["message"]
            )
            store.mark_delivery_sent(delivery["delivery_id"])
        except Exception as error:
            store.mark_delivery_failed(delivery["delivery_id"], type(error).__name__)
            logger.warning("Telegram delivery failed (%s).", type(error).__name__)
