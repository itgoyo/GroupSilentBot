"""
GroupSilentBot — Telegram group mute scheduler
Timezone: CST (UTC+8)
"""

import json
import logging
import os
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

from telegram import Update, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

TZ = ZoneInfo("Asia/Shanghai")
CONFIG_FILE = "config.json"

# Config schema per chat:
# {
#   "<chat_id>": {
#     "periods": [{"start": "23:00", "end": "08:00"}, ...],
#     "is_muting": false,
#     "known_members": [user_id, ...],
#     "temp_unmuted": [user_id, ...]
#   }
# }

# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def load_config() -> dict:
    if Path(CONFIG_FILE).exists():
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_config(config: dict) -> None:
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)


def get_chat_conf(config: dict, chat_id: str) -> dict:
    if chat_id not in config:
        config[chat_id] = {
            "periods": [],
            "is_muting": False,
            "known_members": [],
            "temp_unmuted": [],
        }
    return config[chat_id]


# ---------------------------------------------------------------------------
# Mute logic helpers
# ---------------------------------------------------------------------------

def is_in_period(period: dict) -> bool:
    """Check if current CST time falls within a single period."""
    now = datetime.now(TZ).time().replace(second=0, microsecond=0)
    sh, sm = map(int, period["start"].split(":"))
    eh, em = map(int, period["end"].split(":"))
    start_t = time(sh, sm)
    end_t = time(eh, em)
    if start_t <= end_t:
        return start_t <= now <= end_t
    # Cross-midnight
    return now >= start_t or now <= end_t


def is_mute_time(periods: list) -> bool:
    return any(is_in_period(p) for p in periods)


async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    try:
        member = await context.bot.get_chat_member(
            update.effective_chat.id, update.effective_user.id
        )
        return member.status in ("administrator", "creator")
    except Exception:
        return False


async def get_admin_ids(bot, chat_id: int) -> set:
    try:
        admins = await bot.get_chat_administrators(chat_id)
        ids = {a.user.id for a in admins}
        ids.add(bot.id)
        return ids
    except Exception:
        return {bot.id}


# 全群禁言：修改群组默认权限，新老成员均受约束
async def mute_group(bot, chat_id: int) -> None:
    try:
        await bot.set_chat_permissions(
            chat_id,
            ChatPermissions(
                can_send_messages=False,
                can_send_other_messages=False,
                can_add_web_page_previews=False,
                can_send_polls=False,
                can_change_info=False,
                can_invite_users=False,
                can_pin_messages=False,
            ),
        )
    except Exception as e:
        logger.warning("mute_group %s failed: %s", chat_id, e)


# 全群解禁：恢复群组默认权限
async def unmute_group(bot, chat_id: int) -> None:
    try:
        await bot.set_chat_permissions(
            chat_id,
            ChatPermissions(
                can_send_messages=True,
                can_send_other_messages=True,
                can_add_web_page_previews=True,
                can_send_polls=True,
                can_change_info=False,
                can_invite_users=True,
                can_pin_messages=False,
            ),
        )
    except Exception as e:
        logger.warning("unmute_group %s failed: %s", chat_id, e)


# 单个成员临时解禁（/unmute 命令专用）
async def unmute_user(bot, chat_id: int, user_id: int) -> None:
    try:
        await bot.restrict_chat_member(
            chat_id,
            user_id,
            ChatPermissions(
                can_send_messages=True,
                can_send_other_messages=True,
                can_add_web_page_previews=True,
                can_send_polls=True,
                can_change_info=False,
                can_invite_users=True,
                can_pin_messages=False,
            ),
        )
    except Exception as e:
        logger.warning("unmute_user %s in %s failed: %s", user_id, chat_id, e)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "👋 你好！我是 <b>GroupSilentBot</b>，群组定时禁言机器人。\n\n"
        "📌 <b>功能介绍</b>\n"
        "• 设置每日禁言时间段，到时自动禁言所有普通成员\n"
        "• 支持多个时间段（如夜间 + 午休）\n"
        "• 支持跨天时间段（如 23:00 ~ 08:00）\n"
        "• 管理员全程豁免，不受禁言影响\n"
        "• 禁言期间新加入成员自动被禁言\n"
        "• 支持临时解禁指定成员\n\n"
        "📋 <b>命令列表</b>\n"
        "/addperiod <code>HH:MM-HH:MM</code> — 添加禁言时间段\n"
        "/removeperiod <code>&lt;编号&gt;</code> — 删除指定时间段\n"
        "/listperiods — 查看所有时间段\n"
        "/unmute — 引用消息临时解禁某成员\n"
        "/status — 查看当前群组状态\n\n"
        "⚙️ <b>使用前准备</b>\n"
        "1. 将我添加到群组\n"
        "2. 将我设为管理员（需要「限制成员」和「删除消息」权限）\n"
        "3. 发送 /addperiod 00:00-03:30 开始使用\n\n"
        "⏰ 所有时间均为北京时间（UTC+8）",
        parse_mode="HTML",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "📖 <b>命令使用说明</b>\n\n"
        "<b>/addperiod HH:MM-HH:MM</b>\n"
        "添加一个每日禁言时间段。\n"
        "示例：<code>/addperiod 23:00-08:00</code>（夜间禁言）\n"
        "示例：<code>/addperiod 12:00-13:30</code>（午休禁言）\n\n"
        "<b>/removeperiod &lt;编号&gt;</b>\n"
        "删除指定编号的时间段（编号见 /listperiods）。\n"
        "示例：<code>/removeperiod 1</code>\n\n"
        "<b>/listperiods</b>\n"
        "查看本群所有已配置的禁言时间段及当前状态。\n\n"
        "<b>/unmute</b>\n"
        "临时解禁某成员：先引用（Reply）该成员的消息，再发送此命令。\n"
        "禁言时间段结束后豁免自动失效。\n\n"
        "<b>/status</b>\n"
        "查看当前群组的禁言状态、时间段数量、成员统计。\n\n"
        "⚠️ 除 /listperiods 和 /status 外，其余命令仅管理员可用。",
        parse_mode="HTML",
    )


async def cmd_addperiod(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /addperiod HH:MM-HH:MM
    Add a daily mute period. Cross-midnight is supported (e.g. 23:00-08:00).
    """
    if not await is_admin(update, context):
        await update.message.reply_text("❌ 只有群管理员才能使用此命令。")
        return

    if not context.args or len(context.args) != 1 or "-" not in context.args[0]:
        await update.message.reply_text(
            "用法：/addperiod HH:MM-HH:MM\n示例：/addperiod 23:00-08:00"
        )
        return

    raw = context.args[0]
    parts = raw.split("-")
    if len(parts) != 2:
        await update.message.reply_text("❌ 格式错误，示例：/addperiod 23:00-08:00")
        return

    start_str, end_str = parts[0].strip(), parts[1].strip()
    try:
        datetime.strptime(start_str, "%H:%M")
        datetime.strptime(end_str, "%H:%M")
    except ValueError:
        await update.message.reply_text("❌ 时间格式错误，请使用 HH:MM 格式，例如 23:00")
        return

    if start_str == end_str:
        await update.message.reply_text("❌ 开始时间和结束时间不能相同。")
        return

    chat_id = str(update.effective_chat.id)
    config = load_config()
    conf = get_chat_conf(config, chat_id)

    for p in conf["periods"]:
        if p["start"] == start_str and p["end"] == end_str:
            await update.message.reply_text("⚠️ 该时间段已存在。")
            return

    conf["periods"].append({"start": start_str, "end": end_str})
    save_config(config)

    await update.message.reply_text(
        f"✅ 已添加禁言时间段：{start_str} ~ {end_str}（北京时间）\n"
        f"当前共设置了 {len(conf['periods'])} 个时间段\n\n"
        f"使用 /listperiods 查看所有时间段。"
    )


async def cmd_removeperiod(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /removeperiod <index>
    Remove a mute period by its index (shown in /listperiods).
    """
    if not await is_admin(update, context):
        await update.message.reply_text("❌ 只有群管理员才能使用此命令。")
        return

    if not context.args or len(context.args) != 1:
        await update.message.reply_text(
            "用法：/removeperiod <编号>\n使用 /listperiods 查看编号。"
        )
        return

    try:
        idx = int(context.args[0]) - 1
    except ValueError:
        await update.message.reply_text("❌ 请输入有效的数字编号。")
        return

    chat_id = str(update.effective_chat.id)
    config = load_config()
    conf = get_chat_conf(config, chat_id)

    if not conf["periods"]:
        await update.message.reply_text("当前没有设置任何禁言时间段。")
        return

    if idx < 0 or idx >= len(conf["periods"]):
        await update.message.reply_text(
            f"❌ 编号无效，有效范围：1 ~ {len(conf['periods'])}"
        )
        return

    removed = conf["periods"].pop(idx)
    save_config(config)
    await update.message.reply_text(
        f"✅ 已删除第 {idx + 1} 个时间段：{removed['start']} ~ {removed['end']}"
    )


async def cmd_listperiods(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /listperiods
    List all configured mute periods for this group.
    """
    chat_id = str(update.effective_chat.id)
    config = load_config()
    conf = get_chat_conf(config, chat_id)

    if not conf["periods"]:
        await update.message.reply_text("当前没有设置任何禁言时间段。")
        return

    now_muting = is_mute_time(conf["periods"])
    lines = ["📋 禁言时间段（北京时间 UTC+8）\n"]
    for i, p in enumerate(conf["periods"], 1):
        lines.append(f"  {i}. {p['start']} ~ {p['end']}")

    lines.append(
        f"\n当前状态：{'🔇 禁言中' if now_muting else '🔊 正常发言'}"
    )
    await update.message.reply_text("\n".join(lines))


async def cmd_unmute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /unmute  (reply to a user's message)
    Temporarily unmute a specific member during a mute period.
    The exemption is cleared when the mute period ends.
    """
    if not await is_admin(update, context):
        await update.message.reply_text("❌ 只有群管理员才能使用此命令。")
        return

    if not update.message.reply_to_message:
        await update.message.reply_text(
            "用法：引用目标用户的消息，然后发送 /unmute"
        )
        return

    target = update.message.reply_to_message.from_user
    chat_id = str(update.effective_chat.id)

    config = load_config()
    conf = get_chat_conf(config, chat_id)

    if target.id not in conf.setdefault("temp_unmuted", []):
        conf["temp_unmuted"].append(target.id)
        save_config(config)

    await unmute_user(context.bot, int(chat_id), target.id)
    await update.message.reply_text(
        f"✅ {target.mention_html()} 已被临时解除禁言。\n"
        f"禁言时间段结束后，该豁免将自动失效。",
        parse_mode="HTML",
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /status
    Show current mute status, periods, and tracked member count.
    """
    chat_id = str(update.effective_chat.id)
    config = load_config()
    conf = get_chat_conf(config, chat_id)

    now_str = datetime.now(TZ).strftime("%H:%M:%S")
    muting = conf.get("is_muting", False) and is_mute_time(conf["periods"])

    lines = [
        "📊 群组状态",
        "",
        f"当前时间：{now_str}（北京时间）",
        f"禁言状态：{'🔇 禁言中' if muting else '🔊 正常发言'}",
        f"时间段数量：{len(conf['periods'])} 个",
        f"已记录成员：{len(conf.get('known_members', []))} 人",
        f"临时解禁：{len(conf.get('temp_unmuted', []))} 人",
    ]
    await update.message.reply_text("\n".join(lines))


# ---------------------------------------------------------------------------
# Background job: check schedule every minute
# ---------------------------------------------------------------------------

async def job_check_schedule(context: ContextTypes.DEFAULT_TYPE) -> None:
    config = load_config()
    changed = False

    for chat_id_str, conf in config.items():
        if not conf.get("periods"):
            continue

        chat_id = int(chat_id_str)
        should_mute = is_mute_time(conf["periods"])
        was_muting = conf.get("is_muting", False)

        if should_mute and not was_muting:
            # ---------- Transition: Active → Muting ----------
            conf["is_muting"] = True
            conf["temp_unmuted"] = []
            changed = True

            # 修改群组默认权限为全员禁言（新老成员均受约束）
            await mute_group(context.bot, chat_id)

            # 找出当前命中的时间段
            active_period = next((p for p in conf["periods"] if is_in_period(p)), None)
            period_str = f"{active_period['start']} ~ {active_period['end']}" if active_period else "未知"

            # 列出所有时间段
            all_periods_str = "\n".join(
                f"  {i}. {p['start']} ~ {p['end']}"
                for i, p in enumerate(conf["periods"], 1)
            )

            try:
                ad_keyboard = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔍打开SOSO",  url="https://t.me/soso?start=a_7202424896")],
                    [InlineKeyboardButton("🔍打开XBSO",  url="https://t.me/xbso?start=a_7202424896")],
                    [InlineKeyboardButton("🔍打开SMSS",  url="https://t.me/smss?start=spread_7202424896")],
                    [InlineKeyboardButton("🔍打开超级索引", url="https://t.me/CJSY?start=7202424896")],
                    [InlineKeyboardButton("🔍打开JISO",  url="https://t.me/jiso?start=a_6294881820")],
                    [InlineKeyboardButton("🔍打开KUAI",  url="https://t.me/kuai?start=a_3B44YPB")],
                ])
                await context.bot.send_message(
                    chat_id,
                    f"🔇 禁言时间段已开始\n"
                    f"━━━━━━━━━━━━━━\n"
                    f"⏰ 当前时段：{period_str}（北京时间）\n"
                    f"🔒 全体成员（含新加入者）均已禁言\n"
                    f"👑 管理员不受影响，仍可正常发言\n\n"
                    f"📋 本群全部禁言时段：\n{all_periods_str}\n\n"
                    f"⏬在此期间可以先自行使用以下机器人私聊⏬",
                    reply_markup=ad_keyboard,
                )
            except Exception as e:
                logger.warning("send_message failed for %s: %s", chat_id_str, e)

        elif not should_mute and was_muting:
            # ---------- Transition: Muting → Active ----------
            conf["is_muting"] = False
            conf["temp_unmuted"] = []
            changed = True

            # 恢复群组默认权限，全员解禁
            await unmute_group(context.bot, chat_id)

            all_periods_str = "\n".join(
                f"  {i}. {p['start']} ~ {p['end']}"
                for i, p in enumerate(conf["periods"], 1)
            )

            try:
                await context.bot.send_message(
                    chat_id,
                    f"🔊 禁言时间段已结束，所有成员恢复正常发言\n"
                    f"━━━━━━━━━━━━━━\n"
                    f"📋 本群全部禁言时段：\n{all_periods_str}",
                )
            except Exception as e:
                logger.warning("send_message failed for %s: %s", chat_id_str, e)

    if changed:
        save_config(config)


# ---------------------------------------------------------------------------
# Message handler: track members + delete messages during mute
# ---------------------------------------------------------------------------

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    user = update.effective_user
    chat_id_str = str(update.effective_chat.id)

    config = load_config()
    conf = get_chat_conf(config, chat_id_str)

    # Track member
    known = conf.setdefault("known_members", [])
    if user.id not in known:
        known.append(user.id)
        save_config(config)

    # 禁言期间兜底：删除漏网消息（全群权限应已阻止，此处作双重保险）
    if conf.get("is_muting") and is_mute_time(conf["periods"]):
        admin_ids = await get_admin_ids(context.bot, update.effective_chat.id)
        temp_unmuted = conf.get("temp_unmuted", [])

        if user.id not in admin_ids and user.id not in temp_unmuted:
            try:
                await update.message.delete()
            except Exception as e:
                logger.warning("delete message failed: %s", e)


# ---------------------------------------------------------------------------
# New member handler
# ---------------------------------------------------------------------------

async def handle_new_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.new_chat_members:
        return

    chat_id_str = str(update.effective_chat.id)
    config = load_config()
    conf = get_chat_conf(config, chat_id_str)

    # 仅追踪成员，无需单独禁言：
    # 群组默认权限已通过 set_chat_permissions 设为禁言，新成员加入即受约束
    known = conf.setdefault("known_members", [])
    for member in update.message.new_chat_members:
        if member.is_bot:
            continue
        if member.id not in known:
            known.append(member.id)

    save_config(config)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def post_init(app) -> None:
    from telegram import BotCommand
    commands = [
        BotCommand("start",        "机器人介绍与使用说明"),
        BotCommand("help",         "查看详细命令帮助"),
        BotCommand("addperiod",    "添加禁言时间段"),
        BotCommand("removeperiod", "删除禁言时间段"),
        BotCommand("listperiods",  "查看所有禁言时间段"),
        BotCommand("unmute",       "临时解禁某位成员"),
        BotCommand("status",       "查看当前群组状态"),
    ]
    await app.bot.set_my_commands(commands)

    # 启动时自检：若当前在禁言时段，立即应用全群权限（防止重启后出现空窗期）
    config = load_config()
    for chat_id_str, conf in config.items():
        if not conf.get("periods"):
            continue
        chat_id = int(chat_id_str)
        if is_mute_time(conf["periods"]):
            if not conf.get("is_muting"):
                conf["is_muting"] = True
                save_config(config)
            await mute_group(app.bot, chat_id)
            logger.info("Startup: applied mute_group for chat %s", chat_id_str)
        else:
            if conf.get("is_muting"):
                conf["is_muting"] = False
                save_config(config)
            await unmute_group(app.bot, chat_id)
            logger.info("Startup: applied unmute_group for chat %s", chat_id_str)


def main() -> None:
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("ERROR: BOT_TOKEN environment variable is not set.")

    app = Application.builder().token(token).post_init(post_init).build()

    # Commands
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("addperiod", cmd_addperiod))
    app.add_handler(CommandHandler("removeperiod", cmd_removeperiod))
    app.add_handler(CommandHandler("listperiods", cmd_listperiods))
    app.add_handler(CommandHandler("unmute", cmd_unmute))
    app.add_handler(CommandHandler("status", cmd_status))

    # Events
    app.add_handler(
        MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, handle_new_member)
    )
    app.add_handler(
        MessageHandler(
            filters.ALL & ~filters.COMMAND & ~filters.StatusUpdate.ALL,
            handle_message,
        )
    )

    # Schedule check every 30 seconds for tighter accuracy
    app.job_queue.run_repeating(job_check_schedule, interval=30, first=5)

    logger.info("GroupSilentBot is running.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
