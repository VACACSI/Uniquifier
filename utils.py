"""Вспомогательные функции: папки, FFmpeg, проба медиа, хэши, EXIF."""

import hashlib
import json
import mmap
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

from config import DIRS, MEDIA_DIR
from localization import tr

SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
SEEDED_CREATION_REFERENCE_TS = 1_735_689_600  # 2025-01-01 00:00:00 UTC


@dataclass
class MediaInfo:
    width: int
    height: int
    duration: float
    fps: float
    has_audio: bool
    sample_rate: int


def ensure_dirs() -> None:
    """Создаёт все рабочие папки по умолчанию, если их ещё нет."""
    for path in DIRS.values():
        path.mkdir(parents=True, exist_ok=True)


def list_media_files(folder: Path, exts: set[str]) -> list[Path]:
    """Возвращает отсортированный список медиафайлов в папке."""
    if not folder.exists():
        return []
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in exts
    )


def get_ffmpeg_exe() -> str:
    """Находит исполняемый файл ffmpeg: в PATH, рядом со скриптом или через imageio-ffmpeg."""
    local_bin = Path(__file__).resolve().parent / "bin" / "ffmpeg.exe"
    if local_bin.exists():
        return str(local_bin)

    in_path = shutil.which("ffmpeg")
    if in_path:
        return in_path

    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError(
            tr("FFmpeg не найден. Установите ffmpeg в PATH или пакет imageio-ffmpeg.")
        ) from exc


def encode_mp4(
    cmd: list[str], dst: Path, crf: int, creation_ts: int, timeout: float,
    *,
    software_preset: str,
    comment: str | None = None,
) -> str:
    """Кодирует MP4 программным libx264."""
    output_options = [
        "-c:v", "libx264", "-preset", software_preset, "-crf", str(crf),
        "-map_metadata", "-1", "-metadata", f"creation_time={iso_from_ts(creation_ts)}",
    ]
    if comment is not None:
        output_options.extend(("-metadata", f"comment={comment}"))
    output_options.extend(("-movflags", "+faststart", str(dst)))
    try:
        res = subprocess.run(
            [*cmd, *output_options],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=SUBPROCESS_FLAGS, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        dst.unlink(missing_ok=True)
        raise RuntimeError(tr("FFmpeg не уложился в {timeout:.0f} с для {name}", timeout=timeout, name=dst.name)) from exc
    except BaseException:
        dst.unlink(missing_ok=True)
        raise

    if res.returncode == 0 and dst.exists() and dst.stat().st_size:
        return "libx264"
    dst.unlink(missing_ok=True)
    detail = res.stderr[-1200:].strip() or tr("выходной файл пуст")
    raise RuntimeError(tr("FFmpeg не создал {name}:\n", name=dst.name) + detail)


def _run_media_probe(cmd: list[str], file_path: Path) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=SUBPROCESS_FLAGS, timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(tr("Анализ медиа превысил 30 с: {name}", name=file_path.name)) from exc


def _probe_with_ffprobe(ffprobe_exe: str, file_path: Path, require_video: bool = True) -> MediaInfo:
    res = _run_media_probe(
        [ffprobe_exe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(file_path)],
        file_path,
    )
    if res.returncode:
        raise RuntimeError(tr("Не удалось прочитать {name}: {error}", name=file_path.name, error=res.stderr.strip()))

    data = json.loads(res.stdout)
    streams = data.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    width, height = video.get("width", 0), video.get("height", 0)
    if require_video and (width <= 0 or height <= 0):
        raise RuntimeError(tr("Не удалось определить размеры видеопотока: {name}", name=file_path.name))

    rotation = next((item["rotation"] for item in video.get("side_data_list", []) if "rotation" in item), 0)
    if abs(rotation) % 180 == 90:
        width, height = height, width

    duration = data.get("format", {}).get("duration", video.get("duration", "0"))
    fps = 0.0
    for field in ("avg_frame_rate", "r_frame_rate"):
        value = video.get(field)
        if value and value != "0/0":
            fps = float(Fraction(value))
            if fps > 0:
                break
    sample_rate = int(audio.get("sample_rate", 44100)) if audio is not None else 44100
    return MediaInfo(
        width, height, float(duration) if duration != "N/A" else 0.0,
        fps, audio is not None, sample_rate,
    )


def probe_media(ffmpeg_exe: str, file_path: Path, *, require_video: bool = True) -> MediaInfo:
    """Читает параметры видео через ffprobe или через встроенный FFmpeg."""
    if not file_path.is_file():
        raise FileNotFoundError(tr("Видеофайл не найден: {path}", path=file_path))

    ffmpeg_path = Path(ffmpeg_exe)
    adjacent = ffmpeg_path.with_name("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
    ffprobe_exe = str(adjacent.resolve()) if adjacent.is_file() else shutil.which("ffprobe")
    if ffprobe_exe:
        return _probe_with_ffprobe(ffprobe_exe, file_path, require_video)

    # Без выходного файла ffmpeg -i возвращает ненулевой код даже для валидного входа.
    res = _run_media_probe([ffmpeg_exe, "-hide_banner", "-i", str(file_path)], file_path)
    video = re.search(
        r"^  Stream #[^\n]+: Video:([^\n]*)((?:\n(?!  Stream #)[ \t]+[^\n]*)*)",
        res.stderr, re.MULTILINE,
    )
    dimensions = re.search(r",\s*(\d+)x(\d+)\b", video[1]) if video else None
    if require_video and not dimensions:
        detail = res.stderr.strip().splitlines()[-1:] or [tr("нет данных о входе")]
        raise RuntimeError(tr("Не удалось определить размеры видеопотока: {name}. {detail}", name=file_path.name, detail=detail[0]))

    width, height = map(int, dimensions.groups()) if dimensions else (0, 0)
    rotation = re.search(r"(?:rotation of\s*|rotate\s*:\s*)(-?\d+(?:\.\d+)?)", video[2]) if video else None
    if rotation and abs(float(rotation[1])) % 180 == 90:
        width, height = height, width

    duration = 0.0
    duration_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr)
    if duration_match:
        h, m, s = map(float, duration_match.groups())
        duration = h * 3600 + m * 60 + s
    fps = re.search(r"(\d+(?:\.\d+)?)\s*(?:fps|tbr)", video[1]) if video else None
    audio = re.search(r"^  Stream #[^\n]+: Audio:([^\n]*)", res.stderr, re.MULTILINE)
    sample_rate = re.search(r"(\d+)\s*Hz", audio[1]) if audio else None
    return MediaInfo(
        width, height, duration, float(fps[1]) if fps else 0.0, audio is not None,
        int(sample_rate[1]) if sample_rate else 44100,
    )


def extract_random_frame(ffmpeg_exe: str, video_path: Path, rng: random.Random) -> Image.Image:
    """Извлекает случайный кадр из видео как PIL.Image (для использования видео-фона для фото)."""
    info = probe_media(ffmpeg_exe, video_path)
    ts = rng.uniform(0.0, max(0.0, info.duration - 0.2))
    cmd = [
        ffmpeg_exe, "-ss", f"{ts:.2f}",
        "-i", str(video_path),
        "-frames:v", "1",
        "-f", "image2pipe",
        "-vcodec", "png",
        "-"
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=SUBPROCESS_FLAGS,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(tr("Извлечение кадра из {name} превысило 60 c", name=video_path.name)) from exc
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(tr("Не удалось извлечь кадр из {name}", name=video_path.name))

    from io import BytesIO
    return Image.open(BytesIO(res.stdout)).convert("RGB")


def file_md5(path: Path) -> str:
    """Возвращает короткий MD5-хэш файла для контроля уникальности."""
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def compute_dhash(img: Image.Image, hash_size: int = 8) -> int:
    """Вычисляет 64-битный dHash изображения (без сторонних зависимостей)."""
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = np.asarray(gray, dtype=np.int16)
    diff = pixels[:, 1:] > pixels[:, :-1]
    bits = 0
    for val in diff.flatten():
        bits = (bits << 1) | int(val)
    return bits


def hamming_distance(h1: int, h2: int) -> int:
    """Расстояние Хэмминга между двумя хэшами."""
    return (h1 ^ h2).bit_count()


def random_creation_time(rng: random.Random, reproducible: bool = False) -> str:
    """Возвращает дату съёмки в формате EXIF."""
    timestamp = random_creation_ts(rng, reproducible)
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y:%m:%d %H:%M:%S")


def random_creation_ts(rng: random.Random, reproducible: bool = False) -> int:
    """Берёт дату из 30 дней до опорного момента."""
    reference_ts = SEEDED_CREATION_REFERENCE_TS if reproducible else int(time.time())
    return reference_ts - rng.randint(60, 30 * 86400)


def iso_from_ts(timestamp: int) -> str:
    """Форматирует UNIX-таймстамп в ISO-строку для метаданных видеоконтейнера."""
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_output_path(output_dir: Path, src: Path, copy_idx: int, total_copies: int, ext: str | None = None) -> Path:
    """Формирует уникальное имя выходного файла без перезаписи."""
    target_ext = ext or src.suffix.lower()
    suffix = f"_u{copy_idx}" if total_copies > 1 else "_uniq"
    candidate = output_dir / f"{src.stem}{suffix}{target_ext}"
    counter = 1
    while candidate.exists():
        candidate = output_dir / f"{src.stem}{suffix}_{counter}{target_ext}"
        counter += 1
    return candidate


def _brand4(value: str) -> bytes:
    return value.encode("ascii", errors="ignore")[:4].ljust(4, b" ")


def _patch_ftyp_inplace(data: bytearray) -> bool:
    pos = data.find(b"ftyp", 4, 4096)
    if pos < 4:
        return False
    atom_start = pos - 4
    atom_size = struct.unpack(">I", data[atom_start:atom_start + 4])[0]
    atom_end = atom_start + atom_size
    if atom_size < 16 or atom_end > len(data):
        return False
    major_pos = pos + 4
    minor_pos = major_pos + 4
    compat_pos = minor_pos + 4
    slot_count = (atom_end - compat_pos) // 4
    data[major_pos:major_pos + 4] = _brand4("qt  ")
    data[minor_pos:minor_pos + 4] = struct.pack(">I", 512)
    data[compat_pos:compat_pos + slot_count * 4] = _brand4("qt  ") * slot_count
    return True


def _patch_quicktime_creation_times_inplace(data: bytearray, timestamp: int) -> int:
    packed = struct.pack(">I", timestamp + 2082844800)
    total = 0
    for atom_type in (b"mvhd", b"tkhd", b"mdhd"):
        start = 0
        while True:
            pos = data.find(atom_type, start)
            if pos < 4:
                break
            atom_size = struct.unpack(">I", data[pos - 4:pos])[0]
            if atom_size >= 24 and pos + 16 <= len(data) and data[pos + 4] == 0:
                data[pos + 8:pos + 12] = packed
                data[pos + 12:pos + 16] = packed
                total += 1
            start = pos + 1
    return total


def _patch_avc1_compressor_name_inplace(data: bytearray) -> int:
    count = 0
    start = 0
    while True:
        pos = data.find(b"avc1", start)
        if pos < 4:
            break
        atom_start = pos - 4
        atom_size = struct.unpack(">I", data[atom_start:atom_start + 4])[0]
        if 80 < atom_size < 1000 and atom_start + 82 <= len(data):
            data[atom_start + 50:atom_start + 82] = b"\x00" * 32
            count += 1
        start = pos + 1
    return count


def _replace_same_size_all(data: bytearray | mmap.mmap, pattern: bytes, replacement: str) -> int:
    repl_raw = replacement.encode("utf-8", errors="ignore")
    # Сначала собираем диапазоны, потом патчим — не мутируем буфер во время итерации
    spans = [m.span() for m in re.finditer(pattern, data)]
    for start, end in spans:
        size = end - start
        data[start:end] = repl_raw[:size].ljust(size, b"\x00")
    return len(spans)


def _randomize_metadata_in_buffer(data: bytearray | mmap.mmap, timestamp: int) -> None:
    """Патчит MP4-атомы и сигнатуры FFmpeg/x264 в переданном изменяемом буфере."""
    _patch_ftyp_inplace(data)
    _patch_quicktime_creation_times_inplace(data, timestamp)
    _patch_avc1_compressor_name_inplace(data)
    _replace_same_size_all(data, rb"Lavf\d+\.\d+\.\d+", "Lavf61.1.100")
    _replace_same_size_all(data, rb"Lavc\d+\.\d+\.\d+(?: libx264)?", "Lavc61.3.100")
    _replace_same_size_all(data, rb"x264 - core [^\x00]{20,900}", "")


def randomize_video_metadata(path: Path, rng: random.Random, timestamp: int | None = None) -> None:
    """Бинарно патчит MP4-атомы и сигнатуры, не загружая файл целиком в память (mmap)."""
    if timestamp is None:
        timestamp = random_creation_ts(rng)
    if not path.exists() or path.stat().st_size == 0:
        return
    with path.open("r+b") as f:
        try:
            buf = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_WRITE)
        except (ValueError, OSError):
            # Резервный путь для нестандартных ФС: прежний вариант с полной загрузкой
            data = bytearray(f.read())
            _randomize_metadata_in_buffer(data, timestamp)
            f.seek(0)
            f.write(data)
            return
        with buf:
            _randomize_metadata_in_buffer(buf, timestamp)
            buf.flush()


def append_manifest(record: dict, path: Path | None = None) -> None:
    """Добавляет запись, сохраняя предыдущую версию до завершения записи."""
    manifest_path = path or MEDIA_DIR / "manifest.json"
    lock_path = manifest_path.with_name(manifest_path.name + ".lock")
    with lock_path.open("a+b") as lock:
        # Блокируем отдельный файл: сам манифест заменяется через os.replace.
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)

        try:
            entries = json.loads(manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            entries = []
        except (ValueError, OSError) as exc:
            raise RuntimeError(tr("Не удалось прочитать манифест {path}: {error}", path=manifest_path, error=exc)) from exc
        if not isinstance(entries, list):
            raise RuntimeError(tr("В манифесте {path} ожидался JSON-массив", path=manifest_path))

        entries.append(record)
        write_json_atomic(manifest_path, entries)


def write_json_atomic(path: Path, data: object) -> None:
    """Публикует JSON целиком после успешной записи временного файла."""
    pending_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as pending:
            pending_path = Path(pending.name)
            json.dump(data, pending, ensure_ascii=False, indent=2)
            pending.flush()
            os.fsync(pending.fileno())
        os.replace(pending_path, path)
    finally:
        if pending_path is not None:
            pending_path.unlink(missing_ok=True)
