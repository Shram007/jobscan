#!/usr/bin/env node
/*
 * build_letter.js - one-page cover letter .docx with the same header as the resume.
 *
 * Input : a JSON spec
 *   { "name": "...", "contact": "one line", "links": [{"label","url"}],
 *     "date": "December 1, 2026", "greeting": "Dear Acme hiring team,",
 *     "paragraphs": ["...", "..."], "closing": "Sincerely,", "signature": "..." }
 *   name, contact and links are normally copied from the base resume spec.
 * Output: a .docx (convert with docx2pdf.py and check it is 1 page)
 *
 * Usage:
 *   node build_letter.js --in letter.json --out "tailored/YourName_Acme_CoverLetter.docx"
 *   node build_letter.js --selftest
 *
 * Refuses dashes, double hyphens and literal asterisks, like build_resume.js.
 */

const fs = require("fs");
const { Document, Packer, Paragraph, TextRun, ExternalHyperlink, AlignmentType } = require("docx");

const FONT = "Calibri";
const SZ_NAME = 40, SZ_CONTACT = 17, SZ_BODY = 22; // half-points: 20pt, 8.5pt, 11pt
const PAGE = { width: 12240, height: 15840 };
const MARGIN = { top: 1080, bottom: 1080, left: 1260, right: 1260 };

function problems(spec) {
  const out = [];
  for (const k of ["name", "greeting", "paragraphs", "closing", "signature"]) {
    if (!spec[k] || (Array.isArray(spec[k]) && !spec[k].length)) out.push("missing " + k);
  }
  const text = [spec.greeting, ...(spec.paragraphs || []), spec.closing, spec.signature].join("\n");
  if (/[—–]|--/.test(text)) out.push("contains an em dash, en dash or double hyphen");
  if (/\*/.test(text)) out.push("contains a literal asterisk");
  const words = (spec.paragraphs || []).join(" ").split(/\s+/).filter(Boolean).length;
  if (words > 400) out.push("body is " + words + " words; keep it under 400");
  return out;
}

function para(text, opts = {}) {
  return new Paragraph({
    alignment: opts.align || AlignmentType.LEFT,
    spacing: { after: opts.after == null ? 200 : opts.after },
    children: [new TextRun({ font: FONT, size: opts.size || SZ_BODY, bold: !!opts.bold, text })],
  });
}

function header(spec) {
  const kids = [para(spec.name, { size: SZ_NAME, bold: true, align: AlignmentType.CENTER, after: 40 })];
  const line = [];
  if (spec.contact) line.push(new TextRun({ font: FONT, size: SZ_CONTACT, text: spec.contact }));
  (spec.links || []).forEach((l) => {
    line.push(new TextRun({ font: FONT, size: SZ_CONTACT, text: line.length ? " | " : "" }));
    line.push(new ExternalHyperlink({ link: l.url,
      children: [new TextRun({ font: FONT, size: SZ_CONTACT, text: l.label, style: "Hyperlink" })] }));
  });
  if (line.length) kids.push(new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 360 }, children: line }));
  return kids;
}

function build(spec) {
  const kids = header(spec);
  if (spec.date) kids.push(para(spec.date, { after: 240 }));
  kids.push(para(spec.greeting));
  spec.paragraphs.forEach((p) => kids.push(para(p)));
  kids.push(para(spec.closing, { after: 80 }));
  kids.push(para(spec.signature, { after: 0 }));
  return new Document({ sections: [{ properties: { page: { size: PAGE, margin: MARGIN } }, children: kids }] });
}

function selftest() {
  let n = 0;
  const check = (name, got, want) => {
    n += 1;
    if (JSON.stringify(got) !== JSON.stringify(want)) {
      console.log("FAIL " + name + ": got " + JSON.stringify(got) + " want " + JSON.stringify(want));
      process.exit(1);
    }
  };
  const ok = { name: "Your Name", greeting: "Dear Acme hiring team,", paragraphs: ["One.", "Two."],
               closing: "Sincerely,", signature: "Your Name" };
  check("clean spec", problems(ok), []);
  check("missing body", problems({ ...ok, paragraphs: [] }), ["missing paragraphs"]);
  check("em dash", problems({ ...ok, paragraphs: ["a — b"] }), ["contains an em dash, en dash or double hyphen"]);
  check("double hyphen", problems({ ...ok, closing: "Thanks --" }), ["contains an em dash, en dash or double hyphen"]);
  check("asterisk", problems({ ...ok, paragraphs: ["**bold**"] }), ["contains a literal asterisk"]);
  check("too long", problems({ ...ok, paragraphs: [Array(401).fill("w").join(" ")] }).length, 1);
  check("builds", build(ok) instanceof Document, true);
  console.log("SELFTEST PASSED (all " + n + " checks)");
}

function main() {
  const args = process.argv.slice(2);
  if (args.includes("--selftest")) return selftest();
  const get = (f) => { const i = args.indexOf(f); return i >= 0 ? args[i + 1] : null; };
  const inp = get("--in"), out = get("--out");
  if (!inp || !out) { console.error("usage: node build_letter.js --in letter.json --out letter.docx"); process.exit(2); }
  const spec = JSON.parse(fs.readFileSync(inp, "utf8"));
  const bad = problems(spec);
  if (bad.length) { console.error("REFUSED: " + bad.join("; ")); process.exit(1); }
  Packer.toBuffer(build(spec)).then((buf) => { fs.writeFileSync(out, buf); console.log("wrote " + out); });
}

main();
