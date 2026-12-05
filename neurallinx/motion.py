"""Motion guides for the neural pass, computed on the CPU from small grey frames.

NR is temporal: it reuses its previous output, so it needs to know where
pixels moved. Without motion it still runs, but moving content smears. A
game does not hand us its own motion vectors from outside, so NeuralLinx
estimates them with OpenCV's DIS optical flow at 320x180 and upsamples them.

Fork point: a GPU estimator (VK_NV_optical_flow / NVOFA inside the helper)
would replace this module without touching the wire format.
"""
import numpy as np

try:
    import cv2
except ImportError:          # motion is optional
    cv2 = None

SMALL_W, SMALL_H = 320, 180


def available():
    return cv2 is not None


def gray_small(frame, w, h, fmt):
    """A cheap luminance-ish 320x180 image from an RGBA/BGRA frame (green channel, nearest sampling)."""
    a = np.frombuffer(frame, dtype=np.uint8).reshape(h, w, 4)
    ys = (np.arange(SMALL_H) * h // SMALL_H)
    xs = (np.arange(SMALL_W) * w // SMALL_W)
    return np.ascontiguousarray(a[ys][:, xs, 1])   # ~0.4 ms: only 180 rows are touched


class Motion:
    def __init__(self, mode="auto", scene_cut=0.12):
        self.enabled = (mode == "dis") or (mode == "auto" and available())
        if mode == "dis" and not available():
            raise RuntimeError("motion 'dis' needs OpenCV (sudo pacman -S python-opencv)")
        self.scene_cut = scene_cut
        self.prev = None
        self.dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_ULTRAFAST) if self.enabled else None

    def reset(self):
        self.prev = None

    def step(self, frame, w, h, fmt, mvec_out):
        """Returns (reset, wrote_mvec). Writes RG16F current->previous motion in pixels into mvec_out."""
        g = gray_small(frame, w, h, fmt)
        prev, self.prev = self.prev, g
        if prev is None:
            return True, False
        change = float(np.mean(np.abs(g.astype(np.int16) - prev.astype(np.int16)))) / 255.0
        if change > self.scene_cut:
            return True, False
        if not self.enabled:
            return False, False
        flow = self.dis.calc(g, prev, None)                    # current -> previous, in small pixels
        flow[..., 0] *= w / SMALL_W
        flow[..., 1] *= h / SMALL_H
        upscale_into(flow, w, h, mvec_out)
        return False, True


ROWS = 4   # vertical block size of the upsampled field


def upscale_into(flow, w, h, out):
    """Bilinear-upsample a small RG32F field to w x h RG16F in `out`, cheaply.

    Converting a full-resolution float32 field to float16 in NumPy costs ~20 ms at 1440p.
    Instead: resize to full width but a quarter of the height (smooth in x, cheap), convert
    that to float16 while it is small, then copy each row ROWS times - contiguous copies.
    ~5 ms at 1440p; mean error vs a full bilinear field ~0.1 px.
    """
    dst = np.frombuffer(out, dtype=np.float16).reshape(h, w, 2)
    hq = -(-h // ROWS)
    q = cv2.resize(flow, (w, hq), interpolation=cv2.INTER_LINEAR).astype(np.float16)
    hb = (h // ROWS) * ROWS
    if hb:
        dst[:hb].reshape(h // ROWS, ROWS, w, 2)[:] = q[:h // ROWS, None]
    if hb < h:
        dst[hb:] = q[-1]
