#!/usr/bin/env python3
# Reads the fit_<TAG>_<traces>_term<ON|OFF>.csv files written by run_lhfit.py, prints the step-9 tables for each run,
# saves one figure per run, and writes a comparison table of all runs.
# Usage:  python plot_results.py [folder]          (default: current folder)
import sys, os, glob
import numpy as np, pandas as pd
import matplotlib
matplotlib.use("Agg")                                   # no screen needed (cluster / terminal)
import matplotlib.pyplot as plt

folder = sys.argv[1] if len(sys.argv) > 1 else "."
files = sorted(glob.glob(os.path.join(folder, "fit_*_term*.csv")))
if not files:
    sys.exit(f"no fit_*_term*.csv files in {os.path.abspath(folder)}")

mad = lambda s_: 1.4826 * np.median(np.abs(s_ - np.median(s_)))
ests = {"h_size": "charge sum", "N": "fitted N (total)", "N_cam": "fitted N on camera", "light": "combined"}
summary = []

for path in files:
    name = os.path.basename(path)[:-4]                          # e.g. fit_taudavid_coupled_termON
    traces = "coupled" if "_coupled_" in name else "plain"
    term = "ON" if name.endswith("termON") else "OFF"
    RUN_LABEL = f"{'coupled' if traces == 'coupled' else 'uncoupled'} traces, fit with coupling term {term}"

    fit = pd.read_csv(path)
    use = fit[fit.valid & ~fit.N_lower_limit & (fit.N_true > 0)].copy()
    for c_ in ests:
        use[f"d_{c_}"] = np.log10(use[c_] / use.N_true)

    print("=" * 110)
    print("RUN:", RUN_LABEL, f"| {name}.csv | {len(use)} of {len(fit)} fitted events used (valid, not a lower limit)\n")
    if "edge" in use:
        print("fitted N on camera, log10(N_cam / N_true), by image position and saturation:")
        print(use.groupby(["edge", "saturated"])["d_N_cam"].agg(["count", "median", mad]).round(3), "\n")
    tab = use.groupby(["saturated", "model"]).agg(
        n=("N", "size"),
        size_bias=("d_h_size", "median"), size_scatter=("d_h_size", mad),
        N_bias=("d_N_cam", "median"), N_scatter=("d_N_cam", mad))
    print("log10(estimate / true PE)\n", tab.round(3), "\n")

    lx = np.log10(use.N_true.values)
    reg = {}
    for c_, lab in ests.items():
        b_, a_ = np.polyfit(lx, np.log10(use[c_].values), 1)
        resid = np.log10(use[c_].values) - (a_ + b_ * lx)
        reg[c_] = (a_, b_)
        print(f"{lab:20s}: log10(est) = {a_:+.3f} + {b_:.3f} * log10(N_true) | "
              f"overall bias {np.median(use[f'd_{c_}']):+.3f}, scatter {mad(use[f'd_{c_}']):.3f} | residual scatter {mad(resid):.3f}")

    fig, axs = plt.subplots(1, len(ests), figsize=(5.2 * len(ests), 5.2))
    xl = np.array([use.N_true.min() * 0.8, use.N_true.max() * 1.2])
    for ax_, (c_, lab) in zip(axs, ests.items()):
        ax_.scatter(use.N_true[~use.saturated], use[c_][~use.saturated], s=7, c="tab:blue", label="unsaturated")
        ax_.scatter(use.N_true[use.saturated], use[c_][use.saturated], s=7, c="tab:red", label="saturated")
        ax_.plot(xl, xl, "k--", lw=0.8, label="estimate = true")
        a_, b_ = reg[c_]
        ax_.plot(xl, 10**(a_ + b_ * np.log10(xl)), "g-", lw=1.5, label=f"fit: slope {b_:.2f}, int. {a_:+.2f}")
        ax_.set_xscale("log"); ax_.set_yscale("log")
        ax_.set_xlabel("true PE in camera"); ax_.set_ylabel(lab); ax_.set_title(lab)
        ax_.legend(fontsize=8)
    fig.suptitle(f"{RUN_LABEL}  ({len(use)} events)", fontsize=13, fontweight="bold")
    fig.tight_layout()
    png = os.path.join(folder, f"{name}.png")
    fig.savefig(png, dpi=130); plt.close(fig)
    print("saved figure:", png, "\n")

    # one row per run and group for the comparison table
    groups = {"all": use}
    for sat in (False, True):
        groups[f"{'saturated' if sat else 'unsaturated'}"] = use[use.saturated == sat]
        if "edge" in use:
            for ed in (False, True):
                groups[f"{'saturated' if sat else 'unsaturated'}, {'edge' if ed else 'inner'}"] = use[(use.saturated == sat) & (use.edge == ed)]
    for g, d in groups.items():
        summary.append(dict(traces=traces, term=term, group=g, n=len(d),
                            N_cam_bias=np.median(d.d_N_cam) if len(d) else np.nan,
                            N_cam_scatter=mad(d.d_N_cam) if len(d) > 1 else np.nan,
                            charge_bias=np.median(d.d_h_size) if len(d) else np.nan))

comp = pd.DataFrame(summary)
comp_path = os.path.join(folder, "comparison_all_runs.csv")
comp.round(4).to_csv(comp_path, index=False)
print("=" * 110)
print("COMPARISON, log10(N_cam / N_true): median (n events)")
piv = comp.assign(cell=comp.apply(lambda r: f"{r.N_cam_bias:+.3f} ({r.n})" if r.n else "-", axis=1)) \
          .pivot_table(index="group", columns=["traces", "term"], values="cell", aggfunc="first")
order = [g for g in ["all", "unsaturated", "unsaturated, inner", "unsaturated, edge",
                     "saturated", "saturated, inner", "saturated, edge"] if g in piv.index]
print(piv.loc[order].to_string())
print("\nsaved comparison table:", comp_path)
