"""Batch integration for the photo and video processors from D:\\instagram."""

import inspect
import json
from dataclasses import asdict, replace
from pathlib import Path

import creator
import photo_uniq
from config import VIDEO_QUALITY


PHOTO_PRESETS = {
    1: dict(noise_intensity=(2.0, 6.0), zoom_range=(1.02, 1.05),
            rotate_deg=(-1.5, 1.5), rotate_chance=0.6),
    2: {},
    3: dict(noise_intensity=(6.0, 14.0), zoom_range=(1.06, 1.14),
            rotate_deg=(-3.5, 3.5), rotate_chance=0.95,
            blur_enabled=True, sharpen_enabled=True, border_enabled=True,
            resize_jit_range=(0.94, 0.99), quality_range=(82, 93)),
}

CREATOR_DEFAULTS = {
    name: param.default
    for name, param in inspect.signature(creator.generate).parameters.items()
    if name not in {"segments", "progress", "log"}
}


def _read_json(path: str, allowed: dict) -> dict:
    if not path:
        return {}
    values = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(values, dict):
        raise ValueError(f"{path}: ожидается JSON-объект")
    extra = values.keys() - allowed.keys()
    if extra:
        raise ValueError(f"{path}: неизвестные параметры: {', '.join(sorted(extra))}")
    return values


def photo_config(strength: int, *, copies: int = 3, mirror: bool | None = None,
                 config_path: str = "", out_dir: str = "") -> photo_uniq.UNIQConfig:
    cfg = photo_uniq.UNIQConfig(copies=copies, flip_enabled=True if mirror is None else mirror,
                              **PHOTO_PRESETS[strength])
    values = _read_json(config_path, asdict(cfg))
    if out_dir:
        values["out_dir"] = out_dir
    cfg = replace(cfg, **values)
    if type(cfg.copies) is not int or cfg.copies < 1:
        raise ValueError("copies должно быть положительным целым числом")
    if cfg.noise_type not in {"gaussian", "poisson", "salt_pepper"}:
        raise ValueError("noise_type: gaussian, poisson или salt_pepper")
    return cfg


def video_config(strength: int, options, out_dir: str) -> dict:
    quality = next(name for name, (preset, _) in VIDEO_QUALITY.items() if preset == options.encoder_preset)
    defaults = {
        **CREATOR_DEFAULTS,
        "strength": strength,
        "copies": options.copies,
        "flip": bool(options.mirror),
        "fit": {"blur": "blur", "cover": "cover"}.get(options.video_bg, "auto"),
        "quality": quality,
        "resolution": "1080p" if options.resolution == "1080p" else "720p",
    }
    values = _read_json(options.creator_config, defaults)
    defaults.update(values)
    if "quality" not in values and "crf_override" not in values and options.crf != VIDEO_QUALITY[quality][1]:
        defaults["crf_override"] = options.crf
    if "crf_jitter" not in values:
        defaults["crf_jitter"] = options.crf_jitter
    defaults["out_dir"] = options.output_path or defaults["out_dir"] or out_dir
    if type(defaults["copies"]) is not int or defaults["copies"] < 1:
        raise ValueError("copies должно быть положительным целым числом")
    for key, choices in (("quality", creator.QUALITY), ("strength", creator.STRENGTH),
                         ("resolution", creator.RESOLUTIONS), ("fit", {"auto", "cover", "blur"}),
                         ("text_pos", {"top", "center", "bottom"})):
        if defaults[key] not in choices:
            raise ValueError(f"{key}: {', '.join(map(str, choices))}")
    return defaults
