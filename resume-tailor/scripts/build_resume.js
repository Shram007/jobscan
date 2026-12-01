#!/usr/bin/env node
/*
 * build_resume.js - deterministic resume builder for Your Name.
 *
 * Input : a JSON spec (see base/startup.json for the canonical shape)
 * Output: a .docx using the verified one-page US Letter layout recipe
 *
 * Usage:
 *   node build_resume.js --in spec.json --out "YourName_Company_SWE.docx"
 *
 * Layout recipe is fixed and verified. Do not tune it per job; if a tailored
 * resume runs to 2 pages the fix is to cut bullets, not to shrink the font.
 *
 * Bold: source strings may contain **markers**. They are split into real bold
 * TextRuns here, so the output file never contains literal asterisks.
 */

const fs = require("fs");
const path = require("path");
const {
  Document, Packer, Paragraph, TextRun, ExternalHyperlink,
  AlignmentType, TabStopType, LevelFormat, BorderStyle, convertInchesToTwip,
} = require("docx");

// ---------- layout constants (tightened 2026-08-14 for ~90% page fill) ----
const FONT = "Calibri";
const SZ_BODY = 19;     // half-points => 9.5pt
const SZ_NAME = 40;     // 20pt
const SZ_CONTACT = 17;  // 8.5pt
const SZ_HEADING = 21;  // 10.5pt
const SZ_TECH = 18;     // 9pt  (per-role Technologies line)
const RIGHT_TAB = 10944;
const PAGE = { width: 12240, height: 15840 };
const MARGIN = { top: 360, bottom: 360, left: 648, right: 648 };

// ---------- helpers ----------------------------------------------------------

/** Split "plain **bold** plain" into TextRuns, honouring the bold markers. */
function runs(text, opts = {}) {
  const base = { font: FONT, size: opts.size || SZ_BODY, color: opts.color || "000000" };
  const out = [];
  const parts = String(text).split(/(\*\*[^*]+\*\*)/g);
  for (const p of parts) {
    if (!p) continue;
    if (p.startsWith("**") && p.endsWith("**")) {
      out.push(new TextRun({ ...base, text: p.slice(2, -2), bold: true, italics: !!opts.italics }));
    } else {
      out.push(new TextRun({ ...base, text: p, bold: !!opts.bold, italics: !!opts.italics }));
    }
  }
  return out;
}

/** A " | "-separated run of hyperlinks, e.g. GitHub | Live Demo */
function linkRuns(links, size) {
  const out = [];
  links.forEach((l, i) => {
    if (i > 0) out.push(new TextRun({ font: FONT, size, text: " | " }));
    out.push(new ExternalHyperlink({
      link: l.url,
      children: [new TextRun({ font: FONT, size, text: l.label, style: "Hyperlink" })],
    }));
  });
  return out;
}

function sectionHeading(text) {
  return new Paragraph({
    spacing: { before: 48, after: 20 },
    border: { bottom: { style: BorderStyle.SINGLE, size: 6, color: "000000", space: 1 } },
    children: [new TextRun({ font: FONT, size: SZ_HEADING, bold: true, allCaps: true, text })],
  });
}

/** Entry header: "Company | Role" left, dates flush right via a real tab stop. */
function entryHeader(title, dates) {
  return new Paragraph({
    spacing: { before: 45, after: 4 },
    tabStops: [{ type: TabStopType.RIGHT, position: RIGHT_TAB }],
    children: [
      ...runs(title, { bold: true }),
      ...(dates ? [new TextRun({ font: FONT, size: SZ_BODY, text: `\t${dates}` })] : []),
    ],
  });
}

function bullet(text) {
  return new Paragraph({
    numbering: { reference: "resume-bullets", level: 0 },
    spacing: { before: 0, after: 4, line: 215 },
    indent: { left: convertInchesToTwip(0.22), hanging: convertInchesToTwip(0.14) },
    children: runs(text),
  });
}

// ---------- assembly ---------------------------------------------------------

function build(spec) {
  const children = [];

  children.push(new Paragraph({
    alignment: AlignmentType.CENTER,
    spacing: { after: 0 },
    children: [new TextRun({ font: FONT, size: SZ_NAME, bold: true, text: spec.name })],
  }));

  const contactKids = [new TextRun({ font: FONT, size: SZ_CONTACT, text: spec.contact + " | " })];
  contactKids.push(...linkRuns(spec.links || [], SZ_CONTACT));
  children.push(new Paragraph({
    alignment: AlignmentType.CENTER, spacing: { after: 20 }, children: contactKids,
  }));

  if (spec.summary) {
    children.push(sectionHeading("Summary"));
    children.push(new Paragraph({ spacing: { after: 20 }, children: runs(spec.summary) }));
  }

  for (const section of spec.sections || []) {
    children.push(sectionHeading(section.heading));
    for (const e of section.entries || []) {
      const titleKids = [...runs(e.title, { bold: true })];
      if (e.links && e.links.length) {
        titleKids.push(new TextRun({ font: FONT, size: SZ_BODY, text: " | " }));
        titleKids.push(...linkRuns(e.links, SZ_BODY));
      }
      // A titleless, dateless entry (the skills block) gets no header paragraph,
      // otherwise it burns a blank line of a very tight one-page budget.
      if (titleKids.length || e.dates) {
        children.push(new Paragraph({
          spacing: { before: 55, after: 8 },
          tabStops: [{ type: TabStopType.RIGHT, position: RIGHT_TAB }],
          children: [
            ...titleKids,
            ...(e.dates ? [new TextRun({ font: FONT, size: SZ_BODY, text: `\t${e.dates}` })] : []),
          ],
        }));
      }
      if (e.subtitle) {
        children.push(new Paragraph({
          spacing: { before: 0, after: 8 },
          children: runs(e.subtitle, { italics: true }),
        }));
      }
      // Special handling for skills section: split by ' | ' into separate paragraphs
      if (section.heading === "Technical Skills" || section.heading === "TECHNICAL SKILLS") {
        for (const b of e.bullets || []) {
          const skillLines = b.split(' | ');
          if (skillLines.length > 1) {
            // Multiple skill groups: each gets its own paragraph
            for (const line of skillLines) {
              children.push(bullet(line.trim()));
            }
          } else {
            // Single line: render normally
            children.push(bullet(b));
          }
        }
      } else {
        for (const b of e.bullets || []) children.push(bullet(b));
      }
      // Per-role technology line (resume-builder reference: 9pt italic gray,
      // placed after the bullets, prefixed with a bold-italic "Technologies:").
      if (e.tech) {
        children.push(new Paragraph({
          spacing: { before: 6, after: 10, line: 200 },
          indent: { left: convertInchesToTwip(0.22) },
          children: [
            new TextRun({ font: FONT, size: SZ_TECH, bold: true, italics: true,
                          color: "505050", text: "Technologies: " }),
            ...runs(e.tech, { size: SZ_TECH, italics: true, color: "505050" }),
          ],
        }));
      }
    }
  }

  return new Document({
    numbering: {
      config: [{
        reference: "resume-bullets",
        levels: [{
          level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT,
          style: { paragraph: { indent: { left: convertInchesToTwip(0.22), hanging: convertInchesToTwip(0.14) } } },
        }],
      }],
    },
    sections: [{
      properties: { page: { size: PAGE, margin: MARGIN } },
      children,
    }],
  });
}

// ---------- validation -------------------------------------------------------

const BANNED_PHRASES = [
  "responsible for", "worked on", "helped with", "assisted", "built and maintained",
  "mid-level",
];

function validate(spec) {
  const errs = [];
  const warns = [];
  const walk = [];
  const casingWalk = [];

  if (spec.summary) walk.push(["summary", spec.summary]);

  // Check for projects with fewer than 2 bullets
  for (const s of spec.sections || []) {
    if (s.heading === "Projects" || s.heading === "PROJECTS") {
      for (const e of s.entries || []) {
        const bulletCount = (e.bullets || []).length;
        if (bulletCount < 2) {
          errs.push(`${e.title}: projects must have minimum 2 bullets (has ${bulletCount})`);
        }
      }
    }
    for (const e of s.entries || []) {
      if (e.subtitle) walk.push([`${e.title} subtitle`, e.subtitle]);
      if (e.tech) { walk.push([`${e.title} technologies`, e.tech]);
                    casingWalk.push([`${e.title} technologies`, e.tech]); }
      if (/Skills/i.test(s.heading)) {
        (e.bullets || []).forEach((b, i) => casingWalk.push([`skills line ${i + 1}`, b]));
      }
      (e.bullets || []).forEach((b, i) => walk.push([`${e.title} bullet ${i + 1}`, b]));
    }
  }

  for (const [where, text] of walk) {
    const visible = text.replace(/\*\*/g, "");
    if (/[–—]|--/.test(visible)) {
      errs.push(`em/en dash or double hyphen in ${where}`);
    }
    const lower = visible.toLowerCase();
    for (const p of BANNED_PHRASES) {
      if (lower.includes(p)) errs.push(`banned phrase "${p}" in ${where}`);
    }
    if (where.includes("bullet") && visible.length > 200) {
      errs.push(`bullet over 200 chars (${visible.length}) in ${where}`);
    }
  }

  // Skills-list casing: every comma-separated item in a Skills bullet or a
  // per-role Technologies line starts with a capital (or a digit, or one of the
  // canonically-lowercase names below). Product names keep their own casing;
  // generic concepts get Title Case, so a line never mixes "PostgreSQL" with
  // "data pipelines". This is a hard error: a mixed-case line looks careless in
  // the one place a screener reads nothing but labels.
  const LOWER_OK = new Set([
    "iOS", "npm", "eBPF", "gRPC", "macOS", "pnpm", "yarn", "tRPC", "ndarray",
  ]);
  for (const [where, text] of casingWalk) {
    const visible = text.replace(/\*\*/g, "");
    const body = visible.includes(":") ? visible.slice(visible.indexOf(":") + 1) : visible;
    for (const raw of body.split(",")) {
      const item = raw.trim();
      if (!item) continue;
      const first = item.split(/[\s/(]/)[0];
      if (!first) continue;
      if (LOWER_OK.has(first)) continue;
      if (/^[a-z]/.test(first)) {
        errs.push(`lowercase skills item "${item}" in ${where}; use Title Case for concepts, canonical casing for product names`);
      }
    }
  }

  const architected = walk.filter(([, t]) => /architected/i.test(t)).length;
  if (architected > 1) warns.push(`"Architected" used ${architected} times; the rule is at most one`);

  return { errs, warns };
}

// ---------- cli --------------------------------------------------------------

function arg(flag, dflt) {
  const i = process.argv.indexOf(flag);
  return i > -1 ? process.argv[i + 1] : dflt;
}

(async () => {
  const inPath = arg("--in");
  const outPath = arg("--out");
  if (!inPath || !outPath) {
    console.error("usage: build_resume.js --in spec.json --out out.docx [--force]");
    process.exit(2);
  }

  const spec = JSON.parse(fs.readFileSync(inPath, "utf8"));
  const { errs, warns } = validate(spec);
  warns.forEach((w) => console.warn("WARN: " + w));
  if (errs.length) {
    errs.forEach((e) => console.error("ERROR: " + e));
    if (!process.argv.includes("--force")) {
      console.error("\nRefusing to build. Fix the spec, or pass --force to override.");
      process.exit(1);
    }
  }

  const buf = await Packer.toBuffer(build(spec));
  fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
  fs.writeFileSync(outPath, buf);
  console.log(`wrote ${outPath} (${buf.length} bytes), ${errs.length} errors, ${warns.length} warnings`);
})();
