"""Looks: named sets of NR settings (model preset + per-pass settings), one JSON file each in looks/.

The NR runtime has no named looks of its own. It has knobs: the model preset
(DLSSNR.Hint.Render.Preset), and per evaluation a Style (0/1/2, labelled Natural / Cinematic /
Faithful), Intensity, Local tone, Local structure, Skin ("character") structure and the
automatic character mask. A look is a starting point built from those knobs; any change in the
panel turns it into "Custom". Forks add looks by dropping JSON files into looks/.
"""
import copy
import json
import os

from . import paths

LOOKS_DIR = os.path.join(paths.ROOT, "looks")                  # built-in looks (read-only)
USER_LOOKS_DIR = os.path.join(paths.CONFIG_DIR, "looks")        # looks saved from the panel
# 0 and 1 are labelled Natural / Cinematic by the RenoDX DLSS5 add-on; 2 is the third model
# (RenoDX's other add-on calls them Model A/B/C).
STYLE_NAMES = {0: "Natural", 1: "Cinematic", 2: "Faithful"}
BASELINE = "natural"
PRESET_NAMES = {0: "Default", 1: "Preset #1", 2: "Preset #2", 3: "Preset #3"}
MAX_PASSES = 5
PASS_KEYS = ("intensity", "local_tone", "local_structure", "skin_structure", "style", "automask")
DEFAULT_PASS = {"intensity": 0.7, "local_tone": 0.25, "local_structure": 0.75, "skin_structure": -1.0,
                "style": 2, "automask": True}


def load_all():
    out = {}
    for folder, user in ((LOOKS_DIR, False), (USER_LOOKS_DIR, True)):
        if not os.path.isdir(folder):
            continue
        for fn in sorted(os.listdir(folder)):
            if fn.endswith(".json"):
                try:
                    with open(os.path.join(folder, fn), encoding="utf-8") as f:
                        look = json.load(f)
                except (OSError, ValueError):
                    continue
                look["id"] = ("user-" if user else "") + fn[:-5]
                look["user"] = user
                look.setdefault("order", 50 if user else 99)
                look["passes"] = [normalize_pass(p) for p in look.get("passes", [])][:MAX_PASSES] or \
                    [dict(DEFAULT_PASS)]
                out[look["id"]] = look
    return dict(sorted(out.items(), key=lambda kv: (kv[1].get("order", 99), kv[0])))


def _slug(name):
    s = "".join(c.lower() if c.isalnum() else "-" for c in name).strip("-")
    return "-".join(p for p in s.split("-") if p)[:40] or "look"


def save_user(name, nr):
    """Store the current settings as a look; returns its id."""
    os.makedirs(USER_LOOKS_DIR, exist_ok=True)
    slug = _slug(name)
    look = {"name": name, "order": 50, "preset": int(nr.get("preset", 0)),
            "description": "Your own look.", "passes": [dict(p) for p in nr["pass_params"][:int(nr["passes"])]]}
    with open(os.path.join(USER_LOOKS_DIR, slug + ".json"), "w", encoding="utf-8") as f:
        json.dump(look, f, indent=2)
    return "user-" + slug


def delete_user(look_id):
    if not look_id.startswith("user-"):
        return False
    try:
        os.remove(os.path.join(USER_LOOKS_DIR, look_id[5:] + ".json"))
        return True
    except OSError:
        return False


def normalize_pass(p):
    q = dict(DEFAULT_PASS)
    q.update({k: p[k] for k in PASS_KEYS if k in p})
    q["style"] = int(q["style"])
    q["automask"] = bool(q["automask"])
    return q


def all_same(passes):
    return all(p == passes[0] for p in passes)


def link(nr):
    """Linked mode: every pass uses pass 1's settings."""
    first = nr["pass_params"][0]
    nr["pass_params"] = [dict(first) for _ in nr["pass_params"]]


def apply(nr, look):
    """Copy a look into the config's "nr" section."""
    nr["look"] = look["id"]
    nr["link_passes"] = all_same(look["passes"])
    nr["preset"] = int(look.get("preset", 0))
    nr["pass_params"] = copy.deepcopy(look["passes"])
    nr["passes"] = len(look["passes"])
    sync_first_pass(nr)


def ensure_pass_params(nr):
    """Older configs had one set of values: turn them into per-pass settings."""
    pp = nr.get("pass_params")
    if not isinstance(pp, list) or not pp:
        base = normalize_pass({"intensity": nr.get("intensity", 0.7), "local_tone": nr.get("local_tone", 0.25),
                               "local_structure": nr.get("local_structure", 0.75),
                               "skin_structure": nr.get("skin_structure", -1.0), "style": nr.get("style", 2)})
        pp = [dict(base) for _ in range(max(1, int(nr.get("passes", 1))))]
    pp = [normalize_pass(p) for p in pp][:MAX_PASSES]
    while len(pp) < int(nr.get("passes", 1)):
        pp.append(dict(pp[-1]))
    nr["pass_params"] = pp
    nr["passes"] = max(1, min(MAX_PASSES, int(nr.get("passes", len(pp)))))
    nr.setdefault("look", "custom")
    sync_first_pass(nr)
    return nr


def sync_first_pass(nr):
    """The FRAME message still carries one set of values (pass 1's) for older helpers."""
    p = nr["pass_params"][0]
    for k in ("intensity", "local_tone", "local_structure", "skin_structure", "style"):
        nr[k] = p[k]
