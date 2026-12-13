# Uniquifier

Batch-process photos and videos on Windows, or assemble short clips from videos and still images.

## What you can do

- Create multiple versions of a photo or video with adjustable crop, rotation, color, and grain.
- Export vertical MP4 videos with JPG covers.
- Combine clips and still images with captions, music, and stickers.

## Get started

1. Install **Python 3.10 or later** and download or clone this repository.
2. Run `start_en.bat` for English or `start_ru.bat` for Russian. The first run needs internet access to download the required packages, FFmpeg, and FFprobe if needed.
3. Put your files in `media/photo/input/` or `media/video/input/`, select **Photos** or **Videos**, and choose a strength level. Find the results in the corresponding `output/` folder.

## Command-line examples

From the project folder in PowerShell, using your own filenames:

```powershell
# Create three versions of one photo.
.\start_en.bat --photos --level 3 --copies 3 --input media/photo/input/sample.jpg

# Process the video input folder at 720p.
.\start_en.bat --videos --quality fast --resolution 720p

# Combine one clip and one photo with a caption.
.\start_en.bat creator --seg media/video/input/clip.mp4 --seg media/photo/input/sample.jpg --text "Summer edit" --text-end 2 --copies 1 --out media/video/output
```

Run `.\start_en.bat --help` for batch options or `.\start_en.bat creator --help` for clip assembly options.

## License

[MIT License](LICENSE)
