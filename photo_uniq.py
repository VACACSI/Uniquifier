"""Уникализатор фотографий (JPG / PNG / WEBP / BMP).

Применяет комбинацию пиксельных и метаданных-правок к каждой копии.
Все параметры — диапазоны: финальное значение выбирается случайно из [min, max].

Техники (можно включать/выключать через флаги в UNIQConfig):
  - noise        — пиксельный шум (gaussian/poisson/salt_pepper)
  - rotate       — небольшой поворот (без чёрных углов — кроп с запасом)
  - zoom         — зум-кроп (случайный якорь)
  - flip         — горизонтальное зеркало (с вероятностью flip_chance)
  - hue          — сдвиг оттенка (HSV hue-канал)
  - brightness   — яркость (HSV value-канал)
  - contrast     — контраст (через CLAHE или LinearStretch)
  - saturation   — насыщенность (HSV sat-канал)
  - blur         — лёгкое размытие (gaussian blur, убирает артефакты шума)
  - sharpen      — повышение резкости (unsharp mask)
  - tint         — цветная плашка на весь кадр (случайный цвет, малая альфа)
  - border       — тонкий тёмный бортик (меняет пиксельную структуру краёв)
  - resize_jit   — случайный ресайз ±N% и обратно (меняет хэш по-пиксельно)
  - quality_jit  — сохранение JPEG с случайным quality [min, max]
  - exif_strip   — полная зачистка EXIF-метаданных (всегда включено)
  - exif_fake    — запись случайных EXIF-полей (камера, дата, GPS-бред)

Выход: список путей к созданным копиям вида <stem>_NNxxxxxx.<ext>.

Зависимости: opencv-python (cv2), numpy, piexif (для exif_fake).
  pip install opencv-python numpy piexif
"""

from __future__ import annotations

import math
import secrets
import struct
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

@dataclass
class UNIQConfig:
    # ── количество копий ────────────────────────────────────────────────────
    copies: int = 3

    # ── шум ─────────────────────────────────────────────────────────────────
    noise_enabled: bool = True
    noise_type: str = "gaussian"          # "gaussian" | "poisson" | "salt_pepper"
    noise_intensity: tuple[float, float] = (3.0, 12.0)   # sigma для gaussian

    # ── поворот ─────────────────────────────────────────────────────────────
    rotate_enabled: bool = True
    rotate_deg: tuple[float, float] = (-2.5, 2.5)        # диапазон градусов
    rotate_chance: float = 0.85

    # ── зум-кроп ────────────────────────────────────────────────────────────
    zoom_enabled: bool = True
    zoom_range: tuple[float, float] = (1.03, 1.10)       # 1.0 = без зума

    # ── зеркало ─────────────────────────────────────────────────────────────
    flip_enabled: bool = True
    flip_chance: float = 0.4

    # ── оттенок / насыщенность / яркость ────────────────────────────────────
    hue_enabled: bool = True
    hue_shift: tuple[int, int] = (-10, 10)               # сдвиг hue [0..180]

    saturation_enabled: bool = True
    saturation_scale: tuple[float, float] = (0.88, 1.12)

    brightness_enabled: bool = True
    brightness_scale: tuple[float, float] = (0.92, 1.08)

    # ── контраст ────────────────────────────────────────────────────────────
    contrast_enabled: bool = True
    contrast_alpha: tuple[float, float] = (0.92, 1.08)   # линейный α

    # ── размытие / резкость ─────────────────────────────────────────────────
    blur_enabled: bool = False
    blur_sigma: tuple[float, float] = (0.3, 0.9)

    sharpen_enabled: bool = False
    sharpen_amount: tuple[float, float] = (0.3, 0.9)

    # ── цветная плашка ───────────────────────────────────────────────────────
    tint_enabled: bool = True
    tint_alpha: tuple[float, float] = (0.02, 0.06)       # прозрачность

    # ── бортик ───────────────────────────────────────────────────────────────
    border_enabled: bool = False
    border_frac: tuple[float, float] = (0.010, 0.025)    # доля от ширины
    border_alpha: tuple[float, float] = (0.15, 0.35)
    border_chance: float = 0.5

    # ── ресайз-джиттер ───────────────────────────────────────────────────────
    resize_jit_enabled: bool = True
    resize_jit_range: tuple[float, float] = (0.96, 0.99) # временный downsample

    # ── JPEG quality джиттер ─────────────────────────────────────────────────
    quality_jit_enabled: bool = True
    quality_range: tuple[int, int] = (88, 97)

    # ── EXIF ─────────────────────────────────────────────────────────────────
    exif_strip: bool = True
    exif_fake: bool = True     # записать случайные EXIF-поля после strip

    # ── выходной каталог ─────────────────────────────────────────────────────
    out_dir: Optional[str] = None       # None → рядом с исходником
    out_suffix: str = ""                # доп. суффикс в имени (опционально)


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _rnd(a: float, b: float) -> float:
    return a + (b - a) * (secrets.randbits(53) / (1 << 53))


def _rnd_int(a: int, b: int) -> int:
    if a == b:
        return a
    lo, hi = (a, b) if a < b else (b, a)
    return lo + secrets.randbelow(hi - lo + 1)


def _chance(p: float) -> bool:
    return secrets.randbits(32) / (1 << 32) < p


def _hex(n: int = 3) -> str:
    return f"{secrets.randbits(n * 4):0{n}x}"


# ---------------------------------------------------------------------------
# Пиксельные трансформации (BGR numpy)
# ---------------------------------------------------------------------------

def _apply_noise(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    t = cfg.noise_type
    sigma = _rnd(*cfg.noise_intensity)
    h, w = img.shape[:2]
    if t == "gaussian":
        noise = np.random.normal(0, sigma, img.shape).astype(np.float32)
        return np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    if t == "poisson":
        scale = max(1.0, sigma)
        noise = np.random.poisson(scale, img.shape).astype(np.float32) - scale
        return np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    # salt_pepper
    out = img.copy()
    n_pix = int(h * w * (sigma / 255.0) * 0.5)
    ys = [secrets.randbelow(h) for _ in range(n_pix)]
    xs = [secrets.randbelow(w) for _ in range(n_pix)]
    for y, x in zip(ys, xs):
        out[y, x] = 255 if _chance(0.5) else 0
    return out


def _apply_rotate(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    if not _chance(cfg.rotate_chance):
        return img
    h, w = img.shape[:2]
    if min(w, h) < 2:
        return img
    angle = _rnd(*cfg.rotate_deg)
    half_w, half_h = (w - 1) / 2, (h - 1) / 2
    # Все углы выходного кадра должны попадать внутрь исходного изображения.
    th = math.radians(angle)
    cos_a, sin_a = abs(math.cos(th)), abs(math.sin(th))
    scale_x = cos_a + half_h / half_w * sin_a
    scale_y = cos_a + half_w / half_h * sin_a
    scale = max(scale_x, scale_y) * 1.002
    rotation = cv2.getRotationMatrix2D((half_w, half_h), angle, scale)
    return cv2.warpAffine(img, rotation, (w, h), flags=cv2.INTER_LANCZOS4,
                          borderMode=cv2.BORDER_REFLECT_101)


def _apply_zoom(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    zoom = _rnd(*cfg.zoom_range)
    if zoom <= 1.001:
        return img
    h, w = img.shape[:2]
    crop_h = int(h / zoom)
    crop_w = int(w / zoom)
    # случайный якорь кропа
    max_y = h - crop_h
    max_x = w - crop_w
    y0 = secrets.randbelow(max(1, max_y + 1))
    x0 = secrets.randbelow(max(1, max_x + 1))
    cropped = img[y0:y0 + crop_h, x0:x0 + crop_w]
    return cv2.resize(cropped, (w, h), interpolation=cv2.INTER_LANCZOS4)


def _apply_hsv(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    if cfg.hue_enabled:
        shift = _rnd_int(*cfg.hue_shift)
        hsv[:, :, 0] = (hsv[:, :, 0] + shift) % 180
    if cfg.saturation_enabled:
        sc = _rnd(*cfg.saturation_scale)
        hsv[:, :, 1] = np.clip(hsv[:, :, 1] * sc, 0, 255)
    if cfg.brightness_enabled:
        bc = _rnd(*cfg.brightness_scale)
        hsv[:, :, 2] = np.clip(hsv[:, :, 2] * bc, 0, 255)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)


def _apply_contrast(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    alpha = _rnd(*cfg.contrast_alpha)
    beta = (1.0 - alpha) * 128.0
    return np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)


def _apply_blur(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    sigma = _rnd(*cfg.blur_sigma)
    ksize = int(sigma * 4) | 1  # нечётное
    ksize = max(3, ksize)
    return cv2.GaussianBlur(img, (ksize, ksize), sigma)


def _apply_sharpen(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    amount = _rnd(*cfg.sharpen_amount)
    blurred = cv2.GaussianBlur(img, (0, 0), 3)
    return cv2.addWeighted(img, 1.0 + amount, blurred, -amount, 0)


def _apply_tint(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    alpha = _rnd(*cfg.tint_alpha)
    b = secrets.randbelow(256)
    g = secrets.randbelow(256)
    r = secrets.randbelow(256)
    tint = np.full_like(img, (b, g, r), dtype=np.uint8)
    return cv2.addWeighted(img, 1.0 - alpha, tint, alpha, 0)


def _apply_border(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    if not _chance(cfg.border_chance):
        return img
    h, w = img.shape[:2]
    bw = max(1, int(w * _rnd(*cfg.border_frac)))
    alpha = _rnd(*cfg.border_alpha)
    out = img.copy().astype(np.float32)
    out[:, :bw] *= (1 - alpha)
    out[:, w - bw:] *= (1 - alpha)
    out[:bw, :] *= (1 - alpha)
    out[h - bw:, :] *= (1 - alpha)
    return np.clip(out, 0, 255).astype(np.uint8)


def _apply_resize_jit(img: np.ndarray, cfg: UNIQConfig) -> np.ndarray:
    h, w = img.shape[:2]
    scale = _rnd(*cfg.resize_jit_range)
    new_w = max(32, int(w * scale))
    new_h = max(32, int(h * scale))
    small = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LANCZOS4)


# ---------------------------------------------------------------------------
# EXIF
# ---------------------------------------------------------------------------

CAMERA_MAKES = ["Apple", "Samsung", "Google", "Xiaomi", "Sony", "OnePlus", "Huawei"]
CAMERA_MODELS = {
    "Apple": ["iPhone 13", "iPhone 14", "iPhone 15", "iPhone 14 Pro"],
    "Samsung": ["Galaxy S22", "Galaxy S23", "Galaxy A54", "Galaxy S21 Ultra"],
    "Google": ["Pixel 7", "Pixel 8", "Pixel 7 Pro"],
    "Xiaomi": ["Redmi Note 12", "Mi 12", "Poco X5 Pro"],
    "Sony": ["Xperia 1 IV", "Xperia 5 IV"],
    "OnePlus": ["OnePlus 11", "OnePlus 10 Pro"],
    "Huawei": ["P50 Pro", "Mate 50"],
}
SOFTWARE = ["Adobe Lightroom 7.0", "Snapseed", "VSCO", "Camera 3.4.1", "Halide Mark III"]


def _fake_exif_bytes(w: int, h: int) -> bytes:
    """Создаёт минимальный набор EXIF-байт через piexif (опционально)."""
    try:
        import piexif

        make = secrets.choice(CAMERA_MAKES)
        model = secrets.choice(CAMERA_MODELS[make])
        software = secrets.choice(SOFTWARE)

        # случайная дата в диапазоне последних 2 лет
        now = int(time.time())
        ts = now - secrets.randbelow(2 * 365 * 86400)
        from datetime import datetime, timezone
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        dt_str = dt.strftime("%Y:%m:%d %H:%M:%S")

        # случайные GPS-координаты (широта 0-70, долгота 0-180)
        lat_deg = secrets.randbelow(70)
        lat_min = secrets.randbelow(60)
        lat_sec_num = secrets.randbelow(6000)
        lon_deg = secrets.randbelow(180)
        lon_min = secrets.randbelow(60)
        lon_sec_num = secrets.randbelow(6000)

        exif_ifd = {
            piexif.ExifIFD.DateTimeOriginal: dt_str.encode(),
            piexif.ExifIFD.DateTimeDigitized: dt_str.encode(),
            piexif.ExifIFD.PixelXDimension: w,
            piexif.ExifIFD.PixelYDimension: h,
            piexif.ExifIFD.ColorSpace: 1,
            piexif.ExifIFD.FocalLength: (_rnd_int(24, 85), 1),
            piexif.ExifIFD.ISOSpeedRatings: secrets.choice([50, 100, 200, 400, 800, 1600]),
            piexif.ExifIFD.ExposureTime: (1, secrets.choice([30, 60, 120, 250, 500, 1000])),
            piexif.ExifIFD.FNumber: (secrets.choice([18, 20, 22, 28, 35, 40, 56]), 10),
            piexif.ExifIFD.WhiteBalance: 0,
        }
        gps_ifd = {
            piexif.GPSIFD.GPSLatitudeRef: b"N",
            piexif.GPSIFD.GPSLatitude: ((lat_deg, 1), (lat_min, 1), (lat_sec_num, 100)),
            piexif.GPSIFD.GPSLongitudeRef: b"E",
            piexif.GPSIFD.GPSLongitude: ((lon_deg, 1), (lon_min, 1), (lon_sec_num, 100)),
            piexif.GPSIFD.GPSAltitude: (_rnd_int(0, 500), 1),
            piexif.GPSIFD.GPSAltitudeRef: b"\x00",
        }
        zeroth_ifd = {
            piexif.ImageIFD.Make: make.encode(),
            piexif.ImageIFD.Model: model.encode(),
            piexif.ImageIFD.Software: software.encode(),
            piexif.ImageIFD.DateTime: dt_str.encode(),
            piexif.ImageIFD.ImageWidth: w,
            piexif.ImageIFD.ImageLength: h,
            piexif.ImageIFD.Orientation: secrets.choice([1, 1, 1, 6, 8]),  # в осн. 1
        }
        exif_dict = {"0th": zeroth_ifd, "Exif": exif_ifd, "GPS": gps_ifd}
        return piexif.dump(exif_dict)
    except Exception:
        return b""


# ---------------------------------------------------------------------------
# Основная функция
# ---------------------------------------------------------------------------

def uniquify_photo(
    src: str | Path,
    cfg: UNIQConfig | None = None,
    progress: Optional[Callable[[float], None]] = None,
    log: Callable[[str], None] = print,
) -> list[Path]:
    """Создаёт cfg.copies уникальных копий фото src.

    Возвращает список путей к созданным файлам.
    """
    if cfg is None:
        cfg = UNIQConfig()

    src = Path(src)
    if not src.exists():
        raise FileNotFoundError(f"Файл не найден: {src}")

    ext = src.suffix.lower()
    supported = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
    if ext not in supported:
        raise ValueError(f"Неподдерживаемый формат: {ext}. Поддерживаются: {supported}")

    # Загрузка
    data = np.frombuffer(src.read_bytes(), dtype=np.uint8)
    img_orig = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img_orig is None:
        raise RuntimeError(f"cv2 не смог открыть: {src}")

    h_orig, w_orig = img_orig.shape[:2]

    # Выходной каталог
    if cfg.out_dir:
        out_dir = Path(cfg.out_dir)
    else:
        out_dir = src.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    # Определить выходной формат
    is_jpeg = ext in (".jpg", ".jpeg")
    out_ext = ext

    outs: list[Path] = []

    for i in range(1, cfg.copies + 1):
        img = img_orig.copy()

        # 1. Зум-кроп
        if cfg.zoom_enabled:
            img = _apply_zoom(img, cfg)

        # 2. Поворот
        if cfg.rotate_enabled:
            img = _apply_rotate(img, cfg)

        # 3. Зеркало
        if cfg.flip_enabled and _chance(cfg.flip_chance):
            img = cv2.flip(img, 1)

        # 4. HSV (hue / sat / bright)
        if any([cfg.hue_enabled, cfg.saturation_enabled, cfg.brightness_enabled]):
            img = _apply_hsv(img, cfg)

        # 5. Контраст
        if cfg.contrast_enabled:
            img = _apply_contrast(img, cfg)

        # 6. Шум
        if cfg.noise_enabled:
            img = _apply_noise(img, cfg)

        # 7. Размытие (до или после шума — опционально)
        if cfg.blur_enabled:
            img = _apply_blur(img, cfg)

        # 8. Резкость
        if cfg.sharpen_enabled:
            img = _apply_sharpen(img, cfg)

        # 9. Тинт-плашка
        if cfg.tint_enabled:
            img = _apply_tint(img, cfg)

        # 10. Бортик
        if cfg.border_enabled:
            img = _apply_border(img, cfg)

        # 11. Ресайз-джиттер (меняет хэш по всем пикселям)
        if cfg.resize_jit_enabled:
            img = _apply_resize_jit(img, cfg)

        # Сохранение во временный буфер
        suffix = cfg.out_suffix or ""
        uid = _hex(3)
        copy_n = f"{i:02d}"
        stem = src.stem
        out_name = f"{stem}_{copy_n}{uid}{suffix}{out_ext}"
        out_path = out_dir / out_name

        encode_params = []
        if is_jpeg:
            q = _rnd_int(*cfg.quality_range) if cfg.quality_jit_enabled else 95
            encode_params = [cv2.IMWRITE_JPEG_QUALITY, q]
        elif ext == ".png":
            encode_params = [cv2.IMWRITE_PNG_COMPRESSION, 6]

        ok, buf = cv2.imencode(out_ext, img, encode_params)
        if not ok:
            raise RuntimeError(f"Ошибка кодирования копии {i}")

        raw_bytes = buf.tobytes()

        # EXIF: strip + fake
        if is_jpeg:
            try:
                import piexif
                if cfg.exif_strip:
                    output = BytesIO()
                    piexif.remove(raw_bytes, output)
                    raw_bytes = output.getvalue()
                if cfg.exif_fake:
                    exif_b = _fake_exif_bytes(w_orig, h_orig)
                    if exif_b:
                        output = BytesIO()
                        piexif.insert(exif_b, raw_bytes, output)
                        raw_bytes = output.getvalue()
            except ImportError:
                pass   # piexif не установлен — пропускаем

        out_path.write_bytes(raw_bytes)

        desc_parts = []
        if cfg.zoom_enabled:
            desc_parts.append("зум")
        if cfg.rotate_enabled:
            desc_parts.append("поворот")
        if cfg.noise_enabled:
            desc_parts.append(f"шум({cfg.noise_type})")
        if cfg.hue_enabled:
            desc_parts.append("hue")
        if cfg.tint_enabled:
            desc_parts.append("tint")
        if cfg.resize_jit_enabled:
            desc_parts.append("resize-jit")

        log(f"[photo_uniq] копия {i}/{cfg.copies} → {out_path.name} | {' + '.join(desc_parts)}")

        if progress:
            progress(i / cfg.copies)

        outs.append(out_path)

    return outs


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Уникализатор фотографий")
    ap.add_argument("src", help="Исходное фото (jpg/png/webp/bmp)")
    ap.add_argument("--copies", type=int, default=3, help="Количество копий (default: 3)")
    ap.add_argument("--out-dir", default="", help="Папка для вывода (по умолчанию: рядом с исходником)")
    ap.add_argument("--noise-type", choices=["gaussian", "poisson", "salt_pepper"], default="gaussian")
    ap.add_argument("--noise-intensity", nargs=2, type=float, default=[3.0, 12.0], metavar=("MIN", "MAX"))
    ap.add_argument("--rotate-deg", nargs=2, type=float, default=[-2.5, 2.5], metavar=("MIN", "MAX"))
    ap.add_argument("--zoom", nargs=2, type=float, default=[1.03, 1.10], metavar=("MIN", "MAX"))
    ap.add_argument("--hue-shift", nargs=2, type=int, default=[-10, 10], metavar=("MIN", "MAX"))
    ap.add_argument("--quality", nargs=2, type=int, default=[88, 97], metavar=("MIN", "MAX"))
    ap.add_argument("--no-flip", action="store_true")
    ap.add_argument("--no-tint", action="store_true")
    ap.add_argument("--no-noise", action="store_true")
    ap.add_argument("--no-rotate", action="store_true")
    ap.add_argument("--no-zoom", action="store_true")
    ap.add_argument("--no-hue", action="store_true")
    ap.add_argument("--no-resize-jit", action="store_true")
    ap.add_argument("--blur", action="store_true")
    ap.add_argument("--sharpen", action="store_true")
    ap.add_argument("--border", action="store_true")
    ap.add_argument("--no-exif-fake", action="store_true")
    a = ap.parse_args()

    cfg = UNIQConfig(
        copies=a.copies,
        out_dir=a.out_dir or None,
        noise_type=a.noise_type,
        noise_intensity=tuple(a.noise_intensity),
        rotate_deg=tuple(a.rotate_deg),
        zoom_range=tuple(a.zoom),
        hue_shift=tuple(a.hue_shift),
        quality_range=tuple(a.quality),
        flip_enabled=not a.no_flip,
        tint_enabled=not a.no_tint,
        noise_enabled=not a.no_noise,
        rotate_enabled=not a.no_rotate,
        zoom_enabled=not a.no_zoom,
        hue_enabled=not a.no_hue,
        resize_jit_enabled=not a.no_resize_jit,
        blur_enabled=a.blur,
        sharpen_enabled=a.sharpen,
        border_enabled=a.border,
        exif_fake=not a.no_exif_fake,
    )

    results = uniquify_photo(a.src, cfg)
    print(f"\n✓ Готово: {len(results)} копий")
    for p in results:
        print(f"  {p}")
