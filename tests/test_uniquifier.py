"""Смоук-тесты уникализатора на синтетических фото/видео (без трогания media/)."""

import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
from PIL import Image

import main
import media_reference
import photo_uniq
from config import PHOTO_PRESETS, VIDEO_PRESETS, VideoCompression
from photo_uniquifier import process_photo
from settings import load_settings, save_settings
from utils import (
    SUBPROCESS_FLAGS,
    append_manifest,
    compute_dhash,
    file_md5,
    get_ffmpeg_exe,
    hamming_distance,
    make_output_path,
    probe_media,
    randomize_video_metadata,
)
from video_uniquifier import process_video


def _make_test_image(path: Path, size: tuple[int, int] = (320, 240)) -> None:
    """Градиентная тестовая картинка (богатая по цвету, чтобы dHash был осмысленным)."""
    img = Image.new("RGB", size)
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            px[x, y] = (x * 255 // size[0], y * 255 // size[1], (x + y) % 256)
    img.save(path, format="JPEG", quality=95)


def _mean_volume_db(ffmpeg_exe: str, path: Path) -> float:
    """Средняя громкость первой аудиодорожки через volumedetect."""
    res = subprocess.run(
        [ffmpeg_exe, "-i", str(path), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=SUBPROCESS_FLAGS,
    )
    m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)", res.stderr)
    assert m, f"volumedetect не вернул mean_volume для {path.name}"
    return float(m.group(1))


class PhotoRotationTests(unittest.TestCase):
    def test_rotation_does_not_reflect_portrait_edges(self):
        gradient = np.tile(np.arange(160, dtype=np.uint8), (240, 1))
        for angle in (-3.5, 3.5):
            with self.subTest(angle=angle):
                cfg = photo_uniq.UNIQConfig(rotate_deg=(angle, angle), rotate_chance=1.0)
                rotated = photo_uniq._apply_rotate(gradient, cfg)
                self.assertEqual(rotated.shape, gradient.shape)
                for row in rotated[[0, 120, -1]]:
                    self.assertLess(row[0], row[5])
                    self.assertLess(row[-6], row[-1])


class MediaPipelineTests(unittest.TestCase):
    """Пайплайны фото и видео на синтетических файлах во временном каталоге."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="unikk-tests-")
        base = Path(cls.tmp.name)
        cls.photo_in = base / "photo_in"
        cls.photo_out = base / "photo_out"
        cls.video_in = base / "video_in"
        cls.video_out = base / "video_out"
        cls.bg_dir = base / "bg"
        cls.misc_dir = base / "misc"
        for d in (cls.photo_in, cls.photo_out, cls.video_in, cls.video_out, cls.bg_dir, cls.misc_dir):
            d.mkdir(parents=True)

        _make_test_image(cls.photo_in / "src.jpg")
        _make_test_image(cls.bg_dir / "bg.jpg")
        _make_test_image(cls.photo_in / "other.png")

        try:
            cls.ffmpeg = get_ffmpeg_exe()
        except Exception as exc:
            raise unittest.SkipTest(f"FFmpeg недоступен: {exc}")

        cls.video = cls._make_video(cls.video_in / "src.mp4", with_audio=True)
        cls.bg_video = cls._make_video(cls.bg_dir / "bg.mp4", with_audio=False)
        cls.music = cls._make_music(cls.misc_dir / "track.wav")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def _run_ffmpeg(cls, cmd: list[str], what: str) -> None:
        res = subprocess.run(
            [cls.ffmpeg, "-y", *cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=SUBPROCESS_FLAGS,
        )
        if res.returncode != 0:
            raise unittest.SkipTest(f"ffmpeg не смог собрать {what} (lavfi недоступен?)")

    @classmethod
    def _make_video(cls, dst: Path, with_audio: bool) -> Path:
        cmd = ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1"]
        if with_audio:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=1"]
        cmd += ["-t", "1", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
        if with_audio:
            cmd += ["-c:a", "aac", "-shortest"]
        cmd += [str(dst)]
        cls._run_ffmpeg(cmd, "синтетическое видео")
        return dst

    @classmethod
    def _make_music(cls, dst: Path) -> Path:
        cls._run_ffmpeg(
            ["-f", "lavfi", "-i", "sine=frequency=330:duration=2", "-c:a", "pcm_s16le", str(dst)],
            "синтетический трек",
        )
        return dst

    # --- фото ---

    def test_photo_light_without_bg(self):
        res = process_photo(
            src=self.photo_in / "src.jpg",
            output_dir=self.photo_out,
            preset=PHOTO_PRESETS["1"],
            bg_mode="none",
            bg_files=[],
            copy_idx=1,
            total_copies=1,
        )
        self.assertTrue(res.dst.exists() and res.dst.stat().st_size > 0)
        self.assertIsNotNone(res.dhash_dist)
        self.assertNotEqual(res.src_md5, res.dst_md5)

    def test_photo_on_photo_bg(self):
        res = process_photo(
            src=self.photo_in / "src.jpg",
            output_dir=self.photo_out,
            preset=PHOTO_PRESETS["2"],
            bg_mode="photo_bg",
            bg_files=[self.bg_dir / "bg.jpg"],
            copy_idx=1,
            total_copies=1,
            effects=True,
        )
        self.assertTrue(res.dst.exists() and res.dst.stat().st_size > 0)

    def test_photo_on_video_anim_bg(self):
        res = process_photo(
            src=self.photo_in / "src.jpg",
            output_dir=self.photo_out,
            preset=PHOTO_PRESETS["2"],
            bg_mode="video_anim_bg",
            bg_files=[self.bg_video],
            copy_idx=1,
            total_copies=1,
            ffmpeg_exe=self.ffmpeg,
        )
        self.assertEqual(res.dhash_dist, None)
        self.assertEqual(res.dst.suffix, ".mp4")
        self.assertTrue(res.dst.exists() and res.dst.stat().st_size > 0)

    def test_photo_seed_is_reproducible(self):
        out = self.photo_out
        r1 = process_photo(
            src=self.photo_in / "other.png", output_dir=out,
            preset=PHOTO_PRESETS["1"], bg_mode="none", bg_files=[],
            copy_idx=1, total_copies=1, seed=12345,
        )
        r2 = process_photo(
            src=self.photo_in / "other.png", output_dir=out,
            preset=PHOTO_PRESETS["1"], bg_mode="none", bg_files=[],
            copy_idx=2, total_copies=1, seed=12345,
        )
        self.assertEqual(r1.seed, 12345)
        self.assertEqual(r2.seed, 12345)
        self.assertEqual(file_md5(r1.dst), file_md5(r2.dst))

    def test_jpeg_seed_is_independent_of_clock(self):
        outputs = []
        for timestamp in (1_700_000_000, 1_800_000_000):
            with patch("utils.time.time", return_value=timestamp):
                result = process_photo(
                    self.photo_in / "src.jpg", self.photo_out, PHOTO_PRESETS["1"],
                    "none", [], 1, 1, seed=42,
                )
            outputs.append(result.dst.read_bytes())
        self.assertEqual(*outputs)

    # --- видео ---

    def test_video_keep_audio(self):
        res = process_video(
            src=self.video,
            output_dir=self.video_out,
            preset=VIDEO_PRESETS["1"],
            bg_mode="none",
            bg_files=[],
            copy_idx=1,
            total_copies=1,
            ffmpeg_exe=self.ffmpeg,
        )
        self.assertTrue(res.dst.exists() and res.dst.stat().st_size > 0)
        self.assertNotEqual(res.src_md5, res.dst_md5)

    def test_video_compression_is_independent_of_uniquification_level(self):
        compression = VideoCompression(crf=27, encoder_preset="slow", crf_jitter=2)
        for level, preset in VIDEO_PRESETS.items():
            with self.subTest(level=level), patch("video_uniquifier.encode_mp4", return_value="libx264") as encode:
                with (
                    patch("video_uniquifier.randomize_video_metadata"),
                    patch("video_uniquifier.file_md5"),
                ):
                    process_video(
                        self.video, self.video_out, preset, "none", [], 1, 1, self.ffmpeg,
                        seed=42, compression=compression,
                    )
                self.assertEqual(encode.call_args.args[2], compression.quality_for(42))
                self.assertEqual(encode.call_args.kwargs["software_preset"], "slow")

    def test_video_trim_and_auto_720p_with_music(self):
        source = self.misc_dir / "long.mp4"
        self._run_ffmpeg([
            "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=4",
            "-f", "lavfi", "-i", "sine=f=440:d=4",
            "-c:v", "libx264", "-c:a", "aac", str(source),
        ], "видео для проверки обрезки")
        preset = replace(
            VIDEO_PRESETS["2"], trim_start_sec=(0.5, 0.5),
            trim_end_sec=(1.0, 1.0), speed_delta=(0, 0),
        )
        result = process_video(
            source, self.video_out, preset, "auto", [], 1, 1, self.ffmpeg,
            audio_mode="mix", music_files=[self.music], seed=42,
        )
        info = probe_media(self.ffmpeg, result.dst)
        self.assertEqual((info.width, info.height), (720, 1280))
        self.assertAlmostEqual(info.duration, 2.5, delta=0.15)
        self.assertTrue(info.has_audio)
        self.assertNotAlmostEqual(info.fps, 30.0, places=2)

    def test_photo_can_omit_exif(self):
        preset = replace(PHOTO_PRESETS["3"], write_exif=False)
        result = process_photo(
            self.photo_in / "src.jpg", self.photo_out, preset, "none", [], 1, 1,
            effects=True, seed=42,
        )
        with Image.open(result.dst) as image:
            self.assertEqual(image.size, (320, 240))
            self.assertFalse(image.getexif())

    def test_reference_batch_uses_photo_json_and_writes_exif(self):
        config = self.misc_dir / "reference-photo.json"
        config.write_text(json.dumps({"copies": 1, "out_suffix": "_reference", "noise_type": "poisson"}))
        out = self.misc_dir / "ref_photo"
        with patch("main._record_result", return_value=0) as record, main.console.capture():
            status = main.main(["--photos", "--input", str(self.photo_in / "src.jpg"),
                                "--out", str(out), "--level", "3", "--config", str(config)])
        self.assertEqual(status, 0)
        photo, = out.glob("*_reference.jpg")
        with Image.open(photo) as image:
            self.assertTrue(image.getexif())
        self.assertEqual(record.call_args.args[0]["engine"], "reference")

        stripped = media_reference.photo_config(3, copies=1, out_dir=str(out))
        stripped.exif_fake = False
        result, = photo_uniq.uniquify_photo(self.photo_in / "src.jpg", stripped, log=lambda _: None)
        with Image.open(result) as image:
            self.assertFalse(image.getexif())

    def test_reference_batch_uses_creator_and_writes_cover(self):
        out = self.misc_dir / "ref_video"
        with patch("main._record_result", return_value=0) as record, main.console.capture():
            status = main.main(["--videos", "--input", str(self.video), "--out", str(out), "--copies", "1"])
        self.assertEqual(status, 0)
        result, = out.glob("*_reel.mp4")
        self.assertTrue(Path(f"{result}.jpg").is_file())
        actual = probe_media(self.ffmpeg, result)
        self.assertEqual((actual.width, actual.height), (720, 1280))
        self.assertTrue(actual.has_audio)
        self.assertEqual(record.call_args.args[0]["encoder"], "libx264")

    def test_video_keeps_display_orientation(self):
        rotated = self.misc_dir / "rotated.mp4"
        self._run_ffmpeg(
            ["-display_rotation", "90", "-i", str(self.video), "-c", "copy", str(rotated)],
            "видео с поворотом в метаданных",
        )
        result = process_video(
            rotated, self.video_out, VIDEO_PRESETS["1"], "none", [], 1, 1, self.ffmpeg,
            seed=42, compression=VideoCompression(resolution="source"),
        )
        info = probe_media(self.ffmpeg, result.dst)
        self.assertEqual((info.width, info.height), (240, 320))

    def test_video_smaller_than_sixty_four_pixels(self):
        small = self.misc_dir / "small.mp4"
        self._run_ffmpeg(
            ["-f", "lavfi", "-i", "testsrc2=s=48x48:r=25:d=1", "-c:v", "libx264", str(small)],
            "видео 48x48",
        )
        result = process_video(
            small, self.video_out, VIDEO_PRESETS["1"], "none", [], 1, 1, self.ffmpeg,
            seed=42, compression=VideoCompression(resolution="source"),
        )
        info = probe_media(self.ffmpeg, result.dst)
        self.assertEqual((info.width, info.height), (48, 48))
        self.assertEqual(result.encoder, "libx264")

    def test_video_seed_reproduces_metadata_and_audio_noise(self):
        outputs = []
        for timestamp in (1_700_000_000, 1_800_000_000):
            with patch("utils.time.time", return_value=timestamp):
                result = process_video(
                    self.video, self.video_out, VIDEO_PRESETS["3"], "none", [], 1, 1,
                    self.ffmpeg, effects=True, seed=42,
                )
            outputs.append(result.dst.read_bytes())
        self.assertEqual(*outputs)

    def test_replacement_audio_handles_48_khz_music(self):
        track = self.misc_dir / "track_48k.wav"
        self._run_ffmpeg(
            ["-f", "lavfi", "-i", "sine=f=440:r=48000:d=1", "-c:a", "pcm_s16le", str(track)],
            "трек 48 кГц",
        )
        result = process_video(
            self.video, self.video_out, VIDEO_PRESETS["1"], "none", [], 1, 1,
            self.ffmpeg, audio_mode="replace", music_files=[track], seed=42,
        )
        stats = subprocess.run(
            [self.ffmpeg, "-hide_banner", "-i", str(result.dst), "-vn", "-af", "astats", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=SUBPROCESS_FLAGS, check=True,
        )
        crossing_rate = re.search(r"Zero crossings rate: ([0-9.]+)", stats.stderr)
        self.assertIsNotNone(crossing_rate)
        sample_rate = probe_media(self.ffmpeg, result.dst).sample_rate
        frequency = float(crossing_rate[1]) * sample_rate / 2
        self.assertAlmostEqual(frequency, 440, delta=20)

    def test_video_mute(self):
        res = process_video(
            src=self.video,
            output_dir=self.video_out,
            preset=VIDEO_PRESETS["1"],
            bg_mode="none",
            bg_files=[],
            copy_idx=1,
            total_copies=1,
            ffmpeg_exe=self.ffmpeg,
            audio_mode="mute",
        )
        self.assertTrue(res.dst.exists() and res.dst.stat().st_size > 0)

    def test_video_strong_effects_keep_loudness(self):
        # Регресс на amix normalize: микс родного звука с розовым шумом не должен
        # терять 6 дБ громкости (was: amix делил каждый вход на 2)
        res = process_video(
            src=self.video,
            output_dir=self.video_out,
            preset=VIDEO_PRESETS["3"],
            bg_mode="none",
            bg_files=[],
            copy_idx=1,
            total_copies=1,
            ffmpeg_exe=self.ffmpeg,
            effects=True,
            audio_mode="keep_uniq",
        )
        self.assertTrue(res.dst.exists() and res.dst.stat().st_size > 0)
        out_info = probe_media(self.ffmpeg, res.dst)
        self.assertTrue(out_info.has_audio)
        out_mean = _mean_volume_db(self.ffmpeg, res.dst)
        src_mean = _mean_volume_db(self.ffmpeg, self.video)
        self.assertGreater(out_mean, src_mean - 4.0, f"потеря громкости: {src_mean:.1f} -> {out_mean:.1f} dB")

    def test_video_mix_without_music_falls_back(self):
        # Микс без музыки должен деградировать до keep_uniq, а не падать
        res = process_video(
            src=self.video,
            output_dir=self.video_out,
            preset=VIDEO_PRESETS["1"],
            bg_mode="none",
            bg_files=[],
            copy_idx=1,
            total_copies=1,
            ffmpeg_exe=self.ffmpeg,
            audio_mode="mix",
            music_files=[],
        )
        self.assertTrue(res.dst.exists() and res.dst.stat().st_size > 0)

    def test_video_on_photo_bg(self):
        res = process_video(
            src=self.video,
            output_dir=self.video_out,
            preset=VIDEO_PRESETS["1"],
            bg_mode="photo_bg",
            bg_files=[self.bg_dir / "bg.jpg"],
            copy_idx=1,
            total_copies=1,
            ffmpeg_exe=self.ffmpeg,
        )
        self.assertTrue(res.dst.exists() and res.dst.stat().st_size > 0)

    def test_failed_encode_leaves_no_partial_file(self):
        # Несуществующий исходник -> ffmpeg падает -> битого файла в output быть не должно
        missing_src = self.misc_dir / "no_such_video.mp4"
        with self.assertRaises(Exception):
            process_video(
                src=missing_src,
                output_dir=self.video_out,
                preset=VIDEO_PRESETS["1"],
                bg_mode="none",
                bg_files=[],
                copy_idx=1,
                total_copies=1,
                ffmpeg_exe=self.ffmpeg,
            )
        leftovers = list(self.video_out.glob("no_such_video*"))
        self.assertEqual(leftovers, [])

    # --- метаданные MP4 ---

    def test_metadata_patch_keeps_file_valid(self):
        # Ключевой регресс на mmap-переписывание: после бинарного патча файл должен
        # остаться валидным контейнером
        copy = self.misc_dir / "patched.mp4"
        shutil.copyfile(self.bg_video, copy)
        randomize_video_metadata(copy, random.Random(42), timestamp=1_700_000_000)
        self.assertTrue(copy.exists() and copy.stat().st_size > 0)
        info = probe_media(self.ffmpeg, copy)
        self.assertGreater(info.duration, 0.0)
        self.assertGreater(info.width, 0)

    def test_metadata_patch_matches_original_size(self):
        copy = self.misc_dir / "same_size.mp4"
        shutil.copyfile(self.bg_video, copy)
        size_before = copy.stat().st_size
        randomize_video_metadata(copy, random.Random(1))
        self.assertEqual(copy.stat().st_size, size_before)

    # --- утилиты ---

    def test_probe_media_parses_synthetic_video(self):
        info = probe_media(self.ffmpeg, self.video)
        self.assertAlmostEqual(info.duration, 1.0, delta=0.5)
        self.assertEqual((info.width, info.height), (320, 240))
        self.assertTrue(info.has_audio)

    def test_probe_rejects_missing_and_non_video_inputs(self):
        with self.assertRaises(FileNotFoundError):
            probe_media(self.ffmpeg, self.misc_dir / "missing.mp4")
        with self.assertRaisesRegex(RuntimeError, "видеопотока"):
            probe_media(self.ffmpeg, self.music)

    def test_ffprobe_reads_structured_stream_metadata(self):
        metadata = {
            "streams": [
                {"codec_type": "video", "width": 320, "height": 240, "avg_frame_rate": "30000/1001",
                 "side_data_list": [{"rotation": -90}]},
                {"codec_type": "audio", "sample_rate": "48000"},
            ],
            "format": {"duration": "1.25"},
        }
        with (
            patch("utils.shutil.which", return_value="ffprobe"),
            patch("utils.subprocess.run", return_value=subprocess.CompletedProcess(
                ["ffprobe"], 0, stdout=json.dumps(metadata), stderr="",
            )) as run,
        ):
            info = probe_media(str(self.misc_dir / "ffmpeg"), self.video)
        self.assertIn("-show_streams", run.call_args.args[0])
        self.assertEqual((info.width, info.height), (240, 320))
        self.assertEqual(info.duration, 1.25)
        self.assertAlmostEqual(info.fps, 30000 / 1001)
        self.assertTrue(info.has_audio)
        self.assertEqual(info.sample_rate, 48000)

    def test_dhash_and_hamming(self):
        img = Image.open(self.photo_in / "src.jpg")
        h1 = compute_dhash(img)
        self.assertEqual(hamming_distance(h1, h1), 0)
        other = Image.open(self.bg_dir / "bg.jpg")
        self.assertGreaterEqual(hamming_distance(h1, compute_dhash(other)), 0)

    def test_make_output_path_avoids_overwrite(self):
        out = self.misc_dir
        p1 = make_output_path(out, Path("a.jpg"), 1, 1)
        p1.touch()
        p2 = make_output_path(out, Path("a.jpg"), 1, 1)
        self.assertNotEqual(p1, p2)

    def test_manifest_append(self):
        manifest = self.misc_dir / "manifest.json"
        append_manifest({"n": 1}, path=manifest)
        append_manifest({"n": 2}, path=manifest)
        data = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual([e["n"] for e in data], [1, 2])

    def test_manifest_preserves_damaged_json(self):
        manifest = self.misc_dir / "damaged_manifest.json"
        original = b'[{"n": 1},'
        manifest.write_bytes(original)
        with self.assertRaisesRegex(RuntimeError, "прочитать манифест"):
            append_manifest({"n": 2}, path=manifest)
        self.assertEqual(manifest.read_bytes(), original)

    def test_manifest_preserves_original_if_replace_fails(self):
        manifest = self.misc_dir / "locked_manifest.json"
        append_manifest({"n": 1}, path=manifest)
        with patch("utils.os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                append_manifest({"n": 2}, path=manifest)
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8")), [{"n": 1}])
        self.assertEqual(list(manifest.parent.glob(".locked_manifest.json.*.tmp")), [])

    def test_concurrent_manifest_appends_preserve_all_entries(self):
        manifest = self.misc_dir / "concurrent_manifest.json"
        with ThreadPoolExecutor(max_workers=4) as workers:
            writes = [workers.submit(append_manifest, {"n": i}, manifest) for i in range(8)]
            for write in writes:
                write.result()
        entries = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(sorted(entry["n"] for entry in entries), list(range(8)))


class BatchCliTests(unittest.TestCase):
    def test_legacy_mode_compression_moves_to_shared_options(self):
        data = {
            "preset_revision": 2,
            "options": {"crf_jitter": 0},
            "templates": {
                "1": {"video": {"crf": 19}},
                "2": {"video": {"crf": 26, "encoder_preset": "slow", "crf_jitter": 2}},
                "3": {"video": {"crf": 27}},
            },
        }
        with tempfile.TemporaryDirectory(prefix="unikk-compression-") as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            settings = load_settings(path)
            self.assertEqual((settings.options.crf, settings.options.encoder_preset, settings.options.crf_jitter),
                             (26, "slow", 0))
            save_settings(path, settings)
            saved = json.loads(path.read_text(encoding="utf-8"))
            for template in saved["templates"].values():
                self.assertNotIn("crf", template["video"])
                self.assertNotIn("encoder_preset", template["video"])
                self.assertNotIn("crf_jitter", template["video"])
            self.assertEqual(load_settings(path), settings)

    def test_legacy_settings_update_builtin_defaults_and_keep_user_values(self):
        old_settings = {
            "options": {"effects": False},
            "templates": {
                "1": {"photo": {"crop_pct": [0.005, 0.015]}},
                "3": {
                    "photo": {"crop_pct": [0.05, 0.10], "rotate_abs": [7.0, 8.0]},
                    "video": {"crop_pct": [0.06, 0.11], "speed_delta": [0.07, 0.13]},
                },
                "custom": {"photo": {"label": "Custom", "crop_pct": [0.05, 0.10]}},
            },
        }
        with tempfile.TemporaryDirectory(prefix="unikk-presets-") as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(old_settings), encoding="utf-8")
            settings = load_settings(path)
            self.assertFalse(settings.options.effects)
            self.assertEqual(settings.templates["1"].photo, PHOTO_PRESETS["1"])
            self.assertEqual(settings.templates["3"].photo.crop_pct, PHOTO_PRESETS["3"].crop_pct)
            self.assertEqual(settings.templates["3"].photo.rotate_abs, (7.0, 8.0))
            self.assertEqual(settings.templates["3"].video, VIDEO_PRESETS["3"])
            self.assertEqual(settings.templates["custom"].photo.crop_pct, (0.05, 0.10))

            save_settings(path, settings)
            saved = json.loads(path.read_text(encoding="utf-8"))
            saved["templates"]["3"]["photo"]["crop_pct"] = [0.05, 0.10]
            path.write_text(json.dumps(saved), encoding="utf-8")
            self.assertEqual(load_settings(path).templates["3"].photo.crop_pct, (0.05, 0.10))

    def test_batch_exit_status_and_successful_outputs(self):
        for good, bad, manifest_ok, status in (
            (True, False, True, 0),
            (False, True, True, 1),
            (True, True, True, 1),
            (True, False, False, 1),
        ):
            with self.subTest(good=good, bad=bad, manifest_ok=manifest_ok):
                with tempfile.TemporaryDirectory(prefix="unikk-cli-") as folder:
                    root = Path(folder)
                    dirs = {key: root / key for key in main.DIRS}
                    dirs["photo_input"].mkdir()
                    manifest = root / "manifest.json"
                    if good:
                        _make_test_image(dirs["photo_input"] / "good.jpg")
                    if bad:
                        (dirs["photo_input"] / "bad.jpg").write_bytes(b"invalid")
                    if not manifest_ok:
                        manifest.write_bytes(b"[")

                    with (
                        patch.dict(main.DIRS, dirs),
                        patch("main.SETTINGS_PATH", root / "settings.json"),
                        patch("main.get_ffmpeg_exe", return_value="ffmpeg"),
                        patch("main.append_manifest", side_effect=lambda record: append_manifest(record, manifest)),
                        main.console.capture() as console,
                    ):
                        self.assertEqual(main.main(["--photos", "--engine", "legacy", "--copies", "1",
                                                    "--level", "1", "--seed", "42"]), status)
                    self.assertIn(f"Ошибок: {int(bad or not manifest_ok)}.", console.get())
                    self.assertEqual(len(list(dirs["photo_output"].iterdir())), int(good))
                    if good and manifest_ok:
                        expected_seed = 1043 if bad else 43
                        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))[0]["seed"], expected_seed)

    def test_settings_menu_saves_template_and_lists_it_for_both_targets(self):
        commands = [
            "1", "", "0",
            "3", "1", "4", "", "0", "0",
            "3", "1", "4", "2", "5", "2", "7", "2", "42", "8", "25", "0",
            "2", "2", "Свой шаблон",
            "1", "1", "0.08..0.02", "0.02..0.04", "0",
            "2", "15", "0.8", "0",
            "4", "0",
            "1", "4", "2", "4", "0",
        ]
        with tempfile.TemporaryDirectory(prefix="unikk-menu-") as folder:
            root = Path(folder)
            path = root / "settings.json"
            dirs = {key: root / key for key in main.DIRS}
            with (
                patch.dict(main.DIRS, dirs),
                patch("main.SETTINGS_PATH", path),
                patch("builtins.input", side_effect=commands),
                patch("main.run_selected", return_value=0) as run,
                main.console.capture() as console,
            ):
                self.assertEqual(main.main([]), 0)
            self.assertEqual(console.get().count("4 — Свой шаблон"), 2)
            self.assertNotIn("(по умолчанию)", console.get())
            for option in (
                "1 — Фото", "2 — Видео", "3 — Настройки", "0 — Выход", "0 — Назад",
                "1 — Общие настройки", "2 — Создать шаблон", "3 — Изменить шаблон",
                "4 — Сохранить шаблон",
            ):
                self.assertIn(option, console.get())
            self.assertIn("Введите от..до", console.get())

            saved = load_settings(path)
            key = saved.numbered_templates()["4"]
            template = saved.templates[key]
            self.assertEqual(template.photo.crop_pct, (0.02, 0.04))
            self.assertEqual(saved.options.crf, 25)
            self.assertEqual(template.video.fade_sec, 0.8)
            self.assertEqual(saved.options.copies, 2)
            self.assertTrue(saved.options.mirror)
            self.assertEqual(saved.options.seed, 42)
            self.assertEqual([call.args for call in run.call_args_list], [
                ("фото", key, template, saved.options),
                ("видео", key, template, saved.options),
            ])
            with (
                patch.dict(main.DIRS, dirs),
                patch("main.SETTINGS_PATH", path),
                patch("main.run_selected", return_value=0) as run,
                main.console.capture(),
            ):
                self.assertEqual(main.main(["--photos", "--level", "4", "--copies", "1",
                                            "--no-mirror", "--seed", "7", "--crf", "28"]), 0)
            target, selected, profile, options = run.call_args.args
            self.assertEqual((target, selected, profile), ("фото", key, template))
            self.assertEqual(options.copies, 1)
            self.assertFalse(options.mirror)
            self.assertEqual(options.seed, 7)
            self.assertEqual(options.crf, 28)
            self.assertEqual(load_settings(path), saved)

    def test_all_mode_is_removed(self):
        with patch("sys.stderr"), self.assertRaises(SystemExit) as error:
            main.build_parser().parse_args(["--all"])
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
