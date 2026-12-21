# Memo: AI compute box for the microscope copilot (proposal notes)

2026-12-21. Notes for the funding proposal.

## Decision
Propose an **AMD Ryzen AI Halo** developer platform (Ryzen AI Max+ 395, 128 GB unified memory) as a separate,
network-only AI box. The lab PC stays the instrument workstation: gxsm4, three 4K screens, storage.

## Why a separate box
- **Protects the live instrument PC.** Large models would compete for memory with gxsm4 and GNOME Shell, and
  memory-pressure kills of gxsm4 have already happened on this machine. The AI box can be updated and rebooted at
  any time, even in the middle of a scan.
- **No code changes to switch.** The copilot reaches models over HTTP. The model and host are a JSON entry in
  `recognition/tasks.local.json`, so the box can be replaced or a second one added without code changes.
- **Shareable** with other instruments on the instrument network later.

## Why the Halo
- **All open source and Debian-native.** The GPU driver is in the mainline kernel, Mesa Vulkan and ROCm are open,
  ROCm libraries are in Debian trixie, and llama.cpp runs with no proprietary driver.
- **Capacity.** 128 GB holds a ~120B planner (gpt-oss-120b, ~50 tokens/s) and a 27–35B vision model at the same
  time. That is a large step up from gemma3:12b on the 16 GB GPU now shared with the GUI.
- **Speed is enough.** About 59 TFLOPS FP16, against roughly 125 dense FP16 for the GB10 (its "1 PFLOP" is sparse
  FP4). Text generation is equally fast on both because memory bandwidth is the same: 256 vs 273 GB/s. Reading the
  prompt and image is 3–4× slower than the GB10, about 5–15 s for a CO check. That is fine at scan cadence
  (minutes per scan).
- **Price.** About $4,000 against $5,000–7,000 for GB10 boxes.

## Alternatives considered
| Option | Why not |
|---|---|
| NVIDIA DGX Spark / GB10 | Faster prefill and training, but runs NVIDIA's Ubuntu (DGX OS) with closed CUDA; no Debian path |
| 192 GB Halo ("next" Halo, $7,299) | Same speed, only more capacity; not needed below ~120 GB models |
| Tenstorrent QuietBox 2 ($9,999) | Fully open stack, but expensive, and new vision models are supported later |
| Intel Arc Pro B60 GPUs in a tower | Open stack, but models split across 24 GB GPUs, high power, needs a host PC |
| Mac Studio | macOS |

## Budget lines (quote current prices; memory-driven price swings in 2026)
- **AMD Ryzen AI Halo Developer Platform - Linux OS: $3,999.99** (Micro Center, checked 2026-12-21;
  [listing](https://www.microcenter.com/product/711961/amd-ryzen-ai-halo-developer-platform-linux-os)).
  SKU 049643, Mfr part RAH-001 LINUX OS. Ryzen AI Max+ 395 (3.0 GHz), 128 GB LPDDR5X-8000, Radeon 8060S,
  2 TB SSD, 10GbE, WiFi 7, Bluetooth 5.4, Linux OS. Baseline price for the PO; procurement buys through
  its own vendors / contractors.
- Model storage: the 2 TB included is enough to start (a 120B planner ~60 GB plus a few vision models ~20–30 GB
  each); an extra NVMe is optional later.
- UPS: already available, no cost.
- Network: short cable to the existing 2.5G switch (the box has 10 GbE).
- Setup effort: 1–2 days.

## Setup plan
- **Network:** isolated 2.5G instrument network 192.168.40.x. Give the box a fixed IP away from the instrument
  devices (the coarse controller is .10). There is no internet access, so copy models from the lab PC, and allow a
  temporary route for updates.
- **OS:** Debian 13 with kernel ≥ 6.18.4 for full GPU memory. Use the TTM pages_limit setting, not the BIOS split.
- **Software:**
  - llama.cpp or ollama over Vulkan, with Mesa from backports
  - a systemd wait for the GPU at boot, so llama.cpp doesn't silently fall back to the CPU
  - ROCm in a container if needed
- **Security:** model servers have no real authentication, so bind them to the instrument network only, use a
  firewall, and accept connections from the lab PC only.

## What it enables
- Better CO-tip and tip-state judgements from larger vision models, for every scan and later also during scans.
- Planning and discussion with a ~120B model locally, with no cloud and no load on the instrument PC's GPU.
- Steering in plain language, typed or spoken (local Whisper speech-to-text), turned into the copilot's exact
  commands. Example: "tip's fuzzy, sharpen it somewhere clean, then jump and keep searching" becomes
  `stop; tune; hyperjump; continue`. A small local model (4-12B, possible today) handles clear requests. A ~100B
  model on the box also resolves context: "that ribbon pair from this morning", "same as yesterday but slower",
  choosing a tip tune or a CO re-pickup from the measured tip state, and asking a good clarifying question instead
  of guessing. Expect about 5-10 s per request. The model only proposes; the operator confirms, and the
  deterministic gates (control level, arm, XY switch, level-2 clicks) still apply. This lowers the entry barrier
  for new users who don't know the exact command terms.
- Training the copilot's own detectors (CO halo, tip state, AFM quality) on labelled lab data. This works with
  ROCm PyTorch, though it is less polished than CUDA.

## Copilot side (already prepared)
- **Recognition registry.** `recognition/tasks.json` lists the tasks. The vision CO check (`co_tip_vision`) takes
  model and host as parameters, and the shadow advisor skips the local GPU guard for a remote host.
- **Still to do when the box arrives:**
  - route the planner and chat LLM calls (`spm_goals._ollama` / `deliberate`) through the same host setting
  - benchmark real scan images on the box

## Sources
- AMD Ryzen AI Halo: [cnx-software](https://www.cnx-software.com/2026/06/16/4000-amd-ryzen-ai-halo-developer-platform-features-126-tops-ryzen-ai-max-395-processor/),
  [Tom's Hardware](https://www.tomshardware.com/desktops/mini-pcs/amd-challenges-nvidias-dgx-spark-with-usd3-999-ryzen-ai-halo-with-windows-11-support-strix-halo-desktop-undercuts-nvidia-by-usd700-packs-128gb-of-unified-memory)
- Strix Halo vs GB10 benchmarks: [NVIDIA forum](https://forums.developer.nvidia.com/t/dgx-spark-vs-amd-strix-halo/348751),
  [strix-benchmarks](https://slb350.github.io/strix-benchmarks/)
- Linux setup: [ROCm Strix Halo docs](https://rocm.docs.amd.com/en/latest/how-to/system-optimization/strixhalo.html),
  [Debian ROCm wiki](https://wiki.debian.org/ROCm)
- GB10 on Linux: [DGX Spark user guide](https://docs.nvidia.com/dgx/dgx-spark/dgx-spark.pdf)
- Tenstorrent: [TT-QuietBox](https://tenstorrent.com/en/hardware/tt-quietbox)
