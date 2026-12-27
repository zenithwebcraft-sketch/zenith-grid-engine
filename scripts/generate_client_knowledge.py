#!/usr/bin/env python3
"""Generate client-specific Markdown knowledge base files from brand_config.json using Gemini."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CLIENTS_DIR = PROJECT_ROOT / "data" / "clients"
INGEST_SCRIPT = PROJECT_ROOT / "scripts" / "ingest_knowledge.py"


def slugify_topic(topic: str) -> str:
    """Convert a topic name into a clean ASCII snake_case filename stem."""
    normalized = unicodedata.normalize("NFKD", topic)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_text.lower()).strip("_")
    return slug or "tema_general"


def load_brand_config(client_id: str, brand_config_path: str | None = None) -> dict:
    """Load client brand_config.json from the explicit path or standard client directory."""
    path = (
        Path(brand_config_path).resolve()
        if brand_config_path
        else CLIENTS_DIR / client_id / "brand_config.json"
    )
    if not path.exists():
        raise FileNotFoundError(f"No se encontró brand_config.json en {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def extract_topics(brand_config: dict) -> list[str]:
    """Extract knowledge_base.key_topics, falling back to main_offer + jobs_to_be_done."""
    kb = brand_config.get("knowledge_base") or {}
    key_topics = [str(t).strip() for t in kb.get("key_topics", []) if str(t).strip()]
    if key_topics:
        return key_topics

    ctx = brand_config.get("brand_context") or {}
    fallback: list[str] = []
    main_offer = str(ctx.get("main_offer") or "").strip()
    if main_offer:
        fallback.append(main_offer)
    for job in ctx.get("jobs_to_be_done", []):
        clean_job = str(job).strip()
        if clean_job and clean_job not in fallback:
            fallback.append(clean_job)

    if not fallback:
        raise ValueError(
            "No hay temas en knowledge_base.key_topics ni respaldo en jobs_to_be_done / main_offer."
        )
    return fallback


def strip_markdown_fence(text: str) -> str:
    """Remove accidental outer ```markdown ... ``` wrappers if returned by the model."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:markdown|md)?\s*\n", "", stripped)
        stripped = re.sub(r"\n```\s*$", "", stripped)
    return stripped.strip() + "\n"


def generate_topic_markdown(
    client: genai.Client,
    model_name: str,
    brand_config: dict,
    topic: str,
) -> str:
    """Use Gemini to generate a deep, structured Markdown knowledge document for one topic."""
    identity = brand_config.get("identity", {})
    ctx = brand_config.get("brand_context", {})
    kb = brand_config.get("knowledge_base") or {}
    raw_notes = str(kb.get("raw_knowledge_notes") or "").strip()

    tone = ", ".join(ctx.get("tone_of_voice", [])) or "Cercano, claro y profesional"
    forbidden = ", ".join(ctx.get("forbidden_claims", [])) or "Ninguna especificada"
    objections = "\n".join(f"- {obj}" for obj in ctx.get("main_objections", []) if obj)
    jobs = "\n".join(f"- {j}" for j in ctx.get("jobs_to_be_done", []) if j)

    system_instruction = f"""Eres un investigador estratégico y redactor experto de bases de conocimiento para {identity.get('display_name', '')} ({identity.get('ig_handle', '')}).
Tu objetivo es producir un documento de investigación profunda y accionable en **Markdown limpio** en español sobre un tema clave del cliente, para alimentar su motor de contenido en Instagram.

CONTEXTO DE MARCA:
- Nicho: {identity.get('niche', '')}
- Promesa de bio: {ctx.get('bio_promise', '')}
- Oferta principal: {ctx.get('main_offer', '')}
- Tono de voz: {tone}
- Jobs-To-Be-Done de la audiencia:
{jobs or '- No especificados'}
- Objeciones principales de compra:
{objections or '- No especificadas'}
- PROHIBICIONES ESTRICTAS (nunca incluir ni prometer): {forbidden}

REQUISITOS DE ESTRUCTURA MARKDOWN:
1. Usa encabezados jerárquicos limpios (`#`, `##`, `###`).
2. Cada sección `##` o `###` debe tener entre 1 y 3 párrafos densos pero claros (~700 a 1,100 caracteres por sección), de modo que al trocearse por encabezados queden cápsulas autocontenidas listas para generar carruseles educativos y Reels.
3. Incluye obligatoriamente estas secciones:
   - `# {topic}: Guía Estratégica y Base de Conocimiento`
   - `## 1. Fundamentos y Conceptos Clave` (explicados con claridad, sin tecnicismos innecesarios)
   - `## 2. Mitos Frecuentes y Verdades` (con subsecciones `###` ideales para carruseles y Reels de desmitificación)
   - `## 3. Errores Comunes de la Audiencia y Cómo Resolverlos`
   - `## 4. Escenarios Reales y Ejemplos Prácticos` (alineados al tono de voz de la marca)
   - `## 5. Respuestas Directas a Objeciones Comunes` (respondiendo directamente las objeciones del cliente sin sonar agresivo ni hacer promesas prohibidas)
4. NO envuelvas la respuesta en bloques ```markdown```. Devuelve directamente el texto Markdown."""

    notes_block = (
        f"\n\nINFORMACIÓN PRIORITARIA DEL CLIENTE (FAQs, servicios, precios o notas):\n{raw_notes}"
        if raw_notes
        else ""
    )

    user_prompt = (
        f"Desarrolla el documento completo de base de conocimiento para el tema: **{topic}**."
        f"{notes_block}"
    )

    response = client.models.generate_content(
        model=model_name,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.5,
        ),
    )

    if not response.text:
        raise RuntimeError(f"Gemini devolvió una respuesta vacía para el tema '{topic}'.")

    return strip_markdown_fence(response.text)


def generate_client_knowledge(
    client_id: str,
    brand_config_path: str | None = None,
    model_name: str | None = None,
    run_ingest: bool = False,
    force: bool = False,
) -> list[Path]:
    """Generate one .md file per key topic and optionally run DuckDB ingestion."""
    load_dotenv(PROJECT_ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY_RAW") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise EnvironmentError(
            "GEMINI_API_KEY no está configurada en el entorno o en .env."
        )

    resolved_model = model_name or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    brand_config = load_brand_config(client_id, brand_config_path)
    topics = extract_topics(brand_config)

    raw_dir = CLIENTS_DIR / client_id / "raw_knowledge"
    raw_dir.mkdir(parents=True, exist_ok=True)

    genai_client = genai.Client(api_key=api_key)
    written_files: list[Path] = []

    for topic in topics:
        slug = slugify_topic(topic)
        out_path = raw_dir / f"{slug}.md"

        if out_path.exists() and not force:
            print(f"[SKIP] Ya existe {out_path} (usa --force para sobrescribir).")
            written_files.append(out_path)
            continue

        print(f"Generando conocimiento para '{topic}' -> {out_path.name} (modelo: {resolved_model})...")
        md_content = generate_topic_markdown(genai_client, resolved_model, brand_config, topic)
        out_path.write_text(md_content, encoding="utf-8")
        written_files.append(out_path)
        print(f"[OK] Guardado {out_path} ({len(md_content)} caracteres).")

    if run_ingest:
        print(f"\nEjecutando ingesta en DuckDB para '{client_id}'...")
        subprocess.run(
            [sys.executable, str(INGEST_SCRIPT), "--client", client_id],
            cwd=str(PROJECT_ROOT),
            check=True,
        )

    return written_files


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Genera archivos Markdown de base de conocimiento desde brand_config.json usando Gemini."
    )
    parser.add_argument(
        "--client",
        required=True,
        help="ID del cliente (ej. openworldcl)",
    )
    parser.add_argument(
        "--brand-config",
        default=None,
        help="Ruta opcional a brand_config.json (default: data/clients/<client_id>/brand_config.json)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Modelo de Gemini a utilizar (default: GEMINI_MODEL de .env o gemini-3.5-flash-lite)",
    )
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="Ejecuta scripts/ingest_knowledge.py --client <client_id> al finalizar",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Sobrescribe archivos .md existentes en raw_knowledge/",
    )
    args = parser.parse_args()

    try:
        generate_client_knowledge(
            client_id=args.client,
            brand_config_path=args.brand_config,
            model_name=args.model,
            run_ingest=args.ingest,
            force=args.force,
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
