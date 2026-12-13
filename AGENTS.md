# Media Processing Settings

Treat a request such as “make the noise stronger” as a request to save settings for future runs. Update the selected processing mode after clarifying the request. Use command-line options for a one-off change when the user asks to process just one batch.

## Clarify the Request

1. Ask which mode to change and by how much. If the user has already supplied some details, ask only for what is missing. Distinguish photo processing, standard video processing, and `creator`. If needed, clarify the engine (`reference` or `legacy`) and the strength level (1, 2, or 3) or template name. For video, clarify whether the user means visual grain or audio noise.
2. Read the current effective values for that mode. Offer a percentage increase or a new range, with a few options based on the current values when possible. If both bounds are zero, offer absolute values. Group related questions in one message and wait for the answer before writing changes.
3. For a relative increase, multiply both ends of the range by the agreed factor. Respect the field type, units, and allowed bounds. If the result exceeds those bounds, propose a valid range and confirm it with the user. Confirm the intention before changing the strength level, changing the noise type, or enabling a disabled effect, since those actions can affect other settings.

For example, ask “Where should the noise be stronger: in photos, in standard video, or in `creator`? For video, do you mean visual grain or audio noise? Which strength level should I change, and do you want a 25% increase, a 50% increase, or a specific range?”

## Where Settings Live

The `options.engine` field in `media/settings.json` selects the main processing engine and defaults to `reference`. In `main.py`, command-line options override saved settings. Use `Settings.numbered_templates()` to map a menu number to its template key.

| Mode | Noise fields | Where to make the change |
| --- | --- | --- |
| Photo, `legacy` | `noise_sigma`, `noise_type` | `templates[key].photo` in `media/settings.json`. See `settings.PHOTO_RULES`. |
| Video, `legacy` | `noise_strength` for visual grain, `pink_noise` for audio | `templates[key].video` in `media/settings.json`. See `settings.VIDEO_RULES`. Audio noise requires effects to be enabled and the source audio processing branch to run. |
| Photo, `reference` | `noise_intensity`, `noise_enabled`, `noise_type` | The JSON file selected by `options.photo_config` or `--config`. See `photo_uniq.UNIQConfig` for fields and behavior and `media_reference.PHOTO_PRESETS` for strength defaults. |
| Standard video, `reference`, and `creator` | `noise` for visual grain, `bed` for audio noise amplitude, `bed_chance` for the probability of adding audio noise | `creator.STRENGTH[level]`. Both modes share these ranges. The current `options.creator_config` JSON schema has no noise fields. |

- For `legacy`, load settings with `settings.load_settings(SETTINGS_PATH)`, validate the new values with the corresponding `Rule.parse()`, and save with `settings.save_settings()`. Use the loaded defaults if the file is missing. If reading fails, preserve the file and resolve the error before saving.
- For `reference` photos, write only the requested keys and preserve the other fields in the existing JSON file. If there is no profile yet, you can create `media/reference-photo.json` and save its path in `options.photo_config`. This path applies to **all** strength levels. For a single level, save a separate profile such as `media/reference-photo-strong.json` and use `--level 3 --config media/reference-photo-strong.json`. Automatic selection for one level requires support for per-level profiles in the application.
- For `reference` video, editing `creator.STRENGTH` changes the selected strength level for both standard video and `creator`. Make that edit if the user requests a shared preset change. Saving a personal range or changing only one mode requires support in the corresponding entry point. The standalone `main.py creator` command currently reads neither `media/settings.json` nor `--config`.
- For other settings, check the rules in `settings.py`, the fields in `photo_uniq.UNIQConfig`, and the arguments to `creator.generate`. The commands `python main.py reference-config photo --strength 3` and `python main.py reference-config video --strength 3` show the built-in JSON defaults. Check active overrides in local files separately. Custom `legacy` templates and `reference` settings belong to different processing engines.

## Save and Verify

- Limit changes to the requested mode, strength level, and fields. Store personal settings and profiles in the Git-ignored `media/` directory. Use `utils.write_json_atomic()` or the applicable settings function to write JSON. Create the parent directory before writing a new profile.
- Reload the settings and check the effective values using the same processing engine the user runs. For `reference` photos, call `media_reference.photo_config()` with the selected strength and profile path. To test processing, use a synthetic input or a file agreed with the user and a separate output directory.
- Report the mode, strength level, previous and new values, save location, and how future runs will apply the change. State explicitly when a profile requires `--config`.
