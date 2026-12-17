#!/usr/bin/env python3
"""Generate lightweight static photo galleries from a directory tree.

Recursively discovers directories containing images (ignoring generated
thumbs/, large/, vendor/, and hidden directories) and for each album creates:
  - an album HTML page with PhotoSwipe markup
  - web-optimized thumbnails (thumbs/*.jpg)
  - web-optimized larger images (large/*.jpg)
By default generated media is written under ./media/photos (not tracked in
git) and referenced by the site under /media/photos, which is served from a
Docker volume. Also writes a shared gallery.css, vendors PhotoSwipe assets
locally, and generates an album index when scanning a collection of albums.

Uses only the Python standard library and a locally installed image tool
(macOS sips, ImageMagick magick/convert, or ffmpeg).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_SRC = REPO_ROOT / "src"
DEFAULT_HTML_DIR = SITE_SRC / "photos"
DEFAULT_MEDIA_DIR = REPO_ROOT / "media" / "photos"
DEFAULT_IMAGE_BASE_URL = "/media/photos"
STYLE_CSS = SITE_SRC / "style.css"
VENDOR_SRC = REPO_ROOT / "scripts" / "vendor" / "photoswipe"
VENDOR_FILES = (
    "photoswipe.css",
    "photoswipe.esm.min.js",
    "photoswipe-lightbox.esm.min.js",
    "LICENSE",
)

IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".heic",
    ".heif",
    ".tif",
    ".tiff",
    ".gif",
    ".bmp",
}
SKIP_DIRS = {"thumbs", "large", "vendor"}
NATURAL_SPLIT = re.compile(r"(\d+)")


def natural_key(name: str) -> list:
    key = []
    for part in NATURAL_SPLIT.split(name):
        if part.isdigit():
            key.append((0, int(part)))
        elif part:
            key.append((1, part.lower()))
    return key


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "gallery"


def output_stem(value: str) -> str:
    stem = re.sub(r"[^a-z0-9._-]+", "-", value.strip().lower()).strip(".-_")
    return stem or "photo"


def humanize(value: str) -> str:
    return re.sub(r"[-_]+", " ", value).strip() or value


def rel_href(target: Path, start_dir: Path) -> str:
    return Path(os.path.relpath(target, start_dir)).as_posix()


def module_specifier(path: str) -> str:
    """Ensure a relative browser module specifier is valid (not a bare name)."""
    if (
        path.startswith("./")
        or path.startswith("../")
        or path.startswith("/")
        or "://" in path
    ):
        return path
    return "./" + path


def choose_tool(requested: str) -> str:
    if requested != "auto":
        if not shutil.which(requested):
            raise SystemExit(f"error: image tool '{requested}' not found in PATH")
        return requested

    if sys.platform == "darwin" and shutil.which("sips"):
        return "sips"
    for candidate in ("magick", "convert", "ffmpeg", "sips"):
        if shutil.which(candidate):
            return candidate
    raise SystemExit(
        "error: no supported image tool found; install ImageMagick (magick/convert), "
        "ffmpeg, or use macOS sips"
    )


def run(cmd: list[str]) -> str:
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or exc.stdout or "").strip()
        raise SystemExit(f"error: command failed: {' '.join(cmd)}\n{message}") from exc
    return result.stdout


def image_size(tool: str, path: Path) -> tuple[int, int]:
    if tool == "sips":
        out = run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)])
        width = re.search(r"pixelWidth:\s*(\d+)", out)
        height = re.search(r"pixelHeight:\s*(\d+)", out)
        if not width or not height:
            raise SystemExit(f"error: could not read dimensions of {path}")
        return int(width.group(1)), int(height.group(1))

    if tool in ("magick", "convert"):
        identify = shutil.which("identify")
        if tool == "magick":
            cmd = ["magick", "identify", "-format", "%w %h", str(path)]
        elif identify:
            cmd = [identify, "-format", "%w %h", str(path)]
        else:
            cmd = ["magick", "identify", "-format", "%w %h", str(path)]
        out = run(cmd).strip().split()
        return int(out[0]), int(out[1])

    if tool == "ffmpeg":
        out = run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=s=x:p=0",
                str(path),
            ]
        ).strip()
        w, h = re.match(r"(\d+)x(\d+)", out).groups()
        return int(w), int(h)

    raise SystemExit(f"error: unsupported tool {tool}")


def resize_image(tool: str, src: Path, dst: Path, max_edge: int, quality: int) -> tuple[int, int]:
    dst.parent.mkdir(parents=True, exist_ok=True)

    if tool == "sips":
        # sips can upscale when -Z is larger than the source, so cap it.
        src_w, src_h = image_size(tool, src)
        target = min(max_edge, max(src_w, src_h))
        run(
            [
                "sips",
                "-Z",
                str(target),
                "-s",
                "format",
                "jpeg",
                "-s",
                "formatOptions",
                str(quality),
                str(src),
                "--out",
                str(dst),
            ]
        )
    elif tool in ("magick", "convert"):
        run(
            [
                tool,
                str(src),
                "-auto-orient",
                "-background",
                "white",
                "-alpha",
                "remove",
                "-alpha",
                "off",
                "-thumbnail",
                f"{max_edge}x{max_edge}>",
                "-strip",
                "-quality",
                str(quality),
                "-interlace",
                "Plane",
                str(dst),
            ]
        )
    elif tool == "ffmpeg":
        qscale = max(2, min(31, round(31 - (quality / 100) * 29)))
        vf = (
            f"scale='min({max_edge},iw)':'min({max_edge},ih)':"
            "force_original_aspect_ratio=decrease,format=yuvj420p"
        )
        run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(src),
                "-map_metadata",
                "-1",
                "-vf",
                vf,
                "-frames:v",
                "1",
                "-q:v",
                str(qscale),
                str(dst),
            ]
        )
    else:
        raise SystemExit(f"error: unsupported tool {tool}")

    if not dst.is_file():
        raise SystemExit(f"error: {tool} did not produce {dst}")
    return image_size(tool, dst)


def source_images(directory: Path) -> list[Path]:
    images = [
        p
        for p in directory.iterdir()
        if p.is_file()
        and not p.name.startswith(".")
        and p.suffix.lower() in IMAGE_EXTENSIONS
    ]
    images.sort(key=lambda p: natural_key(p.name))
    return images


def discover_albums(source_root: Path) -> list[tuple[Path, list[Path]]]:
    if not source_root.is_dir():
        raise SystemExit(f"error: source directory not found: {source_root}")

    albums: list[tuple[Path, list[Path]]] = []
    for current, dirs, _files in os.walk(source_root):
        dirs[:] = sorted(
            (d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS),
            key=natural_key,
        )
        current_path = Path(current)
        images = source_images(current_path)
        if images:
            albums.append((current_path, images))

    def album_sort_key(item: tuple[Path, list[Path]]) -> tuple:
        rel = item[0].relative_to(source_root)
        return tuple(tuple(natural_key(part)) for part in rel.parts)

    albums.sort(key=album_sort_key)
    if not albums:
        raise SystemExit(f"error: no supported image files found under {source_root}")
    return albums


def load_album_metadata(source_dir: Path, fallback_paths: tuple[Path, ...] = ()) -> dict:
    metadata_path = source_dir / "album.json"
    if not metadata_path.is_file():
        metadata_path = next((p for p in fallback_paths if p.is_file()), None)
    if metadata_path is None:
        return {}
    try:
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: could not read {metadata_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"error: {metadata_path} must contain a JSON object")
    return data


def description_paragraphs(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [" ".join(str(item).split()) for item in value if str(item).strip()]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        return [" ".join(part.split()) for part in re.split(r"\n\s*\n", text) if part.strip()]
    raise SystemExit("error: description must be a string or a list of strings")


def replace_dir(tmp_dir: Path, dest_dir: Path) -> None:
    if dest_dir.exists():
        if dest_dir.is_dir() and not dest_dir.is_symlink():
            shutil.rmtree(dest_dir)
        else:
            dest_dir.unlink()
    os.replace(tmp_dir, dest_dir)


GALLERY_CSS = """\
/* Generated by scripts/build-gallery.py. Minimal gallery styles. */
.gallery-page {
  max-width: 1200px;
  margin: 0 auto;
  padding: 0 12px 24px;
}

.gallery-page h1 {
  font-size: 1.4rem;
}

.gallery-intro {
  max-width: 65ch;
  line-height: 1.5;
}

.gallery-hint {
  font-size: 0.9rem;
}

.gallery-grid {
  columns: 220px;
  column-gap: 12px;
}

.gallery-grid .responsive {
  float: none;
  width: auto;
  padding: 0;
  margin: 0 0 12px;
  break-inside: avoid;
}

.gallery-grid .clearfix {
  display: none;
}

.gallery {
  break-inside: avoid;
}

.gallery a {
  display: block;
}

.gallery img {
  display: block;
  width: 100%;
  height: auto;
}

.gallery .desc {
  font-size: 0.85rem;
}

.gallery a:focus-visible {
  outline: 2px solid #000;
  outline-offset: 2px;
}

.album-list {
  line-height: 1.8;
}
"""


def ensure_shared_assets(html_dir: Path) -> None:
    if not VENDOR_SRC.is_dir():
        raise SystemExit(f"error: PhotoSwipe vendor directory not found: {VENDOR_SRC}")
    vendor_dest = html_dir / "vendor" / "photoswipe"
    vendor_dest.mkdir(parents=True, exist_ok=True)
    for filename in VENDOR_FILES:
        src = VENDOR_SRC / filename
        if not src.is_file():
            raise SystemExit(f"error: missing vendored asset: {src}")
        dst = vendor_dest / filename
        if not dst.is_file() or src.read_bytes() != dst.read_bytes():
            shutil.copy2(src, dst)
    (html_dir / "gallery.css").write_text(GALLERY_CSS, encoding="utf-8")


def generate_images(
    *,
    source_dir: Path,
    images: list[Path],
    images_out: Path,
    tool: str,
    args: argparse.Namespace,
    title: str,
    captions: dict,
) -> list[dict]:
    images_out.mkdir(parents=True, exist_ok=True)
    tmp_root = Path(tempfile.mkdtemp(prefix=".gallery-", dir=images_out))
    tmp_thumbs = tmp_root / "thumbs"
    tmp_large = tmp_root / "large"
    tmp_thumbs.mkdir()
    tmp_large.mkdir()

    photos: list[dict] = []
    used_names: set[str] = set()
    try:
        total = len(images)
        for index, src in enumerate(images, start=1):
            stem = output_stem(src.stem)
            name = f"{stem}.jpg"
            suffix = 2
            while name.lower() in used_names:
                name = f"{stem}-{suffix}.jpg"
                suffix += 1
            used_names.add(name.lower())

            print(f"[{index}/{total}] processing {src.name} -> {name}", flush=True)
            thumb_w, thumb_h = resize_image(
                tool, src, tmp_thumbs / name, args.thumb_size, args.thumb_quality
            )
            large_w, large_h = resize_image(
                tool, src, tmp_large / name, args.large_size, args.large_quality
            )

            caption = captions.get(src.name) or captions.get(name)
            if caption is not None:
                caption = str(caption)
            alt = caption or f"{title} - {src.stem}"
            photos.append(
                {
                    "name": name,
                    "thumb_width": thumb_w,
                    "thumb_height": thumb_h,
                    "large_width": large_w,
                    "large_height": large_h,
                    "alt": alt,
                    "caption": caption,
                }
            )

        replace_dir(tmp_thumbs, images_out / "thumbs")
        replace_dir(tmp_large, images_out / "large")
    except BaseException:
        shutil.rmtree(tmp_root, ignore_errors=True)
        raise
    shutil.rmtree(tmp_root, ignore_errors=True)
    return photos


def build_html(
    *,
    title: str,
    paragraphs: list[str],
    photos: list[dict],
    album_base_url: str,
    style_href: str,
    gallery_css_href: str,
    pswp_css_href: str,
    pswp_lightbox_href: str,
    pswp_core_href: str,
    nav_hrefs: dict[str, str],
) -> str:
    esc = html.escape
    base = album_base_url.rstrip("/") + "/" if album_base_url else ""

    desc_html = ""
    if paragraphs:
        body = "\n".join(f"      <p>{esc(p)}</p>" for p in paragraphs)
        desc_html = f'    <div class="gallery-intro">\n{body}\n    </div>\n'

    items = []
    for photo in photos:
        name = quote(photo["name"])
        thumb_url = f"{base}thumbs/{name}"
        large_url = f"{base}large/{name}"
        alt = esc(photo["alt"])
        caption = photo.get("caption")
        caption_html = f'\n          <div class="desc">{esc(caption)}</div>' if caption else ""
        items.append(
            f"""      <div class="responsive">
        <div class="gallery">
          <a target="_blank" rel="noopener" href="{esc(large_url)}" data-pswp-width="{photo["large_width"]}" data-pswp-height="{photo["large_height"]}">
            <img src="{esc(thumb_url)}" width="{photo["thumb_width"]}" height="{photo["thumb_height"]}" loading="lazy" alt="{alt}">
          </a>{caption_html}
        </div>
      </div>"""
        )

    gallery_items = "\n".join(items)
    lightbox_path = json.dumps(pswp_lightbox_href)
    core_path = json.dumps(pswp_core_href)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>adam gray - photos - {esc(title)}</title>
  <link rel="stylesheet" href="{esc(style_href)}">
  <link rel="stylesheet" href="{esc(gallery_css_href)}">
  <link rel="stylesheet" href="{esc(pswp_css_href)}">
</head>
<body>
  <ul class="breadcrumb">
    <li><a href="{esc(nav_hrefs["home"])}">home</a></li>
    <li><a href="{esc(nav_hrefs["about"])}">about</a></li>
    <li><a href="{esc(nav_hrefs["resume"])}">résumé</a></li>
    <li><a href="{esc(nav_hrefs["photos"])}">photos</a></li>
  </ul>
  <main class="gallery-page">
    <h1>{esc(title)}</h1>
{desc_html}    <p class="gallery-hint"><em>click a photo to view it full screen.</em></p>
    <div class="gallery-grid" id="gallery">
{gallery_items}
      <div class="clearfix"></div>
    </div>
  </main>
  <script type="module">
    import PhotoSwipeLightbox from {lightbox_path};
    const lightbox = new PhotoSwipeLightbox({{
      gallery: "#gallery",
      children: "a",
      pswpModule: () => import({core_path})
    }});
    lightbox.init();
  </script>
</body>
</html>
"""


def build_index_html(
    *,
    albums: list[dict],
    html_dir: Path,
    style_href: str,
    gallery_css_href: str,
    nav_hrefs: dict[str, str],
) -> str:
    esc = html.escape
    items = []
    for album in albums:
        href = rel_href(album["html_path"], html_dir)
        items.append(f'      <li><a href="{esc(href)}">{esc(album["title"])}</a></li>')
    album_items = "\n".join(items)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>adam gray - photos</title>
  <link rel="stylesheet" href="{esc(style_href)}">
  <link rel="stylesheet" href="{esc(gallery_css_href)}">
</head>
<body>
  <ul class="breadcrumb">
    <li><a href="{esc(nav_hrefs["home"])}">home</a></li>
    <li><a href="{esc(nav_hrefs["about"])}">about</a></li>
    <li><a href="{esc(nav_hrefs["resume"])}">résumé</a></li>
    <li><a href="{esc(nav_hrefs["photos"])}">photos</a></li>
  </ul>
  <main class="gallery-page">
    <h1>photos</h1>
    <ul class="album-list">
{album_items}
    </ul>
  </main>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "source_dir",
        type=Path,
        help="directory containing source photos, or a tree of album directories",
    )
    parser.add_argument(
        "--slug",
        help="gallery slug for a single root album (default: derived from source directory name)",
    )
    parser.add_argument("--title", help="gallery title for a single album (default: album.json title or name)")
    parser.add_argument("--description", help="intro text for a single album; blank lines separate paragraphs")
    parser.add_argument(
        "--description-file",
        type=Path,
        help="file with intro text for a single album; blank lines separate paragraphs",
    )
    parser.add_argument(
        "--html-dir",
        type=Path,
        default=DEFAULT_HTML_DIR,
        help=f"site photos directory for generated HTML, CSS, index, and vendor assets (default: {DEFAULT_HTML_DIR})",
    )
    parser.add_argument(
        "--media-dir",
        type=Path,
        default=DEFAULT_MEDIA_DIR,
        help=f"root directory for generated thumbs/ and large/ (default: {DEFAULT_MEDIA_DIR})",
    )
    parser.add_argument(
        "--images-dir",
        type=Path,
        help="override exact output directory for thumbs/ and large/ (only valid with a single album)",
    )
    parser.add_argument(
        "--image-base-url",
        help=f"base URL where the photos tree is hosted (default: {DEFAULT_IMAGE_BASE_URL})",
    )
    parser.add_argument("--thumb-size", type=int, default=480, help="max thumbnail edge in px (default: 480)")
    parser.add_argument("--large-size", type=int, default=1600, help="max large image edge in px (default: 1600)")
    parser.add_argument("--thumb-quality", type=int, default=75, help="JPEG quality 1-100 for thumbnails (default: 75)")
    parser.add_argument("--large-quality", type=int, default=82, help="JPEG quality 1-100 for large images (default: 82)")
    parser.add_argument(
        "--tool",
        default="auto",
        choices=["auto", "sips", "magick", "convert", "ffmpeg"],
        help="image tool to use (default: auto)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    source_root = args.source_dir.resolve()
    html_dir = args.html_dir.resolve()
    media_root = args.media_dir.resolve()

    for label, value in (("--thumb-size", args.thumb_size), ("--large-size", args.large_size)):
        if value < 1:
            raise SystemExit(f"error: {label} must be positive")
    for label, value in (("--thumb-quality", args.thumb_quality), ("--large-quality", args.large_quality)):
        if not 1 <= value <= 100:
            raise SystemExit(f"error: {label} must be between 1 and 100")

    albums = discover_albums(source_root)
    single_album = len(albums) == 1

    if not single_album:
        for flag, value in (
            ("--slug", args.slug),
            ("--title", args.title),
            ("--description", args.description),
            ("--description-file", args.description_file),
            ("--images-dir", args.images_dir),
        ):
            if value is not None:
                raise SystemExit(f"error: {flag} can only be used when a single album is generated")

    if args.description is not None and args.description_file is not None:
        raise SystemExit("error: use only one of --description and --description-file")

    if args.slug is not None and albums[0][0] != source_root:
        raise SystemExit(
            "error: --slug can only be used when the source directory itself contains the album images"
        )

    tool = choose_tool(args.tool)
    ensure_shared_assets(html_dir)
    generated_albums: list[dict] = []

    for album_number, (album_dir, images) in enumerate(albums, start=1):
        rel_dir = album_dir.relative_to(source_root)

        if rel_dir == Path("."):
            slug = slugify(args.slug or album_dir.name)
            page_path = html_dir / f"{slug}.html"
            default_images_out = media_root / slug
            metadata_fallback = html_dir / slug / "album.json"
            default_title = humanize(slug)
            remote_subpath = slug
        else:
            page_path = html_dir / rel_dir.parent / f"{rel_dir.name}.html"
            default_images_out = media_root / rel_dir
            metadata_fallback = html_dir / rel_dir / "album.json"
            default_title = humanize(rel_dir.name)
            remote_subpath = rel_dir.as_posix()

        images_out = args.images_dir.resolve() if args.images_dir else default_images_out
        metadata = load_album_metadata(album_dir, (metadata_fallback,))
        captions = metadata.get("captions", {})
        if not isinstance(captions, dict):
            raise SystemExit("error: album.json 'captions' must be an object mapping filenames to captions")

        title = (
            (args.title if single_album and args.title else None)
            or metadata.get("title")
            or default_title
        )

        if args.description_file is not None:
            try:
                description_text = args.description_file.read_text(encoding="utf-8")
            except OSError as exc:
                raise SystemExit(f"error: could not read {args.description_file}: {exc}") from exc
        elif single_album and args.description is not None:
            description_text = args.description
        else:
            description_text = metadata.get("description")
        paragraphs = description_paragraphs(description_text)

        album_label = "." if rel_dir == Path(".") else rel_dir.as_posix()
        print(f"=== album {album_number}/{len(albums)}: {album_label} ===", flush=True)
        photos = generate_images(
            source_dir=album_dir,
            images=images,
            images_out=images_out,
            tool=tool,
            args=args,
            title=title,
            captions=captions,
        )

        page_parent = page_path.parent
        style_href = rel_href(STYLE_CSS, page_parent)
        gallery_css_href = rel_href(html_dir / "gallery.css", page_parent)
        vendor_rel = rel_href(html_dir / "vendor" / "photoswipe", page_parent).rstrip("/")
        vendor_prefix = f"{vendor_rel}/" if vendor_rel != "." else ""
        pswp_css_href = vendor_prefix + "photoswipe.css"
        pswp_lightbox_href = module_specifier(vendor_prefix + "photoswipe-lightbox.esm.min.js")
        pswp_core_href = module_specifier(vendor_prefix + "photoswipe.esm.min.js")

        base = (args.image_base_url or DEFAULT_IMAGE_BASE_URL).rstrip("/")
        album_base_url = f"{base}/{quote(remote_subpath, safe='/')}"

        nav_hrefs = {
            "home": rel_href(SITE_SRC / "index.html", page_parent),
            "about": rel_href(SITE_SRC / "about.html", page_parent),
            "resume": rel_href(SITE_SRC / "resume.html", page_parent),
            "photos": rel_href(html_dir / "index.html", page_parent),
        }

        page = build_html(
            title=title,
            paragraphs=paragraphs,
            photos=photos,
            album_base_url=album_base_url,
            style_href=style_href,
            gallery_css_href=gallery_css_href,
            pswp_css_href=pswp_css_href,
            pswp_lightbox_href=pswp_lightbox_href,
            pswp_core_href=pswp_core_href,
            nav_hrefs=nav_hrefs,
        )
        page_path.parent.mkdir(parents=True, exist_ok=True)
        page_path.write_text(page, encoding="utf-8")
        print(
            f"generated {page_path} "
            f"({len(photos)} photos, {images_out / 'thumbs'}, {images_out / 'large'})"
        )
        generated_albums.append({"html_path": page_path, "title": title, "rel_dir": rel_dir})

    is_collection = any(album["rel_dir"] != Path(".") for album in generated_albums)
    if is_collection:
        index_path = html_dir / "index.html"
        index_nav = {
            "home": rel_href(SITE_SRC / "index.html", html_dir),
            "about": rel_href(SITE_SRC / "about.html", html_dir),
            "resume": rel_href(SITE_SRC / "resume.html", html_dir),
            "photos": "index.html",
        }
        index_html = build_index_html(
            albums=generated_albums,
            html_dir=html_dir,
            style_href=rel_href(STYLE_CSS, html_dir),
            gallery_css_href="gallery.css",
            nav_hrefs=index_nav,
        )
        index_path.write_text(index_html, encoding="utf-8")
        print(f"generated {index_path}")

    print(f"generated {len(generated_albums)} album(s); shared assets in {html_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
