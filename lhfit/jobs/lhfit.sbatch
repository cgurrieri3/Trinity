#!/bin/bash
#SBATCH -J lhfit
#SBATCH -A gts-aotte6
#SBATCH -q embers                     # free, but can be stopped if paid jobs need the node; use inferno (charged) only with your PI's OK
#SBATCH -N 1 --ntasks=1 --cpus-per-task=24
#SBATCH --mem=32G
#SBATCH -t 4:00:00
#SBATCH -o lhfit_%x_%j.out

module load anaconda3
eval "$(conda shell.bash hook)"
conda activate lhfit
cd "$SLURM_SUBMIT_DIR"
echo "job $SLURM_JOB_ID on $(hostname) | USE_COUPLING=$USE_COUPLING FIT_COUPLING=$FIT_COUPLING MAX_RUNS=$MAX_RUNS N_TEST=$N_TEST OUTDIR=$OUTDIR"
which python; python -c "import numpy, scipy, uproot; print('numpy', numpy.__version__, '| uproot', uproot.__version__)"
python -u run_lhfit.py
