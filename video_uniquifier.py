"""Движок уникализации видео на базе FFmpeg."""

import math
import random
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

from config import VideoCompression, VideoPreset
from utils import (
    encode_mp4,
    file_md5,
    make_output_path,
    probe_media,
    random_creation_ts,
    randomize_video_metadata,
)


@dataclass
class VideoResult:
    src: Path
    dst: Path
    seed: int
    encoder: str
    src_md5: str
    dst_md5: str


def _even(val: int) -> int:
    """Округляет размер до ближайшего чётного числа (требование H.264/yuv420p)."""
    return max(2, val - (val % 2))


def _rand_signed(rng: random.Random, bounds: tuple[float, float]) -> float:
    """Возвращает случайное отклонение с гарантированным порогом и случайным знаком."""
    val = rng.uniform(*bounds)
    return val if rng.random() < 0.5 else -val


def _build_fg_filters(
    width: int,
    height: int,
    preset: VideoPreset,
    rng: random.Random,
    mirror: bool,
) -> tuple[str, float]:
    """Строит цепочку видеофильтров для основного потока и возвращает итоговый speed."""
    ew = _even(width)
    eh = _even(height)

    crop_x = rng.uniform(*preset.crop_pct)
    crop_y = rng.uniform(*preset.crop_pct)
    cw = rf"max(2\,trunc(iw*{1.0 - 2 * crop_x:.6f}/2)*2)"
    ch = rf"max(2\,trunc(ih*{1.0 - 2 * crop_y:.6f}/2)*2)"

    angle_deg = _rand_signed(rng, preset.rotate_abs) if rng.random() < preset.rotate_chance else 0.0
    angle_rad = angle_deg * math.pi / 180.0

    bri = _rand_signed(rng, preset.brightness_delta)
    con = max(0.65, 1.0 + _rand_signed(rng, preset.contrast_delta))
    sat = max(0.55, 1.0 + _rand_signed(rng, preset.saturation_delta))
    gam = max(0.70, 1.0 + _rand_signed(rng, preset.gamma_delta))
    noise_s = rng.randint(*preset.noise_strength)
    speed = max(0.82, 1.0 + _rand_signed(rng, preset.speed_delta))

    filters = [
        f"crop={cw}:{ch}:x=(iw-ow)*{rng.random():.5f}:y=(ih-oh)*{rng.random():.5f}:exact=1",
        f"scale={ew}:{eh}:flags=lanczos",
    ]
    if min(width, height) < 2:
        filters.insert(0, f"scale={ew}:{eh}:flags=lanczos")
    if abs(angle_deg) > 0.05:
        filters.append(f"rotate={angle_rad:.5f}:fillcolor=black@0:bilinear=1")
        cos_a = math.cos(angle_rad)
        sin_a = abs(math.sin(angle_rad))
        keep = 0.998 / max(cos_a + eh / ew * sin_a, cos_a + ew / eh * sin_a)
        filters.append(f"crop={_even(ew * keep)}:{_even(eh * keep)}:exact=1")
        filters.append(f"scale={ew}:{eh}:flags=lanczos")

    if mirror and rng.random() < preset.mirror_chance:
        filters.append("hflip")

    filters.append(
        f"eq=brightness={bri:.4f}:contrast={con:.4f}:saturation={sat:.4f}:gamma={gam:.4f}"
    )

    if preset.color_shift > 0:
        rs = rng.uniform(-preset.color_shift, preset.color_shift)
        bs = rng.uniform(-preset.color_shift, preset.color_shift)
        filters.append(f"colorbalance=rs={rs:.3f}:bs={bs:.3f}")

    if preset.hue_delta:
        filters.append(f"hue=h={rng.uniform(-preset.hue_delta, preset.hue_delta):.3f}")

    if preset.vignette and rng.random() < preset.vignette_chance:
        filters.append("vignette=PI/4")

    if preset.sharpness > 0:
        filters.append(f"unsharp=5:5:{preset.sharpness}:5:5:0.0")

    if noise_s > 0:
        strength, flags = ("alls", "allf") if preset.full_color_noise else ("c0s", "c0f")
        filters.append(f"noise={strength}={noise_s}:{flags}=t+u")

    filters.append(f"setpts=PTS/{speed:.5f}")
    return ",".join(filters), speed


def _build_audio_filter(
    sample_rate: int,
    speed: float,
    preset: VideoPreset,
    rng: random.Random,
) -> str:
    """Строит синхронизированную аудио-цепочку (питч + темп + микро-EQ)."""
    pitch = max(0.88, 1.0 + _rand_signed(rng, preset.pitch_delta))
    # Чтобы сохранить синхронизацию с видео-скоростью `speed`, компенсируем сдвиг темпа от asetrate
    atempo = speed / pitch
    vol = rng.uniform(*preset.original_volume)
    return (
        f"asetrate={sample_rate}*{pitch:.5f},"
        f"aresample={sample_rate},"
        f"atempo={atempo:.5f},"
        f"highpass=f=35,"
        f"volume={vol:.4f}"
    )


def _add_music_input(
    cmd: list[str], path: Path, ffmpeg_exe: str, preset: VideoPreset,
    rng: random.Random, duration: float,
) -> str:
    cmd.extend(("-stream_loop", "-1"))
    if preset.music_offset_sec:
        track_duration = probe_media(ffmpeg_exe, path, require_video=False).duration
        offset = rng.uniform(0, min(preset.music_offset_sec, max(0, track_duration - 1)))
        if offset > 0.001:
            cmd.extend(("-ss", f"{offset:.3f}"))
    cmd.extend(("-i", str(path)))
    fades = ""
    if duration > 0:
        fade_in = min(preset.music_fade_in, duration / 2)
        fade_out = min(preset.music_fade_out, duration / 2)
        if fade_in > 0:
            fades += f",afade=t=in:d={fade_in:.3f}"
        if fade_out > 0:
            fades += f",afade=t=out:st={duration - fade_out:.3f}:d={fade_out:.3f}"
    return fades


def _create_snow_overlay_png(width: int, height: int, rng: random.Random, count: int = 80) -> Path:
    """Создаёт временный прозрачный PNG со снежинками и микро-линиями (порт из new-unique)."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for _ in range(count):
        x = rng.randint(0, width)
        y = rng.randint(0, height)
        r = rng.randint(1, 3)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, rng.randint(60, 180)))
    for _ in range(count // 2):
        x1 = rng.randint(0, width)
        y1 = rng.randint(0, height)
        x2 = x1 + rng.randint(-15, 15)
        y2 = y1 + rng.randint(-15, 15)
        draw.line((x1, y1, x2, y2), fill=(rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255), 75), width=1)

    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    tmp.close()
    img.save(tmp.name, format="PNG")
    return Path(tmp.name)


def process_video(
    src: Path,
    output_dir: Path,
    preset: VideoPreset,
    bg_mode: str,
    bg_files: list[Path],
    copy_idx: int,
    total_copies: int,
    ffmpeg_exe: str,
    mirror: bool = False,
    effects: bool = False,
    audio_mode: str = "keep_uniq",
    music_files: list[Path] | None = None,
    seed: int | None = None,
    *,
    compression: VideoCompression = VideoCompression(),
) -> VideoResult:
    """Обрабатывает одно видео с заданным пресетом, режимом фона, эффектами и звуком."""
    reproducible = seed is not None
    if seed is None:
        seed = random.SystemRandom().randint(1, 2**31 - 1)
    rng = random.Random(seed)

    info = probe_media(ffmpeg_exe, src)
    dst = make_output_path(output_dir, src, copy_idx, total_copies, ext=".mp4")

    trim_start = rng.uniform(*preset.trim_start_sec)
    trim_end = rng.uniform(*preset.trim_end_sec)
    if info.duration <= 1.5:
        trim_start = trim_end = 0.0
    else:
        trim_start = min(trim_start, info.duration - 1.0)
        trim_end = min(trim_end, info.duration - trim_start - 1.0)

    fg_chain, speed = _build_fg_filters(info.width, info.height, preset, rng, mirror)
    output_duration = (info.duration - trim_start - trim_end) / speed
    canvas_w, canvas_h = (720, 1280) if compression.resolution == "720p" else (1080, 1920)

    cmd = [ffmpeg_exe, "-y"]
    if trim_start > 0:
        cmd += ["-ss", f"{trim_start:.3f}"]
    if trim_end > 0:
        cmd += ["-t", f"{info.duration - trim_start - trim_end:.3f}"]
    cmd += ["-i", str(src)]

    use_photo_bg = bg_mode == "photo_bg" and bool(bg_files)
    use_video_bg = bg_mode == "video_bg" and bool(bg_files)
    use_split_bg = bg_mode == "split_vstack" and bool(bg_files)
    use_self_blur = bg_mode == "self_blur_bg" or (bg_mode == "auto" and info.width / info.height > 0.865)

    next_input_idx = 1
    snow_tmp: Path | None = None

    if use_photo_bg:
        bg_path = rng.choice(bg_files)
        cmd += ["-loop", "1", "-i", str(bg_path)]
        bg_idx = next_input_idx
        next_input_idx += 1
        fill = rng.uniform(*preset.bg_fill)
        max_fg_w = _even(int(canvas_w * fill))
        max_fg_h = _even(int(canvas_h * fill))
        fc_parts = [
            f"[0:v]{fg_chain},scale={max_fg_w}:{max_fg_h}:force_original_aspect_ratio=decrease[fg]",
            f"[{bg_idx}:v]scale={canvas_w}:{canvas_h}:force_original_aspect_ratio=increase,crop={canvas_w}:{canvas_h},boxblur=4:1[bg]",
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[base]",
        ]
        out_w, out_h = canvas_w, canvas_h

    elif use_video_bg:
        bg_path = rng.choice(bg_files)
        cmd += ["-stream_loop", "-1", "-i", str(bg_path)]
        bg_idx = next_input_idx
        next_input_idx += 1
        fill = rng.uniform(*preset.bg_fill)
        max_fg_w = _even(int(canvas_w * fill))
        max_fg_h = _even(int(canvas_h * fill))
        fc_parts = [
            f"[0:v]{fg_chain},scale={max_fg_w}:{max_fg_h}:force_original_aspect_ratio=decrease[fg]",
            f"[{bg_idx}:v]scale={canvas_w}:{canvas_h}:force_original_aspect_ratio=increase,crop={canvas_w}:{canvas_h},boxblur=3:1[bg]",
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[base]",
        ]
        out_w, out_h = canvas_w, canvas_h

    elif use_split_bg:
        bg_path = rng.choice(bg_files)
        cmd += ["-stream_loop", "-1", "-i", str(bg_path)]
        bg_idx = next_input_idx
        next_input_idx += 1
        half_w, half_h = canvas_w, canvas_h // 2
        fc_parts = [
            f"[0:v]{fg_chain},scale={half_w}:{half_h}:force_original_aspect_ratio=increase,crop={half_w}:{half_h}[top]",
            f"[{bg_idx}:v]scale={half_w}:{half_h}:force_original_aspect_ratio=increase,crop={half_w}:{half_h}[bot]",
            f"[top][bot]vstack=inputs=2:shortest=1[base]",
        ]
        out_w, out_h = canvas_w, canvas_h

    elif use_self_blur:
        fill = rng.uniform(*preset.blur_bg_fill)
        max_fg_w = _even(int(canvas_w * fill))
        max_fg_h = _even(int(canvas_h * fill))
        fc_parts = [
            f"[0:v]split=2[main][bg_src]",
            f"[main]{fg_chain},scale={max_fg_w}:{max_fg_h}:force_original_aspect_ratio=decrease[fg]",
            f"[bg_src]scale={canvas_w}:{canvas_h}:force_original_aspect_ratio=increase,crop={canvas_w}:{canvas_h},boxblur=16:2,setpts=PTS/{speed:.5f}[bg]",
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2[base]",
        ]
        out_w, out_h = canvas_w, canvas_h

    elif bg_mode in {"auto", "cover"} or compression.resolution != "source":
        fc_parts = [
            f"[0:v]{fg_chain},scale={canvas_w}:{canvas_h}:force_original_aspect_ratio=increase,"
            f"crop={canvas_w}:{canvas_h},setsar=1[base]"
        ]
        out_w, out_h = canvas_w, canvas_h
    else:
        fc_parts = [f"[0:v]{fg_chain}[base]"]
        out_w, out_h = _even(info.width), _even(info.height)

    # Снег и плавное появление настраиваются независимо.
    visual_output = "base"
    if effects and preset.snow_count > 0:
        snow_tmp = _create_snow_overlay_png(out_w, out_h, rng, count=preset.snow_count)
        cmd += ["-loop", "1", "-i", str(snow_tmp)]
        snow_idx = next_input_idx
        next_input_idx += 1
        fc_parts.append(
            f"[base][{snow_idx}:v]overlay=x='25*sin(t*2*PI/4)':y='15*cos(t*2*PI/5)':shortest=1[snow]"
        )
        visual_output = "snow"
    finish = []
    if preset.tint_opacity:
        color = rng.choice(("orange", "dodgerblue", "limegreen", "orchid", "turquoise"))
        alpha = rng.uniform(preset.tint_opacity / 2, preset.tint_opacity)
        finish.append(f"drawbox=x=0:y=0:w=iw:h=ih:color={color}@{alpha:.4f}:t=fill")
    if rng.random() < preset.band_chance:
        band_h = max(1, int(out_h * rng.uniform(0.10, 0.16)))
        band_y = rng.choice((0, out_h - band_h))
        finish.append(f"drawbox=x=0:y={band_y}:w=iw:h={band_h}:color=black@{rng.uniform(0.18, 0.30):.3f}:t=fill")
    if effects and preset.fade_sec > 0:
        finish.append(f"fade=t=in:st=0:d={preset.fade_sec}")
    if preset.fps_delta and info.fps > 0:
        fps = info.fps * (1 + rng.uniform(-preset.fps_delta, preset.fps_delta))
        finish.append(f"fps={max(1.0, fps):.3f}")
    finish.append("format=yuv420p")
    fc_parts.append(f"[{visual_output}]{','.join(finish)}[v]")

    # Работа со звуком: keep_uniq | replace | mix | mute
    audio_args: list[str] = []
    has_music = bool(music_files)
    if audio_mode == "mix" and (not has_music or not info.has_audio):
        # Микс невозможен: без музыки уникализируем родной звук,
        # без родного звука — полная замена на музыку.
        audio_mode = "replace" if has_music else "keep_uniq"

    if audio_mode == "mute":
        audio_args = ["-an"]
    elif audio_mode == "replace" and has_music:
        music_path = rng.choice(music_files)
        music_fades = _add_music_input(cmd, music_path, ffmpeg_exe, preset, rng, output_duration)
        mus_idx = next_input_idx
        mus_pitch = max(0.92, 1.0 + _rand_signed(rng, preset.pitch_delta))
        mus_vol = rng.uniform(*preset.music_replace_volume)
        fc_parts.append(
            f"[{mus_idx}:a:0]aresample=44100,asetrate=44100*{mus_pitch:.5f},aresample=44100,"
            f"atempo={1 / mus_pitch:.5f},volume={mus_vol:.3f}{music_fades}[a_out]"
        )
        audio_args = ["-map", "[a_out]", "-c:a", "aac", "-b:a", "96k", "-shortest"]
    elif audio_mode == "mix" and has_music and info.has_audio:
        music_path = rng.choice(music_files)
        music_fades = _add_music_input(cmd, music_path, ffmpeg_exe, preset, rng, output_duration)
        mus_idx = next_input_idx
        af = _build_audio_filter(info.sample_rate, speed, preset, rng)
        mus_vol = rng.uniform(*preset.music_mix_volume)
        # normalize=0 сохраняет настроенный пользователем баланс дорожек.
        fc_parts.append(
            f"[0:a:0]{af},volume={preset.original_mix_volume:.3f}[a_main];"
            f"[{mus_idx}:a:0]aresample={info.sample_rate},volume={mus_vol:.3f}{music_fades}[a_bg];"
            f"[a_main][a_bg]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,apad[a_out]"
        )
        audio_args = ["-map", "[a_out]", "-c:a", "aac", "-b:a", "96k", "-shortest"]
    elif info.has_audio:
        af = _build_audio_filter(info.sample_rate, speed, preset, rng)
        if effects and preset.pink_noise[1] > 0:
            noise_amp = rng.uniform(*preset.pink_noise)
            noise_seed = rng.randint(1, 2**31 - 1)
            noise_color = rng.choice(("white", "pink", "brown")) if preset.noise_color == "random" else preset.noise_color
            # normalize=0: без деления входов на 2 — родной звук не теряет 6 дБ,
            # шум добавляется поверх на своей тихой амплитуде
            fc_parts.append(
                f"[0:a:0]{af}[a_main];"
                f"anoisesrc=a={noise_amp:.4f}:c={noise_color}:r={info.sample_rate}:seed={noise_seed}[a_noise];"
                f"[a_main][a_noise]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,apad[a_out]"
            )
            audio_args = ["-map", "[a_out]", "-c:a", "aac", "-b:a", "96k", "-shortest"]
        else:
            audio_args = ["-map", "0:a:0", "-af", f"{af},apad", "-c:a", "aac", "-b:a", "96k", "-shortest"]
    else:
        audio_args = ["-an"]

    if reproducible:
        cmd += ["-filter_complex_threads", "1"]
    cmd += ["-filter_complex", ";".join(fc_parts), "-map", "[v]"] + audio_args
    if reproducible:
        cmd += ["-threads:v", "1"]

    crf = compression.quality_for(seed)
    comment = f"c{rng.getrandbits(32):08x}" if preset.random_comment else None

    creation_ts = random_creation_ts(rng, reproducible)
    # Потолок времени кодирования: 60x realtime, но не меньше 5 минут и не больше 6 часов
    enc_timeout = min(max(300.0, info.duration * 60.0), 6 * 3600.0)

    try:
        encoder = encode_mp4(
            cmd, dst, crf, creation_ts, enc_timeout,
            software_preset=compression.encoder_preset, comment=comment,
        )
    finally:
        if snow_tmp is not None:
            snow_tmp.unlink(missing_ok=True)

    # Бинарный патч MP4-атомов (из new-unique): убирает следы Lavf/Lavc/x264
    randomize_video_metadata(dst, rng, timestamp=creation_ts)

    return VideoResult(
        src=src,
        dst=dst,
        seed=seed,
        encoder=encoder,
        src_md5=file_md5(src),
        dst_md5=file_md5(dst),
    )
