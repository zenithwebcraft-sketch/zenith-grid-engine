#!/usr/bin/env python3
"""Multi-client daily dispatch runner for Zenith Grid Engine."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.daily_delivery import (  # noqa: E402
    deliver_daily,
    find_item_for_date,
    load_monthly_grid,
)

CLIENTS_DIR = PROJECT_ROOT / "data" / "clients"
DISPATCH_LOG_PATH = PROJECT_ROOT / "data" / "dispatch_log.json"
DEFAULT_MIN_LOCAL_HOUR = 8


def load_dispatch_log(log_path: Path = DISPATCH_LOG_PATH) -> dict:
    """Load idempotent dispatch log from JSON."""
    if not log_path.exists():
        return {"deliveries": []}
    return json.loads(log_path.read_text(encoding="utf-8"))


def save_dispatch_log(log_data: dict, log_path: Path = DISPATCH_LOG_PATH) -> None:
    """Persist dispatch log to JSON."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        json.dumps(log_data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def build_sent_set(log_data: dict) -> set[tuple[str, str, str]]:
    """Return set of (client_id, date, delivery_type) already dispatched."""
    return {
        (entry["client_id"], entry["date"], entry["delivery_type"])
        for entry in log_data.get("deliveries", [])
    }


def resolve_delivery_type(item: dict, brand_config: dict, day_name_en: str) -> str:
    """Determine canonical delivery_type for idempotency tracking."""
    cadence = brand_config.get("cadence_and_pillars", {})
    fmt = item.get("format", "Contenido")
    if day_name_en == cadence.get("batch_video_scripts_day", "Sunday") and item.get("operational_note"):
        return f"{fmt}+batch_scripts"
    if day_name_en == cadence.get("stories_reset_day", "Saturday") or fmt == "Reset":
        return "Reset"
    return fmt


def discover_clients(only_client: str | None = None) -> list[tuple[str, dict]]:
    """Discover all client directories containing a valid brand_config.json."""
    if not CLIENTS_DIR.exists():
        return []

    clients: list[tuple[str, dict]] = []
    for entry in sorted(CLIENTS_DIR.iterdir()):
        if not entry.is_dir():
            continue
        client_id = entry.name
        if only_client and client_id != only_client:
            continue
        cfg_path = entry / "brand_config.json"
        if not cfg_path.exists():
            continue
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            clients.append((client_id, cfg))
        except json.JSONDecodeError as exc:
            print(f"[WARN] {client_id}: brand_config.json inválido ({exc}), omitido.")
    return clients


def run_dispatch(
    dry_run: bool = False,
    date_override: str | None = None,
    only_client: str | None = None,
    min_hour: int = DEFAULT_MIN_LOCAL_HOUR,
) -> None:
    """Evaluate all configured clients and dispatch today's scheduled piece."""
    load_dotenv(PROJECT_ROOT / ".env")
    log_data = load_dispatch_log()
    sent_keys = build_sent_set(log_data)
    clients = discover_clients(only_client=only_client)

    if not clients:
        print("No se encontraron clientes con brand_config.json válido.")
        return

    print(f"Clientes detectados ({len(clients)}): {[c[0] for c in clients]}")
    log_modified = False

    for client_id, cfg in clients:
        if not cfg.get("active", True):
            print(f"[SKIP] {client_id}: cliente inactivo (active=false).")
            continue

        identity = cfg.get("identity", {})
        chat_id = str(identity.get("telegram_chat_id") or "").strip()
        if not chat_id:
            print(f"[SKIP] {client_id}: telegram_chat_id vacío, omitido.")
            continue

        tz_name = identity.get("timezone") or "UTC"
        now_local = datetime.now(ZoneInfo(tz_name))
        target_date = (
            datetime.strptime(date_override, "%Y-%m-%d").date()
            if date_override
            else now_local.date()
        )
        date_iso = target_date.isoformat()
        day_name_en = target_date.strftime("%A")

        if not dry_run and date_override is None and now_local.hour < min_hour:
            print(
                f"[WAIT] {client_id}: hora local {now_local.strftime('%H:%M')} ({tz_name}) "
                f"< {min_hour:02d}:00, esperando ventana de envío."
            )
            continue

        try:
            grid = load_monthly_grid(client_id, target_date)
            item = find_item_for_date(grid, target_date)
        except (FileNotFoundError, LookupError) as exc:
            print(f"[SKIP] {client_id} ({date_iso}, {tz_name}): {exc}")
            continue

        delivery_type = resolve_delivery_type(item, cfg, day_name_en)
        key = (client_id, date_iso, delivery_type)

        if key in sent_keys:
            print(
                f"[OK-SKIP] {client_id}: ya enviado hoy ({date_iso}, tipo='{delivery_type}')."
            )
            continue

        print(
            f"\n>>> [{'DRY-RUN' if dry_run else 'DISPATCH'}] {client_id} "
            f"| fecha={date_iso} ({day_name_en}) | tz={tz_name} "
            f"| tipo={delivery_type} | pilar={item.get('pillar')} | topic={item.get('topic')}"
        )

        deliver_daily(client_id=client_id, date_arg=date_iso, dry_run=dry_run)

        if not dry_run:
            log_data.setdefault("deliveries", []).append(
                {
                    "client_id": client_id,
                    "date": date_iso,
                    "delivery_type": delivery_type,
                    "sent_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                }
            )
            sent_keys.add(key)
            log_modified = True

    if log_modified and not dry_run:
        save_dispatch_log(log_data)
        print(f"\nRegistro actualizado en: {DISPATCH_LOG_PATH}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Despachador automático multi-cliente para Zenith Grid Engine."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simula el despacho diario sin enviar mensajes ni actualizar dispatch_log.json",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Fecha objetivo YYYY-MM-DD (opcional; por defecto usa la fecha local de cada cliente)",
    )
    parser.add_argument(
        "--client",
        default=None,
        help="Filtrar por un client_id específico (opcional)",
    )
    parser.add_argument(
        "--min-hour",
        type=int,
        default=DEFAULT_MIN_LOCAL_HOUR,
        help=f"Hora local mínima (0-23) para enviar en cron (default: {DEFAULT_MIN_LOCAL_HOUR})",
    )
    args = parser.parse_args()

    try:
        run_dispatch(
            dry_run=args.dry_run,
            date_override=args.date,
            only_client=args.client,
            min_hour=args.min_hour,
        )
    except Exception as exc:
        print(f"Error en dispatch: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
