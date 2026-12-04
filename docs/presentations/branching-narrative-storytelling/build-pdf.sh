#!/bin/bash
# Rebuild Branching-Narrative-Storytelling.pdf from index.html (uses Google Chrome, no server).
cd "$(dirname "$0")"
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --disable-gpu --no-pdf-header-footer \
  --virtual-time-budget=15000 --user-data-dir="${TMPDIR:-/tmp}/deck-pdf-chrome" \
  --print-to-pdf="$PWD/Branching-Narrative-Storytelling.pdf" "file://$PWD/index.html?pdf" 2>/dev/null
ls -l Branching-Narrative-Storytelling.pdf
