# LHfit: waveform-likelihood reconstruction for the Trinity Demonstrator

Christian Gurrieri, Event Reconstruction subteam. Method after Abe et al. 2024 (LST-1).
**Results are from simulation only** (David's `20260924_taudavid` CARE campaign, 3,617 triggered events).

## Layout
| Path | Contents |
|---|---|
| `run_lhfit.py` | v3 fit |
| `load_care_traces.py` | Stand-alone CARE trace loader |
| `jobs/` | Job scripts |
| `notebooks/` | Analysis and energy-model notebooks |

## v3 fit model
- 2D time gradient (v along the image, u across), exponential arrival-time profile, full model from 4 cleaned pixels (compact round spot below that), fit in ln N.
- Image halo: (1 - f) Gaussian + f Gaussian with k times the widths; `HALO_F = 0.20`, `HALO_K = 3`.
- Real-noise common mode centred by mean (`CM_CENTER=mean`).
- Coupling term fixed, not fitted (board 0.025, edge 0.006, delay 2.1 samples), scaled by `COUP_SCALE`.

## Results
Light, median log10(N_cam / N_true):

| Run | Bias | Scatter |
|---|---|---|
| Plain traces, coupling term off | -0.008 | 0.024 |
| Coupled traces, term off | +0.059 | 0.039 |
| Coupled traces, term on | -0.007 | 0.025 |
| Plain traces, term on | -0.100 | 0.040 |

Energy (log10 E_tau, boosted trees on 14 fit outputs, mean over 5 run-based test sets):
- Resolution 0.178 +/- 0.010 dex (x1.51), compared with 0.342 +/- 0.014 dex from light alone.
- Bias within +/-0.12 dex over 10-250 PeV.
- Error-bar coverage 0.70 +/- 0.02 (target 0.68).

## Using on real data (not yet done)
- Quote N with `HALO_F` = 0 and 0.20 as a systematic range (about 3-4%).
- Set `COUP_SCALE = S_min / 0.86`, where S_min is the chi2 minimum of a strength scan (bright-third median).
- Run a sim-vs-real feature check before applying the energy model.

## Caveats
- NMax and E_tau behave identically in this simulation, so the energy resolution is likely optimistic.
- One campaign; real noise from one night only.

## Paths
Code and notebooks may contain paths under `/storage/scratch1/8/cgurrieri3/` (Phoenix). Edit these before running elsewhere.
Data files are not tracked.

## Open items
- Noise comparison across nights, then coupling scan and v3 on real events.
- Direction reconstruction (needs true shower direction in camera coordinates).
- Classification on real background events.
