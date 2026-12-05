#!/bin/bash
# Submits the four fit runs into a NEW folder:  lhfit_results/<RUN_ID>/   with the job logs in   <RUN_ID>/logs/
# Run #3 (coupled, term on) goes first because it builds the fixed mask in that folder; the other three wait for it.
# Usage (from the folder with run_lhfit.py and lhfit.sbatch):
#   RUN_ID=v2_exp_fm4 FULL_MIN_PIX=4 TIME_PROFILE=exp MAX_RUNS=all N_TEST=all bash submit_all.sh
# Without RUN_ID the folder is named by date and time, e.g. 20261102_1315.
BASE=${BASE:-/storage/scratch1/8/cgurrieri3/lhfit_results}
RUN_ID=${RUN_ID:-$(date +%Y%m%d_%H%M)}
OUT=$BASE/$RUN_ID
LOGS=$OUT/logs
if [ -e "$OUT" ]; then echo "folder $OUT already exists: pick another RUN_ID"; exit 1; fi
mkdir -p "$LOGS"                                   # Slurm does not create the log folder itself

# record what was run, so every folder explains itself
cp run_lhfit.py lhfit.sbatch "$OUT/"
{
  echo "run id:        $RUN_ID"
  echo "submitted:     $(date)"
  echo "MAX_RUNS=${MAX_RUNS:-100} N_TEST=${N_TEST:-all} FULL_MIN_PIX=${FULL_MIN_PIX:-default} TIME_PROFILE=${TIME_PROFILE:-default} RUN_SUFFIX=${RUN_SUFFIX:-}"
} > "$OUT/settings.txt"

COMMON="ALL,OUTDIR=$OUT,MAX_RUNS=${MAX_RUNS:-100},N_TEST=${N_TEST:-all}"
j3=$(sbatch --parsable -J run3_coupled_termON -o "$LOGS/%x_%j.out" --export=$COMMON,USE_COUPLING=1,FIT_COUPLING=1 lhfit.sbatch)
echo "run #3 submitted: $j3" | tee -a "$OUT/settings.txt"
for s in "run2_coupled_termOFF 1 0" "run1_plain_termOFF 0 0" "run4_plain_termON 0 1"; do
  set -- $s
  j=$(sbatch --parsable --dependency=afterok:$j3 -J $1 -o "$LOGS/%x_%j.out" --export=$COMMON,USE_COUPLING=$2,FIT_COUPLING=$3 lhfit.sbatch)
  echo "$1 submitted: $j (waits for $j3)" | tee -a "$OUT/settings.txt"
done
echo "results: $OUT"
echo "logs:    $LOGS"