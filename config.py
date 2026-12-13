"""Конфигурация структурированных папок проекта и пресетов уникализации."""

import random
from dataclasses import dataclass, replace
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MEDIA_DIR = BASE_DIR / "media"

# Структурированные рабочие папки по умолчанию
DIRS = {
    "photo_input": MEDIA_DIR / "photo" / "input",
    "photo_output": MEDIA_DIR / "photo" / "output",
    "video_input": MEDIA_DIR / "video" / "input",
    "video_output": MEDIA_DIR / "video" / "output",
    "bg": MEDIA_DIR / "bg",
    "music": MEDIA_DIR / "music",
}

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mpg", ".mpeg", ".3gp"}
AUDIO_EXTS = {".mp3", ".wav", ".aac", ".m4a", ".ogg", ".flac"}
VIDEO_QUALITY = {"fast": ("veryfast", 24), "balanced": ("medium", 23), "high": ("slow", 22)}


@dataclass(frozen=True, kw_only=True)
class VideoCompression:
    crf: int = VIDEO_QUALITY["fast"][1]
    encoder_preset: str = VIDEO_QUALITY["fast"][0]
    crf_jitter: int = 1
    resolution: str = "720p"

    def quality_for(self, seed: int) -> int:
        rng = random.Random(f"video-compression:{seed}")
        return max(20, min(51, self.crf + rng.randint(-self.crf_jitter, self.crf_jitter)))


@dataclass(frozen=True)
class PhotoPreset:
    name: str
    label: str
    crop_pct: tuple[float, float]       # % обрезки с каждого края
    rotate_abs: tuple[float, float]     # |угол| поворота в градусах (знак +/- случайный)
    brightness_delta: tuple[float, float]  # отклонение яркости от 1.0
    contrast_delta: tuple[float, float]    # отклонение контраста от 1.0
    saturation_delta: tuple[float, float]  # отклонение насыщенности от 1.0
    tint_strength: tuple[int, int]      # сдвиг цветового тона (0..30)
    vignette_strength: float            # сила виньетки (0.0..1.0)
    border_px: tuple[int, int]          # рамка по краям (px)
    noise_sigma: tuple[float, float]    # сила зерна/шума (0..255)
    jpeg_quality: tuple[int, int]       # качество JPEG
    sharpness: tuple[float, float] = (1.0, 1.0)
    edge_blur: tuple[float, float] = (0.0, 0.0)
    line_count: tuple[int, int] = (0, 0)
    snow_count: tuple[int, int] = (0, 0)
    snow_radius: int = 2
    photo_bg_fill: tuple[float, float] = (0.80, 0.90)
    photo_bg_blur: tuple[float, float] = (2.0, 6.0)
    video_bg_fill: tuple[float, float] = (0.78, 0.88)
    noise_type: str = "gaussian"
    hue_delta: float = 0.0
    tint_opacity: float = 0.0
    full_blur: tuple[float, float] = (0.0, 0.0)
    resize_scale: tuple[float, float] = (1.0, 1.0)
    rotate_chance: float = 1.0
    mirror_chance: float = 1.0
    border_chance: float = 1.0
    border_opacity: float = 0.3
    write_exif: bool = True


@dataclass(frozen=True)
class VideoPreset:
    name: str
    label: str
    crop_pct: tuple[float, float]       # % обрезки с каждого края (зум)
    rotate_abs: tuple[float, float]     # |угол| поворота в градусах (знак +/- случайный)
    brightness_delta: tuple[float, float]  # |отклонение| яркости (-1..1)
    contrast_delta: tuple[float, float]    # |отклонение| контраста от 1.0
    saturation_delta: tuple[float, float]  # |отклонение| насыщенности от 1.0
    gamma_delta: tuple[float, float]       # |отклонение| гаммы от 1.0
    color_shift: float                  # сдвиг цветового баланса (0..0.3)
    vignette: bool                      # добавлять ли виньетку
    noise_strength: tuple[int, int]     # ffmpeg noise c0s (0..100)
    speed_delta: tuple[float, float]    # |отклонение| скорости от 1.0
    pitch_delta: tuple[float, float]    # |отклонение| тона аудио от 1.0
    trim_start_sec: tuple[float, float] # обрезка начала (сек)
    sharpness: float = 0.0
    snow_count: int = 0
    fade_sec: float = 0.0
    pink_noise: tuple[float, float] = (0.0, 0.0)
    bg_fill: tuple[float, float] = (0.82, 0.90)
    blur_bg_fill: tuple[float, float] = (0.84, 0.92)
    original_volume: tuple[float, float] = (0.95, 1.05)
    original_mix_volume: float = 0.75
    music_mix_volume: tuple[float, float] = (0.16, 0.30)
    music_replace_volume: tuple[float, float] = (0.75, 0.95)
    trim_end_sec: tuple[float, float] = (0.0, 0.0)
    fps_delta: float = 0.0
    rotate_chance: float = 1.0
    mirror_chance: float = 1.0
    hue_delta: float = 0.0
    tint_opacity: float = 0.0
    band_chance: float = 0.0
    vignette_chance: float = 1.0
    full_color_noise: bool = False
    music_offset_sec: float = 0.0
    music_fade_in: float = 0.0
    music_fade_out: float = 0.0
    noise_color: str = "pink"
    random_comment: bool = False


# Defaults written by older versions of the settings menu.
LEGACY_PHOTO_PRESETS = {
    "1": PhotoPreset(
        name="light",
        label="Лёгкая",
        crop_pct=(0.005, 0.015),
        rotate_abs=(0.2, 0.6),
        brightness_delta=(0.02, 0.04),
        contrast_delta=(0.02, 0.05),
        saturation_delta=(0.02, 0.05),
        tint_strength=(0, 3),
        vignette_strength=0.0,
        border_px=(0, 0),
        noise_sigma=(1.0, 2.5),
        jpeg_quality=(91, 96),
    ),
    "2": PhotoPreset(
        name="medium",
        label="Средняя",
        crop_pct=(0.020, 0.045),
        rotate_abs=(1.0, 2.2),
        brightness_delta=(0.06, 0.12),
        contrast_delta=(0.08, 0.16),
        saturation_delta=(0.10, 0.22),
        tint_strength=(5, 12),
        vignette_strength=0.25,
        border_px=(0, 0),
        noise_sigma=(4.0, 8.0),
        jpeg_quality=(86, 93),
        line_count=(18, 35),
        snow_count=(25, 50),
    ),
    "3": PhotoPreset(
        name="strong",
        label="Сильная",
        crop_pct=(0.050, 0.100),
        rotate_abs=(3.0, 6.0),
        brightness_delta=(0.12, 0.22),
        contrast_delta=(0.18, 0.32),
        saturation_delta=(0.22, 0.42),
        tint_strength=(14, 28),
        vignette_strength=0.55,
        border_px=(6, 16),
        noise_sigma=(10.0, 18.0),
        jpeg_quality=(80, 89),
        sharpness=(1.15, 1.45),
        edge_blur=(3.0, 5.5),
        line_count=(45, 90),
        snow_count=(60, 120),
        snow_radius=3,
    ),
}

LEGACY_VIDEO_PRESETS = {
    "1": VideoPreset(
        name="light",
        label="Лёгкая",
        crop_pct=(0.005, 0.015),
        rotate_abs=(0.2, 0.6),
        brightness_delta=(0.01, 0.03),
        contrast_delta=(0.02, 0.04),
        saturation_delta=(0.02, 0.05),
        gamma_delta=(0.02, 0.04),
        color_shift=0.0,
        vignette=False,
        noise_strength=(1, 3),
        speed_delta=(0.01, 0.02),
        pitch_delta=(0.01, 0.02),
        trim_start_sec=(0.0, 0.05),
    ),
    "2": VideoPreset(
        name="medium",
        label="Средняя",
        crop_pct=(0.025, 0.050),
        rotate_abs=(1.0, 2.2),
        brightness_delta=(0.04, 0.08),
        contrast_delta=(0.08, 0.15),
        saturation_delta=(0.10, 0.22),
        gamma_delta=(0.05, 0.10),
        color_shift=0.06,
        vignette=False,
        noise_strength=(5, 9),
        speed_delta=(0.03, 0.06),
        pitch_delta=(0.02, 0.04),
        trim_start_sec=(0.05, 0.15),
        snow_count=45,
        fade_sec=0.35,
    ),
    "3": VideoPreset(
        name="strong",
        label="Сильная",
        crop_pct=(0.060, 0.110),
        rotate_abs=(2.5, 5.0),
        brightness_delta=(0.08, 0.15),
        contrast_delta=(0.16, 0.30),
        saturation_delta=(0.22, 0.42),
        gamma_delta=(0.10, 0.20),
        color_shift=0.14,
        vignette=True,
        noise_strength=(12, 20),
        speed_delta=(0.07, 0.13),
        pitch_delta=(0.04, 0.08),
        trim_start_sec=(0.10, 0.35),
        sharpness=0.8,
        snow_count=95,
        fade_sec=0.35,
        pink_noise=(0.008, 0.018),
    ),
}


def _increase_range(bounds: tuple[float, float]) -> tuple[float, float]:
    low, high = bounds
    return round(low * 1.15, 4), round(high * 1.15, 4)


PHOTO_MODE_EFFECTS = {
    "1": dict(hue_delta=3, tint_opacity=0.02, resize_scale=(0.98, 0.99), rotate_chance=0.6),
    "2": dict(hue_delta=6, tint_opacity=0.04, resize_scale=(0.96, 0.99),
              rotate_chance=0.85, noise_type="poisson"),
    "3": dict(hue_delta=10, tint_opacity=0.06, resize_scale=(0.94, 0.99),
              rotate_chance=0.95, full_blur=(0.3, 0.9), border_chance=0.5, noise_type="salt_pepper"),
}

VIDEO_MODE_EFFECTS = {
    "1": dict(trim_end_sec=(0.15, 0.5), rotate_chance=0.5, hue_delta=5, tint_opacity=0.03,
              music_offset_sec=15),
    "2": dict(trim_end_sec=(0.3, 0.9), rotate_chance=0.8, hue_delta=9, tint_opacity=0.05,
              band_chance=0.55, music_offset_sec=30, pink_noise=(0.008, 0.015), noise_color="random"),
    "3": dict(trim_end_sec=(0.5, 1.4), rotate_chance=1.0, hue_delta=14, tint_opacity=0.08,
              band_chance=0.8, vignette_chance=0.6, music_offset_sec=45,
              noise_color="random"),
}


PHOTO_PRESETS = {
    number: replace(
        preset,
        crop_pct=_increase_range(preset.crop_pct),
        rotate_abs=_increase_range(preset.rotate_abs),
        brightness_delta=_increase_range(preset.brightness_delta),
        contrast_delta=_increase_range(preset.contrast_delta),
        saturation_delta=_increase_range(preset.saturation_delta),
        noise_sigma=_increase_range(preset.noise_sigma),
        mirror_chance=0.4,
        **PHOTO_MODE_EFFECTS[number],
    )
    for number, preset in LEGACY_PHOTO_PRESETS.items()
}

VIDEO_PRESETS = {
    number: replace(
        preset,
        crop_pct=_increase_range(preset.crop_pct),
        rotate_abs=_increase_range(preset.rotate_abs),
        brightness_delta=_increase_range(preset.brightness_delta),
        contrast_delta=_increase_range(preset.contrast_delta),
        saturation_delta=_increase_range(preset.saturation_delta),
        noise_strength=(preset.noise_strength[0] + 1, preset.noise_strength[1] + 1),
        speed_delta=_increase_range(preset.speed_delta),
        pitch_delta=_increase_range(preset.pitch_delta),
        fps_delta=0.02, mirror_chance=0.5, full_color_noise=True,
        music_fade_in=0.7, music_fade_out=1.5, random_comment=True,
        **VIDEO_MODE_EFFECTS[number],
    )
    for number, preset in LEGACY_VIDEO_PRESETS.items()
}
