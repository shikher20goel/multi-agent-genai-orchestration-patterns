# Trace windows

`burstgpt_v1_windows.json` holds eight fixed windows of consecutive inter-arrival gaps derived
from the public BurstGPT trace. It is the only trace-derived data in this repository and
contains timing gaps only: no prompts, responses, token counts or identifiers.

- **Source:** `data/BurstGPT_1.csv` from https://github.com/HPMLL/BurstGPT
- **Citation:** Y. Wang et al., "BurstGPT: A Real-World Workload Dataset to Optimize LLM Serving
  Systems," KDD 2025, doi:10.1145/3711896.3737413
- **Licence of the source and of this derived file:** Creative Commons Attribution 4.0
  International (CC BY 4.0), https://creativecommons.org/licenses/by/4.0/
- **Changes made:** eight windows of 5,000 consecutive requests were selected at evenly spaced
  positions, timestamps (one-second resolution) were displaced uniformly within their second
  with a fixed seed, and inter-arrival gaps were taken. The file records the SHA-256 of the
  source file, the start row of every window and the jitter seed.
- **Regenerate:** `python -m scripts.extract_trace_windows path/to/BurstGPT_1.csv`

The windows were fixed before any study outcome was computed, and the manuscript reports all
eight. `agentorch.rig.tracereplay` rescales each window by one constant to a condition's
offered rate; see its docstring for what the replay is not.
