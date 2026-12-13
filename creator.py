"""Сборщик креативов: склейка произвольного числа видео/фото, текст, стикер,
музыка, уникализация и пакетная генерация копий.

segments — список путей (видео и картинки вперемешку, порядок = порядок склейки).
Картинка становится статичным фрагментом длиной photo_dur. Копий может быть
сколько угодно; каждая уникализируется случайно.

Выход — готовые к заливу пары <имя>_NNXXXX_reel.mp4 + <имя>_NNXXXX_reel.mp4.jpg
в папке задачи (engine.pairs_from_folder подхватывает их сам).

Геометрия выхода: 1080x1920, 30 fps. fit="auto" (по умолчанию): вертикальные
исходники — cover (заполнить кропом), горизонтальные/квадратные — blur (вписать
с размытым фоном, иначе кроп съедает кадр); fit="cover"/"blur" — принудительно.

Уникализация каждой копии (значения случайные, сила 1-3). Одновременно
меняются ВИДЕО + АУДИО + ДЛИТЕЛЬНОСТЬ + ТЕКСТ — по данным разбора детекта
2025-2026 одиночные слабые правки (только кроп/метаданные) не проходят:
  зум-кроп 3-16%, поворот до 2.6 град (без чёрных углов, точная геометрия),
  скорость +/-7% (видео), hue-сдвиг оттенка, цветовая плашка на весь кадр,
  полоса-бортик, виньетка, яркость/контраст/насыщенность, шум,
  обрезка НАЧАЛА каждого видео и КОНЦА последнего фрагмента (меняет длину),
  сдвиг старта музыки, питч аудио +/-2-5% (asetrate+atempo, длина сохраняется),
  фоновая шумовая подложка (anoisesrc), зеркало (опционально),
  случайный вариант текста со сдвигом времени/размера, случайный стикер,
  джиттер fps и CRF, зачистка метаданных + случайный тег comment.
Звук берётся из первого видео со звуком (громкости music_vol/video_vol).

progress(callback) отдаёт долю 0..1 по всем копиям: рендер читает
`-progress pipe:1` (out_time_us) через ffmpeg.run_async (процесс внутри
библиотеки ffmpeg-python, прямых запусков процессов в модуле нет).

ffmpeg/ffprobe берутся из bin/, при отсутствии — из PATH; нужен ffmpeg >= 4.4.
CLI (без GUI):
  python creator.py --v1 clip1.mp4 --seg clip2.mp4 --seg photo.jpg --music t.mp3 --copies 3
  python creator.py --v1 clip1.mp4 --v2 photo.jpg --photo-dur 5 --copies 5 --strength 3
"""
import argparse
import json
import math
import re
import secrets
import shutil
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    BASE = Path(sys.executable).resolve().parent
else:
    BASE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")

import ffmpeg  # noqa: E402

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mpg", ".mpeg", ".3gp"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}

OUT_W, OUT_H = 720, 1280
RESOLUTIONS = {"720p": (720, 1280), "1080p": (1080, 1920)}

# сила уникализации. По практике арбитража 2025-2026 работают КОМБИНАЦИИ правок
# и заметные дельты: поворот 2-3 град, питч аудио 3-5%, другая длительность.
# Ключи:
#   zoom       — диапазон доп. кропа (насколько сильнее вписываем кадр)
#   speed      — диапазон скорости видео
#   noise      — интенсивность пиксельного шума
#   rot / rot_chance — макс. поворот (град) и вероятность
#   trim       — макс. обрезка НАЧАЛА каждого видео (сек)
#   end_trim   — обрезка КОНЦА последнего фрагмента (мин,макс сек), меняет длину
#   mus_off    — макс. сдвиг старта музыки (сек)
#   pitch      — макс. сдвиг питча аудио (доля), длительность сохраняется
#   hue        — макс. сдвиг оттенка (градусы)
#   tint       — альфа цветовой плашки на весь кадр (мин,макс)
#   band       — шанс тёмной полосы-бортика сверху/снизу
#   vign       — шанс виньетки
#   bed / bed_chance — амплитуда фонового аудиошума и шанс
#   tx_jit     — макс. сдвиг времени появления текста (сек)
STRENGTH = {
    1: {"zoom": (1.03, 1.06), "speed": (0.97, 1.03), "noise": (0, 3), "rot": 0.9,
        "rot_chance": 0.5, "trim": 0.6, "end_trim": (0.15, 0.5), "mus_off": 15,
        "pitch": 0.020, "hue": 5.0, "tint": (0.03, 0.06), "band": 0.0, "vign": 0.0,
        "bed": (0.005, 0.015), "bed_chance": 0.6, "tx_jit": 0.4},
    2: {"zoom": (1.05, 1.11), "speed": (0.95, 1.05), "noise": (1, 5), "rot": 1.8,
        "rot_chance": 0.8, "trim": 1.0, "end_trim": (0.3, 0.9), "mus_off": 30,
        "pitch": 0.035, "hue": 9.0, "tint": (0.04, 0.08), "band": 0.55, "vign": 0.0,
        "bed": (0.008, 0.025), "bed_chance": 0.85, "tx_jit": 0.9},
    3: {"zoom": (1.08, 1.16), "speed": (0.93, 1.07), "noise": (2, 7), "rot": 2.6,
        "rot_chance": 1.0, "trim": 1.5, "end_trim": (0.5, 1.4), "mus_off": 45,
        "pitch": 0.050, "hue": 14.0, "tint": (0.05, 0.10), "band": 0.8, "vign": 0.6,
        "bed": (0.012, 0.035), "bed_chance": 1.0, "tx_jit": 1.4},
}
# оттенки цветовой плашки (тёплый/холодный/пёстрый набор) и цвета аудиошума
TINTS = ("0xFF8C00", "0x1E90FF", "0x32CD32", "0xFF1493", "0x8A2BE2", "0x00CED1",
         "0xFFD700")
NOISE_COLORS = ("white", "pink", "brown")
QUALITY = {"fast": ("veryfast", "24"), "balanced": ("medium", "23"), "high": ("slow", "22")}
HOOK_LEN = (4.0, 6.0)  # видео-хук режется до куска 4–6 с со случайного места файла


def _rnd(a: float, b: float) -> float:
    """Равномерное [a, b) на secrets (криптостойкий источник)."""
    return a + (b - a) * (secrets.randbits(53) / (1 << 53))


def _rnd_int(a: int, b: int) -> int:
    return a + secrets.randbelow(b - a + 1)


def _chance(p: float) -> bool:
    return secrets.randbits(32) / (1 << 32) < p


def _hex(nbits: int) -> str:
    return f"{secrets.randbits(nbits):0{nbits // 4}x}"


def _ev(x) -> int:
    return max(2, int(x) // 2 * 2)


def _kind(path: Path) -> str:
    return "photo" if path.suffix.lower() in IMAGE_EXTS else "video"


def _bin(name: str) -> str:
    local = BASE / "bin" / f"{name}.exe"
    if local.exists():
        return str(local)
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(
            f"{name}.exe не найден — положите его в {BASE / 'bin'} или установите ffmpeg в систему")
    return found


def _probe(path: Path) -> dict | None:
    try:
        data = ffmpeg.probe(str(path), cmd=_bin("ffprobe"))
    except ffmpeg.Error:
        return None
    except FileNotFoundError:
        raise
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if v is None and a is None:
        return None
    num, _, den = ((v or {}).get("r_frame_rate") or "30/1").partition("/")
    try:
        fps = round(float(num) / float(den or 1))
    except (ValueError, ZeroDivisionError):
        fps = 30
    return {"dur": float(data.get("format", {}).get("duration") or 0.0),
            "w": int((v or {}).get("width") or 0), "h": int((v or {}).get("height") or 0),
            "fps": fps if 20 <= fps <= 60 else 30,
            "asr": int((a or {}).get("sample_rate") or 44100),
            "video": v is not None, "audio": a is not None}


def _uniq(strength: int, flip: bool, has_music: bool, n_videos: int, fps: int) -> dict:
    s = STRENGTH[strength]
    k = {1: 0.5, 2: 1.0, 3: 1.4}[strength]
    u = {"trims": [_rnd(0, s["trim"]) for _ in range(n_videos)]}
    u["rot"] = _rnd(-s["rot"], s["rot"]) if _chance(s["rot_chance"]) else 0.0
    u["zoom"] = _rnd(*s["zoom"])
    u["ox"], u["oy"] = secrets.randbits(32) / (1 << 32), secrets.randbits(32) / (1 << 32)
    u["speed"] = _rnd(*s["speed"])
    u["end_trim"] = _rnd(*s["end_trim"])
    u["pitch"] = _rnd(-s["pitch"], s["pitch"])
    u["hue"] = _rnd(-s["hue"], s["hue"])
    u["bright"] = _rnd(-0.04, 0.04) * k
    u["contrast"] = 1.0 + _rnd(-0.05, 0.05) * k
    u["sat"] = 1.0 + _rnd(-0.08, 0.08) * k
    u["noise"] = _rnd_int(*s["noise"])
    u["flip"] = bool(flip) and _chance(0.5)
    u["mus_off"] = _rnd(0, s["mus_off"]) if has_music else 0.0
    u["tint_a"] = _rnd(*s["tint"])
    u["tint_c"] = TINTS[secrets.randbelow(len(TINTS))]
    u["band"] = None
    if _chance(s["band"]):
        u["band"] = {"top": _chance(0.5), "frac": _rnd(0.10, 0.16),
                     "alpha": _rnd(0.18, 0.30)}
    u["vign"] = _chance(s["vign"])
    u["bed_amp"] = _rnd(*s["bed"]) if _chance(s["bed_chance"]) else 0.0
    u["bed_c"] = NOISE_COLORS[secrets.randbelow(len(NOISE_COLORS))]
    u["tx_j"] = _rnd(0, s["tx_jit"])
    u["fps"] = max(15.0, round(fps * (1 + _rnd(-0.02, 0.02)), 2))
    return u


def _describe(u: dict) -> str:
    parts = [f"скорость x{u['speed']:.2f}"]
    parts.append(f"поворот {u['rot']:.2f} град" if u["rot"] else f"зум x{u['zoom']:.2f}")
    if u["trims"]:
        parts.append(f"старт -{u['trims'][0]:.2f}с")
    if u["end_trim"]:
        parts.append(f"конец -{u['end_trim']:.2f}с")
    if abs(u["hue"]) >= 0.5:
        parts.append(f"оттенок {u['hue']:+.0f} град")
    if u["pitch"]:
        parts.append(f"питч {(1 + u['pitch']) * 100:.1f}%")
    if u["noise"]:
        parts.append(f"шум {u['noise']}")
    if u["flip"]:
        parts.append("зеркало")
    if u["bed_amp"]:
        parts.append(f"аудиошум {u['bed_c']}")
    if u["band"]:
        parts.append("полоса")
    if u["vign"]:
        parts.append("виньетка")
    if u["mus_off"]:
        parts.append(f"музыка с {u['mus_off']:.0f}с")
    return " | ".join(parts)


def _vseg(inp, trim: float, end, u: dict, fps: float, kind: str, fit: str,
          out_w: int = OUT_W, out_h: int = OUT_H):
    """Цепочка обработки видео/фото до формата out_w x out_h @fps для concat.
    end — метка конца (сек) для обрезки хвоста последнего видео, None = до конца."""
    s = inp.video
    if kind == "video" and (trim > 0 or end is not None):
        kw = {}
        if trim > 0:
            kw["start"] = f"{trim:.3f}"
        if end is not None:
            kw["end"] = f"{end:.3f}"
        s = s.filter("trim", **kw).filter("setpts", "PTS-STARTPTS")
    if fit == "blur":
        node = s.filter_multi_output("split")
        bg = (node.stream(0)
              .filter("scale", out_w, out_h, force_original_aspect_ratio="increase")
              .filter("crop", out_w, out_h).filter("boxblur", 24, 2).filter("setsar", "1"))
        fg = node.stream(1).filter("scale", out_w, out_h,
                                   force_original_aspect_ratio="decrease", flags="bicubic")
        s = ffmpeg.filter([bg, fg], "overlay", x="(W-w)/2", y="(H-h)/2").filter("setsar", "1")
    else:
        s = (s.filter("scale", out_w, out_h, force_original_aspect_ratio="increase",
                      flags="bicubic").filter("crop", out_w, out_h).filter("setsar", "1"))
    if u["rot"]:
        # точная геометрия: масштаб, при котором наибольший вписанный в
        # повёрнутый кадр прямоугольник 9:16 не меньше выхода (без чёрных углов).
        # Вписанный в повёрнутый (w,h) прямоугольник с аспектом rho:
        # kw = min(w/(cos+sin/rho), h/(sin+cos/rho))
        th = math.radians(abs(u["rot"]))
        c, sn, rho = math.cos(th), math.sin(th), out_w / out_h
        base = min(out_w / (c + sn / rho), out_h / (sn + c / rho))
        sf = out_w * u["zoom"] / base * 1.002
        s = (s.filter("scale", _ev(out_w * sf), _ev(out_h * sf), flags="bicubic")
             .filter("rotate", angle=f"{u['rot']:.4f}*PI/180")
             .filter("crop", _ev(out_w * u["zoom"]), _ev(out_h * u["zoom"]))
             .filter("scale", out_w, out_h, flags="bicubic"))
    elif u["zoom"] > 1.0:
        s = (s.filter("scale", _ev(out_w * u["zoom"]), _ev(out_h * u["zoom"]), flags="bicubic")
             .filter("crop", out_w, out_h,
                     x=f"(iw-ow)*{u['ox']:.3f}", y=f"(ih-oh)*{u['oy']:.3f}"))
    s = s.filter("eq", brightness=f"{u['bright']:.3f}",
                 contrast=f"{u['contrast']:.3f}", saturation=f"{u['sat']:.3f}")
    if abs(u["hue"]) >= 0.5:
        s = s.filter("hue", h=f"{u['hue']:.2f}")
    if u["noise"]:
        s = s.filter("noise", alls=u["noise"], allf="t+u")
    if u["flip"]:
        s = s.filter("hflip")
    s = s.filter("fps", fps)
    if kind == "video":
        s = s.filter("setpts", f"PTS*{1.0 / u['speed']:.5f}")
    return s.filter("format", pix_fmts="yuv420p").filter("setsar", "1")


def _drawtext(pos: str, size: int, start: float, end: float, textfile: Path,
              out_w: int = OUT_W, out_h: int = OUT_H):
    font = BASE / "font.ttf"
    if not font.exists():
        fonts = Path("C:/Windows/Fonts")
        font = next((fonts / n for n in ("arialbd.ttf", "arial.ttf", "segoeui.ttf", "tahoma.ttf")
                     if (fonts / n).exists()), None)
    if font is None:
        raise FileNotFoundError("Не найден шрифт (положите font.ttf в папку проекта)")
    base = max(24, min(120, int(min(out_w, out_h) * 0.055)))
    # джиттер размера/позиции: у каждой копии текст чуть другой
    size = int((size or base) * (1 + _rnd(-0.06, 0.06)))
    size = max(18, min(140, size))
    nudge = _rnd_int(-40, 40)
    y = {"top": "h*0.08", "center": "(h-th)/2", "bottom": "h-th-h*0.08"}[pos]
    if nudge:
        y = f"({y}){nudge:+d}"
    kw = dict(fontfile=str(font).replace("\\", "/"), textfile=str(textfile).replace("\\", "/"),
              fontsize=size,
              fontcolor="white", borderw=3, bordercolor="black@0.85",
              shadowcolor="black@0.5", shadowx=2, shadowy=2, line_spacing=10,
              x="(w-tw)/2", y=y)
    if end > 0:
        kw["enable"] = f"between(t,{start},{end})"
    return kw


def _sticker_overlay(base, sticker, out_w: int = OUT_W):
    """Случайный масштаб/отражение/угол для стикера, наложение на base."""
    sc = _rnd(0.85, 1.15)
    st = sticker.filter("scale", f"iw*{sc:.3f}", f"ih*{sc:.3f}")
    if _chance(0.5):
        st = st.filter("hflip")
    m = int(out_w * 0.04)
    x = f"W-w-{m}" if _chance(0.5) else str(m)
    y = f"H-h-{m}" if _chance(0.5) else str(m)
    return ffmpeg.filter([base, st], "overlay", x=x, y=y)


def _render(stream, ffb: str, total: float, base: float, span: float, progress) -> None:
    """Рендер одного файла с разбором прогресса (-progress pipe:1 на stdout)."""
    with (stream.global_args("-nostats", "-loglevel", "error", "-progress", "pipe:1")
          .overwrite_output()
          .run_async(cmd=ffb, pipe_stdout=True, pipe_stderr=True, quiet=True)) as proc:
        for raw in proc.stdout:
            line = raw.decode("ascii", "replace").strip()
            key, _, val = line.partition("=")
            if key not in ("out_time_us", "out_time_ms") or not val:
                continue
            try:
                frac = float(val) / (total * 1_000_000)
            except ValueError:
                continue
            if progress and 0.0 <= frac <= 1.0:
                progress(base + span * frac)
        err = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", "replace")
        rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg error:\n{err[-600:]}")


def _fit_choice(fit: str, w: int, h: int) -> str:
    """auto: cover только для вертикальных источников, остальное — blur.
    Критерий: при cover-кропе до 9:16 должно оставаться >= ~65% ширины кадра."""
    if fit != "auto":
        return fit
    if not w or not h:
        return "blur"
    return "cover" if w / h <= 0.865 else "blur"


def generate(segments, *, text="", text_pos="bottom", text_size: int = 0,
             text_start: float = 0.0, text_end: float = 0.0, photo_dur: float = 5.0,
             music=None, music_vol: int = 80, video_vol: int = 30, strength: int = 2,
             flip: bool = False, fit: str = "auto", quality: str = "fast",
             resolution: str = "720p", crf_override: int | None = None, crf_jitter: int = 1,
             copies: int = 3, stickers=(), hooks=(), out_dir=None,
             progress=None, log=print) -> list:
    """Собирает copies копий креатива; text — str или список вариантов.

    segments — список путей (видео/фото, порядок = порядок склейки).
    hooks — пул файлов (фото или видео): если задан, КАЖДАЯ копия получает
    случайный файл из пула ПЕРЕД всеми исходниками (ротация хука — самые
    сильные первые секунды для детекта), сами исходники все сохраняются.
    Видео-хук режется до куска 4–6 с со случайного места файла (HOOK_LEN),
    хук-фото длится photo_dur. Звук берётся из первого ИСХОДНОГО видео со
    звуком (хук — запасной источник, если у исходников звука нет).
    progress(callback) получает долю 0..1 по всей задаче.
    Возвращает список путей к созданным видео."""
    ffb, fpb = _bin("ffmpeg"), _bin("ffprobe")
    if isinstance(text, str):
        variants = [text.replace("|", "\n")] if text.strip() else []
    else:
        variants = [t.replace("\\n", "\n").strip() for t in text]
    variants = [t for t in variants if t]
    # временный файл текста — уникальный на вызов generate: две параллельные
    # генерации не должны перетирать текст друг другу
    text_tmp = BASE / f"_creator_text_{secrets.token_hex(8)}.txt"

    segs = []
    for s in segments or ():
        p = Path(s)
        if not p.exists():
            raise FileNotFoundError(f"Фрагмент не найден: {p}")
        segs.append((p, _kind(p)))
    if not segs:
        raise ValueError("Не задано ни одного фрагмента")
    hpool = []
    for s in hooks or ():
        p = Path(s)
        if not p.exists():
            raise FileNotFoundError(f"Хук не найден: {p}")
        hpool.append((p, _kind(p)))
    probed = {}
    for pool in (segs, hpool):
        for p, k in pool:
            if k == "video" and p not in probed:
                pr = _probe(p)
                if pr is None or not pr["video"]:
                    raise ValueError(f"Не удалось прочитать видео: {p}")
                probed[p] = pr
    if fit == "auto":
        # для авто-выбора вписывания нужна геометрия и у фото
        for pool in (segs, hpool):
            for p, k in pool:
                if k == "photo" and p not in probed:
                    probed[p] = _probe(p) or {}
    fps = next((probed[p]["fps"] for p, k in segs if k == "video"), 30)
    if music:
        music = Path(music)
        if not music.exists():
            raise FileNotFoundError(f"Музыка не найдена: {music}")
        pm = _probe(music)
        if pm is None:
            raise ValueError(f"Не удалось прочитать музыку: {music}")
    else:
        pm = None
    stickers = [Path(s) for s in stickers if s and Path(s).exists()]
    has_am = bool(music) and music_vol > 0

    out_dir = Path(out_dir) if out_dir else BASE / "batch"
    out_dir.mkdir(parents=True, exist_ok=True)
    preset, crf = QUALITY.get(quality, QUALITY["fast"])
    if crf_override is not None:
        crf = crf_override
    out_w, out_h = RESOLUTIONS.get(str(resolution).lower(), (720, 1280))

    base_name = re.sub(r"_reel$", "", segs[0][0].stem)
    base_name = re.sub(r"[^\w\-]+", "_", base_name).strip("_")[:40] or "creative"
    outs = []
    try:
        for i in range(1, copies + 1):
            # Ротация хука: случайный файл из пула ставится ПЕРЕД всеми
            # исходниками — ни один фрагмент не теряется, а самые строгие
            # первые секунды занимает свежий хук. Видео-хук берётся куском
            # 4–6 с со случайного места файла.
            hook = None  # (path, kind, ss, dur); для фото ss/dur не используются
            hook_note = ""
            if hpool:
                hp, hk = secrets.choice(hpool)
                if hk == "video":
                    dh = probed[hp]["dur"]
                    lh = _rnd(*HOOK_LEN)
                    if dh > lh + 0.2:
                        sh = _rnd(0, dh - lh - 0.1)
                    else:
                        sh, lh = 0.0, max(1.0, dh)  # хук короче 4 с — берём целиком
                    hook = (hp, hk, sh, lh)
                    hook_note = f"хук={hp.name}[{sh:.1f}с+{lh:.1f}с] | "
                else:
                    hook = (hp, hk, 0.0, 0.0)
                    hook_note = f"хук={hp.name} (фото) | "
            frags = ([(hook[0], hook[1], hook[2], hook[3])] if hook else []) + \
                    [(p, k, None, None) for p, k in segs]
            video_sources = [p for p, k in segs if k == "video"]
            has_av_i = video_vol > 0 and any(probed[f[0]]["audio"] for f in frags
                                             if f[1] == "video")
            u = _uniq(strength, flip, has_am, len(video_sources), fps)
            # Короткий клип должен сохранить кадры для видео и обложки.
            u["trims"] = [
                min(trim, max(0.0, probed[p]["dur"] - 0.5))
                for trim, p in zip(u["trims"], video_sources)
            ]
            n_seg = len(frags)
            total = 0.0
            vi = 0
            for idx, (p, k, sh, lh) in enumerate(frags):
                last = idx == n_seg - 1
                if k == "video":
                    if idx == 0 and hook is not None:
                        total += max(0.2, lh) / u["speed"]
                    else:
                        dur = probed[p]["dur"] - u["trims"][vi] - (u["end_trim"] if last else 0.0)
                        total += max(0.2, dur) / u["speed"]
                        vi += 1
                else:
                    total += max(0.5, photo_dur - (u["end_trim"] if last else 0.0))

            nodes = []  # (input, kind, path, trim)
            fc_v = []
            vi = 0
            for idx, (p, k, sh, lh) in enumerate(frags):
                last = idx == n_seg - 1
                if k == "photo":
                    d_photo = max(0.5, photo_dur - (u["end_trim"] if last else 0.0))
                    node = ffmpeg.input(str(p), loop=1, t=f"{d_photo:.3f}")
                    trim, end = 0.0, None
                elif idx == 0 and hook is not None:
                    # хук-видео: уже готовый кусок со случайного места — без
                    # стартового трима и без конца-обрезки
                    node = ffmpeg.input(str(p), ss=f"{sh:.3f}", t=f"{lh:.3f}")
                    trim, end = 0.0, None
                else:
                    trim = u["trims"][vi]
                    # конец-обрезка только у последнего видео (меняет длительность)
                    end = None
                    if last and u["end_trim"] > 0:
                        candidate = probed[p]["dur"] - u["end_trim"]
                        end = candidate if candidate > trim + 0.3 else None
                    node = ffmpeg.input(str(p))
                    vi += 1
                nodes.append((node, k, p, trim))
                fit_seg = _fit_choice(fit, probed.get(p, {}).get("w", 0),
                                      probed.get(p, {}).get("h", 0))
                fc_v.append(_vseg(node, trim, end, u, u["fps"], k, fit_seg, out_w, out_h))
            vv = ffmpeg.concat(*fc_v, n=len(fc_v), v=1, a=0) if len(fc_v) > 1 else fc_v[0]
            if u["band"]:
                # полоса-бортик сверху/снизу (доп. пиксельная структура кадра)
                bh = int(out_h * u["band"]["frac"])
                by = 0 if u["band"]["top"] else out_h - bh
                vv = vv.filter("drawbox", x=0, y=by, w=out_w, h=bh,
                               color=f"black@{u['band']['alpha']:.2f}", t="fill")
            if u["vign"]:
                vv = vv.filter("vignette", angle="PI/4.6")
            if u["tint_a"]:
                # цветовая плашка на весь кадр (эффект LUT/цветокора)
                vv = vv.filter("drawbox", x=0, y=0, w=out_w, h=out_h,
                               color=f"{u['tint_c']}@{u['tint_a']:.3f}", t="fill")
            if stickers:
                vv = _sticker_overlay(vv, ffmpeg.input(str(secrets.choice(stickers))).video, out_w)
            if variants:
                text_tmp.write_text(secrets.choice(variants), encoding="utf-8")
                # сдвиг времени появления текста у каждой копии
                st_j = text_start + u["tx_j"]
                en_j = max(st_j + 0.5, text_end - u["tx_j"] * 1.5) if text_end > 0 else 0.0
                vv = vv.filter("drawtext", **_drawtext(text_pos, text_size, st_j, en_j, text_tmp, out_w, out_h))

            a_ins = []  # lavfi-входы (тишина/шум), чтобы граф их не потерял
            parts = []  # аудио-дорожки для микса
            p_pitch = 1.0 + u["pitch"]
            # звук: первое видео со звуком из ИСХОДНИКОВ; хук — запасной
            # вариант (его звук длится только 4–6 с)
            a_node = None
            hook_node = None
            if has_av_i:
                for j, (node, k, p, trim) in enumerate(nodes):
                    if k == "video" and probed[p]["audio"]:
                        if j == 0 and hook is not None:
                            hook_node = (node, trim, probed[p]["dur"], probed[p]["asr"])
                        else:
                            a_node = (node, trim, probed[p]["dur"], probed[p]["asr"])
                            break
                if a_node is None:
                    a_node = hook_node
            if a_node is not None:
                node, trim_a, dur_a, asr_a = a_node
                a0 = (node.audio
                      .filter("atrim", start=f"{trim_a:.3f}", end=f"{dur_a + 0.5:.3f}")
                      .filter("asetpts", "PTS-STARTPTS"))
                if u["pitch"]:
                    # питч-сдвиг: asetrate меняет высоту, atempo возвращает длительность
                    a0 = (a0.filter("asetrate", f"{int(asr_a * p_pitch)}")
                          .filter("aresample", "44100")
                          .filter("atempo", f"{1.0 / p_pitch:.5f}"))
                a0 = (a0.filter("atempo", f"{u['speed']:.4f}")
                      .filter("volume", f"{video_vol / 100:.2f}")
                      .filter("aformat", sample_rates=44100, channel_layouts="stereo"))
                parts.append(a0)
            if has_am:
                off = min(u["mus_off"], max(0.0, pm["dur"] - 1.0))
                # конечное число повторов: бесконечный stream_loop + mp3
                # иногда не ограничивается входным -t и аудио крутится вечно
                need = off + total + 1.0
                loops = max(0, int((need - 0.05) // max(pm["dur"], 1.0)))
                mus_in = ffmpeg.input(str(music), stream_loop=loops, t=f"{need:.2f}")
                am = (mus_in.audio
                      .filter("atrim", start=f"{off:.2f}", end=f"{need:.2f}")
                      .filter("asetpts", "PTS-STARTPTS"))
                if u["pitch"]:
                    am = (am.filter("asetrate", f"{int(pm['asr'] * p_pitch)}")
                          .filter("aresample", "44100")
                          .filter("atempo", f"{1.0 / p_pitch:.5f}"))
                am = (am.filter("volume", f"{music_vol / 100:.2f}")
                      .filter("aformat", sample_rates=44100, channel_layouts="stereo")
                      .filter("afade", t="in", d="0.7")
                      .filter("afade", t="out", st=f"{max(0.0, total - 1.5):.3f}", d="1.5"))
                parts.append(am)
            if u["bed_amp"]:
                # фоновая шумовая подложка — маскирует аудио-отпечаток
                bed_in = ffmpeg.input(
                    f"anoisesrc=d={total:.3f}:c={u['bed_c']}:a={u['bed_amp']:.4f}"
                    f":s=44100:seed={secrets.randbelow(1 << 31)}", format="lavfi")
                a_ins.append(bed_in)
                parts.append(bed_in.audio.filter("aformat", sample_rates=44100,
                                                 channel_layouts="stereo"))
            tail = (lambda x: x.filter("apad").filter("atrim", duration=f"{total:.3f}")
                    .filter("asetpts", "PTS-STARTPTS"))
            if len(parts) > 1:
                aa = tail(ffmpeg.filter(parts, "amix", inputs=len(parts),
                                        duration="longest", normalize=0))
            elif len(parts) == 1:
                aa = tail(parts[0])
            else:
                a_ins.append(ffmpeg.input(f"aevalsrc=0:d={total:.3f}:s=44100:c=stereo",
                                          format="lavfi"))
                aa = a_ins[-1].audio

            name = f"{base_name}_{i:02d}{_hex(16)}_reel.mp4"
            out = out_dir / name
            # джиттер CRF: у каждой копии чуть другой битрейт-профиль
            crf_i = str(max(20, min(51, int(crf) + _rnd_int(-crf_jitter, crf_jitter))))
            kw = {"c:v": "libx264", "preset": preset, "crf": crf_i,
                  "c:a": "aac", "b:a": "96k", "map_metadata": "-1",
                  "metadata": f"comment=c{_hex(32)}", "movflags": "+faststart"}
            log(f"[креатив] копия {i}/{copies}: {hook_note}{_describe(u)}")
            try:
                # aevalsrc-вход (если есть) входит в граф через aa — отдельный
                # маппинг не нужен
                _render(ffmpeg.output(vv, aa, str(out), **kw), ffb, total,
                        (i - 1) / copies, 1.0 / copies, progress)
            except RuntimeError as exc:
                raise RuntimeError(f"ffmpeg ошибка на копии {i}: {exc}") from None
            cover = Path(f"{out}.jpg")
            try:
                _render(ffmpeg.output(ffmpeg.input(str(out), ss=f"{min(1.0, total / 2):.2f}").video,
                                      str(cover), **{"frames:v": 1, "q:v": 3}),
                        ffb, 1.0, 0.0, 0.0, None)
            except RuntimeError as exc:
                # без обложки движок пару не возьмёт — копия не должна «молча»
                # пропасть из залива
                log(f"[!!] {name}: обложка не создалась ({str(exc)[:120]}) — копия НЕ "
                    f"попадёт в залив (движку нужна пара *_reel.mp4 + .jpg). Видео: {out}")
                if progress:
                    progress(i / copies)
                continue
            if progress:
                progress(i / copies)
            outs.append(out)
            log(f"[OK] {name} ({total:.1f}с)")
    finally:
        try:
            text_tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return outs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Сборщик креативов (без GUI)")
    ap.add_argument("--v1", default="", help="первое видео (основа)")
    ap.add_argument("--v2", default="", help="второй фрагмент (видео или фото)")
    ap.add_argument("--seg", action="append", default=[],
                    help="ещё фрагмент, можно несколько (порядок = склейка)")
    ap.add_argument("--music", default="", help="музыка (mp3/wav)")
    ap.add_argument("--text", default="", help="текст на видео (| = перевод строки)")
    ap.add_argument("--text-variant", action="append", help="вариант текста для случайного выбора")
    ap.add_argument("--pos", default="bottom", choices=["top", "center", "bottom"])
    ap.add_argument("--size", type=int, default=0, help="размер шрифта (0=авто)")
    ap.add_argument("--text-start", type=float, default=0.0, help="появление текста, секунды")
    ap.add_argument("--text-end", type=float, default=0.0, help="скрытие текста, 0 — весь ролик")
    ap.add_argument("--photo-dur", type=float, default=5.0)
    ap.add_argument("--music-vol", type=int, default=80)
    ap.add_argument("--video-vol", type=int, default=30)
    ap.add_argument("--strength", type=int, default=2, choices=[1, 2, 3])
    ap.add_argument("--flip", action="store_true", help="зеркалить часть копий")
    ap.add_argument("--sticker", action="append", default=[], help="png-стикер (можно несколько)")
    ap.add_argument("--hook", action="append", default=[],
                    help="файл-хук (фото/видео): случайный из пула ставится в начало "
                         "копии ПЕРЕД всеми исходниками, видео — кусок 4–6 с со "
                         "случайного места (можно несколько)")
    ap.add_argument("--fit", default="auto", choices=["auto", "cover", "blur"])
    ap.add_argument("--quality", default="fast", choices=["fast", "balanced", "high"])
    ap.add_argument("--resolution", default="720p", choices=["720p", "1080p"],
                    help="разрешение выхода (720p по умолчанию: 720x1280, 1080p: 1080x1920)")
    ap.add_argument("--copies", type=int, default=3)
    ap.add_argument("--out", default="", help="папка результата (по умолчанию batch/)")
    a = ap.parse_args(argv)
    segs = [x for x in ([a.v1] if a.v1 else []) + a.seg + ([a.v2] if a.v2 else [])]
    if not segs:
        ap.error("нужен хотя бы один фрагмент: --v1 / --seg")
    outs = generate(segs, music=a.music or None,
                    text=a.text_variant or a.text.replace("|", "\n"), text_pos=a.pos, text_size=a.size,
                    text_start=a.text_start, text_end=a.text_end,
                    photo_dur=a.photo_dur, music_vol=a.music_vol, video_vol=a.video_vol,
                    strength=a.strength, flip=a.flip, fit=a.fit, quality=a.quality,
                    resolution=a.resolution,
                    copies=a.copies, stickers=a.sticker, hooks=a.hook,
                    out_dir=Path(a.out) if a.out else None)
    print(f"\nГотово: {len(outs)} копий")
    return int(len(outs) != a.copies)


if __name__ == "__main__":
    raise SystemExit(main())
