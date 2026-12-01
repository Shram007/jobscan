"""Convert a resume .docx to PDF on this machine and report its page count.

LibreOffice (`soffice`) when it is on PATH (the cloud container has it); otherwise
Microsoft Word through COM, driven by a hidden PowerShell process (this Windows PC has
Word but no LibreOffice). Nothing opens on screen either way.

    python resume-tailor/scripts/docx2pdf.py tailored/YourName_Acme_SWE.docx [--outdir DIR]

Prints `pdf=<path> pages=<n>` and exits 0, or prints the error and exits 1.
"""
import argparse
import os
import shutil
import subprocess
import sys

NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW


def page_count(pdf):
    try:
        from pypdf import PdfReader
        return len(PdfReader(pdf).pages)
    except Exception:  # noqa: BLE001 -- pypdf missing or unreadable file
        return None


def via_soffice(docx, outdir):
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        return None
    subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", outdir, docx],
                   capture_output=True, timeout=120, creationflags=NO_WINDOW)
    pdf = os.path.join(outdir, os.path.splitext(os.path.basename(docx))[0] + ".pdf")
    return pdf if os.path.exists(pdf) else None


def via_word(docx, outdir):
    if os.name != "nt":
        return None
    pdf = os.path.join(outdir, os.path.splitext(os.path.basename(docx))[0] + ".pdf")

    def lit(s):  # PowerShell single-quoted literal
        return "'" + s.replace("'", "''") + "'"
    script = ("$ErrorActionPreference='Stop'; $w=New-Object -ComObject Word.Application; $w.Visible=$false; "
              "$w.DisplayAlerts=0; try { $d=$w.Documents.Open(%s,$false,$true); $d.SaveAs2(%s,17); "
              "$d.Close($false) } finally { $w.Quit() }" % (lit(docx), lit(pdf)))
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
                       capture_output=True, text=True, timeout=180, creationflags=NO_WINDOW)
    if r.returncode != 0:
        print(r.stderr.strip()[-500:], file=sys.stderr)
    return pdf if os.path.exists(pdf) else None


def convert(docx, outdir=None):
    docx = os.path.abspath(docx)
    outdir = os.path.abspath(outdir or os.path.dirname(docx))
    os.makedirs(outdir, exist_ok=True)
    return via_soffice(docx, outdir) or via_word(docx, outdir)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("docx")
    ap.add_argument("--outdir")
    a = ap.parse_args()
    if not os.path.exists(a.docx):
        print("no such file: %s" % a.docx)
        return 1
    pdf = convert(a.docx, a.outdir)
    if not pdf:
        print("PDF conversion failed: no soffice on PATH and Word could not convert it")
        return 1
    print("pdf=%s pages=%s" % (pdf, page_count(pdf)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
