"""Движок уникализации фото (Pillow + NumPy + piexif + FFmpeg для видео-фона)."""

import math
import random
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import piexif
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from config import PhotoPreset, VideoCompression
from localization import tr
from utils import (
    encode_mp4,
    compute_dhash,
    extract_random_frame,
    file_md5,
    hamming_distance,
    make_output_path,
    probe_media,
    random_creation_time,
    random_creation_ts,
    randomize_video_metadata,
)

CAMERA_MODELS = [
    ("Apple", "iPhone 14 Pro"),
    ("Apple", "iPhone 15"),
    ("Apple", "iPhone 15 Pro Max"),
    ("Samsung", "SM-S918B"),
    ("Samsung", "SM-S928B"),
    ("Google", "Pixel 8 Pro"),
]


@dataclass
class PhotoResult:
    src: Path
    dst: Path
    seed: int
    dhash_dist: int | None
    src_md5: str
    dst_md5: str


def _rand_signed(rng: random.Random, bounds: tuple[float, float]) -> float:
    """Возвращает случайное отклонение с гарантированным минимальным порогом и случайным знаком."""
    val = rng.uniform(*bounds)
    return val if rng.random() < 0.5 else -val


def _apply_vignette(arr: np.ndarray, strength: float) -> np.ndarray:
    """Накладывает мягкую затемняющую виньетку по краям изображения."""
    if strength <= 0:
        return arr
    h, w = arr.shape[:2]
    y = np.linspace(-1.0, 1.0, h)[:, None]
    x = np.linspace(-1.0, 1.0, w)[None, :]
    dist = np.sqrt(x * x + y * y) / np.sqrt(2.0)
    mask = np.clip(1.0 - strength * (dist ** 2.2), 0.25, 1.0)[..., None]
    return np.clip(arr * mask, 0, 255)


def _apply_snow_layer(img: Image.Image, rng: random.Random, count: int, max_radius: int) -> Image.Image:
    """Накладывает полупрозрачный слой снежинок/бликов (порт SnowLayer из new-unique)."""
    w, h = img.size
    snow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(snow)
    for _ in range(count):
        x = rng.randint(0, w)
        y = rng.randint(0, h)
        r = rng.randint(1, max_radius)
        alpha = rng.randint(45, 175)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, alpha))
    base = img.convert("RGBA")
    base.paste(snow, (0, 0), mask=snow)
    return base.convert("RGB")


def _apply_lines_layer(img: Image.Image, rng: random.Random, density: int) -> Image.Image:
    """Накладывает случайные цветные микро-штрихи (порт LinesLayer из new-unique)."""
    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for _ in range(density):
        x1 = rng.randint(0, w)
        y1 = rng.randint(0, h)
        length = rng.randint(6, 22)
        angle = rng.uniform(0, 6.28)
        x2 = int(x1 + length * np.cos(angle))
        y2 = int(y1 + length * np.sin(angle))
        color = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255), rng.randint(40, 110))
        draw.line((x1, y1, x2, y2), fill=color, width=rng.randint(1, 2))
    base = img.convert("RGBA")
    base.paste(overlay, (0, 0), mask=overlay)
    return base.convert("RGB")


def _apply_edge_blur_layer(img: Image.Image, rng: random.Random, intensity: float = 4.0) -> Image.Image:
    """Размывает края изображения с мягкой растушёвкой (порт BlurLayer из new-unique)."""
    w, h = img.size
    blurred = img.filter(ImageFilter.GaussianBlur(intensity))
    mask = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(mask)
    inset_x = int(w * rng.uniform(0.08, 0.14))
    inset_y = int(h * rng.uniform(0.08, 0.14))
    draw.rectangle((inset_x, inset_y, w - inset_x, h - inset_y), fill=0)
    mask = mask.filter(ImageFilter.GaussianBlur(max(10, min(w, h) // 25)))
    out = img.copy()
    out.paste(blurred, (0, 0), mask)
    return out


def _apply_transforms(
    img: Image.Image,
    preset: PhotoPreset,
    rng: random.Random,
    mirror: bool,
    effects: bool = False,
) -> Image.Image:
    """Применяет набор микро- и видимых трансформаций к изображению."""
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size

    if mirror and rng.random() < preset.mirror_chance:
        img = ImageOps.mirror(img)

    angle = _rand_signed(rng, preset.rotate_abs) if rng.random() < preset.rotate_chance else 0.0
    if abs(angle) > 0.05:
        padding = math.ceil(max(w, h) * abs(math.sin(math.radians(angle))) / 2) + 3
        reflected = np.pad(np.asarray(img), ((padding, padding), (padding, padding), (0, 0)), mode="reflect")
        rotated = Image.fromarray(reflected).rotate(angle, resample=Image.Resampling.BICUBIC)
        img = rotated.crop((padding, padding, padding + w, padding + h))

    scale = 1.0 - 2.0 * rng.uniform(*preset.crop_pct)
    if scale < 1.0:
        crop_w, crop_h = w * scale, h * scale
        x, y = rng.uniform(0, w - crop_w), rng.uniform(0, h - crop_h)
        img = img.resize((w, h), Image.Resampling.LANCZOS, box=(x, y, x + crop_w, y + crop_h))

    # 3. Выраженная цветокоррекция (яркость, контраст, насыщенность, резкость)
    bri_factor = max(0.65, 1.0 + _rand_signed(rng, preset.brightness_delta))
    con_factor = max(0.65, 1.0 + _rand_signed(rng, preset.contrast_delta))
    sat_factor = max(0.50, 1.0 + _rand_signed(rng, preset.saturation_delta))
    img = ImageEnhance.Brightness(img).enhance(bri_factor)
    img = ImageEnhance.Contrast(img).enhance(con_factor)
    img = ImageEnhance.Color(img).enhance(sat_factor)
    if preset.sharpness != (1.0, 1.0):
        img = ImageEnhance.Sharpness(img).enhance(rng.uniform(*preset.sharpness))

    if preset.hue_delta:
        hsv = np.array(img.convert("HSV"))
        shift = round(rng.uniform(-preset.hue_delta, preset.hue_delta) * 256 / 360)
        hsv[..., 0] = (hsv[..., 0].astype(np.int16) + shift) % 256
        img = Image.frombytes("HSV", (w, h), hsv.tobytes()).convert("RGB")

    # 4. Цветовой тональный сдвиг, виньетка и зерно/шум
    arr = np.asarray(img, dtype=np.float32)

    tint = rng.randint(*preset.tint_strength)
    if tint > 0:
        channel_shifts = np.array([
            rng.randint(-tint, tint),
            rng.randint(-tint // 2, tint // 2),
            rng.randint(-tint, tint),
        ], dtype=np.float32)
        arr = np.clip(arr + channel_shifts, 0, 255)
    if preset.tint_opacity:
        alpha = rng.uniform(preset.tint_opacity / 2, preset.tint_opacity)
        color = np.array([rng.randrange(256) for _ in range(3)], dtype=np.float32)
        arr = arr * (1 - alpha) + color * alpha

    if preset.vignette_strength > 0:
        arr = _apply_vignette(arr, preset.vignette_strength)

    sigma = rng.uniform(*preset.noise_sigma)
    if sigma > 0:
        np_rng = np.random.default_rng(rng.randint(0, 2**31 - 1))
        if preset.noise_type == "salt_pepper":
            mask = np_rng.random(arr.shape[:2])
            chance = sigma / 510
            arr[mask < chance / 2] = 0
            arr[mask > 1 - chance / 2] = 255
        else:
            if preset.noise_type == "poisson":
                mean = max(1.0, sigma)
                noise = np_rng.poisson(mean, arr.shape) - mean
            else:
                noise = np_rng.normal(0.0, sigma, arr.shape)
            arr = np.clip(arr + noise, 0, 255)

    img = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    if preset.full_blur[1] > 0:
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(*preset.full_blur)))

    # 5. Визуальные слои эффектов (из new-unique: снег, микро-линии, мягкий блюр краёв)
    if effects:
        if preset.edge_blur[1] > 0:
            img = _apply_edge_blur_layer(img, rng, intensity=rng.uniform(*preset.edge_blur))
        if preset.line_count[1] > 0:
            img = _apply_lines_layer(img, rng, density=rng.randint(*preset.line_count))
        if preset.snow_count[1] > 0:
            img = _apply_snow_layer(img, rng, count=rng.randint(*preset.snow_count), max_radius=preset.snow_radius)

    b_min, b_max = preset.border_px
    if b_max > 0 and rng.random() < preset.border_chance:
        border = min(rng.randint(b_min, b_max), (min(w, h) - 1) // 2)
        if border:
            mask = Image.new("L", (w, h), round(255 * preset.border_opacity))
            mask.paste(0, (border, border, w - border, h - border))
            img.paste((0, 0, 0), mask=mask)

    if preset.resize_scale != (1.0, 1.0):
        scale = rng.uniform(*preset.resize_scale)
        size = max(1, round(w * scale)), max(1, round(h * scale))
        img = img.resize(size, Image.Resampling.BOX).resize((w, h), Image.Resampling.LANCZOS)

    return img


def _composite_on_bg(
    fg: Image.Image,
    bg: Image.Image,
    preset: PhotoPreset,
    rng: random.Random,
) -> Image.Image:
    """Накладывает основное фото по центру поверх подготовленного фона."""
    bg = ImageOps.exif_transpose(bg).convert("RGB")
    # Дотягиваем фон до 1080 по короткой стороне, сохраняя его пропорции
    bw, bh = bg.size
    if min(bw, bh) < 1080:
        scale = 1080 / min(bw, bh)
        bg = bg.resize((int(bw * scale), int(bh * scale)), Image.Resampling.LANCZOS)
        bw, bh = bg.size

    # Лёгкое размытие фона для аккуратного контраста
    if rng.random() < 0.7:
        bg = bg.filter(ImageFilter.GaussianBlur(radius=rng.uniform(*preset.photo_bg_blur)))

    # Вписываем передний план с регулируемыми отступами.
    fill_ratio = rng.uniform(*preset.photo_bg_fill)
    fw, fh = fg.size
    scale = min((bw * fill_ratio) / fw, (bh * fill_ratio) / fh)
    new_fw = max(32, int(fw * scale))
    new_fh = max(32, int(fh * scale))
    fg_resized = fg.resize((new_fw, new_fh), Image.Resampling.LANCZOS)

    pos_x = (bw - new_fw) // 2 + rng.randint(-6, 6)
    pos_y = (bh - new_fh) // 2 + rng.randint(-6, 6)
    pos_x = max(0, min(bw - new_fw, pos_x))
    pos_y = max(0, min(bh - new_fh, pos_y))

    canvas = bg.copy()
    canvas.paste(fg_resized, (pos_x, pos_y))
    return canvas


def _build_random_exif(rng: random.Random, width: int, height: int, reproducible: bool) -> bytes:
    """Генерирует чистый правдоподобный EXIF-блок камеры смартфона."""
    make, model = rng.choice(CAMERA_MODELS)
    dt_str = random_creation_time(rng, reproducible)
    exif_dict = {
        "0th": {
            piexif.ImageIFD.Make: make.encode("utf-8"),
            piexif.ImageIFD.Model: model.encode("utf-8"),
            piexif.ImageIFD.DateTime: dt_str.encode("utf-8"),
            piexif.ImageIFD.Orientation: 1,
        },
        "Exif": {
            piexif.ExifIFD.DateTimeOriginal: dt_str.encode("utf-8"),
            piexif.ExifIFD.DateTimeDigitized: dt_str.encode("utf-8"),
            piexif.ExifIFD.PixelXDimension: width,
            piexif.ExifIFD.PixelYDimension: height,
        },
        "GPS": {},
        "1st": {},
        "thumbnail": None,
    }
    return piexif.dump(exif_dict)


def _save_image(img: Image.Image, dst: Path, preset: PhotoPreset, rng: random.Random, reproducible: bool) -> None:
    """Сохраняет изображение с очищенными/подменёнными метаданными и рандомным сжатием."""
    ext = dst.suffix.lower()
    if ext in {".jpg", ".jpeg"}:
        quality = rng.randint(*preset.jpeg_quality)
        subsampling = rng.choice([0, 2])
        exif_bytes = _build_random_exif(rng, img.width, img.height, reproducible) if preset.write_exif else b""
        img.save(
            dst,
            format="JPEG",
            quality=quality,
            subsampling=subsampling,
            optimize=True,
            exif=exif_bytes,
        )
    elif ext == ".png":
        img.save(dst, format="PNG", compress_level=rng.randint(4, 8), optimize=True)
    elif ext == ".webp":
        img.save(dst, format="WEBP", quality=rng.randint(*preset.jpeg_quality))
    else:
        # Для bmp и прочих — сохраняем как JPEG/оригинал без старого EXIF
        img.save(dst)


def _render_photo_on_video_bg(
    fg_img: Image.Image,
    bg_video: Path,
    dst: Path,
    preset: PhotoPreset,
    ffmpeg_exe: str,
    rng: random.Random,
    reproducible: bool,
    compression: VideoCompression,
    seed: int,
) -> None:
    """Накладывает уникализированное фото поверх видео-фона и сохраняет как MP4."""
    bg_info = probe_media(ffmpeg_exe, bg_video)
    duration = min(max(bg_info.duration, 3.0), 12.0)

    # Ограничиваем размеры фона до чётных
    bw = bg_info.width - (bg_info.width % 2)
    bh = bg_info.height - (bg_info.height % 2)
    fill_ratio = rng.uniform(*preset.video_bg_fill)
    max_fw = max(1, int(bw * fill_ratio))
    max_fh = max(1, int(bh * fill_ratio))

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_fg_path = Path(tmp.name)

    try:
        fg_img.save(tmp_fg_path, format="PNG")
        filter_complex = (
            f"[0:v]scale={bw}:{bh}:force_original_aspect_ratio=increase,"
            f"crop={bw}:{bh},boxblur=4:1[bg];"
            f"[1:v]scale={max_fw}:{max_fh}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1,format=yuv420p[v]"
        )
        cmd = [
            ffmpeg_exe, "-y",
            "-stream_loop", "-1", "-i", str(bg_video),
            "-loop", "1", "-i", str(tmp_fg_path),
            "-t", f"{duration:.2f}",
            "-filter_complex", filter_complex,
            "-map", "[v]",
        ]
        creation_ts = random_creation_ts(rng, reproducible)
        enc_timeout = max(300.0, duration * 60.0)
        encode_mp4(
            cmd, dst, compression.quality_for(seed), creation_ts, enc_timeout,
            software_preset=compression.encoder_preset,
        )
    finally:
        tmp_fg_path.unlink(missing_ok=True)

    # Бинарный патч MP4-атомов — как и для обычных видео (убирает следы Lavf/Lavc)
    randomize_video_metadata(dst, rng, timestamp=creation_ts)


def process_photo(
    src: Path,
    output_dir: Path,
    preset: PhotoPreset,
    bg_mode: str,
    bg_files: list[Path],
    copy_idx: int,
    total_copies: int,
    mirror: bool = False,
    effects: bool = False,
    ffmpeg_exe: str | None = None,
    seed: int | None = None,
    *,
    compression: VideoCompression = VideoCompression(),
) -> PhotoResult:
    """Обрабатывает одно фото с заданным пресетом и режимом фона."""
    reproducible = seed is not None
    if seed is None:
        seed = random.SystemRandom().randint(1, 2**31 - 1)
    rng = random.Random(seed)

    with Image.open(src) as raw_img:
        orig_rgb = ImageOps.exif_transpose(raw_img).convert("RGB")
        orig_dhash = compute_dhash(orig_rgb)

    transformed = _apply_transforms(orig_rgb, preset, rng, mirror=mirror, effects=effects)

    if bg_mode == "photo_bg" and bg_files:
        bg_path = rng.choice(bg_files)
        with Image.open(bg_path) as bg_raw:
            final_img = _composite_on_bg(transformed, bg_raw, preset, rng)
        dst = make_output_path(output_dir, src, copy_idx, total_copies)
        _save_image(final_img, dst, preset, rng, reproducible)
        new_dhash = compute_dhash(final_img)
        dist = hamming_distance(orig_dhash, new_dhash)

    elif bg_mode == "video_frame_bg" and bg_files:
        if not ffmpeg_exe:
            raise RuntimeError(tr("FFmpeg нужен для извлечения кадра из видео-фона."))
        bg_video = rng.choice(bg_files)
        bg_frame = extract_random_frame(ffmpeg_exe, bg_video, rng)
        final_img = _composite_on_bg(transformed, bg_frame, preset, rng)
        dst = make_output_path(output_dir, src, copy_idx, total_copies)
        _save_image(final_img, dst, preset, rng, reproducible)
        new_dhash = compute_dhash(final_img)
        dist = hamming_distance(orig_dhash, new_dhash)

    elif bg_mode == "video_anim_bg" and bg_files:
        if not ffmpeg_exe:
            raise RuntimeError(tr("FFmpeg нужен для наложения фото на видео-фон."))
        bg_video = rng.choice(bg_files)
        dst = make_output_path(output_dir, src, copy_idx, total_copies, ext=".mp4")
        _render_photo_on_video_bg(
            transformed, bg_video, dst, preset, ffmpeg_exe, rng, reproducible, compression, seed,
        )
        dist = None

    else:
        dst = make_output_path(output_dir, src, copy_idx, total_copies)
        _save_image(transformed, dst, preset, rng, reproducible)
        new_dhash = compute_dhash(transformed)
        dist = hamming_distance(orig_dhash, new_dhash)

    return PhotoResult(
        src=src,
        dst=dst,
        seed=seed,
        dhash_dist=dist,
        src_md5=file_md5(src),
        dst_md5=file_md5(dst),
    )
