#!/bin/sh
# Golden-output capture for filters.py. Any refactor must reproduce these
# byte-for-byte. Usage: sh golden/capture.sh <outdir>
set -e
OUT="$1"; mkdir -p "$OUT"
F=tests/fixtures/corpus.json
python3 filters.py --in $F --after 2026-01-01 --out "$OUT/a.json" --report "$OUT/a.txt" >/dev/null
python3 filters.py --in $F --after 2026-01-01 --strict-seniority --out "$OUT/b.json" --report "$OUT/b.txt" >/dev/null
python3 filters.py --in $F --after 2026-06-01 --seen ../seen-urls.txt --out "$OUT/c.json" --report "$OUT/c.txt" >/dev/null
python3 filters.py --in $F --after 2026-01-01 --dup-cap 1 --out "$OUT/d.json" --report "$OUT/d.txt" >/dev/null
