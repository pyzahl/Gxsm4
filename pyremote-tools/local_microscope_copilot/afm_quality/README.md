# afm_quality: HR-AFM image judgement (far / close / good)

Judges a constant-height dF image region by region:

| class | meaning | Z action (2022 auto-AFM rule) |
|---|---|---|
| far | weak or no bond contrast | Z down |
| close | distorted, too strong, sharp edges | Z up |
| good | clear bonds | keep Z |

The image verdict is the majority of close / far / good, as in 2022.

## Origin

This continues the published pico-pilot work (github.com/pyzahl/pico-pilot, GPL-3.0: `auto-afm-AI.py`,
`Detectron2TrainerCommented.ipynb`, `ncfiles3/`). There a detectron2 Mask R-CNN was trained on the same labelled set.
That stack needs pinned old torch/CUDA versions and is no longer usable. The labels are reused unchanged.

## Data (`data/`)

- `labels_clasestres_2022-07-26-01-21-07.json`: COCO polygons, 65 images, 487 regions (Close 86, Far 83, Good 318).
- `files/`: the 65 dF images (330 x 330 px at 45 A, i.e. 0.136 A/px; a few 350/400 px).
  Five of them (TS352, TS558, TS559, TS560, TS562) were missing in pico-pilot's `ncfiles3/files` and were taken from
  the original labelling folder.

## Model

Frozen ImageNet ResNet-18 features of 64 px patches (resized to 128 px), plus a linear classifier for 4 classes
(background, close, far, good). It runs on CPU and trains in a few minutes. Inputs are rescaled to 0.136 A/px and
contrast-normalised on the 0.5 / 99.5 % levels. The torchvision ResNet-18 weights are downloaded once into
`~/.cache/torch`.

Cross-validation, 5 folds grouped by image (no image in both train and test):

| class | recall |
|---|---|
| background | 0.94 |
| close | 0.81 |
| far | 0.80 |
| good | 0.78 |

The image verdict was correct for 50 of 65 images. See `report` in the saved model for the numbers of the current
build.

## Checked on chevron GNRs

The training set holds CPT and PP molecules on Cu(111). On 2026-12-14 it was checked on 3F-chevron GNRs on Au(111):

- An overview AFM image at 0.165 A/px came out with good 31 %, far 18 %, close 8 %. The operator confirmed that the
  green regions match exactly the resolved rings. Red marks the dark, smeared seam spots and purple the bright rim
  atoms.
- First live Auto-Z run on 31 x 16 A windows at 0.125 A/px:
  1. Z -298.0, level 0.1 nA: far.
  2. Z -298.3: far, the limiter hit on 8 % of the pixels, so the level went to 0.2 nA.
  3. Z -298.3, level 0.2 nA: far, with 34 % good.
  4. Z -298.6: good (59 %), so Auto Z ended.

  Every verdict agreed with the operator's own reading.

## Use

```
../.venv/bin/python afm_quality.py train                  # re-train, writes model/afm_patch_cls.pt
../.venv/bin/python afm_quality.py judge SCAN-Xp-dFrequency.nc [r0 r1 c0 c1] --png out.png
```

From Python, `judge(z, px_A)` takes a 2D array (zeros mean not scanned yet) and returns the fractions, the verdict and
the class map.

The copilot will use it as a live judgement during AFM windows (every ~25 lines, shadow only at first). The Z
bisection of the 2022 script can then follow: 0.3 A steps, the step halved on a reversal, done below 0.1 A.
