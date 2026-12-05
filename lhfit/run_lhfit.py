#!/usr/bin/env python3
# LHfit on the 20260924_taudavid CARE campaign: steps 0-7 + fit, no plots. Settings come from environment variables:
#   USE_COUPLING=1/0  FIT_COUPLING=1/0  MAX_RUNS=100|all  N_TEST=20|all  OUTDIR=<folder for results>
# Results: fit_taudavid_<traces>_term<ON|OFF>.csv (+ seeds, mask, events tables) in OUTDIR.
import os
def _env_bool(k, d): return os.environ.get(k, str(int(d))).strip().lower() in ("1", "true", "yes", "on")
def _env_int(k, d):
    v = os.environ.get(k, str(d)).strip().lower()
    return None if v in ("all", "none", "") else int(v)
OUTDIR = os.environ.get("OUTDIR", ".")
os.makedirs(OUTDIR, exist_ok=True); os.chdir(OUTDIR)


# ---- step 0: settings for the 20260924_taudavid campaign (NSB on, same CARE electronics as job 85) ----
import re, glob, os, time
import numpy as np, pandas as pd, awkward as ak, uproot
from scipy.interpolate import CubicSpline
from scipy.ndimage import uniform_filter1d
from scipy.linalg import cholesky, solve_triangular
from scipy.optimize import minimize

TRINITY     = os.environ.get("TRINITY", "/storage/cedar/cedar_cos/cos-lab-aotte6/cos-4a17118/Trinity/TrinityDemonstrator")   # Phoenix path
CAMPAIGN    = f"{TRINITY}/simdata/sofiadata/20260924_taudavid"
TAG         = "taudavid"                                     # used in every saved file name
RUNS        = sorted(glob.glob(f"{CAMPAIGN}/20260924_*_daro"))
MAX_RUNS    = _env_int("MAX_RUNS", 100)   # start with 100 runs (~300 triggered events); None = all 920 (~2,700 events, ~1.5 GB in memory)
MERGED      = f"{TRINITY}/DataAnalysis/MergedData/Output"
NOISE_NIGHT = "20261002"                                     # real Forced noise: only its camera/board-wide part is used now

GAIN      = 24.1      # ADC counts per PE (peak amplitude of one PE)
PED       = 313       # FADC pedestal in this CARE config
ADC_MAX   = 4096      # 12-bit clip level in CARE raw counts
N_FADC    = 200       # CARE FADC samples per trace
LIN_MAX   = 100.0     # PE: above this the response is non-linear -> treated as a lower limit
MODEL_ERR = 0.05      # fractional model error added to the variance
FULL_MIN_PIX = _env_int("FULL_MIN_PIX", 4)   # images with fewer cleaned pixels use the compact (round-spot) model

FIT_W = np.arange(-12, 68)   # samples around the rise time used in the fit
NW = len(FIT_W)

ADD_COMMON_MODE = True   # True: add the camera- and board-wide part of real noise (the sim's NSB is independent per pixel)
USE_COUPLING = _env_bool("USE_COUPLING", True)   # True: later steps use the coupled traces | False: the plain ones
FIT_COUPLING = _env_bool("FIT_COUPLING", True)   # True: the fit model includes the board/edge coupling term | False: plain light-only model
RUN_PARALLEL = True      # True: use multiprocessing to speed up the fits | False: run serially (for debugging)
FIX_MASK = True          # build the mask once (first run) and reuse it in all runs
SAVE_NPY = False         # True: save the trace arrays (large: ~0.5 GB each for all runs)

CORE_SIG, BND_SIG = 5.0, 2.5   # our cleaning (step 5): core and boundary thresholds in units of the charge noise

HALO_F = float(os.environ.get("HALO_F", 0.20))     # fraction of the light in the wide halo (0 = old model)
HALO_K = float(os.environ.get("HALO_K", 3))     # halo width = HALO_K x the core widths

def load_tree(files, name, nmax=300):
    out, got = [], 0
    for p in files:
        with uproot.open(p) as ff:
            if name not in ff or ff[name].num_entries == 0:
                continue
            sv = ff[name]["Events/Event/signalValue"].array(entry_stop=nmax - got, library="ak")
            out.append(ak.to_numpy(ak.to_regular(sv, axis=None)).astype(np.float32))
            got += len(out[-1])
        if got >= nmax:
            break
    return np.concatenate(out) if out else np.empty((0, 256, 512), np.float32)

print("runs found:", len(RUNS), "| using:", MAX_RUNS or len(RUNS))


# ---- step 1: read the triggered events straight from the CARE output of each run (traces + true PE + ISOG truth) ----
TRACE_BR = [f"vFADCTraces{k}" for k in range(256)]

def isog_table(rundir):
    f_ = sorted(glob.glob(f"{rundir}/ISOG/Tilt_*/*.txt"))
    if not f_:
        return None
    a = np.genfromtxt(f_[0], skip_header=2)
    return a[None, :] if a.ndim == 1 else a

def load_run(rundir):
    files = [p for p in sorted(glob.glob(f"{rundir}/CARE/Tilt_*/*.root")) if not p.endswith("_tdem.root")]
    if not files:
        return None, "no CARE root file"
    with uproot.open(files[0]) as r:
        se = r["Events/tSimulatedEvents"].arrays(["arrayTriggerBit", "energy"], library="np")
        trig = np.flatnonzero(np.asarray(se["arrayTriggerBit"]).astype(bool))
        if len(trig) == 0:
            return None, "no triggered events"
        a = r["Events/T0"].arrays(TRACE_BR + ["vPEInPixel"], library="np")
    raw_ = np.stack([np.stack([np.asarray(a[b][i]) for b in TRACE_BR]) for i in trig]).astype(np.int16)
    tpe_ = np.stack([np.asarray(a["vPEInPixel"][i])[-256:] for i in trig]).astype(np.int32)
    return dict(n_ent=len(se["energy"]), trig=trig, raw=raw_, tpe=tpe_, energy=np.asarray(se["energy"])[trig]), "ok"

runs = RUNS[:MAX_RUNS] if MAX_RUNS else RUNS
raws, tpes, info, skipped = [], [], [], {}
t_start = time.time()
for n_, d_ in enumerate(runs):
    try:
        res, why = load_run(d_)
    except Exception as e:
        res, why = None, f"read error ({type(e).__name__})"
    if why == "ok":
        tab = isog_table(d_)
        isog_ok = tab is not None and len(tab) == res["n_ent"] and tab.shape[1] >= 22   # row i <-> entry i only if counts agree
        for j, i in enumerate(res["trig"]):
            info.append(dict(run=os.path.basename(d_), entry=int(i), n_entries=res["n_ent"], care_energy=float(res["energy"][j]),
                             E_nu=float(tab[i, 10]) if isog_ok else np.nan, E_tau=float(tab[i, 21]) if isog_ok else np.nan,
                             isog_ok=isog_ok))
        raws.append(res["raw"]); tpes.append(res["tpe"])
    else:
        skipped[why] = skipped.get(why, 0) + 1
    if (n_ + 1) % 25 == 0 or n_ + 1 == len(runs):
        el = time.time() - t_start
        print(f"  runs {n_ + 1}/{len(runs)} | triggered events so far {sum(len(x) for x in raws)} | "
              f"{el:.0f} s elapsed, ~{el / (n_ + 1) * (len(runs) - n_ - 1):.0f} s left", flush=True)

raw = np.concatenate(raws); peT = np.concatenate(tpes).astype(float); ev_info = pd.DataFrame(info)
del raws, tpes

tail = raw[:, :, -40:].mean(axis=2, keepdims=True)                 # baseline from the last 40 samples (pulses sit at ~20-60)
pe = ((raw - tail) / GAIN).astype(np.float32)                      # PE, includes the simulated NSB
hi_sim = (raw >= ADC_MAX) | (pe > LIN_MAX)                         # saturated high or non-linear -> lower limit
lo_sim = raw <= 0                                                  # clipped at the floor -> dropped
audit = ((raw >= ADC_MAX) | (raw <= 0)).any(axis=2)                # trace has a clipped sample
n_ev, L = pe.shape[0], pe.shape[2]
ev_info["N_true"] = peT.sum(axis=1)

print("events:", n_ev, "| traces", pe.shape, "| skipped runs:", skipped or "none")
print("clipped traces:", int(audit.sum()), "| events with a clipped pixel:", int(audit.any(axis=1).sum()))
print("ISOG rows matched to CARE entries in", int(ev_info.isog_ok.sum()), "of", n_ev, "events")
pk = pe.max(axis=1).argmax(axis=1)
print("camera peak sample 5/50/95%:", np.percentile(pk, [5, 50, 95]).astype(int), "| peaks inside the baseline window:", int((pk >= L - 40).sum()))
m_ = ev_info.isog_ok.values
if m_.any():
    r_ = ev_info.care_energy[m_] / ev_info.E_tau[m_]
    print("CARE 'energy' / ISOG tau energy (GeV): median", float(np.median(r_)).__round__(5),
          "| log correlation", round(float(np.corrcoef(np.log10(ev_info.care_energy[m_]), np.log10(ev_info.E_tau[m_]))[0, 1]), 3))


# ---- step 2: pulse template (AGET 2025-12; identical to the campaign's pulse file, checked 2026-10-26) ----
PULSE_NS = [-400, -390, -380, -370, -360, -350, -340, -330, -320, -310, -300, -290, -280, -270, -260, -250, -240, -230, -220, -210,
            -200, -190, -180, -170, -160, -150, -140, -130, -120, -110, -100, -90, -80, -70, -60, -50, -40, -30, -20, -10,
            0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120, 130, 140, 150, 160, 170, 180, 190,
            200, 210, 220, 230, 240, 250, 260, 270, 280, 290, 300, 310, 320, 330, 340, 350, 360, 370, 380, 390,
            400, 410, 420, 430, 440, 450, 460, 470, 480, 490, 500, 510]
PULSE_AMP = [-0.002094, -0.001894, -0.001727, -0.001507, -0.001658, -0.002212, -0.002322, -0.002096, -0.001494, -0.000928,
             -0.000481, -0.000239, -7.5e-05, -0.000181, -0.000171, -0.00034, -0.000827, -0.001088, -0.001436, -0.001869,
             -0.001855, -0.001478, -0.001189, -0.001068, -0.001159, -0.000783, -0.000293, 0.000199, 0.000442, 0.000629,
             0.000293, -7.2e-05, -0.000766, -0.002055, -0.004242, -0.00644, -0.017344, -0.127832, -0.493943, -0.843964,
             -1, -0.873295, -0.616468, -0.381273, -0.224022, -0.120131, -0.044332, -0.002636, 0.005543, -0.014697,
             -0.054698, -0.099556, -0.127403, -0.135928, -0.129252, -0.109745, -0.080749, -0.047937, -0.01952, 0.000397,
             0.009624, 0.009421, 0.000353, -0.014792, -0.033186, -0.04912, -0.057772, -0.057445, -0.049094, -0.035497,
             -0.020468, -0.007188, 0.002336, 0.00667, 0.006079, 0.001611, -0.005437, -0.012948, -0.019551, -0.02316,
             -0.023214, -0.019602, -0.013648, -0.006772, -0.000723, 0.003294, 0.004982, 0.004143, 0.001526, -0.002151,
             -0.006566, -0.00995]
CARE_T, CARE_Y = np.array(PULSE_NS, float), -np.array(PULSE_AMP)
assert len(CARE_T) == 92 and np.isclose(CARE_Y.max(), 1.0), "unexpected pulse"
_TS = CARE_T / 10.0
_cs_T = CubicSpline(_TS, CARE_Y)

def Tfun(t):
    t = np.asarray(t, float)
    return np.where((t >= _TS[0]) & (t <= _TS[-1]), _cs_T(np.clip(t, _TS[0], _TS[-1])), 0.0)

tt = np.arange(-10, 40, 0.01); a_ = np.nonzero(Tfun(tt) >= 0.5)[0]
print("T(0) =", Tfun(0.0).round(3), "| FWHM =", round(tt[a_[-1]] - tt[a_[0]], 2), "samples", flush=True)


# ---- step 3/4: noise. The sim already has NSB (independent per pixel). Add only the camera/board-wide part of real
#      noise, then build sigma and the sample covariance from the sim's own light-free pixels ----
QUIET = slice(5, 225)
vf = load_tree(sorted(glob.glob(f"{MERGED}/{NOISE_NIGHT}/*.root")), "Forced", nmax=300)
xf = (np.median(vf[..., QUIET], axis=2, keepdims=True) - vf) / GAIN          # PE, pulses positive
bank = xf[..., QUIET.start:QUIET.start + L]
CM_CENTER = os.environ.get("CM_CENTER", "mean")
bank = bank - (np.mean if CM_CENTER == "mean" else np.median)(bank, axis=2, keepdims=True)
del vf, xf

# shared parts of the real noise: camera mean, and each board's mean minus the camera mean
_brd = np.arange(256) // 16
s2 = float(bank.var(axis=2).mean())                                            # real per-pixel variance
cm_cam = bank.mean(axis=1)                                                     # (n_noise, L)
cm_brd = bank.reshape(len(bank), 16, 16, -1).mean(axis=2) - cm_cam[:, None, :] # (n_noise, 16, L)
# these means still contain a little independent noise (s2/256, s2/16 - s2/256); scale it out so only the shared part is added
f_cam = np.sqrt(max(cm_cam.var() - s2 / 256, 0) / cm_cam.var())
f_brd = np.sqrt(max(cm_brd.var() - s2 * (1 / 16 - 1 / 256), 0) / cm_brd.var())
rng = np.random.default_rng(2)
pick = rng.integers(0, len(bank), n_ev)
if ADD_COMMON_MODE:
    cm_add = (f_cam * cm_cam[pick][:, None, :] + f_brd * cm_brd[pick][:, _brd, :]).astype(np.float32)
else:
    cm_add = np.zeros_like(pe)
print(f"real noise: per-pixel sigma {np.sqrt(s2):.3f} PE | shared part scale: camera {f_cam:.2f}, board {f_brd:.2f} | "
      f"common mode {'ADDED' if ADD_COMMON_MODE else 'not added'}")

pe_noisy = pe + cm_add                                                         # sim NSB + shared real noise (no coupling yet)
quiet = peT == 0                                                               # pixels that received no shower light

def pair_corr(x, q, n=40):
    # mean noise correlation between light-free pixels: same board / other boards
    same, other = [], []
    for e in range(min(n, len(x))):
        idx = np.flatnonzero(q[e]); C = np.corrcoef(x[e, idx])
        b = _brd[idx]; iu = np.triu_indices(len(idx), 1)
        sb = b[iu[0]] == b[iu[1]]
        same.append(C[iu][sb].mean()); other.append(C[iu][~sb].mean())
    return np.mean(same), np.mean(other)

s0, o0 = pair_corr(pe, quiet); s1, o1 = pair_corr(pe_noisy, quiet)
print(f"pixel-pair noise correlation  same board / other boards:  sim NSB only {s0:.3f} / {o0:.3f} | "
      f"after common mode {s1:.3f} / {o1:.3f} | real data ~0.15 / ~0.09")

# sigma per pixel and the sample covariance, from light-free pixels only
vt = pe_noisy.var(axis=2)
SIG = np.sqrt(np.where(quiet.sum(0) > 0, (vt * quiet).sum(0) / np.maximum(quiet.sum(0), 1), np.median(vt)))
ie, ip = np.nonzero(quiet)
sel = rng.choice(len(ie), size=min(15000, len(ie)), replace=False)
z = pe_noisy[ie[sel], ip[sel]] / SIG[ip[sel], None]
segs = np.concatenate([z[:, s:s + NW] for s in range(5, L - NW - 5, 13)])
C_noise = segs.T @ segs / len(segs)
_e, _V = np.linalg.eigh(C_noise); C_noise = (_V * np.clip(_e, 1e-3, None)) @ _V.T   # keep positive definite

def whiten_mat(keep):
    # L^-1 for the kept samples of one pixel (drop rows/cols of masked samples, then Cholesky)
    Ck = C_noise[np.ix_(keep, keep)]
    return solve_triangular(cholesky(Ck, lower=True), np.eye(int(keep.sum())), lower=True)

LINV = whiten_mat(np.ones(NW, bool))
print("sigma per pixel, PE (5/50/95):", np.percentile(SIG, [5, 50, 95]).round(3), "| real data ~0.57")
print("correlation at lag 1, 5, 20:", [round(float(np.mean(np.diag(C_noise, k)) / np.diag(C_noise).mean()), 2) for k in (1, 5, 20)])
print("noise-only chi2/ndf (should be 1.00):", round(float(((segs @ LINV.T)**2).sum(1).mean() / NW), 2))
pe_img = pe_noisy                                                              # step 4b replaces this if USE_COUPLING


# ---- step 4b: inject the board/neighbour coupling, keep both versions, choose which one the later steps use ----
from scipy.ndimage import convolve1d
KAP, D_, W_ = 0.025, 2.1, 1.0  # board coupling (fraction of charge), delay (samples), width of the delay box (samples)
KAPPA_EDGE = 0.006             # adjacent pixels, small and uncertain; 0 leaves it out

_pid = np.arange(256); _b, _k = _pid // 16, _pid % 16
_PX = ((_b % 4) * 4 + _k // 4).astype(int); _PY = ((_b // 4) * 4 + _k % 4).astype(int)
_pos4 = {(x, y): i for i, (x, y) in enumerate(zip(_PX, _PY))}
_NBR = np.array([[_pos4.get((x + dx, y + dy), -1) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))] for x, y in zip(_PX, _PY)])

RK = 15; _mk = np.arange(-RK, RK + 1)
lo_, hi_ = D_ - W_ / 2, D_ + W_ / 2
H = np.clip(np.minimum(_mk + 0.5, hi_) - np.maximum(_mk - 0.5, lo_), 0, None) / W_    # unit-sum kernel: delay D_, box W_

# the source is pe (light + simulated NSB, clipped by the ADC): real coupling also carries NSB
n_e = pe.shape[0]
_Pb = pe.reshape(n_e, 16, 16, -1)
delta = KAP * (_Pb.sum(2, keepdims=True) - _Pb).reshape(n_e, 256, -1)             # the other 15 pixels of the board
if KAPPA_EDGE:
    for j in range(4):
        nk = _NBR[:, j]
        delta += KAPPA_EDGE * pe[:, np.where(nk >= 0, nk, 0), :] * (nk >= 0)[None, :, None]
pe_c = (pe + convolve1d(delta, H, axis=-1, mode="constant")).astype(np.float32)
del delta, _Pb

pe_img_plain = pe_noisy.astype(np.float32)                                        # step 3's result (sim NSB + common mode)
pe_img_c = (pe_c + cm_add).astype(np.float32)                                     # same noise, plus coupling
if SAVE_NPY:
    np.save(f"pe_img_plain_{TAG}.npy", pe_img_plain); np.save(f"pe_img_coupled_{TAG}.npy", pe_img_c)
with open(f"coupling_params_{TAG}.txt", "w") as f_:
    f_.write(f"KAP={KAP} D={D_} W={W_} KAPPA_EDGE={KAPPA_EDGE} ADD_COMMON_MODE={ADD_COMMON_MODE}\n")
pe_img = pe_img_c if USE_COUPLING else pe_img_plain
print("later steps use the", "COUPLED" if USE_COUPLING else "PLAIN", "traces | max |coupled - plain| (PE):",
      float(np.abs(pe_img_c - pe_img_plain).max().round(2)), "| shape", pe_img.shape)


# ---- step 5: our own cleaning + Hillas seeds (the team's EventCleaning output only exists for job 85) ----
# --- camera geometry (exact/dict IPlotTools::FindBin) ---
pid = np.arange(256); board, kk = pid // 16, pid % 16
PX = ((board % 4) * 4 + kk // 4).astype(float)
PY = ((board // 4) * 4 + kk % 4).astype(float)
_pos = {(int(x), int(y)): i for i, (x, y) in enumerate(zip(PX, PY))}
NBR = np.array([[_pos.get((int(x) + dx, int(y) + dy), -1) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
                for x, y in zip(PX, PY)])

def any_nb(m):                                         # True where a pixel has a True 4-neighbour
    mp = np.concatenate([m, np.zeros((m.shape[0], 1), bool)], axis=1)
    return mp[:, NBR].any(axis=2)

# --- event time, charge and peak time per pixel ---
W = np.arange(-8, 21)                                  # charge window around the event time (samples)
A_W = Tfun(W).sum()                                    # one PE -> Q = 1

def window_traces(x, t_ev, Wn):
    idx = t_ev[:, None] + Wn[None, :]
    return np.take_along_axis(x, np.broadcast_to(idx[:, None, :], (x.shape[0], x.shape[1], len(Wn))), axis=2)

def charges_and_times(x, t_ev):
    wt = window_traces(x, t_ev, W)
    Qx = wt.sum(axis=2) / A_W
    ws = uniform_filter1d(wt, 3, axis=2)
    k = np.clip(ws.argmax(axis=2), 1, len(W) - 2)
    y0 = np.take_along_axis(ws, (k - 1)[..., None], 2)[..., 0]
    y1 = np.take_along_axis(ws, k[..., None], 2)[..., 0]
    y2 = np.take_along_axis(ws, (k + 1)[..., None], 2)[..., 0]
    den = y0 - 2 * y1 + y2
    d = np.where(np.abs(den) > 1e-9, 0.5 * (y0 - y2) / np.where(den == 0, 1, den), 0.0)
    return Qx, t_ev[:, None] + W[0] + k + np.clip(d, -0.5, 0.5)

# --- cleaning: charge around the time of the brightest pixel, core/boundary thresholds in units of the charge noise ---
sm = uniform_filter1d(pe_img, 3, axis=2)
pbest = sm.max(axis=2).argmax(axis=1)                                  # brightest pixel of each event
t_peak = sm[np.arange(n_ev), pbest].argmax(axis=1)
t_c = np.clip(t_peak - 2, -W[0], L - 1 - W[-1])                        # W starts 8 samples before
Q0, _ = charges_and_times(pe_img, t_c)
sigQ = SIG * np.sqrt(C_noise[:len(W), :len(W)].sum()) / A_W            # noise of Q per pixel, from the noise model
S = Q0 / sigQ[None, :]
core = S > CORE_SIG
bnd = S > BND_SIG
core2 = (core & any_nb(bnd)) | (S > 2 * CORE_SIG)                      # a core pixel needs a neighbour above boundary, unless very bright
mask = core2 | (bnd & any_nb(core2))
MASK_FILE = f"step5_mask_{TAG}_fixed.npy"
if FIX_MASK and os.path.exists(MASK_FILE):
    mask = np.load(MASK_FILE); print("using the fixed mask from", MASK_FILE)
    assert mask.shape == (n_ev, 256), "fixed mask was built for a different event set: delete it and rerun"
elif FIX_MASK:
    np.save(MASK_FILE, mask); print("saved this mask as the fixed mask:", MASK_FILE)
print(f"charge noise per pixel (median): {np.median(sigQ):.2f} PE | thresholds: core {CORE_SIG} sigma, boundary {BND_SIG} sigma")

# Hillas parameters of the cleaned image (seeds for the fit)
wq = np.where(mask, np.clip(Q0, 0, None), 0.0); sw = wq.sum(1)
with np.errstate(invalid="ignore", divide="ignore"):
    cx = (wq * PX).sum(1) / sw; cy = (wq * PY).sum(1) / sw
    sxx = (wq * (PX - cx[:, None])**2).sum(1) / sw; syy = (wq * (PY - cy[:, None])**2).sum(1) / sw
    sxy = (wq * (PX - cx[:, None]) * (PY - cy[:, None])).sum(1) / sw
psi = 0.5 * np.arctan2(2 * sxy, sxx - syy)
_dd = np.sqrt(((sxx - syy) / 2)**2 + sxy**2)
length = np.sqrt(np.clip((sxx + syy) / 2 + _dd, 0, None)); width = np.sqrt(np.clip((sxx + syy) / 2 - _dd, 0, None))
psi = np.nan_to_num(psi)

# --- event time from the cleaned pixels: rise, fall, and how long the light lasts ---
has_img = mask.any(1)
s_img = np.where(has_img[:, None], np.einsum("ept,ep->et", pe_img, mask.astype(float)), pe_img.sum(1))
s_img = uniform_filter1d(s_img, 3, axis=1)                    # summed trace of the cleaned pixels
above = s_img >= 0.5 * s_img.max(1, keepdims=True)
t_rise = above.argmax(1)                                      # first sample above half maximum
t_fall = L - 1 - above[:, ::-1].argmax(1)                     # last sample above half maximum
tau0 = np.clip(t_fall - t_rise + 1 - 4.4, 0, 50)              # spread beyond one photon's pulse (FWHM 4.4) -> fit start
t_ev = np.clip(t_rise, max(-W[0], -FIT_W[0]), L - 1 - max(W[-1], FIT_W[-1]))   # fit window = t_ev + FIT_W

# charge over the whole pulse: 8 samples before the rise to 20 after the fall
_t = np.arange(L)[None, :]
win = ((_t >= t_rise[:, None] - 8) & (_t <= t_fall[:, None] + 20)).astype(float)
Q = np.einsum("ept,et->ep", pe_img, win) / A_W
_, tpix = charges_and_times(pe_img, t_ev)                     # pixel peak times (seed for the time gradient v)

# --- starting values: position/shape from our Hillas; light and timing from the charges in the cleaned pixels ---
w_ = np.where(mask, Q, 0.0)
size = w_.sum(1)
with np.errstate(invalid="ignore", divide="ignore"):
    lax = (PX - cx[:, None]) * np.cos(psi)[:, None] + (PY - cy[:, None]) * np.sin(psi)[:, None]
    lm = (w_ * lax).sum(1) / size; tm = (w_ * tpix).sum(1) / size
    v = (w_ * (lax - lm[:, None]) * (tpix - tm[:, None])).sum(1) / (w_ * (lax - lm[:, None])**2).sum(1)
    clip_frac = (w_ * audit).sum(1) / size
v = np.where(np.isfinite(v), v, 0.0)
t0 = np.where(np.isfinite(tm - v * lm), tm - v * lm, t_ev.astype(float))

hil = pd.DataFrame(dict(size=size, npix=mask.sum(1), ec_npix=mask.sum(1), ec_size=sw,
                        cx=cx, cy=cy, psi=psi, length=length, width=width,
                        v=v, t0=t0, clip_frac=np.nan_to_num(clip_frac), ec_flag=np.where(has_img, 5, 0),
                        t_rise=t_rise, t_fall=t_fall, tau0=tau0))
hil["ok"] = (hil.ec_flag == 5) & (hil.npix >= 1)

# --- checks, against the true PE per pixel ---
lit = peT >= 5
print("events with an image:", int(has_img.sum()), "of", n_ev, "| to fit:", int(hil.ok.sum()),
      "| pixels per image 10/50/90%:", np.percentile(mask.sum(1)[has_img], [10, 50, 90]).astype(int))
print("pixels with >= 5 true PE that are in the mask:", f"{(mask & lit).sum() / max(lit.sum(), 1):.1%}",
      "| mask pixels with no true light (NSB only):", f"{(mask & (peT == 0)).sum() / max(mask.sum(), 1):.1%}")
print("full model (>= %d px): %d | compact: %d" % (FULL_MIN_PIX, int((hil.ok & (hil.npix >= FULL_MIN_PIX)).sum()),
                                                  int((hil.ok & (hil.npix < FULL_MIN_PIX)).sum())))
hil.to_csv(f"step5_seeds_{TAG}.csv", index_label="event")
np.save(f"step5_mask_{TAG}.npy", mask)
ev_info.to_csv(f"events_{TAG}.csv", index_label="event")
print("saved", f"step5_seeds_{TAG}.csv, step5_mask_{TAG}.npy, events_{TAG}.csv")
print("light duration beyond one photon (tau0, samples), 10/50/90%:",
      np.percentile(tau0[hil.ok], [10, 50, 90]).round(1), "| longer than 15:", int((tau0[hil.ok] > 15).sum()))


# ---- step 6: truth. Already loaded with the traces: peT (true PE per pixel), ev_info (run, entry, energies, N_true) ----
Qn, _ = charges_and_times(pe_img, t_ev)                          # charge in the same window
okp = (peT > 5) & ~audit
r_ = Qn[okp] / peT[okp]
print("events:", n_ev, "| true PE in camera 10/50/90%:", np.percentile(peT.sum(1), [10, 50, 90]).round(0))
print(f"pixel charge / true PE (unsaturated, >5 PE): median {np.median(r_):.3f} | "
      f"spread {1.4826 * np.median(np.abs(r_ - np.median(r_))):.3f} | correlation {np.corrcoef(Qn[okp], peT[okp])[0, 1]:.3f}")


ALPHA = float(np.mean(Tfun(np.arange(-10, 30, 1.0))**2))
PNAMES = ["N", "x0", "y0", "psi", "lp", "lm", "w", "v", "t0", "tau", "u"]   # v, u: time gradient along / across the image (samples per pixel)

# pulse for light arriving evenly over tau samples: T convolved with a box of width tau (same area as T, so mu stays PE)
_tg = np.arange(-40, 160, 0.05); _Cg = np.cumsum(Tfun(_tg)) * 0.05          # running integral of T
_C = lambda t: np.interp(t, _tg, _Cg, left=0.0, right=_Cg[-1])
def Ttau(t, tau):
    t = np.asarray(t, float)
    return Tfun(t) if tau < 0.05 else (_C(t) - _C(t - tau)) / tau
_SUB = (np.arange(4) + 0.5) / 4 - 0.5
SX, SY = [g.ravel() for g in np.meshgrid(_SUB, _SUB)]

# --- coupling: a delayed copy of each pixel's signal also shows up on the other pixels of its board and on its neighbours ---
# measured on real Forced data: ~2.5% of the charge on every other pixel of the board, ~0.6% extra on adjacent pixels,
# about 2 samples later. CARE does not simulate it. Set board = edge = 0 to switch the term off.
COUP_SCALE = float(os.environ.get("COUP_SCALE", 1.0))   # strength of the model's coupling term, 1 = the injected values
COUPLING = dict(board=0.025 * COUP_SCALE if FIT_COUPLING else 0.0, edge=0.006 * COUP_SCALE if FIT_COUPLING else 0.0, delay=2.1, width=1.0)
_tr = "COUPLED" if pe_img is globals().get("pe_img_c") else "PLAIN" if pe_img is globals().get("pe_img_plain") else "unknown"
print(f"traces in pe_img: {_tr} | fit coupling term: {'ON' if FIT_COUPLING else 'OFF'}")
if (_tr == "PLAIN") and FIT_COUPLING: print("  note: coupling term ON with PLAIN traces is the 'wrong correction' run (expect N about 18% low)")
def _taps(delay, width):
    mk = np.arange(-15, 16); lo, hi = delay - width / 2, delay + width / 2
    h = np.clip(np.minimum(mk + 0.5, hi) - np.maximum(mk - 0.5, lo), 0, None) / max(width, 1e-3)
    return mk[h > 1e-3], h[h > 1e-3]
_BRD = np.arange(256) // 16
_SAMEB = (_BRD[:, None] == _BRD[None, :]) & ~np.eye(256, dtype=bool)          # same board, other pixel
_ISNB = np.zeros((256, 256), bool)                                            # 4 edge neighbours
for _i in range(256):
    for _j in NBR[_i]:
        if _j >= 0: _ISNB[_i, _j] = True

def pixel_light(prm, px, py):
    N, x0, y0, psi, lp, lm, w, v, t0, tau, u = prm
    c, s = np.cos(psi), np.sin(psi)
    X = px[:, None] + SX[None, :] - x0; Y = py[:, None] + SY[None, :] - y0
    l = X * c + Y * s; tr = -X * s + Y * c
    def _g(l, tr, lp_, lm_, w_):
        return np.exp(-0.5 * (l / np.where(l >= 0, lp_, lm_))**2 - 0.5 * (tr / w_)**2) / (np.pi * w_ * (lp_ + lm_))
    dens = _g(l, tr, lp, lm, w) if HALO_F == 0 else \
    (1 - HALO_F) * _g(l, tr, lp, lm, w) + HALO_F * _g(l, tr, HALO_K * lp, HALO_K * lm, HALO_K * w)
    mu = N * dens.mean(axis=1)
    lc = (px - x0) * c + (py - y0) * s
    tc = -(px - x0) * s + (py - y0) * c
    return mu, t0 + v * lc + u * tc                                           # PE and pulse time of every pixel (2D time gradient)

def model_traces(prm, px, py, tj):                                            # light only (no coupling)
    mu, tp = pixel_light(prm, px, py)
    return mu, mu[:, None] * Ttau(tj[None, :] - tp[:, None], prm[9])

def model_coupled(prm, pxu, pyu, tj, Cmat, isel):
    # pixels pxu/pyu = fitted pixels plus the pixels whose coupled signal can reach them; isel = rows of the fitted ones
    mu, tp = pixel_light(prm, pxu, pyu)
    M = mu[:, None] * Ttau(tj[None, :] - tp[:, None], prm[9])
    if Cmat is not None:
        cpl = sum(h_ * mu[:, None] * Ttau(tj[None, :] - tp[:, None] - m_, prm[9]) for m_, h_ in zip(*_taps(COUPLING["delay"], COUPLING["width"])))
        return mu[isel], M[isel] + Cmat @ cpl
    return mu[isel], M[isel]

def select_pixels(hh, maskrow):
    dx, dy = PX - hh.cx, PY - hh.cy
    c, s = np.cos(hh.psi), np.sin(hh.psi)
    l = dx * c + dy * s; tr = -dx * s + dy * c
    inside = (l / (3 * max(hh.length, 1.0)))**2 + (tr / (3 * max(hh.width, 1.0)))**2 <= 1
    return inside | maskrow | any_nb(maskrow[None, :])[0]

LIMITS = {"N": (1.0, 2e5), "x0": (-6, 21), "y0": (-6, 21), "psi": (-np.pi, np.pi), "lp": (0.1, 30), "lm": (0.1, 30),
          "w": (0.1, 15), "v": (-15, 15), "u": (-15, 15), "vx": (-15, 15), "vy": (-15, 15), "sigma": (0.1, 10), "tau": (0.0, 50.0)}

def fit_event(x_ev, hi_row, lo_row, t_e, hh, maskrow, sig):
    selp = select_pixels(hh, maskrow)
    tj = t_e + FIT_W
    if selp.sum() < 3 or tj[0] < 0 or tj[-1] >= x_ev.shape[1]:
        return None
    S = x_ev[selp][:, tj]; px, py, sg = PX[selp], PY[selp], sig[selp]
    HI, DROP = hi_row[selp][:, tj], (hi_row | lo_row)[selp][:, tj]
    full_rows = ~DROP.any(axis=1)
    part = [(i, ~DROP[i], whiten_mat(~DROP[i]) if (~DROP[i]).sum() >= 2 else None) for i in np.flatnonzero(~full_rows)]
    n_kept = int(full_rows.sum()) * NW + sum(int(k.sum()) for _, k, _ in part)
    MU_FIX = [None]                                              # pass 2 freezes the variance here

    ks = np.flatnonzero(selp)                                    # fitted pixels, plus pixels whose coupled signal reaches them
    if COUPLING["board"] or COUPLING["edge"]:
        ku = np.flatnonzero(selp | _SAMEB[selp].any(0) | _ISNB[selp].any(0))
        Cmat = COUPLING["board"] * _SAMEB[np.ix_(ks, ku)] + COUPLING["edge"] * _ISNB[np.ix_(ks, ku)]
    else:
        ku, Cmat = ks, None
    isel = np.searchsorted(ku, ks); pxu, pyu = PX[ku], PY[ku]
    USEC = [False]                                               # the multi-start search runs without the coupling term (fast)
    iall = np.arange(len(ks))

    def nll(prm, return_chi2=False):
        if USEC[0]:
            mu, M = model_coupled(prm, pxu, pyu, tj, Cmat, isel)
        else:
            mu, M = model_coupled(prm, px, py, tj, None, iall)
        mv = mu if MU_FIX[0] is None else MU_FIX[0]
        s2 = sg**2 + ALPHA * mv + ALPHA * (MODEL_ERR * mv)**2
        R = S - M
        rw = R[full_rows] @ LINV.T
        chi2 = ((rw**2).sum(1) / s2[full_rows]).sum()
        out = 0.5 * chi2 + 0.5 * NW * np.log(s2[full_rows]).sum()
        for i, keep, Lw in part:
            if Lw is not None:
                c2 = ((Lw @ R[i, keep])**2).sum() / s2[i]
                chi2 += c2; out += 0.5 * c2 + 0.5 * keep.sum() * np.log(s2[i])
            out += 0.5 * (np.clip(LIN_MAX - M[i, HI[i]], 0, None)**2).sum() / s2[i]
        return chi2 if return_chi2 else out

    full = int(maskrow.sum()) >= FULL_MIN_PIX
    # time-gradient seed: weighted straight-line fit of each cleaned pixel's peak time against its x and y
    gx = gy = 0.0
    mp_ = np.flatnonzero(maskrow)
    if len(mp_) >= 3:
        sm_ = uniform_filter1d(x_ev[mp_][:, tj], 3, axis=1)
        tpk = tj[sm_.argmax(axis=1)].astype(float); wpk = np.sqrt(np.clip(sm_.max(axis=1), 1e-3, None))
        A_ = np.c_[np.ones(len(mp_)), PX[mp_] - hh.cx, PY[mp_] - hh.cy]
        coef = np.linalg.lstsq(A_ * wpk[:, None], tpk * wpk, rcond=None)[0]
        gx, gy = float(np.clip(coef[1], -14, 14)), float(np.clip(coef[2], -14, 14))
    N0 = max(hh["size"] * (1 + 2 * hh.clip_frac), 10.0)          # clipped charge is underestimated: start higher
    t00 = float(np.clip(t_e + 2, tj[0] + 1, tj[-1] - 1))         # t_e is the rise time; T peaks ~2 samples later
    if full:
        names = PNAMES
        expand = lambda q: np.asarray(q, float)
        cp_, sp_ = np.cos(hh.psi), np.sin(hh.psi)
        start = np.array([N0, hh.cx, hh.cy, hh.psi, max(hh.length, 0.5), max(hh.length, 0.5), max(hh.width, 0.3),
                          gx * cp_ + gy * sp_, t00, 0.0, -gx * sp_ + gy * cp_])
    else:
        names = ["N", "x0", "y0", "sigma", "t0", "tau", "vx", "vy"]                 # psi = 0, so v = gradient in x, u = in y
        expand = lambda q: np.array([q[0], q[1], q[2], 0.0, q[3], q[3], q[3], q[6], q[4], q[5], q[7]])
        start = np.array([N0, hh.cx, hh.cy, max(np.sqrt(max(hh.length, 0.3) * max(hh.width, 0.3)), 0.3), t00, 0.0, gx, gy])

    lims = dict(LIMITS, t0=(tj[0], tj[-1]))
    bnds = [lims[nm] for nm in names]
    N_floor = max(lims["N"][0], 0.5 * hh["size"])                # light can't be far below the charge already seen
    bnds[0] = (np.log(N_floor), np.log(lims["N"][1]))             # fit ln N
    g = lambda q: nll(expand(np.r_[np.exp(q[0]), q[1:]]))
    q0 = np.clip(np.r_[np.log(start[0]), start[1:]], [b[0] for b in bnds], [b[1] for b in bnds])

    lo_b, hi_b = np.array([b[0] for b in bnds]), np.array([b[1] for b in bnds])
    starts = []
    i_tau = names.index("tau")
    for tau_s in sorted({0.0, float(hh.tau0)}):                  # narrow pulse, and the spread measured in step 5
        for mult, sg0 in ((1.0, None), (3.0, 0.5), (10.0, 1.0)):  # brighter starts; wider spot for the compact model
            qs = q0.copy(); qs[0] += np.log(mult); qs[i_tau] = tau_s
            if not full and sg0 is not None:
                qs[3] = sg0
            starts.append(np.clip(qs, lo_b, hi_b))
    qz = q0.copy(); qz[i_tau] = 0.0                                              # one start without the time gradient, as before
    for nm in ("v", "u", "vx", "vy"):
        if nm in names: qz[names.index(nm)] = 0.0
    starts.append(np.clip(qz, lo_b, hi_b))
    runs = [minimize(g, qs, method="L-BFGS-B", bounds=bnds) for qs in starts]   # pass 1 from each start
    res = min(runs, key=lambda r_: r_.fun)                                      # keep the best
    USEC[0] = Cmat is not None                                                  # from here on the coupling term is in the model
    res = minimize(g, res.x, method="L-BFGS-B", bounds=bnds)                    # pass 1b: polish with the coupling term
    MU_FIX[0] = model_traces(expand(np.r_[np.exp(res.x[0]), res.x[1:]]), px, py, tj)[0]
    res = minimize(g, res.x, method="L-BFGS-B", bounds=bnds)                    # pass 2: variance frozen
    vals = np.r_[np.exp(res.x[0]), res.x[1:]]
    prm = expand(vals)
    N_cam = float(model_traces(prm, PX, PY, tj[:1])[0].sum())                   # light that lands on the 256 camera pixels

    out = {k_: prm[i] for i, k_ in enumerate(PNAMES)}
    if not full:
        out.update(psi=np.nan, sigma=prm[4])                                    # compact: v, u = time gradient in x, y
    out["at_floor"] = bool(vals[0] <= 1.05 * N_floor)
    out.update(model="full" if full else "compact", valid=bool(vals[0] > 1.05 * N_floor), nfit_pix=int(selp.sum()),
               n_sat_samples=int(HI.sum()), chi2ndf=nll(prm, True) / max(n_kept - len(names), 1),
               N_cam=N_cam, cam_frac=N_cam / prm[0])
    return out

def fit_events(x, hi_x, lo_x, t_evx, hilx, maskx, sig, events, label="", every=5):
    rows, t_start, n_tot = [], time.time(), len(events)
    for i, e_ in enumerate(events):
        r = fit_event(x[e_], hi_x[e_], lo_x[e_], int(t_evx[e_]), hilx.iloc[e_], maskx[e_], sig)
        if r is not None:
            r["event"] = int(e_); rows.append(r)
        if (i + 1) % every == 0 or i + 1 == n_tot:
            el = time.time() - t_start
            print(f"{label}{i + 1}/{n_tot} events | {el:.0f} s elapsed | about {el / (i + 1) * (n_tot - i - 1):.0f} s left", flush=True)
    return pd.DataFrame(rows)

print("alpha =", round(ALPHA, 3), "| coupling term:", COUPLING)

# ---- optional light-arrival profile: "box" (default) or "exp" (fast start, exponential tail) ----
TIME_PROFILE = os.environ.get("TIME_PROFILE", "exp").strip().lower()
if TIME_PROFILE == "exp":
    from scipy.signal import lfilter
    _dt = 0.05
    _tg2 = np.arange(-40, 300, _dt)
    _Tg2 = Tfun(_tg2)
    def Ttau(t, lam):
        t = np.asarray(t, float)
        if lam < 0.05:
            return Tfun(t)
        a = np.exp(-_dt / lam)
        return np.interp(t, _tg2, lfilter([1 - a], [1, -a], _Tg2), left=0.0, right=0.0)
print(f"time profile: {TIME_PROFILE} | full model from {FULL_MIN_PIX} cleaned pixels", flush=True)

# ---- parallel fit ----
import multiprocessing as mp
try:
    from threadpoolctl import threadpool_limits
except ImportError:
    threadpool_limits = None
N_PROC = int(os.environ.get("SLURM_CPUS_PER_TASK", max(1, (os.cpu_count() or 2) - 1)))

def _fit_one(e_):
    r = fit_event(pe_img[e_], hi_sim[e_], lo_sim[e_], int(t_ev[e_]), hil.iloc[e_], mask[e_], SIG)
    if r is not None:
        r["event"] = int(e_)
    return r

def fit_events_parallel(events, n_proc=N_PROC, label="CARE "):
    events = list(events); rows, t0_ = [], time.time()
    ctx = mp.get_context("fork")
    lim = threadpool_limits(limits=1) if threadpool_limits else None
    try:
        with ctx.Pool(n_proc) as pool:
            for k, r in enumerate(pool.imap_unordered(_fit_one, events, chunksize=1), 1):
                if r is not None:
                    rows.append(r)
                if k % 10 == 0 or k == len(events):
                    el = time.time() - t0_
                    print(f"{label}{k}/{len(events)} events | {el:.0f} s elapsed | about {el / k * (len(events) - k):.0f} s left", flush=True)
    finally:
        if lim is not None: lim.restore_original_limits()
    return pd.DataFrame(rows).sort_values("event").reset_index(drop=True)

# ---- fit ----
N_TEST = _env_int("N_TEST", None)
events_to_fit = np.flatnonzero(hil.ok)[:N_TEST] if N_TEST else np.flatnonzero(hil.ok)
cost = hil.npix.values[events_to_fit] * np.log1p(hil["size"].values[events_to_fit])
events_to_fit = events_to_fit[np.argsort(-cost)]                 # biggest images first: shorter tail
print(f"fitting {len(events_to_fit)} events with {N_PROC} processes", flush=True)
fit = fit_events_parallel(events_to_fit)
fit = fit.join(hil.add_prefix("h_"), on="event")
fit = fit.join(ev_info.add_prefix("ev_"), on="event")
fit["N_true"] = peT.sum(axis=1)[fit.event.values]
fit["saturated"] = fit.n_sat_samples > 0
fit["N_lower_limit"] = fit.N > 1e5
fit["light"] = np.where(fit.valid, fit.N_cam, fit.h_size)
fit["edge"] = fit.h_cy >= 12.5
fit["failed"] = fit.N_cam <= 0.5 * fit.h_size        
print(f"fitted {len(fit)} events | valid {fit.valid.mean():.0%} | median chi2/ndf {fit.chi2ndf.median():.2f} | "
      f"lower limits {int(fit.N_lower_limit.sum())} | edge images {fit.edge.mean():.0%} | failed fits {int(fit.failed.sum())}")
print(fit.model.value_counts().to_string())
run_name = f"{'coupled' if USE_COUPLING else 'plain'}_term{'ON' if FIT_COUPLING else 'OFF'}" + os.environ.get("RUN_SUFFIX", "")
fit.to_csv(f"fit_{TAG}_{run_name}.csv", index=False)
print("saved", os.path.abspath(f"fit_{TAG}_{run_name}.csv"), flush=True)