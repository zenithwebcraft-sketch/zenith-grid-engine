#!/usr/bin/env python3
"""Generate a monthly Instagram content grid using DuckDB knowledge chunks and Google Gemini."""

from __future__ import annotations

import argparse
import calendar
import json
import os
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

import duckdb
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "knowledge_base.duckdb"
CLIENTS_DIR = PROJECT_ROOT / "data" / "clients"

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

SPANISH_MONTHS = {
    1: "Enero",
    2: "Febrero",
    3: "Marzo",
    4: "Abril",
    5: "Mayo",
    6: "Junio",
    7: "Julio",
    8: "Agosto",
    9: "Septiembre",
    10: "Octubre",
    11: "Noviembre",
    12: "Diciembre",
}

SPANISH_DAYS = {
    0: "Lunes",
    1: "Martes",
    2: "Miércoles",
    3: "Jueves",
    4: "Viernes",
    5: "Sábado",
    6: "Domingo",
}

FEED_SCHEDULE = {
    1: "18:30",  # Martes
    2: "12:00",  # Miércoles
    3: "08:00",  # Jueves
    6: "20:00",  # Domingo
}

NON_FEED_SCHEDULE = {
    0: "12:30",  # Lunes (Trial Reel + Stories)
    4: "11:00",  # Viernes (Trial Reel + Stories)
    5: "09:00",  # Sábado (Reset de Stories 24h)
}


@dataclass
class KnowledgeChunk:
    chunk_id: str
    topic_tag: str
    section_title: str
    content: str
    times_used: int


@dataclass
class DaySlot:
    day_date: date
    day_name: str
    suggested_time: str
    pillar: str
    format: Literal["Reel", "Carrusel 4:5", "Stories", "Trial Reel", "Reset"]
    is_sunday_batch: bool = False
    chunk: KnowledgeChunk | None = None


class GeneratedPiece(BaseModel):
    date: str = Field(description="Fecha en formato YYYY-MM-DD")
    topic: str = Field(description="Título editorial conciso de la pieza")
    hook_3s: str = Field(description="Gancho de los primeros 3 segundos para detener el scroll")
    cta_keyword: str = Field(
        description="Palabra clave de Comment-to-DM (ej. CLARIDAD, BARRAS, SESION) o cadena vacía en Reset"
    )
    script_or_slides: list[str] = Field(
        min_length=3,
        max_length=12,
        description="Lista de 8 a 10 láminas para Carrusel 4:5, o guion de 30-60s dividido por tiempos para Reel/Trial Reel",
    )
    caption: str = Field(description="Copy completo listo para publicar en Instagram")
    hashtags: list[str] = Field(
        min_length=5,
        max_length=5,
        description="Exactamente 5 hashtags SEO relevantes",
    )

    @field_validator("hashtags")
    @classmethod
    def validate_hashtags(cls, value: list[str]) -> list[str]:
        normalized = []
        for tag in value:
            clean = tag.strip()
            if not clean.startswith("#"):
                clean = f"#{clean}"
            normalized.append(clean)
        if len(normalized) != 5:
            raise ValueError("Se requieren exactamente 5 hashtags.")
        return normalized


class WeeklyGridResponse(BaseModel):
    items: list[GeneratedPiece]


def load_brand_config(client_id: str, fallback_path: str | None = None) -> dict:
    """Load client brand_config.json from the standard path or an optional fallback."""
    primary = CLIENTS_DIR / client_id / "brand_config.json"
    if primary.exists():
        return json.loads(primary.read_text(encoding="utf-8"))
    if fallback_path:
        alt = Path(fallback_path)
        if alt.exists():
            return json.loads(alt.read_text(encoding="utf-8"))
    raise FileNotFoundError(
        f"No se encontró brand_config.json en {primary}"
        + (f" ni en {fallback_path}" if fallback_path else "")
    )


def fetch_balanced_chunks(
    conn: duckdb.DuckDBPyConnection, client_id: str, needed: int
) -> list[KnowledgeChunk]:
    """Fetch fresh chunks ordered by least-used, interleaved evenly across topic_tags."""
    rows = conn.execute(
        """
        SELECT chunk_id, topic_tag, section_title, content, times_used
        FROM knowledge_chunks
        WHERE client_id = ?
        ORDER BY times_used ASC, last_used_at ASC NULLS FIRST, chunk_id ASC
        """,
        [client_id],
    ).fetchall()

    if not rows:
        raise RuntimeError(
            f"No hay cápsulas en knowledge_chunks para el cliente '{client_id}'. "
            "Ejecuta primero scripts/ingest_knowledge.py."
        )

    by_topic: dict[str, list[KnowledgeChunk]] = {}
    for chunk_id, topic_tag, section_title, content, times_used in rows:
        by_topic.setdefault(topic_tag, []).append(
            KnowledgeChunk(
                chunk_id=chunk_id,
                topic_tag=topic_tag,
                section_title=section_title,
                content=content,
                times_used=times_used,
            )
        )

    topics = sorted(by_topic.keys())
    balanced: list[KnowledgeChunk] = []
    idx = 0
    while len(balanced) < needed:
        added_any = False
        for topic in topics:
            bucket = by_topic[topic]
            if idx < len(bucket):
                balanced.append(bucket[idx])
                added_any = True
                if len(balanced) >= needed:
                    break
        if not added_any:
            break
        idx += 1

    return balanced


def plan_month_slots(year: int, month: int, brand_config: dict) -> list[DaySlot]:
    """Build daily slots for the entire month adhering to the 2026 cadence and pillar mix."""
    num_days = calendar.monthrange(year, month)[1]
    all_dates = [date(year, month, day) for day in range(1, num_days + 1)]

    # Target counts per pillar (~40% Educación, ~25% Atracción, ~20% Conexión, ~15% Oferta)
    target_oferta = max(1, round(num_days * 0.15))
    target_conexion = max(1, round(num_days * 0.20))
    target_atraccion = max(1, round(num_days * 0.25))

    saturdays = [d for d in all_dates if d.weekday() == 5]
    mon_fri = [d for d in all_dates if d.weekday() in (0, 4)]
    feed_days = [d for d in all_dates if d.weekday() in FEED_SCHEDULE]

    slot_map: dict[date, DaySlot] = {}

    # 1. Saturdays -> Reset de Stories (Conexión)
    for d in saturdays:
        slot_map[d] = DaySlot(
            day_date=d,
            day_name=SPANISH_DAYS[d.weekday()],
            suggested_time=NON_FEED_SCHEDULE[d.weekday()],
            pillar="Conexión",
            format="Reset",
        )

    # 2. Mondays & Fridays -> Trial Reel + Stories (Atracción, or Conexión if needed to hit ~20%)
    extra_conexion_needed = max(0, target_conexion - len(saturdays))
    for i, d in enumerate(mon_fri):
        if len(mon_fri) - i <= extra_conexion_needed:
            pillar = "Conexión"
            fmt: Literal["Reel", "Carrusel 4:5", "Stories", "Trial Reel", "Reset"] = "Stories"
            extra_conexion_needed -= 1
        else:
            pillar = "Atracción"
            fmt = "Trial Reel"
        slot_map[d] = DaySlot(
            day_date=d,
            day_name=SPANISH_DAYS[d.weekday()],
            suggested_time=NON_FEED_SCHEDULE[d.weekday()],
            pillar=pillar,
            format=fmt,
        )

    # 3. Feed days (Tue, Wed, Thu, Sun) -> Distribute Oferta (~15%), any remaining Atracción/Conexión, and Educación (~40%)
    sundays = [d for d in feed_days if d.weekday() == 6]
    non_sunday_feed = [d for d in feed_days if d.weekday() != 6]

    # Place Oferta evenly across Sundays first, then Thursdays/Tuesdays if more needed
    oferta_candidates = sundays + list(reversed(non_sunday_feed))
    oferta_dates = set(oferta_candidates[:target_oferta])

    current_atraccion = sum(1 for s in slot_map.values() if s.pillar == "Atracción")
    needed_atraccion_feed = max(0, target_atraccion - current_atraccion)
    atraccion_feed_dates: set[date] = set()
    for d in non_sunday_feed:
        if d not in oferta_dates and len(atraccion_feed_dates) < needed_atraccion_feed:
            atraccion_feed_dates.add(d)

    for d in feed_days:
        is_sunday = d.weekday() == 6
        if d in oferta_dates:
            pillar = "Oferta"
            fmt = "Carrusel 4:5"
        elif d in atraccion_feed_dates:
            pillar = "Atracción"
            fmt = "Reel"
        elif extra_conexion_needed > 0:
            pillar = "Conexión"
            fmt = "Carrusel 4:5"
            extra_conexion_needed -= 1
        else:
            pillar = "Educación"
            fmt = "Carrusel 4:5"

        slot_map[d] = DaySlot(
            day_date=d,
            day_name=SPANISH_DAYS[d.weekday()],
            suggested_time=FEED_SCHEDULE[d.weekday()],
            pillar=pillar,
            format=fmt,
            is_sunday_batch=is_sunday,
        )

    return [slot_map[d] for d in all_dates]


def assign_knowledge_chunks(slots: list[DaySlot], chunks: list[KnowledgeChunk]) -> None:
    """Assign real DuckDB chunks to Educación and Oferta slots."""
    chunk_idx = 0
    for slot in slots:
        if slot.pillar in ("Educación", "Oferta") and chunk_idx < len(chunks):
            slot.chunk = chunks[chunk_idx]
            chunk_idx += 1


def build_reset_item(client_id: str, slot: DaySlot) -> dict:
    """Create the deterministic Saturday algorithmic Reset item."""
    date_str = slot.day_date.isoformat()
    prefix = client_id[:3] if client_id != "peoplesinlimites" else "psl"
    return {
        "id": f"{prefix}-{date_str}",
        "date": date_str,
        "day_name": slot.day_name,
        "suggested_time": slot.suggested_time,
        "pillar": "Conexión",
        "format": "Reset",
        "topic": "Reset de Stories (24h sin publicar)",
        "hook_3s": "Pausa consciente de 24 horas en Stories para recuperación algorítmica.",
        "cta_keyword": "",
        "status": "Pendiente",
        "script_or_slides": [
            "Regla del día: 0 Stories publicadas durante 24 horas completas.",
            "Objetivo algorítmico: Permitir que expiren las historias previas y reiniciar la retención del domingo.",
            "Preparación interna: Revisar mensajes privados pendientes de la semana.",
        ],
        "caption": "Reset semanal de Stories (24h sin publicar) para cuidar la salud del alcance y volver con fuerza mañana.",
        "hashtags": [
            "#resetcreativo",
            "#pausaconsciente",
            "#equilibriomental",
            "#autodescubrimiento",
            f"#{client_id}",
        ],
    }


def generate_batch_with_gemini(
    client: genai.Client,
    brand_config: dict,
    batch_slots: list[DaySlot],
) -> dict[str, GeneratedPiece]:
    """Call Gemini with structured Pydantic output for a weekly batch of slots."""
    ctx = brand_config["brand_context"]
    identity = brand_config["identity"]

    system_instruction = f"""Eres el estratega editorial senior de {identity['display_name']} ({identity['ig_handle']}).
Tu tarea es redactar piezas de contenido para Instagram de altísima calidad en español neutro/latinoamericano.

CONTEXTO DE MARCA:
- Promesa: {ctx['bio_promise']}
- Tono de voz OBLIGATORIO: {', '.join(ctx['tone_of_voice'])}
- Oferta principal: {ctx['main_offer']}
- Palabras clave Comment-to-DM permitidas: {', '.join(ctx['dm_keywords'])}
- Objeciones principales a resolver: {' | '.join(ctx['main_objections'])}
- REGLAS PROHIBIDAS (NUNCA incluir): {', '.join(ctx['forbidden_claims'])}

INSTRUCCIONES DE FORMATO POR PIEZA:
1. Para "Carrusel 4:5": `script_or_slides` debe tener entre 8 y 10 láminas numeradas ("Lámina 1: ...", ..., "Lámina N (CTA): ..."). El `(CTA)` SIEMPRE debe ser la ÚLTIMA lámina del carrusel; está prohibido agregar cualquier lámina después del CTA.
2. Para "Reel" o "Trial Reel": `script_or_slides` debe contener ÚNICAMENTE el guion hablado/visual de 30-60 segundos dividido por bloques de tiempo ("0-3s (Hook): ...", "3-15s: ...", etc.), listo para TTS. NUNCA incluyas líneas de "Idea de Story", "Ideas de Stories" ni "Nota:" dentro de `script_or_slides`.
3. Para "Stories": `script_or_slides` debe tener 3-5 frames interactivos (encuesta, caja de preguntas, reflexión).
4. NUNCA agregues textos tipo "Nota operativa: Entrega en lote de los guiones..." dentro de `script_or_slides` (ese arreglo se renderizará directamente como diapositivas PNG).
5. Si la pieza incluye una CÁPSULA DE CONOCIMIENTO REAL, basa el contenido fielmente en los hechos, datos, historia o conceptos de esa cápsula sin inventar afirmaciones médicas ni promesas financieras.
6. Cada pieza debe incluir EXACTAMENTE 5 hashtags SEO relevantes (con `#`) en `hashtags[]`, y NO repitas esos hashtags dentro de `caption`.
7. En piezas de Oferta o Educación con llamado a la acción, usa una de las palabras clave DM permitidas ({', '.join(ctx['dm_keywords'])})."""

    slots_payload = []
    for slot in batch_slots:
        entry: dict = {
            "date": slot.day_date.isoformat(),
            "day_name": slot.day_name,
            "suggested_time": slot.suggested_time,
            "pillar": slot.pillar,
            "format": slot.format,
            "is_sunday_batch": slot.is_sunday_batch,
        }
        if slot.chunk:
            entry["knowledge_chunk"] = {
                "topic_tag": slot.chunk.topic_tag,
                "section_title": slot.chunk.section_title,
                "content": slot.chunk.content,
            }
        slots_payload.append(entry)

    user_prompt = (
        "Genera el contenido completo para exactamente estas fechas, manteniendo el orden y "
        "respetando las especificaciones de cada día:\n\n"
        + json.dumps(slots_payload, ensure_ascii=False, indent=2)
    )

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=WeeklyGridResponse,
            temperature=0.7,
        ),
    )

    parsed = WeeklyGridResponse.model_validate_json(response.text)
    return {item.date: item for item in parsed.items}


def generate_monthly_grid(
    client_id: str,
    month_str: str,
    dry_run: bool = False,
    fallback_brand_config: str | None = None,
) -> Path:
    """Orchestrate DuckDB retrieval, Gemini generation, JSON export, and DuckDB updates."""
    load_dotenv(PROJECT_ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY_RAW") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise EnvironmentError(
            "GEMINI_API_KEY no está configurada. Configúrala en el entorno o en .env antes de ejecutar."
        )

    try:
        year_s, month_s = month_str.split("-")
        year, month = int(year_s), int(month_s)
        if not (1 <= month <= 12):
            raise ValueError
    except ValueError as exc:
        raise ValueError(f"Formato de --month inválido: '{month_str}'. Usa YYYY-MM (ej. 2027-01).") from exc

    brand_config = load_brand_config(client_id, fallback_brand_config)
    slots = plan_month_slots(year, month, brand_config)

    chunk_slots_count = sum(1 for s in slots if s.pillar in ("Educación", "Oferta"))

    conn = duckdb.connect(str(DB_PATH))
    try:
        chunks = fetch_balanced_chunks(conn, client_id, chunk_slots_count)
        assign_knowledge_chunks(slots, chunks)

        genai_client = genai.Client(api_key=api_key)

        non_reset_slots = [s for s in slots if s.format != "Reset"]
        generated_by_date: dict[str, GeneratedPiece] = {}

        # Process in weekly batches (~6-7 items per Gemini call)
        batch_size = 6
        for i in range(0, len(non_reset_slots), batch_size):
            batch = non_reset_slots[i : i + batch_size]
            batch_result = generate_batch_with_gemini(genai_client, brand_config, batch)
            generated_by_date.update(batch_result)

        prefix = client_id[:3] if client_id != "peoplesinlimites" else "psl"
        items: list[dict] = []
        used_chunks: list[KnowledgeChunk] = []

        for slot in slots:
            if slot.format == "Reset":
                items.append(build_reset_item(client_id, slot))
                continue

            date_str = slot.day_date.isoformat()
            piece = generated_by_date.get(date_str)
            if piece is None:
                raise RuntimeError(f"Gemini no devolvió la pieza para la fecha {date_str}.")

            cleaned_slides = [
                s for s in piece.script_or_slides
                if not s.strip().lower().startswith("nota operativa")
            ]

            item_dict: dict = {
                "id": f"{prefix}-{date_str}",
                "date": date_str,
                "day_name": slot.day_name,
                "suggested_time": slot.suggested_time,
                "pillar": slot.pillar,
                "format": slot.format,
                "topic": piece.topic,
                "hook_3s": piece.hook_3s,
                "cta_keyword": piece.cta_keyword,
                "status": "Pendiente",
                "script_or_slides": cleaned_slides,
                "caption": piece.caption,
                "hashtags": piece.hashtags,
            }

            if slot.is_sunday_batch:
                item_dict["operational_note"] = (
                    "Entrega en lote de los guiones de video de la semana siguiente."
                )

            if slot.chunk is not None:
                item_dict["source_chunk_id"] = slot.chunk.chunk_id
                item_dict["source_section_title"] = slot.chunk.section_title
                used_chunks.append(slot.chunk)

            items.append(item_dict)

        output_payload = {
            "client_id": client_id,
            "month": f"{SPANISH_MONTHS[month]} {year}",
            "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "items": items,
        }

        out_path = CLIENTS_DIR / client_id / f"monthly_grid_{month_str}.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(output_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if not dry_run and used_chunks:
            conn.executemany(
                """
                UPDATE knowledge_chunks
                SET times_used = times_used + 1,
                    last_used_at = CURRENT_TIMESTAMP
                WHERE chunk_id = ?
                """,
                [(c.chunk_id,) for c in used_chunks],
            )

        topic_counts = Counter(c.topic_tag for c in used_chunks)
        pillar_counts = Counter(s.pillar for s in slots)
        print(f"Grilla generada en: {out_path}")
        print(f"Total de días: {len(items)} | Distribución de pilares: {dict(pillar_counts)}")
        print(f"Cápsulas asignadas por topic_tag: {dict(topic_counts)}")
        print(f"DuckDB actualizado: {'NO (--dry-run)' if dry_run else f'SÍ ({len(used_chunks)} cápsulas)'}")

        # Pre-flight QA audit
        import subprocess
        audit_script = PROJECT_ROOT / "scripts" / "audit_client_grid.py"
        if audit_script.exists():
            print("\nEjecutando auditoría pre-flight (audit_client_grid.py)...")
            audit_proc = subprocess.run(
                [sys.executable, str(audit_script), "--input", str(out_path)],
                cwd=str(PROJECT_ROOT),
            )
            if audit_proc.returncode != 0:
                raise RuntimeError(
                    "La auditoría pre-flight detectó errores bloqueantes (exit code 1). "
                    "Revisa el reporte antes de publicar o activar envíos por Telegram."
                )

        return out_path
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generador de grillas mensuales para Zenith Grid Engine."
    )
    parser.add_argument(
        "--client",
        default="peoplesinlimites",
        help="ID del cliente (default: peoplesinlimites)",
    )
    parser.add_argument(
        "--month",
        required=True,
        help="Mes a generar en formato YYYY-MM (ej: 2027-01)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Genera la grilla sin actualizar times_used en DuckDB",
    )
    parser.add_argument(
        "--brand-config",
        default=None,
        help="Ruta alternativa de respaldo para brand_config.json",
    )
    args = parser.parse_args()

    try:
        generate_monthly_grid(
            client_id=args.client,
            month_str=args.month,
            dry_run=args.dry_run,
            fallback_brand_config=args.brand_config,
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
