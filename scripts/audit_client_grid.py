#!/usr/bin/env python3
"""Read-only QA audit script for Zenith Grid Engine monthly JSON grids and renderers."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CLIENTS_DIR = PROJECT_ROOT / "data" / "clients"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"

REQUIRED_FIELDS = (
    "id",
    "date",
    "suggested_time",
    "format",
    "topic",
    "script_or_slides",
    "caption",
    "hashtags",
)

VIDEO_FORMATS = {"Reel", "Trial Reel"}

CONTAMINATION_RE = re.compile(
    r"^\s*(?:idea(?:s)?\s+de\s+stor(?:y|ies)|stories?\s+del\s+d[ií]a|"
    r"nota(?:\s+operativa)?\s*:|indicaci[oó]n(?:\s+t[eé]cnica)?\s*:|"
    r"sugerencia\s+de\s+stor(?:y|ies)\s*:?)",
    re.IGNORECASE,
)

HASHTAG_RE = re.compile(r"#([0-9A-Za-zÀ-ÖØ-öø-ÿ_]+)")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DOUBLE_SPACE_RE = re.compile(r" {2,}")
SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+(?:[,.;:!?](?!\.\.)|(?<!\.)\.\.(?!\.))")
MISSING_SPACE_AFTER_COMMA_RE = re.compile(r",(?=[A-Za-zÁÉÍÓÚÑáéíóúñ])")

KNOWN_TYPOS: dict[str, str] = {
    "dogout": "dugout",
    "predichos": "predicciones",
    "trasnmites": "tramites",
    "trasnmite": "tramite",
    "trasmitir": "transmitir",
    "acces": "access",
    "bussiness": "business",
    "inmersion": "inmersión",
    "traducion": "traducción",
}

PILLAR_EXPOSURE_RE = re.compile(
    r"(?:OFERTA\s*·|EDUCACI[ÓO]N\s*·|ATRACCI[ÓO]N\s*·|CONEXI[ÓO]N\s*·|"
    r"pillarLabel|item\.pillar)"
)


@dataclass
class Finding:
    severity: str  # "ERROR" (blocking) or "WARN" (non-blocking)
    category: str
    date: str
    item_id: str
    message: str


@dataclass
class FileAuditResult:
    client_id: str
    file_path: Path
    total_items: int = 0
    findings: list[Finding] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "ERROR")

    @property
    def warn_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "WARN")


def normalize_tag(tag: str) -> str:
    """Normalize hashtag: strip '#', lowercase, and remove accents/diacritics."""
    raw = tag.lstrip("#").strip().lower()
    nfkd = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def check_text_formatting(
    text: str, field_name: str, date_str: str, item_id: str, findings: list[Finding]
) -> None:
    """Check for double spaces, broken punctuation, missing spaces, and known typos."""
    if DOUBLE_SPACE_RE.search(text):
        findings.append(
            Finding("WARN", "formato", date_str, item_id, f"Espacios dobles en '{field_name}'.")
        )
    if SPACE_BEFORE_PUNCT_RE.search(text):
        findings.append(
            Finding(
                "WARN",
                "formato",
                date_str,
                item_id,
                f"Espacio antes de signo de puntuación en '{field_name}'.",
            )
        )
    if MISSING_SPACE_AFTER_COMMA_RE.search(text):
        findings.append(
            Finding(
                "WARN",
                "formato",
                date_str,
                item_id,
                f"Posible palabra pegada tras coma en '{field_name}'.",
            )
        )
    if text.count("¿") != text.count("?"):
        findings.append(
            Finding(
                "WARN",
                "puntuación",
                date_str,
                item_id,
                f"Signos '¿'/'?' desbalanceados en '{field_name}'.",
            )
        )
    if text.count("¡") != text.count("!"):
        findings.append(
            Finding(
                "WARN",
                "puntuación",
                date_str,
                item_id,
                f"Signos '¡'/'!' desbalanceados en '{field_name}'.",
            )
        )

    words = re.findall(r"\b[A-Za-zÁÉÍÓÚÑáéíóúñ]+\b", text)
    for word in words:
        low = word.lower()
        if low in KNOWN_TYPOS:
            findings.append(
                Finding(
                    "WARN",
                    "typo",
                    date_str,
                    item_id,
                    f"Posible errata '{word}' (¿quisiste decir '{KNOWN_TYPOS[low]}') en '{field_name}'.",
                )
            )


def run_gemini_spellcheck(items: list[dict], findings: list[Finding]) -> None:
    """Optional single-call economical Gemini spellcheck across all items."""
    load_dotenv(PROJECT_ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY_RAW") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("[INFO] --spellcheck omitido: no hay GEMINI_API_KEY configurada en .env/entorno.")
        return

    from google import genai
    from google.genai import types

    compact_payload = [
        {
            "id": it.get("id", ""),
            "date": it.get("date", ""),
            "topic": it.get("topic", ""),
            "hook_3s": it.get("hook_3s", ""),
            "caption": it.get("caption", ""),
            "script_or_slides": it.get("script_or_slides", []),
        }
        for it in items
    ]

    prompt = (
        "Revisa únicamente errores ortográficos reales, typos evidentes o palabras pegadas en español/inglés "
        "en este listado de piezas de Instagram. NO reportes diferencias de estilo ni nombres propios. "
        "Devuelve un JSON con la forma {\"issues\": [{\"date\": \"YYYY-MM-DD\", \"id\": \"...\", "
        "\"field\": \"...\", \"detail\": \"...\"}]}. Si no hay errores reales, devuelve {\"issues\": []}.\n\n"
        + json.dumps(compact_payload, ensure_ascii=False)
    )

    client = genai.Client(api_key=api_key)
    model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    res = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.1,
        ),
    )
    data = json.loads(res.text or '{"issues": []}')
    for issue in data.get("issues", []):
        findings.append(
            Finding(
                "WARN",
                "spellcheck-ia",
                str(issue.get("date", "?")),
                str(issue.get("id", "?")),
                f"{issue.get('field', 'texto')}: {issue.get('detail', '')}",
            )
        )


def audit_grid_file(
    json_path: Path, client_id_hint: str | None = None, spellcheck: bool = False
) -> FileAuditResult:
    """Audit a single monthly_grid JSON file in read-only mode."""
    client_id = client_id_hint or json_path.parent.name
    result = FileAuditResult(client_id=client_id, file_path=json_path)

    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as exc:
        result.findings.append(
            Finding("ERROR", "json", "-", "-", f"No se pudo parsear JSON: {exc}")
        )
        return result

    if data.get("client_id"):
        result.client_id = str(data["client_id"])

    items = data.get("items")
    if not isinstance(items, list) or len(items) == 0:
        result.findings.append(
            Finding("ERROR", "esquema", "-", "-", "El campo 'items' falta o está vacío.")
        )
        return result

    result.total_items = len(items)

    for idx, item in enumerate(items):
        date_str = str(item.get("date") or f"item#{idx+1}")
        item_id = str(item.get("id") or f"item#{idx+1}")

        # 1. Required fields
        for req in REQUIRED_FIELDS:
            val = item.get(req)
            is_missing = (
                val is None
                or (isinstance(val, str) and not val.strip())
                or (isinstance(val, list) and len(val) == 0)
            )
            if is_missing:
                result.findings.append(
                    Finding(
                        "ERROR",
                        "esquema",
                        date_str,
                        item_id,
                        f"Campo obligatorio faltante o vacío: '{req}'.",
                    )
                )

        if item.get("date") and not DATE_RE.match(str(item["date"])):
            result.findings.append(
                Finding(
                    "ERROR",
                    "esquema",
                    date_str,
                    item_id,
                    f"Formato de fecha inválido: '{item['date']}' (esperado YYYY-MM-DD).",
                )
            )

        fmt = str(item.get("format") or "")
        slides_or_script = item.get("script_or_slides")
        lines: list[str] = (
            [str(x) for x in slides_or_script]
            if isinstance(slides_or_script, list)
            else ([str(slides_or_script)] if slides_or_script else [])
        )

        # 2. Reel/Video script contamination (blocking for TTS)
        if fmt in VIDEO_FORMATS:
            for line in lines:
                if CONTAMINATION_RE.match(line):
                    preview = line[:75] + ("..." if len(line) > 75 else "")
                    result.findings.append(
                        Finding(
                            "ERROR",
                            "guion_tts",
                            date_str,
                            item_id,
                            f"Línea contaminada en {fmt} (no apta para TTS): \"{preview}\"",
                        )
                    )

        # 3. Duplicate hashtags (hashtags[] vs caption and internal duplicates)
        hashtags_list = item.get("hashtags") if isinstance(item.get("hashtags"), list) else []
        caption_str = str(item.get("caption") or "")

        norm_list: list[str] = []
        seen_in_list: set[str] = set()
        for tag in hashtags_list:
            norm = normalize_tag(str(tag))
            if norm in seen_in_list:
                result.findings.append(
                    Finding(
                        "WARN",
                        "hashtags",
                        date_str,
                        item_id,
                        f"Hashtag duplicado dentro de hashtags[]: '{tag}'.",
                    )
                )
            seen_in_list.add(norm)
            norm_list.append(norm)

        caption_tags = {normalize_tag(m) for m in HASHTAG_RE.findall(caption_str)}
        overlap = caption_tags.intersection(seen_in_list)
        if overlap:
            result.findings.append(
                Finding(
                    "WARN",
                    "hashtags",
                    date_str,
                    item_id,
                    f"Hashtag(s) repetido(s) entre caption y hashtags[]: {sorted(overlap)}.",
                )
            )

        if len(hashtags_list) != 5:
            result.findings.append(
                Finding(
                    "WARN",
                    "hashtags",
                    date_str,
                    item_id,
                    f"Cantidad de hashtags es {len(hashtags_list)} (esperado: 5).",
                )
            )

        # 4. Empty or malformed CTA keyword
        cta_kw = str(item.get("cta_keyword") or "").strip()
        if fmt != "Reset" and not cta_kw:
            result.findings.append(
                Finding(
                    "WARN",
                    "cta_vacio",
                    date_str,
                    item_id,
                    f"cta_keyword vacío en pieza '{fmt}' (no renderizar badge/botón vacío).",
                )
            )
        elif cta_kw and (" " in cta_kw or cta_kw != cta_kw.upper()):
            result.findings.append(
                Finding(
                    "WARN",
                    "cta_formato",
                    date_str,
                    item_id,
                    f"cta_keyword '{cta_kw}' debería ser una sola palabra en MAYÚSCULAS.",
                )
            )

        # 5. Formatting & typos
        for fname in ("topic", "hook_3s", "caption"):
            if item.get(fname):
                check_text_formatting(
                    str(item[fname]), fname, date_str, item_id, result.findings
                )
        for s_idx, s_line in enumerate(lines, start=1):
            check_text_formatting(
                s_line, f"script_or_slides[{s_idx}]", date_str, item_id, result.findings
            )

    if spellcheck:
        run_gemini_spellcheck(items, result.findings)

    return result


def audit_renderers() -> list[Finding]:
    """Scan renderer scripts to ensure internal pillar prefixes are not exposed publicly."""
    findings: list[Finding] = []
    renderer_files = sorted(SCRIPTS_DIR.glob("render_*.*"))
    for rpath in renderer_files:
        content = rpath.read_text(encoding="utf-8")
        for line_no, line in enumerate(content.splitlines(), start=1):
            if PILLAR_EXPOSURE_RE.search(line):
                findings.append(
                    Finding(
                        "ERROR",
                        "renderer",
                        "-",
                        rpath.name,
                        f"Posible exposición de pilar interno en línea {line_no}: {line.strip()[:80]}",
                    )
                )
    return findings


def discover_all_grids() -> list[Path]:
    """Find latest monthly_grid_*.json (or monthly_grid.json) for each client."""
    paths: list[Path] = []
    if not CLIENTS_DIR.exists():
        return paths
    for client_dir in sorted(CLIENTS_DIR.iterdir()):
        if not client_dir.is_dir():
            continue
        monthly = sorted(client_dir.glob("monthly_grid_*.json"))
        if monthly:
            paths.append(monthly[-1])
        elif (client_dir / "monthly_grid.json").exists():
            paths.append(client_dir / "monthly_grid.json")
    return paths


def print_report(results: list[FileAuditResult], renderer_findings: list[Finding]) -> None:
    """Print detailed per-file findings and a concise summary table."""
    for res in results:
        print(f"\n=== AUDITORÍA: @{res.client_id} ({res.file_path.name}, {res.total_items} días) ===")
        if not res.findings:
            print("  [LIMPIO] 0 errores, 0 advertencias.")
        else:
            for f in res.findings:
                print(f"  [{f.severity}] {f.date} ({f.item_id}) [{f.category}]: {f.message}")

    print("\n=== REVISIÓN DE RENDERERS ===")
    if not renderer_findings:
        print("  [OK] Sin prefijos de pilar interno (OFERTA/EDUCACIÓN/ATRACCIÓN/CONEXIÓN) en renderers.")
    else:
        for f in renderer_findings:
            print(f"  [{f.severity}] {f.item_id}: {f.message}")

    print("\n=== TABLA RESUMEN ===")
    print(f"{'Cliente':<20} | {'Días':>4} | {'ERROR':>5} | {'WARN':>5} | {'Estado'}")
    print("-" * 62)
    for res in results:
        status = "BLOQUEADO" if res.error_count > 0 else ("CON ALERTAS" if res.warn_count > 0 else "LIMPIO")
        print(
            f"{res.client_id:<20} | {res.total_items:>4} | {res.error_count:>5} | {res.warn_count:>5} | {status}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Auditoría de calidad (solo lectura) para grillas mensuales de Zenith Grid Engine."
    )
    parser.add_argument(
        "--input",
        action="append",
        default=[],
        help="Ruta a un archivo monthly_grid JSON específico (puede repetirse)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Audita las grillas de todos los clientes en data/clients/",
    )
    parser.add_argument(
        "--spellcheck",
        action="store_true",
        help="Ejecuta revisión ortográfica económica con Gemini (si GEMINI_API_KEY está disponible)",
    )
    args = parser.parse_args()

    target_paths: list[Path] = []
    if args.input:
        target_paths.extend(Path(p).resolve() for p in args.input)
    if args.all or not target_paths:
        target_paths.extend(discover_all_grids())

    if not target_paths:
        print("No se encontraron archivos JSON de grilla para auditar.", file=sys.stderr)
        sys.exit(1)

    results = [audit_grid_file(p, spellcheck=args.spellcheck) for p in target_paths]
    renderer_findings = audit_renderers()
    print_report(results, renderer_findings)

    total_errors = sum(r.error_count for r in results) + sum(
        1 for f in renderer_findings if f.severity == "ERROR"
    )
    sys.exit(1 if total_errors > 0 else 0)


if __name__ == "__main__":
    main()
