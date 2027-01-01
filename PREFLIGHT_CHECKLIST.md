# Pre-Flight Checklist — Onboarding y Publicación de Clientes (Zenith Grid Engine)

Todo cliente nuevo (por ejemplo `supernesto2.0` o próximos) debe completar este flujo antes de publicar su grilla en `zenith-grid-portal` y activar el despacho automático por Telegram.

## 1. Configuración y Base de Conocimiento
1. Crear `data/clients/<client_id>/brand_config.json` (con `identity.timezone`, `identity.telegram_chat_id`, `brand_context`, `cadence_and_pillars` y `visual_brand_kit`).
2. Colocar los documentos fuente `.md` en `data/clients/<client_id>/raw_knowledge/` (o generarlos con `python3 scripts/generate_client_knowledge.py --client <client_id>`).
3. Ingerir las cápsulas en DuckDB:
   ```bash
   python3 scripts/ingest_knowledge.py --client <client_id>
   ```

## 2. Generación de Grilla Mensual + Pre-Flight Automático
Al ejecutar `generate_monthly_grid.py`, se dispara automáticamente la auditoría `pre-flight` (`scripts/audit_client_grid.py`) sobre el JSON generado:
```bash
python3 scripts/generate_monthly_grid.py --client <client_id> --month YYYY-MM
```

## 3. Auditoría Manual / Multi-Cliente (`audit_client_grid.py`)
Para auditar uno o todos los clientes en modo **solo lectura**:
```bash
# Un cliente específico
python3 scripts/audit_client_grid.py --input data/clients/<client_id>/monthly_grid_YYYY-MM.json

# Todos los clientes + revisión ortográfica opcional con Gemini
python3 scripts/audit_client_grid.py --all --spellcheck
```

### Qué valida `audit_client_grid.py`
- **Esquema y campos obligatorios:** `id`, `date`, `suggested_time`, `format`, `topic`, `script_or_slides`, `caption`, `hashtags`.
- **Contaminación de guiones en Reels/Video:** bloquea líneas como `Idea de Story`, `Ideas de Stories`, `Stories del día`, `Nota:` dentro de `script_or_slides` (para no enviarlas al TTS).
- **Hashtags duplicados:** detecta repeticiones entre `caption` y `hashtags[]` o duplicados internos (insensible a mayúsculas y tildes).
- **CTA vacío o mal formado:** advierte si `cta_keyword` está vacío en piezas no-`Reset` para evitar badges vacíos.
- **Ortografía, typos y formato:** espacios dobles, puntuación desbalanceada (`¿`/`?`, `¡`/`!`), palabras pegadas y erratas comunes (`--spellcheck` opcional vía Gemini).
- **Renderers:** verifica que `scripts/render_*.mjs` no expongan prefijos de pilar interno (`OFERTA ·`, `EDUCACIÓN ·`, etc.) al público.

### Códigos de salida
- **`0`:** Limpio (o únicamente advertencias no bloqueantes `WARN`). Listo para aprobar y activar Telegram.
- **`1`:** Con alertas bloqueantes (`ERROR`, por ejemplo guion contaminado para TTS, campos obligatorios faltantes o exposición de pilar en renderers). **No aprobar ni activar envíos hasta corregir.**

## 4. Publicación y Activación
1. Renderizar y revisar visualmente al menos 1 carrusel de prueba hacia Telegram de admin:
   ```bash
   node scripts/render_carousel.mjs --client <client_id> --date YYYY-MM-DD
   ```
2. Copiar `brand_config.json` y `monthly_grid_YYYY-MM.json` (como `monthly_grid.json`) a `zenith-grid-portal/public/data/clients/<client_id>/`.
3. Verificar `npm run build` en `zenith-grid-portal` y hacer push a `main`.
4. Respaldar `data/clients/<client_id>/` y `data/knowledge_base.duckdb` en `zenith-grid-engine`.
