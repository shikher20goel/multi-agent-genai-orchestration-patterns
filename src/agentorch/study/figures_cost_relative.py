"""Within-platform relative cost figure (reviewer comment on the log-scale
cost chart).

The released ``cost_per_1k.png`` puts a conversation-plus-action billing
model and a per-token billing model on one logarithmic axis, so the visual
gap between platforms reads as a performance difference. This figure removes
the shared axis: one panel per platform, linear scale, each pattern's cost
expressed as a multiple of that platform's leanest pattern. Nothing can be
read across panels, which is the point - only the within-platform ordering
is robust to the pricing assumption.

Reads ``figures/cost_ledger.csv`` (already produced by the seeded study) and
writes ``figures/cost_relative.png`` and ``figures/cost_relative.csv``. It
adds an output; it changes no existing one.

Usage: ``python -m agentorch.study.figures_cost_relative [--figures figures/]``.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

PATTERN_ORDER = [f"P{i}" for i in range(1, 8)]
BILLING = {"agentforce": "conversation-plus-action billing",
           "bedrock": "per-token billing"}


def relative_costs(ledger: pd.DataFrame) -> pd.DataFrame:
    """Per-(platform, pattern) mean cost as a multiple of the platform minimum."""
    agg = (ledger.groupby(["platform", "pattern"], as_index=False)
           ["mean_cost_units"].mean())
    agg["platform_min"] = agg.groupby("platform")["mean_cost_units"].transform("min")
    agg["relative_cost"] = agg["mean_cost_units"] / agg["platform_min"]
    return agg[["platform", "pattern", "mean_cost_units", "relative_cost"]]


def make_figure(rel: pd.DataFrame, out_path: Path) -> None:
    platforms = sorted(rel["platform"].unique())
    fig, axes = plt.subplots(1, len(platforms), figsize=(7.0, 2.6), sharey=False)
    for ax, platform in zip(axes, platforms):
        sub = rel[rel["platform"] == platform].set_index("pattern")
        ys = [float(sub.loc[p, "relative_cost"]) for p in PATTERN_ORDER]
        ax.bar(PATTERN_ORDER, ys, color="0.45", width=0.7)
        for x, y in enumerate(ys):
            ax.text(x, y, f"{y:.1f}x", ha="center", va="bottom", fontsize=7)
        ax.set_title(f"{platform} ({BILLING.get(platform, '')})", fontsize=9)
        ax.set_ylabel("cost relative to this platform's\nleanest pattern (x)", fontsize=8)
        ax.set_ylim(0, max(ys) * 1.15)
        ax.grid(True, axis="y", alpha=0.25, linewidth=0.4)
        ax.tick_params(labelsize=8)
    fig.tight_layout()
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Within-platform relative cost figure")
    ap.add_argument("--figures", default="figures/")
    args = ap.parse_args(argv)
    out = Path(args.figures)
    rel = relative_costs(pd.read_csv(out / "cost_ledger.csv"))
    rel.to_csv(out / "cost_relative.csv", index=False, float_format="%.6f")
    make_figure(rel, out / "cost_relative.png")
    print(rel.pivot(index="pattern", columns="platform", values="relative_cost").round(2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
