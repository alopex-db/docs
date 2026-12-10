#!/bin/bash
# Whole-pool run: build -> eval -> latency -> sizes, each step logged; continue to next step only if previous OK.
# Usage: [SR_ROOT=<work dir>] [PG_MWM=768MB] bash p2_run.sh [MODEL]
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "$HERE" && . "${SR_VENV:-$HERE/venv}/bin/activate"
R="${SR_ROOT:-$HERE/work}"; m=${1:-ruri-v3-30m}; mkdir -p "$R/logs"; L=$R/logs/p2_${m}
for st in build eval latency sizes; do
  echo "$(date "+%F %T %Z") step $st start; $(uptime)" | tee -a ${L}_run.log
  python3 -u p2.py "$m" $st > ${L}_${st}.log 2>&1; rc=$?
  echo "$(date "+%F %T %Z") step $st rc=$rc; $(uptime)" | tee -a ${L}_run.log
  [ $rc -ne 0 ] && { echo "P2_FAIL $st" | tee -a ${L}_run.log; exit $rc; }
done
echo "$(date "+%F %T %Z") P2_DONE" | tee -a ${L}_run.log
