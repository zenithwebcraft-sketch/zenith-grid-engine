#!/usr/bin/env node
/**
 * Generic multi-client 4:5 (1080x1350) Instagram carousel renderer using Sharp (SVG -> PNG).
 *
 * Usage:
 *   node scripts/render_carousel.mjs --client peoplesinlimites --date 2027-01-03
 */

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import sharp from "sharp";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const PROJECT_ROOT = path.resolve(__dirname, "..");

const WIDTH = 1080;
const HEIGHT = 1350;

function parseArgs(argv) {
  const args = {
    client: "peoplesinlimites",
    date: null,
    grid: null,
    outDir: null,
    onlyCover: false,
  };

  for (let i = 2; i < argv.length; i++) {
    const key = argv[i];
    const val = argv[i + 1];
    if (key === "--client" && val) {
      args.client = val;
      i++;
    } else if (key === "--date" && val) {
      args.date = val;
      i++;
    } else if (key === "--grid" && val) {
      args.grid = val;
      i++;
    } else if (key === "--out-dir" && val) {
      args.outDir = val;
      i++;
    } else if (key === "--only-cover") {
      args.onlyCover = true;
    }
  }

  if (!args.date) {
    throw new Error("Falta el argumento obligatorio --date (ej. --date 2027-01-03)");
  }
  return args;
}

function escapeXml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

function cleanSlidePrefix(rawText) {
  return String(rawText ?? "")
    .replace(/^L[aá]mina\s*\d+\s*(?:\([^)]*\))?\s*:\s*/i, "")
    .trim();
}

function wrapText(text, maxCharsPerLine) {
  const words = String(text ?? "").trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return [];

  const lines = [];
  let current = "";

  for (const word of words) {
    if (!current) {
      current = word;
    } else if (current.length + 1 + word.length <= maxCharsPerLine) {
      current += ` ${word}`;
    } else {
      lines.push(current);
      current = word;
    }
  }
  if (current) lines.push(current);
  return lines;
}

function renderTextLines({
  lines,
  x,
  startY,
  lineHeight,
  fontSize,
  fontFamily,
  fontWeight = "400",
  fill,
  textAnchor = "start",
}) {
  return lines
    .map((line, idx) => {
      const y = startY + idx * lineHeight;
      return `<text x="${x}" y="${y}" font-family="${escapeXml(fontFamily)}" font-size="${fontSize}" font-weight="${fontWeight}" fill="${escapeXml(fill)}" text-anchor="${textAnchor}">${escapeXml(line)}</text>`;
    })
    .join("\n    ");
}

function resolveGridPath(clientId, dateStr, explicitGrid) {
  if (explicitGrid) {
    return path.resolve(explicitGrid);
  }
  const monthStr = dateStr.slice(0, 7);
  const clientDir = path.join(PROJECT_ROOT, "data", "clients", clientId);
  const candidates = [
    path.join(clientDir, `monthly_grid_${monthStr}.json`),
    path.join(clientDir, "monthly_grid.json"),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  throw new Error(`No se encontró archivo de grilla para ${clientId} en ${candidates.join(" ni ")}`);
}

function isLightColor(hex) {
  const clean = String(hex || "").replace("#", "");
  if (clean.length !== 6) return false;
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  const luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return luminance > 0.6;
}

function buildCoverSvg({ slideText, igHandle, colors, fonts }) {
  const cleanText = cleanSlidePrefix(slideText);
  const isLong = cleanText.length > 95;
  const fontSize = fonts.isMonoHeading ? (isLong ? 50 : 58) : isLong ? 58 : 68;
  const lineHeight = fonts.isMonoHeading ? (isLong ? 68 : 78) : isLong ? 76 : 88;
  const maxChars = fonts.isMonoHeading ? (isLong ? 23 : 19) : isLong ? 25 : 21;
  const lines = wrapText(cleanText, maxChars);

  const totalHeight = lines.length * lineHeight;
  const startY = Math.max(360, Math.round((1178 - 44 - totalHeight) / 2 + 76));
  const lightMode = isLightColor(colors.background);

  const bgMid = lightMode ? "#FFFFFF" : colors.primary;
  const glowTopOpacity = lightMode ? "0.10" : "0.38";
  const glowAccentOpacity = lightMode ? "0.12" : "0.16";
  const frameOpacity = lightMode ? "0.45" : "0.28";

  return `<?xml version="1.0" encoding="UTF-8"?>
<svg width="${WIDTH}" height="${HEIGHT}" viewBox="0 0 ${WIDTH} ${HEIGHT}" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="coverBg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="${colors.background}"/>
      <stop offset="55%" stop-color="${bgMid}"/>
      <stop offset="100%" stop-color="${colors.background}"/>
    </linearGradient>
    <radialGradient id="glowTop" cx="85%" cy="15%" r="55%">
      <stop offset="0%" stop-color="${colors.secondary}" stop-opacity="${glowTopOpacity}"/>
      <stop offset="100%" stop-color="${colors.background}" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="glowAccent" cx="15%" cy="85%" r="45%">
      <stop offset="0%" stop-color="${colors.accent}" stop-opacity="${glowAccentOpacity}"/>
      <stop offset="100%" stop-color="${colors.background}" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <rect width="${WIDTH}" height="${HEIGHT}" fill="url(#coverBg)"/>
  <rect width="${WIDTH}" height="${HEIGHT}" fill="url(#glowTop)"/>
  <rect width="${WIDTH}" height="${HEIGHT}" fill="url(#glowAccent)"/>

  <!-- Subtle editorial frame -->
  <rect x="44" y="44" width="${WIDTH - 88}" height="${HEIGHT - 88}" rx="32" fill="none" stroke="${colors.accent}" stroke-opacity="${frameOpacity}" stroke-width="2"/>

  <!-- Gold accent bar above headline -->
  <rect x="96" y="${startY - 96}" width="110" height="6" rx="3" fill="${colors.accent}"/>

  <!-- Headline -->
  ${renderTextLines({
    lines,
    x: 96,
    startY,
    lineHeight,
    fontSize,
    fontFamily: fonts.headings,
    fontWeight: "700",
    fill: colors.text,
  })}

  <!-- Footer -->
  <line x1="96" y1="1178" x2="${WIDTH - 96}" y2="1178" stroke="${colors.text}" stroke-opacity="0.18" stroke-width="1.5"/>
  <text x="96" y="1238" font-family="${escapeXml(fonts.body)}" font-size="28" font-weight="600" fill="${colors.text}" fill-opacity="0.9">${escapeXml(igHandle)}</text>

  <rect x="756" y="1202" width="228" height="56" rx="28" fill="${colors.accent}" fill-opacity="0.14" stroke="${colors.accent}" stroke-width="2"/>
  <text x="870" y="1238" font-family="${escapeXml(fonts.body)}" font-size="25" font-weight="700" fill="${colors.accent}" text-anchor="middle">Desliza →</text>
</svg>`;
}

function buildBodySvg({ slideText, slideNum, totalSlides, igHandle, colors, fonts }) {
  const cleanText = cleanSlidePrefix(slideText);
  const len = cleanText.length;
  let fontSize = 48;
  let lineHeight = 68;
  let maxChars = 31;

  if (len > 180) {
    fontSize = 38;
    lineHeight = 54;
    maxChars = 38;
  } else if (len > 120) {
    fontSize = 42;
    lineHeight = 60;
    maxChars = 35;
  }

  const lines = wrapText(cleanText, maxChars);
  const totalHeight = lines.length * lineHeight;
  const startY = Math.max(360, Math.round((HEIGHT - totalHeight) / 2) + 10);

  const numLabel = `${String(slideNum).padStart(2, "0")} / ${String(totalSlides).padStart(2, "0")}`;

  const barTotalWidth = 340;
  const barFillWidth = Math.round((slideNum / totalSlides) * barTotalWidth);
  const lightMode = isLightColor(colors.background);

  const bgBottom = lightMode ? colors.background : "#190e2e";
  const cardFill = lightMode ? "#FFFFFF" : colors.primary;
  const cardFillOpacity = lightMode ? "1" : "0.34";
  const cardStrokeOpacity = lightMode ? "0.28" : "0.45";

  return `<?xml version="1.0" encoding="UTF-8"?>
<svg width="${WIDTH}" height="${HEIGHT}" viewBox="0 0 ${WIDTH} ${HEIGHT}" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="bodyBg" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="${colors.background}"/>
      <stop offset="100%" stop-color="${bgBottom}"/>
    </linearGradient>
  </defs>

  <rect width="${WIDTH}" height="${HEIGHT}" fill="url(#bodyBg)"/>

  <!-- Inner editorial card -->
  <rect x="56" y="64" width="${WIDTH - 112}" height="${HEIGHT - 128}" rx="36" fill="${cardFill}" fill-opacity="${cardFillOpacity}" stroke="${colors.secondary}" stroke-opacity="${cardStrokeOpacity}" stroke-width="2"/>

  <!-- Slide number -->
  <text x="108" y="154" font-family="${escapeXml(fonts.headings)}" font-size="44" font-weight="700" fill="${colors.accent}">${escapeXml(numLabel)}</text>

  <!-- Subtle decorative accent line -->
  <line x1="108" y1="196" x2="260" y2="196" stroke="${colors.accent}" stroke-width="4" stroke-linecap="round"/>

  <!-- Main slide body -->
  ${renderTextLines({
    lines,
    x: 108,
    startY,
    lineHeight,
    fontSize,
    fontFamily: fonts.body,
    fontWeight: "500",
    fill: colors.text,
  })}

  <!-- Minimalist footer with progress bar -->
  <line x1="108" y1="1156" x2="${WIDTH - 108}" y2="1156" stroke="${colors.text}" stroke-opacity="0.14" stroke-width="1.5"/>
  <text x="108" y="1218" font-family="${escapeXml(fonts.body)}" font-size="26" font-weight="600" fill="${colors.text}" fill-opacity="0.82">${escapeXml(igHandle)}</text>

  <rect x="${WIDTH - 108 - barTotalWidth}" y="1202" width="${barTotalWidth}" height="10" rx="5" fill="${colors.text}" fill-opacity="0.15"/>
  <rect x="${WIDTH - 108 - barTotalWidth}" y="1202" width="${barFillWidth}" height="10" rx="5" fill="${colors.accent}"/>
</svg>`;
}

function escapeRegExp(str) {
  return String(str).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function splitCtaText(cleanText, ctaKeyword) {
  const pattern = ctaKeyword
    ? new RegExp(`comenta\\s+["'“”]?${escapeRegExp(ctaKeyword.trim())}["'“”]?\\b`, "i")
    : /comenta\s+["'“”]?([A-ZÁÉÍÓÚÑ0-9_-]{2,})["'“”]?/i;

  const match = cleanText.match(pattern);
  if (!match || match.index === undefined) {
    return { headline: cleanText, subtext: "" };
  }

  const headline = cleanText
    .slice(0, match.index)
    .replace(/[\s,;:–—-]+$/g, "")
    .trim();

  let subtext = cleanText
    .slice(match.index + match[0].length)
    .replace(/^[\s,;:–—-]+/g, "")
    .trim();

  if (subtext === ".") subtext = "";

  return { headline, subtext };
}

function buildCtaSvg({ slideText, ctaKeyword, igHandle, colors, fonts }) {
  const cleanText = cleanSlidePrefix(slideText);
  const { headline, subtext } = splitCtaText(cleanText, ctaKeyword);

  const isLongHeadline = headline.length > 90;
  const hFontSize = isLongHeadline ? 42 : 48;
  const hLineHeight = isLongHeadline ? 58 : 66;
  const headlineLines = headline ? wrapText(headline, isLongHeadline ? 30 : 25) : [];

  const sFontSize = 32;
  const sLineHeight = 46;
  const subtextLines = subtext ? wrapText(subtext, 34) : [];

  const keywordText = ctaKeyword ? `Comenta ${ctaKeyword.toUpperCase()}` : "Escríbenos por DM";
  const btnWidth = Math.min(760, Math.max(460, keywordText.length * 26 + 110));
  const btnHeight = 96;
  const btnX = Math.round((WIDTH - btnWidth) / 2);

  const gapBeforeBtn = headlineLines.length > 0 ? 48 : 0;
  const gapAfterBtn = subtextLines.length > 0 ? 54 : 0;
  const headlineHeight = headlineLines.length * hLineHeight;
  const subtextHeight = subtextLines.length * sLineHeight;
  const totalBlockHeight = headlineHeight + gapBeforeBtn + btnHeight + gapAfterBtn + subtextHeight;

  const blockTop = Math.max(280, Math.round(250 + (880 - totalBlockHeight) / 2));
  const headlineStartY = blockTop + hFontSize * 0.85;
  const btnY = blockTop + headlineHeight + gapBeforeBtn;
  const subtextStartY = btnY + btnHeight + gapAfterBtn + sFontSize * 0.35;

  const lightMode = isLightColor(colors.background);
  const bgEdge = lightMode ? "#FFFFFF" : colors.primary;
  const btnTextColor = lightMode ? "#FFFFFF" : colors.background;

  return `<?xml version="1.0" encoding="UTF-8"?>
<svg width="${WIDTH}" height="${HEIGHT}" viewBox="0 0 ${WIDTH} ${HEIGHT}" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="ctaBg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="${bgEdge}"/>
      <stop offset="50%" stop-color="${colors.background}"/>
      <stop offset="100%" stop-color="${bgEdge}"/>
    </linearGradient>
    <radialGradient id="ctaGlow" cx="50%" cy="55%" r="55%">
      <stop offset="0%" stop-color="${colors.accent}" stop-opacity="0.14"/>
      <stop offset="100%" stop-color="${colors.background}" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <rect width="${WIDTH}" height="${HEIGHT}" fill="url(#ctaBg)"/>
  <rect width="${WIDTH}" height="${HEIGHT}" fill="url(#ctaGlow)"/>

  <!-- Highlighted accent border -->
  <rect x="48" y="48" width="${WIDTH - 96}" height="${HEIGHT - 96}" rx="36" fill="none" stroke="${colors.accent}" stroke-width="4"/>
  <rect x="64" y="64" width="${WIDTH - 128}" height="${HEIGHT - 128}" rx="28" fill="none" stroke="${colors.accent}" stroke-opacity="0.35" stroke-width="1.5"/>

  <!-- Kicker -->
  <text x="${WIDTH / 2}" y="190" font-family="${escapeXml(fonts.body)}" font-size="24" font-weight="700" letter-spacing="4" fill="${colors.accent}" text-anchor="middle">DA EL SIGUIENTE PASO</text>
  <line x1="${WIDTH / 2 - 70}" y1="220" x2="${WIDTH / 2 + 70}" y2="220" stroke="${colors.accent}" stroke-width="3"/>

  <!-- Headline before CTA button -->
  ${
    headlineLines.length > 0
      ? renderTextLines({
          lines: headlineLines,
          x: WIDTH / 2,
          startY: headlineStartY,
          lineHeight: hLineHeight,
          fontSize: hFontSize,
          fontFamily: fonts.headings,
          fontWeight: "700",
          fill: colors.text,
          textAnchor: "middle",
        })
      : ""
  }

  <!-- CTA Keyword Button -->
  <rect x="${btnX}" y="${btnY}" width="${btnWidth}" height="${btnHeight}" rx="48" fill="${colors.accent}"/>
  <text x="${WIDTH / 2}" y="${btnY + 60}" font-family="${escapeXml(fonts.body)}" font-size="36" font-weight="800" letter-spacing="1.5" fill="${btnTextColor}" text-anchor="middle">${escapeXml(keywordText)}</text>

  <!-- Subtext after CTA button -->
  ${
    subtextLines.length > 0
      ? renderTextLines({
          lines: subtextLines,
          x: WIDTH / 2,
          startY: subtextStartY,
          lineHeight: sLineHeight,
          fontSize: sFontSize,
          fontFamily: fonts.body,
          fontWeight: "400",
          fill: colors.text,
          textAnchor: "middle",
        })
      : ""
  }

  <!-- Footer -->
  <text x="${WIDTH / 2}" y="1195" font-family="${escapeXml(fonts.body)}" font-size="28" font-weight="600" fill="${colors.text}" fill-opacity="0.9" text-anchor="middle">${escapeXml(igHandle)}</text>
  <text x="${WIDTH / 2}" y="1238" font-family="${escapeXml(fonts.body)}" font-size="22" font-weight="400" fill="${colors.accent}" fill-opacity="0.95" text-anchor="middle">Te enviamos los detalles por mensaje directo</text>
</svg>`;
}

async function main() {
  const args = parseArgs(process.argv);

  const brandPath = path.join(PROJECT_ROOT, "data", "clients", args.client, "brand_config.json");
  if (!fs.existsSync(brandPath)) {
    throw new Error(`No se encontró brand_config.json en ${brandPath}`);
  }
  const brandConfig = JSON.parse(fs.readFileSync(brandPath, "utf-8"));

  const gridPath = resolveGridPath(args.client, args.date, args.grid);
  const grid = JSON.parse(fs.readFileSync(gridPath, "utf-8"));

  const item = (grid.items || []).find((entry) => entry.date === args.date);
  if (!item) {
    throw new Error(`No se encontró ninguna pieza para la fecha ${args.date} en ${gridPath}`);
  }

  const slides = Array.isArray(item.script_or_slides) ? item.script_or_slides : [];
  if (slides.length === 0) {
    throw new Error(`La pieza ${args.date} no tiene láminas en script_or_slides.`);
  }

  const outDir = args.outDir
    ? path.resolve(args.outDir)
    : path.join(PROJECT_ROOT, "output", "carousels", args.client, args.date);
  fs.mkdirSync(outDir, { recursive: true });

  const colors = brandConfig.visual_brand_kit?.colors || {
    primary: "#2d1b4e",
    secondary: "#6b3fa0",
    accent: "#d4af37",
    background: "#120a21",
    text: "#f8f5ff",
  };

  const typo = brandConfig.visual_brand_kit?.typography || {
    headings: "Playfair Display",
    body: "Inter",
  };

  const isMonoHeading = /mono|code|consolas|courier/i.test(typo.headings || "");
  const isSansHeading = /inter|sans|jakarta|grotesk|dm sans|roboto|poppins|montserrat/i.test(
    typo.headings || ""
  );

  const headingFallback = isMonoHeading
    ? "'DejaVu Sans Mono', 'Liberation Mono', monospace"
    : isSansHeading
    ? "'Liberation Sans', 'DejaVu Sans', Arial, sans-serif"
    : "'Liberation Serif', 'DejaVu Serif', Georgia, serif";

  const fonts = {
    headings: `'${typo.headings}', ${headingFallback}`,
    body: `'${typo.body}', 'Liberation Sans', 'DejaVu Sans', Arial, sans-serif`,
    isMonoHeading,
  };

  const igHandle = brandConfig.identity?.ig_handle || `@${args.client}`;
  const ctaKeyword = item.cta_keyword || "";
  const totalSlides = slides.length;

  const generatedFiles = [];

  const limit = args.onlyCover ? 1 : totalSlides;
  for (let idx = 0; idx < limit; idx++) {
    const slideNum = idx + 1;
    const slideText = slides[idx];

    let svg;
    if (idx === 0) {
      svg = buildCoverSvg({ slideText, igHandle, colors, fonts });
    } else if (idx === totalSlides - 1) {
      svg = buildCtaSvg({ slideText, ctaKeyword, igHandle, colors, fonts });
    } else {
      svg = buildBodySvg({ slideText, slideNum, totalSlides, igHandle, colors, fonts });
    }

    const fileName = `slide_${String(slideNum).padStart(2, "0")}.png`;
    const outPath = path.join(outDir, fileName);

    await sharp(Buffer.from(svg))
      .png({ quality: 95, compressionLevel: 6 })
      .toFile(outPath);

    generatedFiles.push(outPath);
  }

  console.log(
    JSON.stringify(
      {
        client: args.client,
        date: args.date,
        out_dir: outDir,
        slides_count: generatedFiles.length,
        files: generatedFiles,
      },
      null,
      2
    )
  );
}

main().catch((err) => {
  console.error(`Error renderizando carrusel: ${err.message}`);
  process.exit(1);
});
