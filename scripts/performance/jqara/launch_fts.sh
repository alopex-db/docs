#!/bin/bash
set -e
# Main full-text caches only: p2.py eval (load_fts_cache) reads dt / fts_u / docs_text.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "$HERE" && . "${SR_VENV:-$HERE/venv}/bin/activate"
R="${SR_ROOT:-$HERE/work}"
mkdir -p "$R/logs/fts_cache" "$R/tmp/shards"
L=$R/logs/fts_cache
for spec in "sqlite fts_u main" "postgres docs_text main"; do
  set -- $spec
  nohup setsid python fts_cache.py $1 $2 $3 0 1 > $L/$1__$2.log 2>&1 < /dev/null &
done
for t in dt; do
  m=main
  for k in 0 1 2 3; do
    d=$R/tmp/shards/alopex_${t}_$k
    [ -d $d ] || cp -a $R/db/alopex_$t $d
    nohup setsid python fts_cache.py alopex $t $m $k 4 $(realpath $d) > $L/alopex__${t}_$k.log 2>&1 < /dev/null &
  done
done
sleep 5; ls $L
