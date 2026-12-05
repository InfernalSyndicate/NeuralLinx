# NeuralLinx architecture

## Why a Windows helper

The NR runtime (`nvngx_dlssnr.dll`) is a Windows DLL that exposes NGX feature 18 for
D3D12, Vulkan, D3D11 and CUDA. NVIDIA publishes no Linux build of it: the public DLSS
SDK has none, and the Linux driver's NGX has no NR snippet. Under Proton, though,
the NVIDIA driver's own Wine NGX DLL (`/usr/lib/nvidia/wine/nvngx.dll`, which Proton
copies into the prefix when `PROTON_ENABLE_NVAPI=1`) loads Windows snippets and runs
them on the Linux driver through vkd3d-proton and dxvk-nvapi. NeuralLinx therefore
runs only the neural pass in a Windows program, `nlx_nr.exe`, and does everything
else natively.

NeuralLinx uses NGX the standard way: initialise NGX, point it at the folder holding
`nvngx_dlssnr.dll`, then `CreateFeature(18)` and `EvaluateFeature`. It does not hook
anything or get around any NVIDIA check. If the driver refuses a runtime, for example
an unsigned one, the self-test reports the NGX error code.

## Processes and data flow

1. **Capture** (`neurallinx/capture.py`): the xdg-desktop-portal ScreenCast session
   provides a PipeWire node and fd, and GStreamer's `pipewiresrc` feeds `appsink`,
   which hands frames over as BGRx/BGRA/RGBx/RGBA. Only the newest frame is kept.
   With "window" capture the compositor delivers that window's own contents, which
   don't include our overlay.
2. **Shared memory** (`neurallinx/wire.py`, `helper/nlx_wire.h`): a single file,
   `/dev/shm/neurallinx-<uid>-<pid>`, holding a 4 KiB header followed by IN, OUT and
   MVEC planes, each sized for `max_size`. The helper opens it as
   `Z:\dev\shm\...`. Wine maps it `MAP_SHARED`, so both sides share the same pages.
3. **Control**: 64-byte messages. The host sends them on the helper's stdin; the
   helper answers on stdout and writes `NLXSYNC1` first, so anything a launcher
   prints beforehand is skipped. `FRAME` → `DONE` with the NGX result and timings.
   The helper's logs go to stderr, which the host writes to `~/.local/share/neurallinx/logs/`.
4. **Helper** (`helper/nlx_nr.cpp`): picks the DXGI adapter with vendor 0x10DE, creates
   the D3D12 device (vkd3d-proton), loads NGX from `_nvngx.dll` or `nvngx.dll`, and
   initialises it with a project id and the runtime's folder as the feature search
   path. Each frame goes: rows from shm → upload buffer → color texture (BGRA8; it
   switches to RGBA8 plus a CPU swizzle if the runtime refuses BGRA) → Evaluate →
   output texture (RGBA8 UAV) → readback buffer → rows into shm.
5. **Motion** (`neurallinx/motion.py`, optional): OpenCV DIS optical flow at 320x180,
   from the current frame back to the previous one, scaled to pixels and written as
   RG16F into the MVEC plane. A large luminance change counts as a scene cut and sets
   `Reset`.
6. **Presenter** (`neurallinx/presenter.py`): a GTK4 window turned into a wlr-layer-shell
   overlay surface: layer OVERLAY, anchored to all edges, exclusive zone -1, no
   keyboard, and an empty input region so it's click-through. Frames arrive as
   `Gdk.MemoryTexture`, and only the newest pending frame gets drawn.

## NGX details the helper depends on

* Feature id 18 ("Reserved18" in the public header).
* Parameter names come from the runtime's own strings: `DLSSNR.Color`, `.Output`,
  `.MVec`, `.MVecScaleX/Y`, `.Width/.Height`, `.ScalingRatio`, `.Hint.Render.Preset`,
  `.Enabled`, `.Reset`, `.Style`, `.UseAutoMask`, `.Intensity`, `.LocalToneStrength`,
  `.LocalStructureStrength`, `.SkinStructureStrength`, and `*Subrect*`. Depth, UI, mask and
  distortion inputs also exist but aren't used.
* `NVSDK_NGX_Parameter` is an MSVC C++ interface. MSVC puts overloaded virtual
  functions in reverse declaration order, so the helper calls its vtable slots by
  index (`ngx_min.h`) instead of calling GCC's view of the class.
* Init: `NVSDK_NGX_D3D12_Init_ProjectID`, falling back to `NVSDK_NGX_D3D12_Init_Ext`.
  The exported signatures put the SDK version before the feature info.
  `--init-order info-first` reverses that in case a driver disagrees, and
  `--init-api` forces one entry point.

## Findings on the reference machine (RTX 5080, driver 620.85.02, Proton Experimental 11.0)

* vkd3d-proton, dxvk-nvapi and the driver's Wine NGX core all come up inside the helper. NGX
  finds `/usr/lib/nvidia/wine` through the environment and initialises from `nlx_nr.exe`.
* The driver's NGX loads feature runtimes only if NVIDIA signed them
  (`nvLoadSignedLibraryW`). The unsigned 310.9.16 runtime is refused, as expected.
* Proton's `run` verb starts programs through `steam.exe`, which drops their stdio. NeuralLinx
  uses `runinprefix` and also has the helper write its log to a file.

## 0.2 additions

* **Pipelining (wire v2).** The shm file has two slots (IN, OUT and MVEC each), and FRAME
  names the slot in `fmt` bits 8..15. The host prepares frame N+1 (copy, motion) in one slot
  while the helper runs NR on frame N in the other, then collects N. Throughput is the slower
  of the two sides instead of their sum, at the cost of about one frame of latency.
* **Boost** (`FLAG_BOOST`). The helper shrinks the frame to the network size on the CPU
  (bilinear, 8 threads), runs NR at that size (ScalingRatio 1.0), and adds the bilinearly
  upscaled *difference* (NR output - NR input) to the full-resolution original. The upscale is
  separable: the difference is upscaled horizontally once per small row (int16, 1/16 steps),
  then each output pixel is one vertical blend. Pixels NR didn't change come back
  bit-identical.
* **Passes.** 1-5 chained NR features, each with its own temporal history. `NLX_PASS`
  messages (no reply) carry per-pass style, intensity, tone, structure, skin and auto-mask.
  The panel links all passes by default.
* **Wipe.** `FLAG_SPLIT` plus the FRAME `result` field (position in 1/1000 of the width).
* **Hiding the overlay from capture (KDE).** A KWin script, loaded over D-Bus while
  NeuralLinx runs, sets `excludeFromCapture` on the overlay. It matches NeuralLinx's PID and
  a window with no title, since a layer-shell surface has none and KWin reports a layer-shell
  surface with an unknown namespace as a normal window. The control panel stays capturable,
  so it remains visible through the overlay.
* **Safety nets.** (1) A watchdog: if no new captured frame arrives for 1.5 s, the overlay
  hides (a compositor only sends frames on damage, and an overlay over a static picture would
  otherwise freeze the screen). The overlay is also drawn at 99.6% opacity, so the compositor
  never treats it as opaque and stops repainting what is underneath. (2) Feedback detection:
  if each captured frame matches one of the last four outputs (and not the previous input)
  for 5 frames, NR is switched off with an explanation.
* **Motion.** OpenCV DIS flow at 320x180. It is upsampled to full size in float16 through a
  quarter-height pass plus row copies, about 5 ms at 1440p instead of about 20 ms.

## Things to measure on hardware

* Which runtime loads: signed 310.8 or unsigned 310.9.16.
* Cost per frame at 1440p and 4K, with the network at 65% and at 100%.
* Whether the BGRA8 input is accepted.
* Whether the zero-motion path looks acceptable when OpenCV isn't installed.
* Wait time: each frame is processed synchronously. The next step would be
  double-buffering the shm planes and pipelining upload, evaluate and readback.
