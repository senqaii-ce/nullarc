#!/bin/bash
# Self-test of the recycler, no GPU needed: a clean run finds nothing; a damaged run finds the damage, writes STOP the
# way the E25 runner reads it, and records the right page, word count and byte lane.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $*"; exit 1; }

clang -O2 -Wall -Wextra -o "$T/recycler" "$HERE/recycler.c" || fail "build"
clang -O2 -Wall -Wextra -o "$T/recycler-hook" "$HERE/recycler.c" \
  '-DRECYCLE_HOOK(chunks,n,step)=do{if((step)==40){chunk_t*x=&(chunks)[((step)+3)%(n)];for(int j=0;j<8;j++)((uint8_t*)x->p)[4096*2+64+j*4+3]^=0xFF;}}while(0)' \
  || fail "build with the hook"

mkdir "$T/clean" "$T/hit"
"$T/recycler" "$T/clean" 64 256 5 8; code=$?
[ $code = 0 ] || fail "clean run exit $code"
[ -e "$T/clean/STOP" ] && fail "clean run wrote STOP"
passes=$(grep -c '"event":"pass"' "$T/clean/recycle.jsonl")
[ "$passes" -ge 2 ] || fail "clean run made $passes passes"
echo "clean: exit 0, $passes passes, no STOP"

"$T/recycler-hook" "$T/hit" 64 256 5 8; code=$?
[ $code = 3 ] || fail "damaged run exit $code"
grep -q '"event":"difference"' "$T/hit/STOP" || fail "STOP has no difference"
/usr/bin/python3 -I - "$T/hit/recycle-diff.json" <<'EOF' || fail "record"
import json, sys
r = json.load(open(sys.argv[1]))
assert r['source'] == 'recycler', r['source']
assert r['page'] == 2 and r['offset'] == 2 * 4096 + 64, (r['page'], r['offset'])
assert r['changed_words_in_page'] == 4, r['changed_words_in_page']
assert r['byte_lanes_32'] == '0x8', r['byte_lanes_32']
assert len(r['words']) == 4 and len(r['page_hex']) == 4096 * 2
print('damaged: exit 3, STOP written, page 2 offset 8256, 4 words, byte lane 3 only')
EOF

# the runner's own reader must see it
/usr/bin/python3 -I - "$T/hit" <<'EOF' || fail "runner reader"
import sys
from pathlib import Path
text = (Path(sys.argv[1]) / 'STOP').read_text()
assert '"event":"difference"' in text
print('runner reader: STOP is a difference')
EOF
echo PASS
