"""
Optional post-download transcode (ffmpeg re-encode to one uniform output format)
for the task runner.

Extracted from runner.py (2026-10-24 refactor), ZERO behaviour change. Unlike the
pure runner_discs / runner_classify slices, transcode legitimately needs runtime
state: the configured ffmpeg path and the `transcode-keep-original` toggle live in
runner's `_config`, and tests monkeypatch `runner._probe_acodec`. To keep that
exact contract, `_transcode_dir` reads `_config` and calls `_probe_acodec`
LATE-BOUND through `ripster.runner` (lazy import inside the function) — so
`runner.install()`'s config and any test monkeypatch on `runner.*` still apply,
with no test change. `_ffprobe_for` is pure (no config, nobody patches it) and is
called module-locally. runner.py re-imports every name here, so `ripster.runner.X`
keeps resolving.
"""
from __future__ import annotations


# Audio files eligible for post-download transcode (any of these → the target).
_TRANSCODE_SRC_EXTS = {".flac", ".m4a", ".alac", ".wav", ".aac", ".aiff",
                       ".mp3", ".ogg", ".opus"}

# target → (output extension, ffmpeg audio-codec name, encode args)
_TRANSCODE_TARGETS = {
    "mp3":  (".mp3",  "mp3",  ["-map_metadata", "0", "-id3v2_version", "3",
                               "-codec:a", "libmp3lame", "-b:a", "320k"]),
    "flac": (".flac", "flac", ["-map", "0:a", "-map", "0:v?", "-map_metadata", "0",
                               "-c:v", "copy", "-codec:a", "flac",
                               "-compression_level", "8"]),
    "alac": (".m4a",  "alac", ["-map", "0:a", "-map", "0:v?", "-map_metadata", "0",
                               "-c:v", "copy", "-codec:a", "alac"]),
}


def _ffprobe_for(ffmpeg_path: str) -> str:
    """Derive the ffprobe path that sits next to the configured ffmpeg binary."""
    import re as _re
    return _re.sub(r"ffmpeg(\.exe)?$", lambda m: "ffprobe" + (m.group(1) or ""),
                   ffmpeg_path) if ffmpeg_path else "ffprobe"


def _probe_acodec(ffprobe: str, f) -> str:
    """Return the first audio stream's codec_name (lower), or '' on any failure."""
    import subprocess as _sp
    try:
        cp = _sp.run([ffprobe, "-v", "error", "-select_streams", "a:0",
                      "-show_entries", "stream=codec_name", "-of",
                      "default=nw=1:nk=1", str(f)],
                     capture_output=True, timeout=30,
                     creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
        return (cp.stdout or b"").decode("utf-8", "ignore").strip().lower()
    except Exception:
        return ""


def _transcode_dir(save_dir: str, target: str = "mp3") -> int:
    """Optional, service-agnostic: re-encode every downloaded audio file in
    `save_dir` to a single uniform `target` format ("mp3" 320 / "flac" / "alac")
    via ffmpeg (metadata + cover carried over). Controlled by Settings key
    `transcode-format`. Files already in the target codec are skipped. Returns the
    count converted. Blocking — call via asyncio.to_thread. Originals removed
    unless `transcode-keep-original`."""
    import subprocess as _sp
    import os as _os
    from pathlib import Path as _P
    # Late-bound: ffmpeg path + keep-original toggle + the (test-patchable)
    # codec probe all live on runner — read them through the live module so
    # install()'s config and test monkeypatches apply unchanged.
    from ripster import runner as _r
    target = (target or "mp3").lower()
    if target not in _TRANSCODE_TARGETS:
        return 0
    out_ext, codec, enc = _TRANSCODE_TARGETS[target]
    ff = (_r._config.get("gamdl-ffmpeg-path") or "ffmpeg").strip() or "ffmpeg"
    fp = _ffprobe_for(ff)
    keep = bool(_r._config.get("transcode-keep-original"))
    n = 0
    try:
        for f in _P(save_dir).rglob("*"):
            if not f.is_file() or f.suffix.lower() not in _TRANSCODE_SRC_EXTS:
                continue
            # Lossy → FLAC/ALAC — это ФАЛЬШИВЫЙ lossless: те же потери в большом
            # контейнере, который выдаёт себя за оригинал. А при выключенном
            # transcode-keep-original исходник ещё и удалялся. Такие файлы
            # оставляем как есть и честно пишем почему. 19.09.2026.
            if codec in ("flac", "alac"):
                _sfx = f.suffix.lower()
                if (_sfx in (".mp3", ".ogg", ".opus", ".aac")
                        or (_sfx == ".m4a" and _r._probe_acodec(fp, f) == "aac")):
                    print(f"[transcode] пропуск {f.name}: источник с потерями — "
                          f"в {target} получился бы фальшивый lossless", flush=True)
                    continue
            # Already in the target codec? Extension is decisive except for .m4a,
            # which may hold either AAC or ALAC — probe to tell them apart.
            if f.suffix.lower() == out_ext:
                if out_ext != ".m4a" or _r._probe_acodec(fp, f) == codec:
                    continue
            out_final = f.with_suffix(out_ext)
            # Encode to a temp file first, then atomically move into place. This
            # also handles the ALAC-from-AAC case where source and output share
            # the .m4a extension (out_final == f) by overwriting in one step.
            tmp = f.with_name(f".__tc__{f.stem}{out_ext}")
            try:
                cp = _sp.run([ff, "-y", "-i", str(f), *enc, str(tmp)],
                             capture_output=True, timeout=600,
                             creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
                if cp.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
                    _os.replace(str(tmp), str(out_final))   # atomic; may overwrite f
                    n += 1
                    if out_final != f and not keep:
                        try: f.unlink()
                        except Exception: pass
                else:
                    try: tmp.unlink()
                    except Exception: pass
                    print(f"[transcode] ffmpeg failed for {f.name}: "
                          f"{(cp.stderr or b'')[-200:]!r}", flush=True)
            except Exception as e:
                try: tmp.unlink()
                except Exception: pass
                print(f"[transcode] {f.name}: {type(e).__name__}: {e}", flush=True)
    except Exception as e:
        print(f"[transcode] scan error: {e}", flush=True)
    return n


def _transcode_dir_to_mp3(save_dir: str, bitrate: str = "320k") -> int:
    """Backward-compat shim — see `_transcode_dir`."""
    return _transcode_dir(save_dir, "mp3")
