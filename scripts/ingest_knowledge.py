#!/usr/bin/env python3
"""Ingest Markdown knowledge files into DuckDB for Zenith Grid Engine."""

from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path

import duckdb

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "knowledge_base.duckdb"
CLIENTS_DIR = PROJECT_ROOT / "data" / "clients"

MAX_CHUNK_CHARS = 1200
MIN_CHUNK_CHARS = 80

TOPIC_TAG_MAP: dict[str, str] = {
    "tarot.md": "tarot",
    "access_bars.md": "barras_de_access",
}

HEADER_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
BASE64_IMAGE_DEF_RE = re.compile(r"^\[[^\]]+\]:\s*<data:image/[^>]+>\s*$", re.MULTILINE)
IMAGE_REF_RE = re.compile(r"!\[\]\[[^\]]+\]\s*")


def clean_markdown_text(raw_text: str) -> str:
    """Remove embedded base64 image definitions and inline image placeholders."""
    text = BASE64_IMAGE_DEF_RE.sub("", raw_text)
    text = IMAGE_REF_RE.sub("", text)
    return text.strip()


def clean_heading(title: str) -> str:
    """Normalize a Markdown heading by stripping bold markers and escaped dots."""
    cleaned = title.strip()
    cleaned = re.sub(r"^\*\*(.+)\*\*$", r"\1", cleaned)
    cleaned = cleaned.replace(r"\.", ".")
    cleaned = cleaned.replace(r"\!", "!")
    return cleaned.strip()


def resolve_topic_tag(filename: str) -> str:
    """Map source filename to its canonical topic_tag."""
    lower = filename.lower()
    if lower in TOPIC_TAG_MAP:
        return TOPIC_TAG_MAP[lower]
    return Path(filename).stem.lower().replace("-", "_").replace(" ", "_")


def split_into_sections(text: str, fallback_title: str) -> list[tuple[str, str]]:
    """Split Markdown document into (section_title, body) pairs by #, ##, ### headers."""
    sections: list[tuple[str, str]] = []
    current_title = fallback_title
    current_lines: list[str] = []

    for line in text.splitlines():
        match = HEADER_RE.match(line)
        if match:
            body = "\n".join(current_lines).strip()
            if body:
                sections.append((current_title, body))
            current_title = clean_heading(match.group(2))
            current_lines = []
        else:
            current_lines.append(line)

    trailing_body = "\n".join(current_lines).strip()
    if trailing_body:
        sections.append((current_title, trailing_body))

    return sections


def split_oversized_paragraph(paragraph: str, max_chars: int) -> list[str]:
    """Split a single paragraph exceeding max_chars along sentence boundaries."""
    if len(paragraph) <= max_chars:
        return [paragraph]

    sentences = re.split(r"(?<=[.!?])\s+", paragraph)
    parts: list[str] = []
    current = ""

    for sentence in sentences:
        if not sentence:
            continue
        candidate = f"{current} {sentence}".strip() if current else sentence
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                parts.append(current)
            if len(sentence) <= max_chars:
                current = sentence
            else:
                # Hard wrap only if a single sentence itself exceeds max_chars
                for idx in range(0, len(sentence), max_chars):
                    parts.append(sentence[idx : idx + max_chars].strip())
                current = ""

    if current:
        parts.append(current)

    return parts


def chunk_section(title: str, body: str, max_chars: int = MAX_CHUNK_CHARS) -> list[tuple[str, str]]:
    """Subdivide a section by paragraphs when it exceeds max_chars."""
    if len(body) <= max_chars:
        return [(title, body)]

    raw_paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    paragraphs: list[str] = []
    for para in raw_paragraphs:
        paragraphs.extend(split_oversized_paragraph(para, max_chars))

    chunks_text: list[str] = []
    current_group: list[str] = []
    current_len = 0

    for para in paragraphs:
        separator_len = 2 if current_group else 0
        if current_len + separator_len + len(para) <= max_chars:
            current_group.append(para)
            current_len += separator_len + len(para)
        else:
            if current_group:
                chunks_text.append("\n\n".join(current_group))
            current_group = [para]
            current_len = len(para)

    if current_group:
        chunks_text.append("\n\n".join(current_group))

    if len(chunks_text) == 1:
        return [(title, chunks_text[0])]

    return [
        (f"{title} (Parte {idx})", text)
        for idx, text in enumerate(chunks_text, start=1)
    ]


def build_chunk_id(client_id: str, source_file: str, section_title: str, content: str) -> str:
    """Generate a deterministic SHA-256 primary key for idempotent ingestion."""
    payload = f"{client_id}::{source_file}::{section_title}::{content}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def ensure_schema(conn: duckdb.DuckDBPyConnection) -> None:
    """Create the knowledge_chunks table if it does not already exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_chunks (
            chunk_id VARCHAR PRIMARY KEY,
            client_id VARCHAR NOT NULL,
            source_file VARCHAR NOT NULL,
            topic_tag VARCHAR NOT NULL,
            section_title VARCHAR NOT NULL,
            content TEXT NOT NULL,
            char_count INTEGER NOT NULL,
            times_used INTEGER DEFAULT 0,
            last_used_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def ingest_client(client_id: str, db_path: Path = DB_PATH) -> tuple[int, int]:
    """Ingest all Markdown files for a client into DuckDB. Returns (parsed, inserted)."""
    raw_dir = CLIENTS_DIR / client_id / "raw_knowledge"
    if not raw_dir.exists():
        raise FileNotFoundError(f"Raw knowledge directory not found: {raw_dir}")

    md_files = sorted(raw_dir.glob("*.md"))
    if not md_files:
        print(f"No .md files found in {raw_dir}")
        return (0, 0)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(db_path))
    ensure_schema(conn)

    parsed_count = 0
    inserted_count = 0

    try:
        for md_path in md_files:
            source_file = md_path.name
            topic_tag = resolve_topic_tag(source_file)
            raw_text = md_path.read_text(encoding="utf-8")
            cleaned_text = clean_markdown_text(raw_text)

            sections = split_into_sections(cleaned_text, fallback_title=md_path.stem)

            for sec_title, sec_body in sections:
                if len(sec_body) < MIN_CHUNK_CHARS:
                    continue

                for chunk_title, chunk_content in chunk_section(sec_title, sec_body):
                    if len(chunk_content) < MIN_CHUNK_CHARS:
                        continue

                    parsed_count += 1
                    chunk_id = build_chunk_id(client_id, source_file, chunk_title, chunk_content)
                    char_count = len(chunk_content)

                    existing = conn.execute(
                        "SELECT 1 FROM knowledge_chunks WHERE chunk_id = ?",
                        [chunk_id],
                    ).fetchone()
                    if existing:
                        continue

                    conn.execute(
                        """
                        INSERT INTO knowledge_chunks (
                            chunk_id, client_id, source_file, topic_tag,
                            section_title, content, char_count
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            chunk_id,
                            client_id,
                            source_file,
                            topic_tag,
                            chunk_title,
                            chunk_content,
                            char_count,
                        ],
                    )
                    inserted_count += 1
    finally:
        conn.close()

    return (parsed_count, inserted_count)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Ingest client Markdown knowledge into Zenith Grid Engine DuckDB."
    )
    parser.add_argument(
        "--client",
        default="peoplesinlimites",
        help="Client identifier (default: peoplesinlimites)",
    )
    args = parser.parse_args()

    parsed, inserted = ingest_client(args.client)
    print(
        f"Ingestion complete for client '{args.client}': "
        f"{parsed} valid chunks processed, {inserted} new chunks inserted."
    )


if __name__ == "__main__":
    main()
