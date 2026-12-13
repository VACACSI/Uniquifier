"""Параметры запуска, шаблоны и их хранение."""

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from config import (
    LEGACY_PHOTO_PRESETS,
    LEGACY_VIDEO_PRESETS,
    MEDIA_DIR,
    PHOTO_PRESETS,
    VIDEO_PRESETS,
    PhotoPreset,
    VideoCompression,
    VideoPreset,
)
from localization import tr
from utils import write_json_atomic

SETTINGS_PATH = MEDIA_DIR / "settings.json"
PRESET_REVISION = 4
PHOTO_BACKGROUNDS = {"none": "без фона", "photo": "фото", "frame": "кадр видео", "anim": "видео"}
VIDEO_BACKGROUNDS = {"none": "без фона", "photo": "фото", "blur": "размытое видео",
                     "video": "видео", "split": "разделённый экран",
                     "auto": "авто 9:16", "cover": "кроп 9:16"}
AUDIO_MODES = {"keep": "обработка исходного звука", "replace": "замена музыкой",
               "mix": "подмешивание музыки", "mute": "без звука"}


@dataclass(frozen=True)
class Rule:
    label: str
    kind: str
    low: int | float = 0
    high: int | float = 0
    choices: tuple[str, ...] = ()

    def describe(self) -> str:
        if self.choices:
            return " / ".join(self.choices)
        if self.kind == "text":
            return tr("путь к файлу, 0 — очистить")
        if self.kind == "seed":
            return tr("целое число / random")
        if self.kind.endswith("_range"):
            return tr("от..до в пределах {low}–{high}", low=self.low, high=self.high)
        return f"{self.low}–{self.high}"

    def parse(self, raw):
        if self.kind == "text":
            if not isinstance(raw, str):
                raise ValueError(tr("Ожидалась строка."))
            return "" if raw == "0" else raw.strip()
        if self.choices:
            text = format_value(raw).casefold()
            if text not in self.choices:
                raise ValueError(tr("Допустимые значения — {bounds}.", bounds=self.describe()))
            if self.kind in {"bool", "auto"}:
                return {"on": True, "off": False, "auto": None}[text]
            return text
        if self.kind == "seed" and (raw is None or str(raw).casefold() == "random"):
            return None

        convert = float if self.kind.startswith("float") else int
        if self.kind.endswith("_range"):
            parts = raw if isinstance(raw, (tuple, list)) else str(raw).split("..")
            if len(parts) not in (1, 2):
                raise ValueError(tr("Введите число или диапазон в формате от..до."))
            values = tuple(convert(str(value).replace(",", ".")) for value in parts)
            low, high = values[0], values[-1]
            if not self.low <= low <= high <= self.high:
                raise ValueError(tr("Введите {bounds}.", bounds=self.describe()))
            return low, high

        number = convert(str(raw).replace(",", "."))
        if self.kind != "seed" and not self.low <= number <= self.high:
            raise ValueError(tr("Допустимые значения — {bounds}.", bounds=self.describe()))
        return number


def format_value(value) -> str:
    if value is None:
        return "auto"
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, tuple):
        return f"{value[0]}..{value[1]}"
    return str(value)


COMPRESSION_RULES = {
    "crf": Rule("Качество H.264, ниже — выше качество", "int", 20, 51),
    "encoder_preset": Rule("Пресет сжатия libx264", "choice", choices=("veryfast", "medium", "slow")),
    "crf_jitter": Rule("Разброс CRF между копиями", "int", 0, 10),
    "resolution": Rule("Выходное разрешение", "choice", choices=("720p", "1080p", "source")),
}
RUN_RULES = {
    "photo_bg": Rule("Фон фото", "choice", choices=tuple(PHOTO_BACKGROUNDS)),
    "video_bg": Rule("Фон видео", "choice", choices=tuple(VIDEO_BACKGROUNDS)),
    "audio": Rule("Звук видео", "choice", choices=tuple(AUDIO_MODES)),
    "copies": Rule("Копий на файл", "int", 1, 50),
    "mirror": Rule("Зеркальное отражение", "auto", choices=("auto", "on", "off")),
    "effects": Rule("Видимые эффекты и фоновый аудиошум", "auto", choices=("auto", "on", "off")),
    "seed": Rule("Seed для повторяемых запусков", "seed"),
    **COMPRESSION_RULES,
    "engine": Rule("Обработчик медиа", "choice", choices=("reference", "legacy")),
    "photo_config": Rule("JSON настроек фото", "text"),
    "creator_config": Rule("JSON настроек креативов", "text"),
}
COMMON_RULES = {
    "crop_pct": Rule("Обрезка с каждой стороны, доля кадра", "float_range", 0, 0.45),
    "rotate_abs": Rule("Поворот, градусы", "float_range", 0, 45),
    "brightness_delta": Rule("Отклонение яркости", "float_range", 0, 1),
    "contrast_delta": Rule("Отклонение контраста", "float_range", 0, 1),
    "saturation_delta": Rule("Отклонение насыщенности", "float_range", 0, 2),
}
PHOTO_RULES = {
    **COMMON_RULES,
    "tint_strength": Rule("Сдвиг цветовых каналов", "int_range", 0, 30),
    "vignette_strength": Rule("Виньетка", "float", 0, 1),
    "border_px": Rule("Рамка, пиксели", "int_range", 0, 256),
    "noise_sigma": Rule("Интенсивность зерна", "float_range", 0, 255),
    "jpeg_quality": Rule("Качество JPEG и WebP", "int_range", 1, 100),
    "sharpness": Rule("Резкость, 1 — исходная", "float_range", 0, 5),
    "edge_blur": Rule("Размытие краёв, пиксели", "float_range", 0, 100),
    "line_count": Rule("Число микролиний", "int_range", 0, 1000),
    "snow_count": Rule("Число снежинок", "int_range", 0, 1000),
    "snow_radius": Rule("Радиус снежинки, пиксели", "int", 1, 50),
    "photo_bg_fill": Rule("Доля кадра под фото на статичном фоне", "float_range", 0.1, 1),
    "photo_bg_blur": Rule("Размытие статичного фона, пиксели", "float_range", 0, 100),
    "video_bg_fill": Rule("Доля кадра под фото на видео-фоне", "float_range", 0.1, 1),
    "noise_type": Rule("Тип шума фото", "choice", choices=("gaussian", "poisson", "salt_pepper")),
    "hue_delta": Rule("Сдвиг оттенка, градусы", "float", 0, 180),
    "tint_opacity": Rule("Прозрачность цветной плашки", "float", 0, 1),
    "full_blur": Rule("Размытие всего фото, пиксели", "float_range", 0, 100),
    "resize_scale": Rule("Промежуточный масштаб фото", "float_range", 0.1, 1),
    "rotate_chance": Rule("Вероятность поворота", "float", 0, 1),
    "mirror_chance": Rule("Вероятность отражения при включённом зеркале", "float", 0, 1),
    "border_chance": Rule("Вероятность рамки", "float", 0, 1),
    "border_opacity": Rule("Прозрачность рамки", "float", 0, 1),
    "write_exif": Rule("Записывать новый EXIF в JPEG", "bool", choices=("on", "off")),
}
VIDEO_RULES = {
    **COMMON_RULES,
    "gamma_delta": Rule("Отклонение гаммы", "float_range", 0, 4),
    "color_shift": Rule("Сдвиг цветового баланса", "float", 0, 0.3),
    "vignette": Rule("Виньетка", "bool", choices=("on", "off")),
    "noise_strength": Rule("Интенсивность шума", "int_range", 0, 100),
    "speed_delta": Rule("Отклонение скорости", "float_range", 0, 0.5),
    "pitch_delta": Rule("Отклонение тона звука", "float_range", 0, 0.5),
    "trim_start_sec": Rule("Обрезка начала, секунды", "float_range", 0, 3600),
    "sharpness": Rule("Резкость", "float", 0, 5),
    "snow_count": Rule("Число снежинок", "int", 0, 1000),
    "fade_sec": Rule("Плавное появление, секунды", "float", 0, 10),
    "pink_noise": Rule("Амплитуда фонового аудиошума", "float_range", 0, 1),
    "bg_fill": Rule("Доля кадра под видео на внешнем фоне", "float_range", 0.1, 1),
    "blur_bg_fill": Rule("Доля кадра под видео на размытом фоне", "float_range", 0.1, 1),
    "original_volume": Rule("Множитель громкости исходного звука", "float_range", 0, 2),
    "original_mix_volume": Rule("Дополнительный множитель исходного звука в миксе", "float", 0, 1),
    "music_mix_volume": Rule("Множитель громкости музыки в миксе", "float_range", 0, 1),
    "music_replace_volume": Rule("Множитель громкости при замене звука", "float_range", 0, 2),
    "trim_end_sec": Rule("Обрезка конца, секунды", "float_range", 0, 3600),
    "fps_delta": Rule("Относительное отклонение FPS", "float", 0, 0.5),
    "hue_delta": Rule("Сдвиг оттенка, градусы", "float", 0, 180),
    "tint_opacity": Rule("Прозрачность цветной плашки", "float", 0, 1),
    "rotate_chance": Rule("Вероятность поворота", "float", 0, 1),
    "mirror_chance": Rule("Вероятность отражения при включённом зеркале", "float", 0, 1),
    "band_chance": Rule("Вероятность тёмной полосы", "float", 0, 1),
    "vignette_chance": Rule("Вероятность виньетки", "float", 0, 1),
    "full_color_noise": Rule("Шум по всем цветовым каналам", "bool", choices=("on", "off")),
    "music_offset_sec": Rule("Максимальный сдвиг начала музыки, секунды", "float", 0, 3600),
    "music_fade_in": Rule("Появление музыки, секунды", "float", 0, 60),
    "music_fade_out": Rule("Затухание музыки, секунды", "float", 0, 60),
    "noise_color": Rule("Цвет фонового аудиошума", "choice", choices=("white", "pink", "brown", "random")),
    "random_comment": Rule("Случайный комментарий MP4", "bool", choices=("on", "off")),
}
TEMPLATE_RULES = {"effects": Rule("Эффекты в режиме auto", "bool", choices=("on", "off"))}


@dataclass(frozen=True)
class RunOptions(VideoCompression):
    photo_bg: str = "none"
    video_bg: str = "auto"
    audio: str = "keep"
    copies: int = 3
    mirror: bool | None = None
    effects: bool | None = None
    seed: int | None = None
    engine: str = "reference"
    photo_config: str = ""
    creator_config: str = ""
    input_path: str = ""
    output_path: str = ""


@dataclass(frozen=True)
class Template:
    photo: PhotoPreset
    video: VideoPreset
    effects: bool

    @property
    def label(self) -> str:
        return self.photo.label

    @property
    def display_label(self) -> str:
        is_builtin = any(
            (self.photo.name, self.label) == (preset.name, preset.label)
            for preset in PHOTO_PRESETS.values()
        )
        return tr(self.label) if is_builtin else self.label

    def with_name(self, name: str) -> "Template":
        return replace(self, photo=replace(self.photo, name=name.casefold(), label=name),
                       video=replace(self.video, name=name.casefold(), label=name))


def default_templates() -> dict[str, Template]:
    return {
        number: Template(photo, VIDEO_PRESETS[number], number != "1")
        for number, photo in PHOTO_PRESETS.items()
    }


@dataclass(frozen=True)
class Settings:
    options: RunOptions = field(default_factory=RunOptions)
    templates: dict[str, Template] = field(default_factory=default_templates)

    def numbered_templates(self) -> dict[str, str]:
        return {str(number): key for number, key in enumerate(self.templates, start=1)}

    def new_template_key(self, name: str) -> str:
        key = name.casefold()
        if not key.strip() or not key.isprintable() or key == "0":
            raise ValueError(tr("Введите название шаблона."))
        labels = {template.label.casefold() for template in self.templates.values()}
        if key in self.templates or key in labels:
            raise ValueError(tr("Шаблон «{name}» уже существует.", name=name))
        return key


def _parse_fields(data: dict, rules: dict[str, Rule]) -> dict:
    if not isinstance(data, dict):
        raise ValueError(tr("Ожидался JSON-объект."))
    parsed = {}
    for key, rule in rules.items():
        if key in data:
            try:
                parsed[key] = rule.parse(data[key])
            except ValueError as exc:
                raise ValueError(f"{key}: {exc}") from exc
    return parsed


def load_settings(path: Path) -> Settings:
    defaults = Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defaults
    if not isinstance(data, dict):
        raise ValueError(tr("Ожидался JSON-объект настроек."))

    templates = defaults.templates.copy()
    saved = data.get("templates", {})
    if not isinstance(saved, dict):
        raise ValueError(tr("Некорректный список шаблонов."))
    revision = data.get("preset_revision", 1)
    uses_old_defaults = revision == 1
    raw_options = data.get("options", {})
    if isinstance(raw_options, dict) and revision in (1, 2, 3):
        raw_options = raw_options.copy()
        if raw_options.get("crf") == 23 and raw_options.get("encoder_preset") == "medium":
            raw_options.pop("crf")
            raw_options.pop("encoder_preset")
        if isinstance(raw_options.get("crf"), int) and raw_options["crf"] < 20:
            raw_options["crf"] = 20
    option_fields = _parse_fields(raw_options, RUN_RULES)
    if revision in (1, 2, 3):
        medium = saved.get("2", {})
        if isinstance(medium, dict):
            old_compression = medium.get("video", {})
            if isinstance(old_compression, dict):
                inherited = {key: value for key, value in old_compression.items() if key not in option_fields}
                if inherited.get("resolution") == "source":
                    inherited.pop("resolution")
                if revision == 3 or inherited.get("crf") in (19, 20, 23):
                    inherited.pop("crf", None)
                    inherited.pop("encoder_preset", None)
                if isinstance(inherited.get("crf"), int) and inherited["crf"] < 20:
                    inherited["crf"] = 20
                option_fields = {**_parse_fields(inherited, COMPRESSION_RULES), **option_fields}
    options = replace(defaults.options, **option_fields)
    for key, item in saved.items():
        if not isinstance(item, dict):
            raise ValueError(tr("Некорректный шаблон «{key}».", key=key))
        base = templates.get(key)
        photo = item.get("photo", {})
        if base is None:
            label = photo.get("label") if isinstance(photo, dict) else None
            if not isinstance(label, str) or Settings(options, templates).new_template_key(label) != key:
                raise ValueError(tr("Некорректное имя шаблона «{key}».", key=key))
            base = defaults.templates["2"].with_name(label)
        photo_fields = _parse_fields(photo, PHOTO_RULES)
        video_fields = _parse_fields(item.get("video", {}), VIDEO_RULES)
        if uses_old_defaults and key in LEGACY_PHOTO_PRESETS:
            photo_fields = {
                name: value for name, value in photo_fields.items()
                if value != getattr(LEGACY_PHOTO_PRESETS[key], name)
            }
            video_fields = {
                name: value for name, value in video_fields.items()
                if value != getattr(LEGACY_VIDEO_PRESETS[key], name)
            }
        templates[key] = replace(
            base, **_parse_fields(item, TEMPLATE_RULES),
            photo=replace(base.photo, **photo_fields),
            video=replace(base.video, **video_fields),
        )
    return Settings(options, templates)


def save_settings(path: Path, settings: Settings) -> None:
    data = asdict(settings)
    data["options"].pop("input_path")
    data["options"].pop("output_path")
    write_json_atomic(path, {"preset_revision": PRESET_REVISION, **data})
