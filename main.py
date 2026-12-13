"""Консольный уникализатор фото и видео."""

import argparse
import json
import os
import sys
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.table import Table

from config import (
    AUDIO_EXTS,
    BASE_DIR,
    DIRS,
    IMAGE_EXTS,
    PhotoPreset,
    VIDEO_EXTS,
    VIDEO_QUALITY,
    VideoPreset,
)
from localization import tr
import creator
import media_reference
import photo_uniq
from photo_uniquifier import process_photo
from settings import (
    AUDIO_MODES,
    PHOTO_BACKGROUNDS,
    VIDEO_BACKGROUNDS,
    RUN_RULES,
    SETTINGS_PATH,
    RunOptions,
    Template,
    load_settings,
)
from settings_menu import open_settings_menu
from utils import append_manifest, ensure_dirs, file_md5, get_ffmpeg_exe, list_media_files
from video_uniquifier import process_video

APP_NAME = "IOSGram Uniquifier"
console = Console()


def _rel(path: Path) -> str:
    """Путь относительно корня проекта для манифеста."""
    try:
        return path.relative_to(BASE_DIR).as_posix()
    except ValueError:
        return path.as_posix()


def _read_input() -> str:
    """Читает строку ввода, аккуратно выходя при Ctrl+C или закрытом stdin."""
    try:
        return input("> ").strip()
    except EOFError:
        console.print(tr("\n[dim]Поток ввода закрыт — выход.[/dim]"))
        raise SystemExit(0)


def ask_choice(prompt: str, valid: dict[str, str]) -> str:
    """Показывает пронумерованные варианты и принимает номер."""
    console.print(f"\n[bold cyan]{prompt}[/bold cyan]")
    for key, label in valid.items():
        console.print(f"  {key} — {label}", markup=False)

    while True:
        raw = _read_input()
        if raw in valid:
            return raw
        console.print(tr("[red]Выберите один из указанных вариантов.[/red]"))


def show_status_table() -> None:
    """Отображает структурированную таблицу папок проекта и количество файлов."""
    table = Table(title=tr("Рабочие папки проекта"), show_lines=True)
    table.add_column(tr("Папка"), style="cyan")
    table.add_column(tr("Назначение"), style="white")
    table.add_column(tr("Файлов"), justify="right", style="green")

    counts = {
        "photo_input": len(list_media_files(DIRS["photo_input"], IMAGE_EXTS)),
        "photo_output": len(list_media_files(DIRS["photo_output"], IMAGE_EXTS | VIDEO_EXTS)),
        "video_input": len(list_media_files(DIRS["video_input"], VIDEO_EXTS)),
        "video_output": len(list_media_files(DIRS["video_output"], VIDEO_EXTS)),
        "bg": len(list_media_files(DIRS["bg"], IMAGE_EXTS | VIDEO_EXTS)),
        "music": len(list_media_files(DIRS["music"], AUDIO_EXTS)),
    }
    descriptions = {
        "photo_input": tr("Исходные фото"),
        "photo_output": tr("Готовые фото"),
        "video_input": tr("Исходные видео"),
        "video_output": tr("Готовые видео"),
        "bg": tr("Общая папка фонов (фото и видео)"),
        "music": tr("Музыка для замены/подмешивания звука в видео"),
    }

    for key, path in DIRS.items():
        rel = _rel(path) + "/"
        table.add_row(rel, descriptions[key], str(counts[key]))

    console.print(table)


def _record_result(record: dict) -> int:
    """Записывает готовый результат и возвращает число ошибок записи."""
    try:
        append_manifest(record)
    except (OSError, RuntimeError) as exc:
        message = tr("Не удалось записать результат {output} в манифест: {error}", output=record["dst"], error=exc)
        console.print(message, style="red", markup=False)
        return 1
    return 0


def run_photo_batch(
    level: str,
    preset: PhotoPreset,
    options: RunOptions,
    effects: bool,
    ffmpeg_exe: str | None,
) -> int:
    """Запускает пакетную уникализацию фото."""
    photos = list_media_files(DIRS["photo_input"], IMAGE_EXTS)
    if not photos:
        console.print(tr("[yellow]Папка media/photo/input/ пуста — фото пропущены.[/yellow]"))
        return 0

    bg_mode, bg_exts = {
        "none": ("none", set()),
        "photo": ("photo_bg", IMAGE_EXTS),
        "frame": ("video_frame_bg", VIDEO_EXTS),
        "anim": ("video_anim_bg", VIDEO_EXTS),
    }[options.photo_bg]
    bg_files = list_media_files(DIRS["bg"], bg_exts) if bg_exts else []

    if bg_mode != "none" and not bg_files:
        need = tr("картинок") if bg_mode == "photo_bg" else tr("видеофайлов")
        console.print(
            tr("[yellow]В папке media/bg/ нет подходящих {kind} для фона — фото будут обработаны без фона.[/yellow]", kind=need)
        )
        bg_mode = "none"

    copies = options.copies
    base_seed = options.seed
    total_tasks = len(photos) * copies
    results = []
    errors = 0
    item_no = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task_id = progress.add_task(tr("Уникализация фото..."), total=total_tasks)
        for src in photos:
            for c in range(1, copies + 1):
                description = tr("Фото: {name} ({copy}/{copies})", name=src.name, copy=c, copies=copies)
                progress.update(task_id, description=description)
                seed = base_seed if base_seed is None else ((base_seed + item_no * 1000 + c) % (2**31 - 1) or 1)
                item_no += 1
                try:
                    res = process_photo(
                        src=src,
                        output_dir=DIRS["photo_output"],
                        preset=preset,
                        bg_mode=bg_mode,
                        bg_files=bg_files,
                        copy_idx=c,
                        total_copies=copies,
                        mirror=options.mirror,
                        effects=effects,
                        ffmpeg_exe=ffmpeg_exe,
                        seed=seed,
                        compression=options,
                    )
                except Exception as exc:
                    errors += 1
                    console.print(tr("Ошибка обработки {name}: {error}", name=src.name, error=exc), style="red", markup=False)
                else:
                    results.append(res)
                    errors += _record_result({
                        "ts": datetime.now().isoformat(timespec="seconds"),
                        "type": "photo",
                        "src": _rel(src),
                        "dst": _rel(res.dst),
                        "level": level,
                        "preset": preset.name,
                        "bg_mode": bg_mode,
                        "mirror": options.mirror,
                        "effects": effects,
                        "copy": f"{c}/{copies}",
                        "seed": res.seed,
                        "dhash_dist": res.dhash_dist,
                        "src_md5": res.src_md5,
                        "dst_md5": res.dst_md5,
                    })
                progress.advance(task_id)

    if results:
        summary = Table(title=tr("Готово фото: {count}", count=len(results)))
        summary.add_column(tr("Исходник"), style="cyan")
        summary.add_column(tr("Результат"), style="green")
        summary.add_column("Seed", justify="right")
        summary.add_column(tr("dHash сдвиг"), justify="right")
        summary.add_column(tr("MD5 (до -> после)"), style="dim")
        for r in results:
            dhash_str = tr("{distance} бит", distance=r.dhash_dist) if r.dhash_dist is not None else "MP4"
            summary.add_row(
                r.src.name,
                r.dst.name,
                str(r.seed),
                dhash_str,
                f"{r.src_md5} -> {r.dst_md5}",
            )
        console.print(summary)
    console.print(tr(
        "Копий создано: {count}/{total}. Ошибок: {errors}.", count=len(results), total=total_tasks, errors=errors,
    ))
    return errors


def run_video_batch(
    level: str,
    preset: VideoPreset,
    options: RunOptions,
    effects: bool,
    ffmpeg_exe: str,
) -> int:
    """Запускает пакетную уникализацию видео."""
    videos = list_media_files(DIRS["video_input"], VIDEO_EXTS)
    if not videos:
        console.print(tr("[yellow]Папка media/video/input/ пуста — видео пропущены.[/yellow]"))
        return 0

    bg_mode, bg_exts = {
        "none": ("none", set()),
        "photo": ("photo_bg", IMAGE_EXTS),
        "blur": ("self_blur_bg", set()),
        "video": ("video_bg", VIDEO_EXTS),
        "split": ("split_vstack", VIDEO_EXTS),
        "auto": ("auto", set()),
        "cover": ("cover", set()),
    }[options.video_bg]
    bg_files = list_media_files(DIRS["bg"], bg_exts) if bg_exts else []

    if bg_mode in {"photo_bg", "video_bg", "split_vstack"} and not bg_files:
        need = tr("картинок") if bg_mode == "photo_bg" else tr("видеофайлов")
        console.print(
            tr("[yellow]В папке media/bg/ нет подходящих {kind} для фона — видео будут обработаны без фона.[/yellow]", kind=need)
        )
        bg_mode = "none"

    audio_mode = "keep_uniq" if options.audio == "keep" else options.audio
    music_files = list_media_files(DIRS["music"], AUDIO_EXTS) if audio_mode in {"replace", "mix"} else []
    if audio_mode in {"replace", "mix"} and not music_files:
        console.print(
            tr("[yellow]В папке media/music/ нет треков — будет уникализирован родной звук видео.[/yellow]")
        )
        audio_mode = "keep_uniq"

    copies = options.copies
    base_seed = options.seed
    total_tasks = len(videos) * copies
    results = []
    errors = 0
    item_no = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task_id = progress.add_task(tr("Уникализация видео..."), total=total_tasks)
        for src in videos:
            for c in range(1, copies + 1):
                description = tr("Видео: {name} ({copy}/{copies})", name=src.name, copy=c, copies=copies)
                progress.update(task_id, description=description)
                seed = base_seed if base_seed is None else ((base_seed + item_no * 1000 + c) % (2**31 - 1) or 1)
                item_no += 1
                try:
                    res = process_video(
                        src=src,
                        output_dir=DIRS["video_output"],
                        preset=preset,
                        bg_mode=bg_mode,
                        bg_files=bg_files,
                        copy_idx=c,
                        total_copies=copies,
                        ffmpeg_exe=ffmpeg_exe,
                        mirror=options.mirror,
                        effects=effects,
                        audio_mode=audio_mode,
                        music_files=music_files,
                        seed=seed,
                        compression=options,
                    )
                except Exception as exc:
                    errors += 1
                    console.print(tr("Ошибка обработки {name}: {error}", name=src.name, error=exc), style="red", markup=False)
                else:
                    results.append(res)
                    errors += _record_result({
                        "ts": datetime.now().isoformat(timespec="seconds"),
                        "type": "video",
                        "src": _rel(src),
                        "dst": _rel(res.dst),
                        "level": level,
                        "preset": preset.name,
                        "bg_mode": bg_mode,
                        "audio_mode": audio_mode,
                        "mirror": options.mirror,
                        "effects": effects,
                        "copy": f"{c}/{copies}",
                        "seed": res.seed,
                        "dhash_dist": None,
                        "encoder": res.encoder,
                        "src_md5": res.src_md5,
                        "dst_md5": res.dst_md5,
                    })
                progress.advance(task_id)

    if results:
        summary = Table(title=tr("Готово видео: {count}", count=len(results)))
        summary.add_column(tr("Исходник"), style="cyan")
        summary.add_column(tr("Результат"), style="green")
        summary.add_column(tr("Энкодер"))
        summary.add_column("Seed", justify="right")
        summary.add_column(tr("MD5 (до -> после)"), style="dim")
        for r in results:
            summary.add_row(
                r.src.name,
                r.dst.name,
                r.encoder,
                str(r.seed),
                f"{r.src_md5} -> {r.dst_md5}",
            )
        console.print(summary)
    console.print(tr(
        "Копий создано: {count}/{total}. Ошибок: {errors}.", count=len(results), total=total_tasks, errors=errors,
    ))
    return errors


def run_reference_batch(target: str, level: str, options: RunOptions) -> int:
    is_photo = target == "фото"
    kind = "photo" if is_photo else "video"
    legacy_only = options.seed is not None or options.effects is not None or (
        options.photo_bg != "none" if is_photo else
        options.video_bg in {"photo", "video", "split"} or options.audio != "keep" or options.resolution == "source"
    )
    if legacy_only:
        console.print("Выбранные параметры доступны через --engine legacy. "
                      "Для эталонного обработчика используйте JSON настроек.", style="red", markup=False)
        return 1
    extensions = IMAGE_EXTS if is_photo else VIDEO_EXTS
    source = Path(options.input_path) if options.input_path else DIRS[f"{kind}_input"]
    if not source.exists():
        console.print(f"Путь не найден: {source}", style="red", markup=False)
        return 1
    files = [source] if source.is_file() and source.suffix.lower() in extensions else (
        list_media_files(source, extensions) if source.is_dir() else []
    )
    if not files:
        console.print(f"Нет подходящих файлов: {source}", style="yellow", markup=False)
        return 0 if source.is_dir() else 1

    strength = int(level) if level in {"1", "2", "3"} else 2
    out_dir = str(DIRS[f"{kind}_output"])
    try:
        if is_photo:
            cfg = media_reference.photo_config(
                strength, copies=options.copies, mirror=options.mirror,
                config_path=options.photo_config, out_dir=options.output_path,
            )
            cfg.out_dir = cfg.out_dir or out_dir
            copies = cfg.copies
        else:
            video = media_reference.video_config(strength, options, out_dir)
            copies = video["copies"]
    except (OSError, ValueError, TypeError) as exc:
        console.print(str(exc), style="red", markup=False)
        return 1

    errors = completed = 0
    with Progress(console=console) as progress:
        task = progress.add_task(tr("Уникализация фото..." if is_photo else "Уникализация видео..."), total=len(files))
        for index, src in enumerate(files):
            progress.update(task, description=src.name, completed=index)

            def update(fraction: float) -> None:
                progress.update(task, completed=index + min(1, fraction))

            try:
                if is_photo:
                    outputs = photo_uniq.uniquify_photo(src, cfg, progress=update, log=lambda _: None)
                else:
                    outputs = creator.generate(
                        [src], **video, progress=update,
                        log=lambda msg: progress.console.print(msg, markup=False),
                    )
                completed += len(outputs)
                errors += copies - len(outputs)
                src_md5 = file_md5(src)
                for out in outputs:
                    record = {
                        "ts": datetime.now().isoformat(timespec="seconds"),
                        "type": kind, "src": _rel(src), "dst": _rel(out), "level": level,
                        "engine": "reference", "encoder": None if is_photo else "libx264",
                        "src_md5": src_md5, "dst_md5": file_md5(out),
                    }
                    if not is_photo:
                        record["cover"] = _rel(Path(f"{out}.jpg"))
                    errors += _record_result(record)
            except Exception as exc:
                errors += 1
                progress.console.print(tr("Ошибка обработки {name}: {error}", name=src.name, error=exc),
                                       style="red", markup=False)
            progress.update(task, completed=index + 1)
    console.print(f"Готово: {completed}. Ошибок: {errors}.")
    return int(errors > 0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description=tr("Пакетная обработка фото или видео. Без целевого флага открывается меню."),
        argument_default=argparse.SUPPRESS,
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--photos", dest="target", action="store_const", const="фото", help=tr("обработать фото и выйти"))
    target.add_argument("--videos", dest="target", action="store_const", const="видео", help=tr("обработать видео и выйти"))
    parser.add_argument("--level", help=tr("номер степени для пакетного запуска"))
    parser.add_argument("--photo-bg", choices=tuple(PHOTO_BACKGROUNDS), help=tr("фон для фото"))
    parser.add_argument("--video-bg", choices=tuple(VIDEO_BACKGROUNDS), help=tr("фон для видео"))
    parser.add_argument("--audio", choices=tuple(AUDIO_MODES), help=tr("работа со звуком видео"))
    parser.add_argument("--copies", type=int, help=tr("копий на каждый файл, 1–50"))
    parser.add_argument("--mirror", action=argparse.BooleanOptionalAction, help=tr("зеркальное отражение"))
    parser.add_argument("--effects", action=argparse.BooleanOptionalAction, help=tr("видимые эффекты и фоновый аудиошум"))
    parser.add_argument("--seed", type=int, help=tr("целое число для повторяемого запуска"))
    parser.add_argument("--quality", choices=VIDEO_QUALITY, help=tr("Профиль сжатия видео"))
    parser.add_argument("--resolution", choices=RUN_RULES["resolution"].choices, help=tr(RUN_RULES["resolution"].label))
    parser.add_argument("--crf", type=int, choices=range(20, 52), metavar="20..51", help=tr(RUN_RULES["crf"].label))
    parser.add_argument("--encoder-preset", choices=RUN_RULES["encoder_preset"].choices, help=tr(RUN_RULES["encoder_preset"].label))
    parser.add_argument("--crf-jitter", type=int, choices=range(11), metavar="0..10", help=tr(RUN_RULES["crf_jitter"].label))
    parser.add_argument("--engine", choices=RUN_RULES["engine"].choices, help=tr(RUN_RULES["engine"].label))
    parser.add_argument("--input", dest="input_path", help="исходный файл или папка")
    parser.add_argument("--out", dest="output_path", help="папка результата")
    parser.add_argument("--config", help="JSON настроек выбранного обработчика")
    return parser


def run_selected(target: str, level: str, template: Template, options: RunOptions) -> int:
    if options.engine == "reference":
        return run_reference_batch(target, level, options)
    effects = template.effects if options.effects is None else options.effects
    ffmpeg_exe = None
    if target == "видео" or options.photo_bg in {"frame", "anim"}:
        try:
            ffmpeg_exe = get_ffmpeg_exe()
        except Exception as exc:
            console.print(tr("Ошибка инициализации FFmpeg: {error}", error=exc), style="red", markup=False)
            return 1

    if target == "фото":
        errors = run_photo_batch(level, template.photo, options, effects, ffmpeg_exe)
    else:
        errors = run_video_batch(level, template.video, options, effects, ffmpeg_exe)
    return int(errors > 0)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "creator":
        return creator.main(argv[1:])
    if argv and argv[0] == "reference-config":
        export = argparse.ArgumentParser(prog="main.py reference-config")
        export.add_argument("kind", choices=("photo", "video"))
        export.add_argument("--strength", type=int, choices=(1, 2, 3), default=2)
        args = export.parse_args(argv[1:])
        if args.kind == "photo":
            defaults = asdict(media_reference.photo_config(args.strength))
        else:
            defaults = media_reference.video_config(args.strength, RunOptions(), "")
        print(json.dumps(defaults, ensure_ascii=False, indent=2))
        return 0
    parser = build_parser()
    args = vars(parser.parse_args(argv))
    overrides = {key: args[key] for key in (*RUN_RULES, "input_path", "output_path") if key in args}
    if "config" in args:
        if "target" not in args:
            parser.error("--config требует --photos или --videos")
        overrides["photo_config" if args["target"] == "фото" else "creator_config"] = args["config"]
    if args.get("engine") == "legacy" and any(key in args for key in ("config", "input_path", "output_path")):
        parser.error("--config, --input и --out относятся к обработчику reference")
    if "quality" in args:
        encoder_preset, crf = VIDEO_QUALITY[args["quality"]]
        overrides = {"encoder_preset": encoder_preset, "crf": crf, "crf_jitter": 1, **overrides}
    if "copies" in overrides and not 1 <= overrides["copies"] <= 50:
        console.print(tr("[red]--copies должен быть от 1 до 50.[/red]"))
        return 1
    try:
        settings = load_settings(SETTINGS_PATH)
    except (OSError, ValueError) as exc:
        message = tr("Не удалось прочитать настройки {path}: {error}", path=SETTINGS_PATH, error=exc)
        console.print(message, style="red", markup=False)
        return 1

    ensure_dirs()
    console.print(Panel.fit(f"[bold white]{APP_NAME}[/bold white]", border_style="cyan"))

    if "target" in args:
        number = args.get("level", "2")
        level = settings.numbered_templates().get(number)
        if level is None:
            parser.error(tr("Нет степени с номером {number}.", number=number))
        options = replace(settings.options, **overrides)
        return run_selected(args["target"], level, settings.templates[level], options)

    show_status_table()
    menu = {"1": tr("Фото"), "2": tr("Видео"), "3": tr("Настройки"), "0": tr("Выход")}
    while True:
        action = ask_choice(tr("Главное меню"), menu)
        if action == "0":
            return 0
        if action == "3":
            settings = open_settings_menu(console, ask_choice, _read_input, SETTINGS_PATH, settings)
            continue

        numbered = settings.numbered_templates()
        labels = {number: settings.templates[key].display_label for number, key in numbered.items()}
        choice = ask_choice(tr("Выберите степень уникализации"), {**labels, "0": tr("Назад")})
        if choice == "0":
            continue
        level = numbered[choice]
        options = replace(settings.options, **overrides)
        target = "фото" if action == "1" else "видео"
        run_selected(target, level, settings.templates[level], options)


if __name__ == "__main__":
    try:
        if os.environ.pop("UNIKK_CLEAR_STARTUP", None) == "1":
            # Rich's legacy Windows renderer homes the cursor without erasing the screen.
            if os.name != "nt" or os.system("cls") != 0:
                console.clear()
        sys.exit(main())
    except KeyboardInterrupt:
        console.print(tr("\n[yellow]Прервано пользователем — частичные файлы удалены, выход.[/yellow]"))
        sys.exit(130)
