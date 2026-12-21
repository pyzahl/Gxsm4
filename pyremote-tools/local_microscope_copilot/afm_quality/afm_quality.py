#!/usr/bin/env python3
"""HR-AFM dF image quality: far / close / good (and background), per region and per image.

Successor of the detectron2 Mask R-CNN in pico-pilot (github.com/pyzahl/pico-pilot, auto-afm-AI.py, 2022), trained on
the same labelled set (data/: 65 dF images, 487 COCO polygons; classes Close / Far / Good). Instead of an instance
segmentation net it uses frozen ImageNet ResNet-18 features of 64 px patches (resized to 128) and a linear classifier
-- CPU only, trains in minutes, no detectron2 / CUDA pinning.

  'far'   : weak / no bond contrast            -> Z down
  'close' : distorted, too strong, sharp edges -> Z up
  'good'  : clear bonds                        -> keep Z
Image verdict as in 2022: majority of close / far / good pixels.

CLI:
  afm_quality.py train [--data DIR] [--model FILE]     grouped 5-fold CV by image, then fit on all and save
  afm_quality.py judge FILE.nc [r0 r1 c0 c1] [--png OUT] [--model FILE]
Training pixel size: 45 A / 330 px = 0.136 A/px; inputs are rescaled to it.
The ResNet-18 ImageNet weights come from torchvision (downloaded once into ~/.cache/torch)."""
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
LABELS = "labels_clasestres_2022-07-26-01-21-07.json"
MODEL = os.path.join(HERE, "model", "afm_patch_cls.pt")
CLASSES = ["background", "close", "far", "good"]          # COCO ids 1 Close, 2 Far, 3 Good
PATCH, CORE, TRAIN_STRIDE = 64, 24, 12
TRAIN_PX_A = 45.0 / 330.0

_net = None


def _torch():
    """Import torch and limit it to 4 CPU threads.

    Returns:
        module: the torch module.
    """
    import torch
    torch.set_num_threads(4)
    return torch


def _backbone():
    """Return the frozen ImageNet ResNet-18 feature extractor (cached in the module global _net).

    The final fc layer is replaced by Identity, so the network outputs 512 features.

    Returns:
        torch.nn.Module: ResNet-18 in eval mode.
    """
    global _net
    if _net is None:
        torch = _torch()
        import torchvision
        net = torchvision.models.resnet18(weights=torchvision.models.ResNet18_Weights.DEFAULT)
        net.fc = torch.nn.Identity()
        net.eval()
        _net = net
    return _net


def features(patches):
    """patches: list of PATCH x PATCH float arrays in 0..1 -> N x 512

    Each patch is replicated to 3 channels, resized to 128 x 128, ImageNet-normalised and passed through
    the frozen backbone in batches of 256.

    Args:
        patches (list[np.ndarray]): patches of shape (PATCH, PATCH) = (64, 64), float, values in 0..1.

    Returns:
        np.ndarray, shape (N, 512), float32: feature vectors (shape (0, 512) for no patches).
    """
    torch = _torch()
    net = _backbone()
    mean = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
    std = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)
    out = []
    with torch.no_grad():
        for i in range(0, len(patches), 256):
            x = torch.from_numpy(np.stack(patches[i:i + 256]).astype(np.float32)).unsqueeze(1).repeat(1, 3, 1, 1)
            x = torch.nn.functional.interpolate(x, size=128, mode="bilinear", align_corners=False)
            out.append(net((x - mean) / std).numpy())
    return np.concatenate(out) if out else np.zeros((0, 512), np.float32)


# ------------------------------------------------------------------------------------------------ training
def _label_map(im, al):
    """Rasterise the COCO polygon annotations of one image into a class map.

    Larger regions are drawn first, so small regions end up on top.

    Args:
        im (dict): COCO image record with "height" and "width" (px).
        al (list[dict]): COCO annotations of that image ("segmentation" polygons, "area", "category_id").

    Returns:
        np.ndarray, shape (height, width), uint8: class id per pixel (0 background, 1 close, 2 far, 3 good).
    """
    import cv2
    m = np.zeros((im["height"], im["width"]), np.uint8)
    for a in sorted(al, key=lambda a: -a["area"]):          # small regions last (on top)
        for s in a["segmentation"]:
            pts = np.round(np.array(s, float).reshape(-1, 2)).astype(np.int32)
            cv2.fillPoly(m, [pts], int(a["category_id"]))
    return m


def build_patches(data_dir=DATA_DIR):
    """Cut the labelled training images into patches and compute their features.

    Patches of PATCH px are taken every TRAIN_STRIDE px; a patch is kept when >= 60 % of its central
    CORE x CORE pixels have one class.

    Args:
        data_dir (str, optional): folder with the COCO label JSON (LABELS) and files/. Defaults to DATA_DIR.

    Returns:
        tuple: (X, Y, G, missing) -- X (np.ndarray, shape (N, 512), float32): patch features; Y (np.ndarray,
        shape (N,), int): class id; G (np.ndarray, shape (N,), int): COCO image id (group for CV);
        missing (list[str]): image files not found.

    Raises:
        ValueError: if no image yields patches (np.concatenate of an empty list).
    """
    import cv2
    d = json.load(open(os.path.join(data_dir, LABELS)))
    anns = {}
    for a in d["annotations"]:
        anns.setdefault(a["image_id"], []).append(a)
    X, Y, G, missing = [], [], [], []
    for im in d["images"]:
        p = os.path.join(data_dir, "files", im["file_name"])
        if not os.path.exists(p):
            missing.append(im["file_name"])
            continue
        img = cv2.imread(p, cv2.IMREAD_GRAYSCALE).astype(np.float32) / 255.0
        lm = _label_map(im, anns.get(im["id"], []))
        ps, ys = [], []
        H, W = img.shape
        for y in range(0, H - PATCH + 1, TRAIN_STRIDE):
            for x in range(0, W - PATCH + 1, TRAIN_STRIDE):
                o = (PATCH - CORE) // 2
                c = lm[y + o:y + o + CORE, x + o:x + o + CORE]
                cnt = np.bincount(c.ravel(), minlength=4)
                k = int(cnt.argmax())
                if cnt[k] < 0.6 * c.size:
                    continue                               # mixed core: skip
                ps.append(img[y:y + PATCH, x:x + PATCH]); ys.append(k)
        if ps:
            X.append(features(ps)); Y += ys; G += [im["id"]] * len(ys)
    return np.concatenate(X), np.array(Y), np.array(G), missing


def fit(X, Y, epochs=300):
    """Train the linear classifier head on standardised features (class-balanced cross entropy, Adam).

    Args:
        X (np.ndarray, shape (N, 512), float): patch features.
        Y (np.ndarray, shape (N,), int): class ids 0..3.
        epochs (int, optional): full-batch training epochs. Defaults to 300.

    Returns:
        dict: "state" (torch state_dict of the nn.Linear(512, 4)), "mu", "sd" (np.ndarray, shape (512,),
        feature mean and std used for standardisation).
    """
    torch = _torch()
    mu, sd = X.mean(0), X.std(0) + 1e-6
    xt = torch.from_numpy((X - mu) / sd).float()
    yt = torch.from_numpy(Y).long()
    cw = torch.tensor([1.0 / max(1, int((Y == k).sum())) for k in range(4)], dtype=torch.float32)
    cw = cw / cw.sum() * 4
    lin = torch.nn.Linear(X.shape[1], 4)
    opt = torch.optim.Adam(lin.parameters(), lr=1e-2, weight_decay=1e-3)
    for _ in range(epochs):
        opt.zero_grad()
        torch.nn.functional.cross_entropy(lin(xt), yt, weight=cw).backward()
        opt.step()
    return {"state": lin.state_dict(), "mu": mu, "sd": sd}


def _probs(model, X):
    """Apply a fitted linear head to feature vectors.

    Args:
        model (dict): fit() result or loaded model ("state", "mu", "sd").
        X (np.ndarray, shape (N, 512), float): feature vectors.

    Returns:
        np.ndarray, shape (N, 4), float32: class probabilities (background, close, far, good).
    """
    torch = _torch()
    lin = torch.nn.Linear(X.shape[1], 4)
    lin.load_state_dict(model["state"])
    with torch.no_grad():
        return torch.softmax(lin(torch.from_numpy((X - model["mu"]) / model["sd"]).float()), 1).numpy()


def train(data_dir=DATA_DIR, model_path=MODEL, folds=5, seed=0):
    """Train with grouped k-fold cross-validation by image, then fit on all data and save the model.

    Args:
        data_dir (str, optional): training data folder. Defaults to DATA_DIR.
        model_path (str, optional): output model file (torch.save). Defaults to MODEL.
        folds (int, optional): number of CV folds. Defaults to 5.
        seed (int, optional): RNG seed for the image split. Defaults to 0.

    Returns:
        dict: report with "patches" (int), "per_class" (dict class -> int), "images" (int), "missing_images"
        (list), "cv_recall" (dict class -> float), "cv_patch_accuracy" (float), "cv_image_verdict"
        (str "ok/n"), "cv_confusion_rows_true" (4x4 list of int).
    """
    torch = _torch()
    X, Y, G, missing = build_patches(data_dir)
    rep = {"patches": int(len(Y)), "per_class": {CLASSES[k]: int((Y == k).sum()) for k in range(4)},
           "images": int(len(set(G))), "missing_images": missing}
    rng = np.random.default_rng(seed)
    ug = np.array(sorted(set(G)))
    rng.shuffle(ug)
    conf = np.zeros((4, 4), int)
    ok = n = 0
    for f in np.array_split(ug, folds):
        te = np.isin(G, f)
        pr = _probs(fit(X[~te], Y[~te]), X[te]).argmax(1)
        for a, b in zip(Y[te], pr):
            conf[a, b] += 1
        for g in f:
            s = G[te] == g
            lab = [int((Y[te][s] == k).sum()) for k in (1, 2, 3)]
            prd = [int((pr[s] == k).sum()) for k in (1, 2, 3)]
            if sum(lab):
                n += 1
                ok += int(np.argmax(lab) == np.argmax(prd))
    rep["cv_recall"] = {CLASSES[k]: round(conf[k, k] / max(1, conf[k].sum()), 3) for k in range(4)}
    rep["cv_patch_accuracy"] = round(float(np.trace(conf) / conf.sum()), 3)
    rep["cv_image_verdict"] = f"{ok}/{n}"
    rep["cv_confusion_rows_true"] = conf.tolist()
    m = fit(X, Y)
    os.makedirs(os.path.dirname(model_path), exist_ok=True)
    torch.save(dict(m, classes=CLASSES, patch=PATCH, train_px_A=TRAIN_PX_A, report=rep,
                    note="ResNet18 ImageNet frozen, 64 px patch resized to 128, linear head"), model_path)
    return rep


# ------------------------------------------------------------------------------------------------ judging
_model = None


def load_model(path=MODEL):
    """Load the saved classifier (cached in the module global _model).

    Args:
        path (str, optional): model file. Defaults to MODEL.

    Returns:
        dict: fit() keys plus "classes" (list[str]), "patch" (int, px), "train_px_A" (float, A/px),
        "report" (dict), "note" (str) and "_path" (str).
    """
    global _model
    if _model is None or _model.get("_path") != path:
        _model = dict(_torch().load(path, weights_only=False), _path=path)
    return _model


def judge(z, px_A, model_path=MODEL, stride=8, exclude=None, exclude_frac=0.2):
    """z: 2D dF image (any units; zeros = not scanned yet), px_A: pixel size in A.
    exclude: optional bool mask (same shape as z), e.g. pixels where the current limiter lifted Z (not constant height):
    patches whose core has more than exclude_frac of such pixels are marked 'limited' (class 4) and left out of the
    shares and the verdict.
    -> {'fractions': {class: share of the covered area}, 'molecule': {close/far/good share among them}, 'verdict',
        'cls_map' (int, -1 = not covered; in the rescaled grid), 'scale'}

    The image is cropped to scanned rows/columns, rescaled to the training pixel size (TRAIN_PX_A) and
    contrast-normalised (0.5..99.5 percentile) before patch classification.

    Args:
        z (array-like, shape (ny, nx), float): dF image (any units; 0 = not scanned).
        px_A (float): pixel size in A.
        model_path (str, optional): classifier model file. Defaults to MODEL.
        stride (int, optional): patch stride in rescaled pixels. Defaults to 8.
        exclude (array-like | None, optional): bool mask, shape (ny, nx), of pixels to exclude (e.g. current
            limiter active). Defaults to None.
        exclude_frac (float, optional): maximum excluded fraction of a patch core. Defaults to 0.2.

    Returns:
        dict: "fractions" (dict "background"/"close"/"far"/"good"/"limited" -> float share of the covered
        area), "molecule" (dict "close"/"far"/"good" -> float share among molecule classes), "verdict" (str:
        "close", "far", "good", "limited" or "none"), "cls_map" (np.ndarray, shape (H, W), int: -1 not covered,
        0..3 class, 4 limited; rescaled grid), "img" (np.ndarray, shape (H, W), float32, normalised image),
        "scale" (float, rescale factor px_A / train_px_A). If the image is smaller than one patch:
        {"error": str}.
    """
    import cv2
    M = load_model(model_path)
    z = np.asarray(z, float)
    ex = None if exclude is None else np.asarray(exclude, bool)
    rows = np.any(z != 0, axis=1)
    if rows.any():
        z = z[rows]
        ex = None if ex is None else ex[rows]
    cols = np.any(z != 0, axis=0)
    if cols.any():
        z = z[:, cols]
        ex = None if ex is None else ex[:, cols]
    f = float(px_A) / M["train_px_A"]
    size = (max(1, int(round(z.shape[1] * f))), max(1, int(round(z.shape[0] * f))))
    z = cv2.resize(z, size, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_LINEAR)
    if ex is not None:
        ex = cv2.resize(ex.astype(np.float32), size, interpolation=cv2.INTER_LINEAR) > 0.5
    lo, hi = np.percentile(z, [0.5, 99.5])
    img = np.clip((z - lo) / max(hi - lo, 1e-12), 0, 1).astype(np.float32)
    P = M["patch"]
    H, W = img.shape
    if H < P or W < P:
        return {"error": f"image {W}x{H} px (at {M['train_px_A']:.3f} A/px) smaller than one {P} px patch"}
    ps, pos = [], []
    for y in range(0, H - P + 1, stride):
        for x in range(0, W - P + 1, stride):
            ps.append(img[y:y + P, x:x + P]); pos.append((y, x))
    pr = _probs(M, features(ps))
    votes = np.zeros((4, H, W))
    lim = np.zeros((H, W), bool)
    o = (P - CORE) // 2
    for (y, x), p in zip(pos, pr):
        if ex is not None and ex[y + o:y + o + CORE, x + o:x + o + CORE].mean() > exclude_frac:
            lim[y + o:y + o + CORE, x + o:x + o + CORE] = True       # not constant height here: no judgement
            continue
        votes[:, y + o:y + o + CORE, x + o:x + o + CORE] += p[:, None, None]
    cov = votes.sum(0) > 0
    cls = np.where(cov, votes.argmax(0), -1)
    cls = np.where(lim & ~cov, 4, cls)
    names = M["classes"]
    allc = int(cov.sum() + (cls == 4).sum())
    frac = {names[k]: round(float((cls == k).sum()) / max(1, allc), 3) for k in range(4)}
    frac["limited"] = round(float((cls == 4).sum()) / max(1, allc), 3)
    msum = sum(frac[k] for k in ("close", "far", "good"))
    mol = {k: round(frac[k] / msum, 3) if msum else 0.0 for k in ("close", "far", "good")}
    verdict = max(mol, key=mol.get) if msum else "none"
    if frac["limited"] > 0.5 or (frac["limited"] > 0 and msum < frac["limited"]):
        verdict = "limited"                         # mostly not constant height: the limiter decides, not the image
    return {"fractions": frac, "molecule": mol, "verdict": verdict, "cls_map": cls, "img": img, "scale": f}


def judge_nc(path, window=None, model_path=MODEL):
    """Judge the dF image of a GXSM NetCDF file.

    Args:
        path (str): .nc file (FloatField and dx are read).
        window (Sequence[int] | None, optional): (r0, r1, c0, c1) pixel window. Defaults to None.
        model_path (str, optional): classifier model file. Defaults to MODEL.

    Returns:
        dict: judge() result.
    """
    import netCDF4
    with netCDF4.Dataset(path) as d:
        z = np.array(d["FloatField"][...]).squeeze().astype(float)
        dx = float(d["dx"][...])
    if window:
        r0, r1, c0, c1 = window
        z = z[r0:r1, c0:c1]
    return judge(z, dx, model_path)


def save_png(res, out, title=""):
    """Save a two-panel PNG: rescaled dF image and the class overlay with the verdict.

    Args:
        res (dict): judge() result ("img", "cls_map", "verdict", "molecule").
        out (str): output PNG path.
        title (str, optional): left panel title. Defaults to "".

    Returns:
        None.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap
    fig, ax = plt.subplots(1, 2, figsize=(12, 6))
    ax[0].imshow(res["img"], cmap="gray")
    ax[0].set_title(title or "dF (rescaled)")
    ax[1].imshow(res["img"], cmap="gray")
    cm = ListedColormap([(0, 0, 0, 0), (0.55, 0.2, 1, 0.45), (1, 0.1, 0.1, 0.45), (0.1, 0.9, 0.1, 0.45),
                         (1, 0.85, 0, 0.5)])
    ax[1].imshow(np.where(res["cls_map"] >= 0, res["cls_map"], 0), cmap=cm, vmin=0, vmax=4, interpolation="nearest")
    ax[1].set_title(f"purple close | red far | green good | yellow limited -> {res['verdict']} {res['molecule']}",
                    fontsize=9)
    for a in ax:
        a.axis("off")
    fig.tight_layout()
    fig.savefig(out, dpi=80)
    plt.close(fig)


def main(argv):
    """Command line entry point ("train" or "judge", see the module docstring).

    Args:
        argv (list[str]): arguments without the program name.

    Returns:
        int: exit code (0 ok, 1 judge error, 2 usage).
    """
    if not argv or argv[0] not in ("train", "judge"):
        print(__doc__)
        return 2
    opt = {k: argv[i + 1] for i, k in enumerate(argv) if k in ("--data", "--model", "--png") and i + 1 < len(argv)}
    pos = [a for i, a in enumerate(argv[1:], 1) if not a.startswith("--") and argv[i - 1] not in opt]
    mp = opt.get("--model", MODEL)
    if argv[0] == "train":
        print(json.dumps(train(opt.get("--data", DATA_DIR), mp), indent=1))
        return 0
    win = [int(v) for v in pos[1:5]] if len(pos) >= 5 else None
    res = judge_nc(pos[0], win, mp)
    if res.get("error"):
        print(res["error"])
        return 1
    print(json.dumps({k: res[k] for k in ("verdict", "molecule", "fractions")}))
    if "--png" in opt:
        save_png(res, opt["--png"], os.path.basename(pos[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
