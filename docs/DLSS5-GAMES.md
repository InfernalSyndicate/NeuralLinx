# Getting an NR runtime (`nvngx_dlssnr.dll`)

NeuralLinx needs NVIDIA's neural-rendering runtime, `nvngx_dlssnr.dll`. **NeuralLinx does not
include it** — NVIDIA does not permit redistributing it, and your driver only loads a copy
**signed by NVIDIA**. You supply it yourself, from a game you own, at your own risk.

The easiest way:

```bash
bash scripts/find-runtime.sh        # scans your games, imports the newest signed copy
./neurallinx.sh selftest
```

If that finds nothing, import one by hand once you've located it:

```bash
find /path/to/SteamLibrary -iname nvngx_dlssnr.dll
bash scripts/import-runtime.sh "/path/to/that/nvngx_dlssnr.dll"
```

## Which games ship it

DLSS 5 neural rendering is new, so few titles carry this DLL yet. As of December 5, 2026, it is
live in four PC games with official integrations:

> **Don't own any of them? War Thunder is free to play.** Install it and you have a signed
> copy at no cost — you only need its files, not to play it. On Linux, Steam installs War
> Thunder's native Linux build by default and the DLL comes with the **Windows** build: force
> Proton for it (Properties > Compatibility), let its launcher finish downloading, then run
> `find-runtime.sh`.

| Game | Runtime version | Signed? | Notes |
|---|---|---|---|
| **War Thunder** (free to play) | run the scanner to check | yes | "Eagle's Shadow" update, mid-Nov 2026. 3D-guided neural rendering; uses NVIDIA's Oct 2026 model. |
| **Hogwarts Legacy** | 310.9.16.0 (~254 MB) | yes | Under `Engine/Plugins/Runtime/Nvidia/DLSS/.../Win64/`. Loads on driver 620. Official integration Nov 5, 2026. |
| **Where Winds Meet** | run the scanner to check | yes | Official integration Nov 23, 2026. Needs Game Ready driver 621.24 or newer. |
| **NBA 2K27** (early access) | 310.8.0.0 (~158 MB) | yes | The first public copy. On driver 620 this older build was **refused** at load — too old. |

Version numbers above are only filled in for copies inspected directly; for the others,
`find-runtime.sh` reports the exact version it finds on your disk. Prefer the **highest version**
your driver will accept — the 310.8 build from NBA 2K27 is refused by current drivers, while the
310.9.16 copy from Hogwarts Legacy loads. This list only names titles confirmed with an official
integration and will keep growing (other titles, including the Metro Redux re-releases, have been
reported adding it).

## A warning about modded games

If you've used **RenoDX or ReShade** to inject neural rendering into a game, that mod
**overwrites the game's signed DLL with an unsigned, patched one** (often larger, ~263 MB).
An unsigned copy will not load through NeuralLinx — the driver refuses it.

The good news: those tools keep the original signed DLL in a **`.renodx-backup`** folder next
to where they replaced it. `find-runtime.sh` searches those backups too and always prefers a
signed copy, so on a modded install it should still find the real one.

## Supplying your own, at your own risk

If you have a signed `nvngx_dlssnr.dll` from somewhere else, drop it here and setup will pick
it up:

```
~/.local/share/neurallinx/runtime-dropin/nvngx_dlssnr.dll
```

You are responsible for having the right to use whatever file you place there. NeuralLinx does
not bypass NVIDIA's signature check and won't help you do so; an unsigned file placed here is
reported but not used unless you force it with `import-runtime.sh --allow-unsigned`, and the
driver will almost certainly still refuse to load it.
