#!/usr/bin/env python3
"""Daily Telegram delivery engine for Zenith Grid Engine."""

from __future__ import annotations

import argparse
import html
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CLIENTS_DIR = PROJECT_ROOT / "data" / "clients"


def load_brand_config(client_id: str) -> dict:
    """Load client brand_config.json."""
    config_path = CLIENTS_DIR / client_id / "brand_config.json"
    if not config_path.exists():
        raise FileNotFoundError(f"No se encontró brand_config.json en {config_path}")
    return json.loads(config_path.read_text(encoding="utf-8"))


def resolve_target_date(date_arg: str | None, tz_name: str) -> date:
    """Parse --date or return today's date in the client's timezone."""
    if date_arg:
        return date.fromisoformat(date_arg)
    return datetime.now(ZoneInfo(tz_name)).date()


def load_monthly_grid(client_id: str, target_date: date) -> dict:
    """Load monthly_grid_<YYYY-MM>.json or fallback to monthly_grid.json."""
    month_str = target_date.strftime("%Y-%m")
    client_dir = CLIENTS_DIR / client_id
    candidates = [
        client_dir / f"monthly_grid_{month_str}.json",
        client_dir / "monthly_grid.json",
    ]
    for path in candidates:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError(
        f"No se encontró grilla mensual para {client_id} en {candidates[0]} ni en {candidates[1]}"
    )


def find_item_for_date(grid: dict, target_date: date) -> dict:
    """Find the grid item matching target_date."""
    target_iso = target_date.isoformat()
    for item in grid.get("items", []):
        if item.get("date") == target_iso:
            return item
    raise LookupError(f"No existe ninguna pieza programada para la fecha {target_iso}.")


def get_next_week_video_scripts(grid: dict, sunday_date: date) -> list[dict]:
    """Collect Reel / Trial Reel items for the following 7 days (Mon-Sun)."""
    start = sunday_date + timedelta(days=1)
    end = sunday_date + timedelta(days=7)
    videos: list[dict] = []
    for item in grid.get("items", []):
        item_date_str = item.get("date", "")
        try:
            item_date = date.fromisoformat(item_date_str)
        except ValueError:
            continue
        if start <= item_date <= end and item.get("format") in ("Reel", "Trial Reel"):
            videos.append(item)
    return videos


def format_copy_block(caption: str, hashtags: list[str]) -> str:
    """Format caption and hashtags into a one-tap copyable <pre> block for Telegram HTML."""
    tags_line = " ".join(hashtags)
    combined = f"{caption.strip()}\n\n{tags_line}".strip()
    return f"<pre>{html.escape(combined)}</pre>"


def format_telegram_message(
    item: dict,
    brand_config: dict,
    grid: dict,
    target_date: date,
) -> str:
    """Build the Telegram HTML message routed by content format."""
    ig_handle = html.escape(brand_config["identity"]["ig_handle"])
    day_name = html.escape(item.get("day_name", ""))
    date_iso = html.escape(item["date"])
    fmt = item.get("format", "")
    pillar = html.escape(item.get("pillar", ""))
    suggested_time = html.escape(item.get("suggested_time", ""))
    cta_keyword = html.escape(item.get("cta_keyword", "") or "N/A")
    topic = html.escape(item.get("topic", ""))
    hook_3s = html.escape(item.get("hook_3s", ""))

    # 1. Saturday Reset
    if fmt == "Reset":
        return (
            f"🧘 <b>{ig_handle} | {day_name} {date_iso}</b>\n\n"
            "Hoy es tu Reset de 24h en Stories. No publiques hoy para reiniciar el alcance de mañana."
        )

    lines: list[str] = []

    # 2. Carrusel 4:5
    if fmt == "Carrusel 4:5":
        lines.append(f"📲 <b>{ig_handle} | Entrega Diaria — {day_name} {date_iso}</b>")
        lines.append(
            f"🏛 <b>Pilar:</b> {pillar} | 🎨 <b>Formato:</b> Carrusel 4:5 | ⏰ <b>Hora:</b> {suggested_time}"
        )
        lines.append(f"🔑 <b>Palabra clave DM:</b> <code>{cta_keyword}</code>")
        lines.append("")
        lines.append(f"📌 <b>Tema:</b> {topic}")
        lines.append(f"⚡ <b>Gancho 3s:</b> {hook_3s}")
        lines.append("")
        lines.append("🖼 <b>Láminas del Carrusel:</b>")
        for slide in item.get("script_or_slides", []):
            lines.append(f"• {html.escape(slide)}")

    # 3. Reel / Trial Reel / Stories
    else:
        lines.append(f"🎬 <b>{ig_handle} | Ficha de Grabación — {day_name} {date_iso}</b>")
        lines.append(
            f"🏛 <b>Pilar:</b> {pillar} | 🎥 <b>Formato:</b> {html.escape(fmt)} | ⏰ <b>Hora:</b> {suggested_time}"
        )
        lines.append(f"🔑 <b>Palabra clave DM:</b> <code>{cta_keyword}</code>")
        lines.append("")
        lines.append(f"📌 <b>Tema:</b> {topic}")
        lines.append(f"⚡ <b>Gancho 3s:</b> {hook_3s}")
        lines.append("")
        lines.append("📝 <b>Guion / Estructura:</b>")
        for block in item.get("script_or_slides", []):
            lines.append(f"• {html.escape(block)}")

    # Copy + 5 hashtags block
    lines.append("")
    lines.append("📋 <b>Copy + 5 Hashtags (toca para copiar):</b>")
    lines.append(format_copy_block(item.get("caption", ""), item.get("hashtags", [])))

    # 4. Sunday batch operational_note + next week video script summary
    if item.get("operational_note"):
        lines.append("")
        lines.append(f"📦 <b>Nota operativa:</b> {html.escape(item['operational_note'])}")
        next_videos = get_next_week_video_scripts(grid, target_date)
        if next_videos:
            lines.append("🗓 <b>Resumen de guiones de video de la próxima semana (grabación en lote):</b>")
            for vid in next_videos:
                v_date = html.escape(vid.get("date", ""))
                v_day = html.escape(vid.get("day_name", ""))
                v_fmt = html.escape(vid.get("format", ""))
                v_topic = html.escape(vid.get("topic", ""))
                v_hook = html.escape(vid.get("hook_3s", ""))
                lines.append(f"  ▸ <b>{v_day} {v_date} ({v_fmt}):</b> {v_topic}")
                lines.append(f"    <i>Hook:</i> {v_hook}")

    return "\n".join(lines)


def build_inline_keyboard(client_id: str, date_iso: str) -> dict:
    """Build Telegram inline keyboard with Approve and Regenerate buttons."""
    return {
        "inline_keyboard": [
            [
                {
                    "text": "✅ Aprobar",
                    "callback_data": f"approve:{client_id}:{date_iso}",
                },
                {
                    "text": "🔄 Regenerar idea",
                    "callback_data": f"regen:{client_id}:{date_iso}",
                },
            ]
        ]
    }


def ensure_carousel_slides(client_id: str, date_iso: str) -> list[Path]:
    """Return rendered PNG slide paths, invoking render_carousel.mjs if not yet generated."""
    out_dir = PROJECT_ROOT / "output" / "carousels" / client_id / date_iso
    existing = sorted(out_dir.glob("slide_*.png"))
    if existing:
        return existing

    renderer = PROJECT_ROOT / "scripts" / "render_carousel.mjs"
    subprocess.run(
        ["node", str(renderer), "--client", client_id, "--date", date_iso, "--out-dir", str(out_dir)],
        cwd=str(PROJECT_ROOT),
        check=True,
    )
    rendered = sorted(out_dir.glob("slide_*.png"))
    if not rendered:
        raise RuntimeError(f"No se generaron láminas PNG en {out_dir}")
    return rendered


def format_carousel_followup_message(
    item: dict,
    brand_config: dict,
    grid: dict,
    target_date: date,
) -> str:
    """Format concise follow-up message with one-tap copyable caption + hashtags and Sunday batch note."""
    ig_handle = html.escape(brand_config["identity"]["ig_handle"])
    day_name = html.escape(item.get("day_name", ""))
    date_iso = html.escape(item["date"])
    pillar = html.escape(item.get("pillar", ""))
    suggested_time = html.escape(item.get("suggested_time", ""))
    cta_keyword = html.escape(item.get("cta_keyword", "") or "N/A")
    hook_3s = html.escape(item.get("hook_3s", ""))

    lines = [
        f"📲 <b>{ig_handle} | {day_name} {date_iso} — Carrusel 4:5</b>",
        f"🏛 <b>Pilar:</b> {pillar} | ⏰ <b>Hora:</b> {suggested_time} | 🔑 <b>DM:</b> <code>{cta_keyword}</code>",
        f"⚡ <b>Gancho 3s:</b> {hook_3s}",
        "",
        "📋 <b>Copy + 5 Hashtags (toca para copiar):</b>",
        format_copy_block(item.get("caption", ""), item.get("hashtags", [])),
    ]

    if item.get("operational_note"):
        lines.append("")
        lines.append(f"📦 <b>Nota operativa:</b> {html.escape(item['operational_note'])}")
        next_videos = get_next_week_video_scripts(grid, target_date)
        if next_videos:
            lines.append("🗓 <b>Resumen de guiones de video de la próxima semana (grabación en lote):</b>")
            for vid in next_videos:
                v_date = html.escape(vid.get("date", ""))
                v_day = html.escape(vid.get("day_name", ""))
                v_fmt = html.escape(vid.get("format", ""))
                v_topic = html.escape(vid.get("topic", ""))
                v_hook = html.escape(vid.get("hook_3s", ""))
                lines.append(f"  ▸ <b>{v_day} {v_date} ({v_fmt}):</b> {v_topic}")
                lines.append(f"    <i>Hook:</i> {v_hook}")

    return "\n".join(lines)


def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    reply_markup: dict,
) -> dict:
    """Send HTML message with inline keyboard via Telegram Bot API."""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": reply_markup,
        "disable_web_page_preview": True,
    }
    response = requests.post(url, json=payload, timeout=20)
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return data


def send_telegram_media_group(
    bot_token: str,
    chat_id: str,
    slide_paths: list[Path],
    caption: str,
) -> dict:
    """Send carousel PNG slides as a Telegram album via sendMediaGroup."""
    url = f"https://api.telegram.org/bot{bot_token}/sendMediaGroup"
    media: list[dict] = []
    files: dict[str, tuple[str, bytes, str]] = {}

    safe_caption = caption.strip()
    if len(safe_caption) > 1024:
        safe_caption = safe_caption[:1021] + "..."

    for idx, slide_path in enumerate(slide_paths[:10]):
        attach_key = f"slide_{idx:02d}"
        entry: dict = {
            "type": "photo",
            "media": f"attach://{attach_key}",
        }
        if idx == 0 and safe_caption:
            entry["caption"] = safe_caption
        media.append(entry)
        files[attach_key] = (slide_path.name, slide_path.read_bytes(), "image/png")

    response = requests.post(
        url,
        data={"chat_id": chat_id, "media": json.dumps(media)},
        files=files,
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram sendMediaGroup error: {data}")
    return data


def deliver_daily(
    client_id: str,
    date_arg: str | None = None,
    dry_run: bool = False,
) -> None:
    """Load config and grid, format the daily piece, and deliver via Telegram (or dry-run)."""
    load_dotenv(PROJECT_ROOT / ".env")
    brand_config = load_brand_config(client_id)
    tz_name = brand_config["identity"]["timezone"]
    chat_id = str(brand_config["identity"]["telegram_chat_id"])

    target_date = resolve_target_date(date_arg, tz_name)
    date_iso = target_date.isoformat()
    grid = load_monthly_grid(client_id, target_date)
    item = find_item_for_date(grid, target_date)
    keyboard = build_inline_keyboard(client_id, date_iso)

    is_carousel = item.get("format") == "Carrusel 4:5"

    if is_carousel:
        slide_paths = ensure_carousel_slides(client_id, date_iso)
        followup_msg = format_carousel_followup_message(item, brand_config, grid, target_date)
        tags_line = " ".join(item.get("hashtags", []))
        album_caption = f"{item.get('caption', '').strip()}\n\n{tags_line}".strip()

        if dry_run:
            print(f"=== DRY RUN TELEGRAM CAROUSEL ALBUM ({len(slide_paths)} PNGs, chat_id={chat_id}) ===")
            for p in slide_paths:
                print(f"  - {p}")
            print("\n=== ALBUM CAPTION ===")
            print(album_caption)
            print("\n=== FOLLOW-UP MESSAGE (parse_mode=HTML) ===")
            print(followup_msg)
            print("\n=== INLINE KEYBOARD ===")
            print(json.dumps(keyboard, ensure_ascii=False, indent=2))
            return

        bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        if not bot_token:
            raise EnvironmentError(
                "TELEGRAM_BOT_TOKEN no está configurada en el entorno o en .env."
            )

        album_res = send_telegram_media_group(bot_token, chat_id, slide_paths, album_caption)
        album_msg_ids = [m["message_id"] for m in album_res["result"]]

        followup_res = send_telegram_message(bot_token, chat_id, followup_msg, keyboard)
        followup_msg_id = followup_res["result"]["message_id"]
        print(
            f"Carrusel enviado a Telegram (chat_id={chat_id}, slides={len(slide_paths)}, "
            f"album_message_ids={album_msg_ids}, followup_message_id={followup_msg_id}) para {date_iso}."
        )
        return

    message = format_telegram_message(item, brand_config, grid, target_date)

    if dry_run:
        print(f"=== DRY RUN TELEGRAM DELIVERY (chat_id={chat_id}, parse_mode=HTML) ===")
        print(message)
        print("\n=== INLINE KEYBOARD ===")
        print(json.dumps(keyboard, ensure_ascii=False, indent=2))
        return

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        raise EnvironmentError(
            "TELEGRAM_BOT_TOKEN no está configurada en el entorno o en .env."
        )

    result = send_telegram_message(bot_token, chat_id, message, keyboard)
    msg_id = result["result"]["message_id"]
    print(f"Entrega enviada a Telegram (chat_id={chat_id}, message_id={msg_id}) para {date_iso}.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Entrega diaria por Telegram para Zenith Grid Engine."
    )
    parser.add_argument(
        "--client",
        default="peoplesinlimites",
        help="ID del cliente (default: peoplesinlimites)",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Fecha objetivo YYYY-MM-DD (default: fecha actual en la zona horaria del cliente)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Imprime el mensaje formateado en consola sin enviarlo a Telegram",
    )
    args = parser.parse_args()

    try:
        deliver_daily(
            client_id=args.client,
            date_arg=args.date,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
