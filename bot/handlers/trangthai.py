"""/trangthai — chỉ admin: trạng thái các task cuối ngày (lần chạy theo lịch gần nhất, lỗi, lần tới)."""

from __future__ import annotations

import asyncio
import html
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot.services import status as S
from core.config import get_settings

log = logging.getLogger(__name__)

LEGEND = "✅ xong · ⏳ đang chạy · 🕒 chờ · ⏸ chờ task trước · 🔁 lỗi, sẽ thử lại · ❌ bỏ cuộc"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    m, s = divmod(int(seconds), 60)
    return f" · {m // 60}h{m % 60:02d}" if m >= 60 else f" · {m}p{s:02d}"


def status_text(rows: list[S.TaskStatus]) -> str:
    lines = ["🛠 <b>Task cuối ngày</b>", ""]
    for r in rows:
        name = f"<code>{r.task.name}</code>"
        if r.status is None:
            lines.append(f"· {name} — chưa tới lần chạy đầu")
            continue
        when = f"{r.run_date:%d/%m}"
        if r.last is not None and r.last.finished_at is not None:
            when += f", xong lúc {r.last.finished_at:%d/%m %H:%M}{_duration(r.last.seconds)}"
        elif r.last is not None:
            when += f", bắt đầu {r.last.started_at:%H:%M}"
        lines.append(f"{r.icon} {name} — {when}")
        if r.status in (S.FAILED, S.GAVE_UP) and r.last and r.last.error:
            err = r.last.error.strip().splitlines()
            lines.append(f"    <i>{html.escape(err[0][:200])}</i> (lỗi {r.failures} lần)")
    nxt = min((r.next_at for r in rows if r.next_at), default=None)
    if nxt:
        lines += ["", f"Lần chạy tới: {nxt:%d/%m %H:%M}"]
    lines += ["", LEGEND, "Chi tiết: <code>python -m jobs.run list</code>, log ở <code>logs/jobs/</code>"]
    return "\n".join(lines)


async def trangthai(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    msg = update.effective_message
    if user is None or user.id not in get_settings().telegram_admin_ids:
        await msg.reply_text("Lệnh này chỉ dành cho quản trị viên.")
        return
    rows = await asyncio.to_thread(S.collect)  # đọc database — không chặn vòng lặp của bot
    await msg.reply_text(status_text(rows), parse_mode=ParseMode.HTML)
