# payload/

NVIDIA's runtimes go here. They are **not** part of NeuralLinx and are never committed
(see `.gitignore`), because NVIDIA does not allow redistributing them.

```
payload/nr/<name>/nvngx_dlssnr.dll     neural rendering runtime (needed)
payload/sr/<name>/nvngx_dlss.dll       super resolution (optional, future upscaling mode)
payload/fg/<name>/nvngx_dlssg.dll      frame generation (optional, future)
```

Import a signed NR runtime from a game you own:

    bash scripts/import-runtime.sh "/path/to/Game/.../nvngx_dlssnr.dll"
