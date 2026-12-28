"""Telegram commands, manual access approval, and alert delivery."""

from __future__ import annotations

import logging
from collections.abc import Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from database.live_store import LiveStore

logger = logging.getLogger(__name__)

# A pending user who keeps messaging should not be able to flood the
# administrator, but a request must stay recoverable if a notification is
# missed or deleted.
REQUEST_NOTIFY_COOLDOWN_SECONDS = 3600

APPROVED_WELCOME = (
    "✅ Access approved.\n\n"
    "You will now receive live market alerts automatically.\n"
    "Commands: /market, /nifty, /banknifty, /signals, /opening, /status."
)


def _render_report(report: dict) -> str:
    emoji = "📈 🟢" if report["bias"] == "BULLISH" else "📉 🔴" if report["bias"] == "BEARISH" else "⚖️ 🟡"
    text = (
        f"{emoji} {report['index_name']} — {report['bias']}\n"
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


def parse_access_callback(data: str | None) -> tuple[str, str] | None:
    if not data:
        return None
    parts = data.split(":", 2)
    if len(parts) != 3 or parts[0] != "access":
        return None
    action, requester_id = parts[1], parts[2]
    if action not in {"APPROVED", "REJECTED"} or not requester_id.isdigit():
        return None
    return action, requester_id


def build_application(
    token: str,
    store: LiveStore,
    admin_id: str,
    status_provider: Callable[[], str],
    firebase=None,
) -> Application:
    application = Application.builder().token(token).build()

    def _request_keyboard(user_id: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve", callback_data=f"access:APPROVED:{user_id}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"access:REJECTED:{user_id}"),
        ]])

    async def announce_access_request(
        context: ContextTypes.DEFAULT_TYPE,
        user,
        chat_id: str,
        *,
        repeat: bool = False,
        force: bool = False,
    ) -> bool:
        """Send the administrator an approve/reject prompt for a pending user."""
        if not force and not store.claim_access_request_notification(
            chat_id, REQUEST_NOTIFY_COOLDOWN_SECONDS
        ):
            return False
        username = getattr(user, "username", None)
        first_name = getattr(user, "first_name", None)
        full_name = getattr(user, "full_name", None) or first_name or "Unknown"
        if firebase:
            firebase.write("pending_access_requests", str(chat_id), {
                "user_id": str(chat_id),
                "username": username,
                "first_name": first_name,
                "status": "PENDING",
            })
        heading = (
            "🔔 Access request still waiting" if repeat
            else "🔔 New Telegram access request"
        )
        try:
            await context.bot.send_message(
                chat_id=admin_id,
                text=(
                    f"{heading}\n\n"
                    f"Name: {full_name}\n"
                    f"Username: @{username or 'none'}\n"
                    f"User ID: {chat_id}\n\n"
                    "Approve to let this person use the bot and receive alerts."
                ),
                reply_markup=_request_keyboard(str(chat_id)),
            )
            return True
        except Exception as error:
            logger.warning("Could not notify admin (%s).", type(error).__name__)
            return False

    async def register_and_announce(
        update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> tuple[str | None, bool]:
        """Register the sender and prompt the administrator when pending.

        Shared by /start and by any other first message, so a person who simply
        writes to the bot is registered rather than ignored.
        """
        chat, user = update.effective_chat, update.effective_user
        if not chat or not user:
            return None, False
        previous_status = store.user_status(str(chat.id))
        status = store.register_user(
            str(chat.id), user.username, user.first_name,
            approved=str(user.id) == admin_id,
        )
        if firebase:
            firebase.write("telegram_users", str(chat.id), {
                "chat_id": str(chat.id),
                "username": user.username,
                "first_name": user.first_name,
                "status": status,
            })
        notified = False
        if status == "PENDING":
            notified = await announce_access_request(
                context, user, str(chat.id),
                repeat=previous_status == "PENDING",
            )
        return status, notified

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message, chat, user = update.effective_message, update.effective_chat, update.effective_user
        if not message or not chat or not user:
            return
        if chat.type != "private":
            await message.reply_text("Please message this bot privately to request access.")
            return
        previous_status = store.user_status(str(chat.id))
        status, notified = await register_and_announce(update, context)
        if status == "APPROVED":
            await message.reply_text(
                APPROVED_WELCOME if previous_status != "APPROVED"
                else "Access approved. Use /market for the latest analysis."
            )
            return
        if previous_status == "PENDING":
            await message.reply_text(
                "⏳ Your access request is still PENDING.\n"
                + ("The administrator has been reminded." if notified
                   else "The administrator has already been notified.")
            )
            return
        await message.reply_text(
            "👋 Access request sent.\n\n"
            "The administrator has been asked to approve you. "
            "You will be messaged here as soon as a decision is made, and "
            "market alerts will start arriving automatically once approved."
        )

    async def first_contact(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle any private message that is not a known command.

        Without this, a person who writes 'hi' instead of /start is never
        registered and the administrator never learns they exist.
        """
        message, chat, user = update.effective_message, update.effective_chat, update.effective_user
        if not message or not chat or not user or chat.type != "private":
            return
        previous_status = store.user_status(str(chat.id))
        status, notified = await register_and_announce(update, context)
        if status == "APPROVED":
            if previous_status != "APPROVED":
                await message.reply_text(APPROVED_WELCOME)
            else:
                await message.reply_text(
                    "Commands: /market, /nifty, /banknifty, /signals, /opening, /status."
                )
            return
        if status == "REJECTED":
            await message.reply_text(
                "Your access request was rejected. Contact the administrator for assistance."
            )
            return
        if previous_status == "PENDING":
            await message.reply_text(
                "⏳ Your access request is still PENDING. "
                + ("The administrator has been reminded." if notified
                   else "The administrator has already been notified.")
            )
            return
        await message.reply_text(
            "👋 Access request sent.\n\n"
            "The administrator has been asked to approve you. "
            "You will be messaged here as soon as a decision is made."
        )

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

    async def opening(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message, chat = update.effective_message, update.effective_chat
        if not message or not chat:
            return
        if store.user_status(str(chat.id)) != "APPROVED":
            await message.reply_text("Access is not approved. Use /start to request access.")
            return
        openings = store.latest_opening_records(10)
        latencies = store.latest_latency_records(10)
        lines = ["⏱️ OPENING-SESSION DIAGNOSTIC"]
        if openings:
            for row in openings:
                lines.append(
                    f"{row['instrument']} | {row['session_date']} | "
                    f"{row['stage']} | {row['direction']} | "
                    f"gap {row['opening_gap_percent']:.2f}% | "
                    f"velocity {row['velocity_per_minute']:.3f}/min | "
                    f"volume x{row['volume_ratio']:.2f}" 
                    if row['opening_gap_percent'] is not None and row['velocity_per_minute'] is not None and row['volume_ratio'] is not None
                    else f"{row['instrument']} | {row['session_date']} | {row['stage']} | {row['direction']}"
                )
        else:
            lines.append("No opening-session records are available yet.")
        if latencies:
            lines.append("\nLatest measured latency:")
            for row in latencies:
                parts = [f"{row['instrument']}"]
                if row['data_latency_ms'] is not None:
                    parts.append(f"data {row['data_latency_ms']} ms")
                if row['analysis_latency_ms'] is not None:
                    parts.append(f"analysis {row['analysis_latency_ms']} ms")
                if row['telegram_latency_ms'] is not None:
                    parts.append(f"Telegram {row['telegram_latency_ms']} ms")
                if row['total_latency_ms'] is not None:
                    parts.append(f"total {row['total_latency_ms']} ms")
                lines.append(" | ".join(parts))
        else:
            lines.append("No measured latency records are available yet.")
        await message.reply_text("\n".join(lines))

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
        """List pending requests, each with its own approve/reject buttons."""
        message = update.effective_message
        if not message:
            return
        if not _is_admin(update, admin_id):
            await message.reply_text("Administrator only.")
            return
        rows = store.list_users("PENDING")
        if not rows:
            await message.reply_text("No pending access requests.")
            return
        await message.reply_text(f"{len(rows)} pending access request(s):")
        for row in rows:
            await message.reply_text(
                f"Name: {row['first_name'] or 'Unknown'}\n"
                f"Username: @{row['username'] or 'none'}\n"
                f"User ID: {row['chat_id']}",
                reply_markup=_request_keyboard(str(row["chat_id"])),
            )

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

    async def access_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query:
            return

        if not update.effective_user or str(update.effective_user.id) != admin_id:
            await query.answer("Administrator only.", show_alert=True)
            return

        parsed = parse_access_callback(query.data)
        if parsed is None:
            await query.answer("Invalid access request action.", show_alert=True)
            await query.edit_message_text("Invalid access request action.")
            return

        action, requester_id = parsed

        current_status = store.user_status(requester_id)
        if current_status not in {"PENDING", "APPROVED", "REJECTED"}:
            await query.edit_message_text("This Telegram user is not registered.")
            return
        if current_status != "PENDING":
            await query.edit_message_text(
                f"This request has already been resolved: {current_status}."
            )
            return

        changed = store.resolve_pending_access(requester_id, action)
        if not changed:
            resolved_status = store.user_status(requester_id)
            await query.edit_message_text(
                f"This request is no longer pending: {resolved_status or 'user not found'}.",
                reply_markup=None,
            )
            return

        result_text = "approved" if action == "APPROVED" else "rejected"
        if firebase:
            firebase.write("telegram_users", requester_id, {
                "chat_id": requester_id,
                "status": action,
            })
            firebase.write("access_requests", requester_id, {
                "user_id": requester_id,
                "status": action,
            })
        outcome_emoji = "✅" if action == "APPROVED" else "❌"
        await query.edit_message_text(
            f"{outcome_emoji} Access request resolved: {result_text}\nUser ID: {requester_id}",
            reply_markup=None,
        )
        try:
            await context.bot.send_message(
                chat_id=requester_id,
                text=(
                    APPROVED_WELCOME if action == "APPROVED"
                    else "❌ Your access request was rejected. "
                         "Contact the administrator for assistance."
                ),
            )
        except Exception as error:
            logger.warning("Could not notify access requester %s (%s).", requester_id, type(error).__name__)

    handlers = (
        ("start", start), ("market", market), ("opening", opening), ("nifty", nifty),
        ("banknifty", banknifty), ("signals", signals), ("status", status),
        ("admin", admin_help), ("pending", pending), ("users", users),
        ("approve", approve), ("reject", reject), ("revoke", revoke),
    )
    for command, handler in handlers:
        application.add_handler(CommandHandler(command, handler))
    application.add_handler(CallbackQueryHandler(access_callback, pattern=r"^access:"))
    # Registered last and in a later group so every command keeps priority: this
    # only sees private messages that no command handled.
    application.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, first_contact),
        group=1,
    )
    return application


async def deliver_pending_alerts(application: Application, store: LiveStore, firebase=None) -> None:
    """Retry pending per-user deliveries; Telegram sendMessage is at-least-once."""
    for alert in store.pending_alerts():
        recipients = [user["chat_id"] for user in store.list_users("APPROVED")]
        if recipients:
            store.prepare_alert_deliveries(alert["id"], recipients)
    for delivery in store.pending_deliveries():
        submission_ms = int(__import__("time").time() * 1000)
        try:
            await application.bot.send_message(
                chat_id=delivery["chat_id"], text=delivery["message"]
            )
            response_ms = int(__import__("time").time() * 1000)
            store.mark_delivery_sent(delivery["delivery_id"])
            alert_key = delivery.get("alert_key") or str(delivery["alert_id"])
            instrument = delivery.get("index_name") or "UNKNOWN"
            store.record_alert_history(
                alert_key, delivery["chat_id"], "sent", {"message": delivery["message"]}
            )
            signal_generation_ms = delivery.get("signal_generation_ms")
            telegram_latency_ms = response_ms - submission_ms
            total_latency_ms = (
                response_ms - int(signal_generation_ms)
                if signal_generation_ms is not None else None
            )
            store.record_latency({
                # The instrument and the signal key must identify the signal,
                # not the outbox row, or the /opening latency diagnostic cannot
                # be traced back to a market event.
                "instrument": instrument,
                "signal_key": f"{alert_key}:{delivery['chat_id']}",
                "telegram_submission_ms": submission_ms,
                "telegram_response_ms": response_ms,
                "telegram_latency_ms": telegram_latency_ms,
                "total_latency_ms": total_latency_ms,
            })
            if firebase:
                firebase.write("alert_history", f"{delivery['alert_id']}:{delivery['chat_id']}:sent", {
                    "alert_id": delivery["alert_id"],
                    "chat_id": delivery["chat_id"],
                    "status": "sent",
                })
        except Exception as error:
            store.mark_delivery_failed(delivery["delivery_id"], type(error).__name__)
            store.record_alert_history(
                delivery.get("alert_key") or str(delivery["alert_id"]),
                delivery["chat_id"], "failed", {"message": delivery["message"]}, type(error).__name__
            )
            if firebase:
                firebase.write("alert_history", f"{delivery['alert_id']}:{delivery['chat_id']}:failed", {
                    "alert_id": delivery["alert_id"],
                    "chat_id": delivery["chat_id"],
                    "status": "failed",
                    "error": type(error).__name__,
                })
            logger.warning("Telegram delivery failed (%s).", type(error).__name__)
