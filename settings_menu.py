"""Интерактивное редактирование параметров и шаблонов."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from localization import tr
from settings import (
    AUDIO_MODES,
    PHOTO_BACKGROUNDS,
    PHOTO_RULES,
    RUN_RULES,
    TEMPLATE_RULES,
    VIDEO_BACKGROUNDS,
    VIDEO_RULES,
    Rule,
    Settings,
    Template,
    format_value,
    save_settings,
)

VALUE_LABELS = {"photo_bg": PHOTO_BACKGROUNDS, "video_bg": VIDEO_BACKGROUNDS, "audio": AUDIO_MODES}
TOGGLE_LABELS = {"on": "Включено", "off": "Выключено", "auto": "По шаблону"}


def _value_label(key: str, value) -> str:
    if key == "seed" and value is None:
        return tr("Случайный")
    formatted = format_value(value)
    return tr(VALUE_LABELS.get(key, TOGGLE_LABELS).get(formatted, formatted))


def _read_field(console: Console, ask: Callable[..., str], read: Callable[[], str], key: str, rule: Rule, current):
    label = tr(rule.label)
    if rule.choices:
        choices = {str(number): choice for number, choice in enumerate(rule.choices, start=1)}
        labels = VALUE_LABELS.get(key, TOGGLE_LABELS)
        number = ask(label, {**{n: tr(labels.get(choice, choice)) for n, choice in choices.items()}, "0": tr("Назад")})
        return current if number == "0" else rule.parse(choices[number])
    if key == "seed":
        action = ask(label, {"1": tr("Случайный"), "2": tr("Ввести число"), "0": tr("Назад")})
        if action == "0":
            return current
        if action == "1":
            return None

    bounds = tr("целое число") if key == "seed" else rule.describe()
    console.print(
        tr("{label} — {bounds}. Сейчас {value}.", label=label, bounds=bounds, value=_value_label(key, current)),
        markup=False,
    )
    if rule.kind.endswith("_range"):
        console.print(tr("Введите одно число или диапазон, например 0.01..0.04."))
    console.print(tr("Пустой ввод оставляет текущее значение."))
    while True:
        raw = read()
        if not raw:
            return current
        try:
            return rule.parse(raw)
        except ValueError as exc:
            message = tr("Допустимое значение — {bounds}. {error}", bounds=bounds, error=exc)
            console.print(message, style="red", markup=False)


def _edit_fields(
    console: Console, ask: Callable[..., str], read: Callable[[], str], title: str, value, rules: dict[str, Rule],
):
    fields = {str(number): key for number, key in enumerate(rules, start=1)}
    updated = value
    while True:
        table = Table(title=Text(title))
        table.add_column(tr("№"), justify="right")
        table.add_column(tr("Параметр"))
        table.add_column(tr("Значение"))
        for number, key in fields.items():
            table.add_row(number, tr(rules[key].label), _value_label(key, getattr(updated, key)))
        console.print(table)
        console.print(tr("Введите номер параметра. 0 — Назад."))
        while True:
            number = read()
            if number in fields or number == "0":
                break
            console.print(tr("Введите номер из списка или 0."), style="red")

        if number == "0":
            return updated
        key = fields[number]
        parsed = _read_field(console, ask, read, key, rules[key], getattr(updated, key))
        updated = replace(updated, **{key: parsed})


def _choose_template(ask: Callable[..., str], settings: Settings, prompt: str) -> str | None:
    numbered = settings.numbered_templates()
    options = {number: settings.templates[key].display_label for number, key in numbered.items()}
    choice = ask(prompt, {**options, "0": tr("Назад")})
    return numbered.get(choice)


def _edit_template(
    console: Console, ask: Callable[..., str], read: Callable[[], str], template: Template,
) -> Template | None:
    while True:
        console.print(Text(tr("Шаблон «{name}»", name=template.display_label), style="bold cyan"))
        section = ask(tr("Редактирование шаблона"), {
            "1": tr("Параметры фото"),
            "2": tr("Параметры видео"),
            "3": tr("Эффекты шаблона"),
            "4": tr("Сохранить шаблон"),
            "0": tr("Назад"),
        })
        if section == "0":
            return None
        if section == "4":
            return template
        if section == "1":
            photo = _edit_fields(console, ask, read, tr("Параметры фото"), template.photo, PHOTO_RULES)
            template = replace(template, photo=photo)
        elif section == "2":
            video = _edit_fields(console, ask, read, tr("Параметры видео"), template.video, VIDEO_RULES)
            template = replace(template, video=video)
        else:
            template = _edit_fields(console, ask, read, tr("Эффекты шаблона"), template, TEMPLATE_RULES)


def open_settings_menu(
    console: Console, ask: Callable[..., str], read: Callable[[], str], path: Path, settings: Settings,
) -> Settings:
    while True:
        section = ask(tr("Настройки"), {
            "1": tr("Общие настройки"),
            "2": tr("Создать шаблон"),
            "3": tr("Изменить шаблон"),
            "0": tr("Назад"),
        })
        if section == "0":
            return settings
        if section == "1":
            options = _edit_fields(console, ask, read, tr("Общие параметры"), settings.options, RUN_RULES)
            if options == settings.options:
                continue
            updated = replace(settings, options=options)
        else:
            prompt = tr("Выберите шаблон-основу.") if section == "2" else tr("Выберите шаблон для редактирования.")
            key = _choose_template(ask, settings, prompt)
            if key is None:
                continue
            template = settings.templates[key]
            if section == "2":
                console.print(tr("Введите название нового шаблона. 0 — Назад."))
                while True:
                    name = read()
                    if name == "0":
                        break
                    try:
                        key = settings.new_template_key(name)
                    except ValueError as exc:
                        console.print(str(exc), style="red", markup=False)
                    else:
                        template = template.with_name(name)
                        break
                if name == "0":
                    continue
            template = _edit_template(console, ask, read, template)
            if template is None:
                continue
            updated = replace(settings, templates={**settings.templates, key: template})

        try:
            save_settings(path, updated)
        except OSError as exc:
            console.print(tr("Не удалось сохранить настройки {path} — {error}", path=path, error=exc), style="red", markup=False)
        else:
            settings = updated
            console.print(tr("Настройки сохранены."), style="green")
