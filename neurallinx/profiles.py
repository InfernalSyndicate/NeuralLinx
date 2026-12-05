"""Desktop / distro profiles: which capture backend, which presenter, which launcher.

A profile is a JSON file in profiles/. Forks for other gaming distros add a file
here (and, if needed, a capture or presenter backend) instead of patching the
pipeline. See docs/FORKING.md.
"""
import json
import os

from . import paths

REQUIRED = ("name", "capture", "presenter", "launch")


def load_all():
    out = {}
    if not os.path.isdir(paths.PROFILES):
        return out
    for fn in sorted(os.listdir(paths.PROFILES)):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(paths.PROFILES, fn), encoding="utf-8") as f:
            prof = json.load(f)
        missing = [k for k in REQUIRED if k not in prof]
        if missing:
            raise ValueError("profile %s lacks %s" % (fn, ", ".join(missing)))
        prof["id"] = fn[:-5]
        out[prof["id"]] = prof
    return out


def _matches(prof, env):
    m = prof.get("match") or {}
    desk = env.get("XDG_CURRENT_DESKTOP", "").lower().split(":")
    if m.get("env_set") and not all(env.get(k) for k in m["env_set"]):
        return False
    if m.get("session_type") and env.get("XDG_SESSION_TYPE", "") != m["session_type"]:
        return False
    if m.get("desktop") and not any(d.lower() in desk for d in m["desktop"]):
        return False
    return bool(m)


def detect(env=None):
    """The best profile for this session: highest 'priority' among those whose 'match' fits."""
    env = env if env is not None else os.environ
    profs = load_all()
    hits = [p for p in profs.values() if _matches(p, env)]
    if not hits:
        return profs.get("generic-wayland") or next(iter(profs.values()))
    return max(hits, key=lambda p: p.get("priority", 0))


def get(name="auto"):
    if name in (None, "", "auto"):
        return detect()
    profs = load_all()
    if name not in profs:
        raise KeyError("unknown profile %r (have: %s)" % (name, ", ".join(sorted(profs))))
    return profs[name]
