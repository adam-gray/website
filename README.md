This is my personal website, built with html & nginx, deployed on my vps with docker and traefik.

## Photo galleries

`scripts/build-gallery.py` generates photo galleries from a directory tree. It recursively discovers album directories (any directory containing images, ignoring generated `thumbs/`, `large/`, `vendor/`, and hidden directories), then creates:

- a gallery HTML page per album, with PhotoSwipe markup for responsive full-screen viewing
- web-optimized thumbnails (`thumbs/*.jpg`) and larger images (`large/*.jpg`)
- a shared minimal `gallery.css`
- vendored PhotoSwipe v5.4.4 assets under `src/photos/vendor/photoswipe/` (copied from `scripts/vendor/photoswipe/`, no CDN or third-party network dependency)
- an `index.html` album list when scanning a collection of albums

Generated photo media is written to `./media/photos/` by default and is ignored by git. The site references it at `/media/photos/...`, which nginx serves from the bind-mounted `./media` directory at `/usr/share/nginx/html/media`.

Put original/source photos in `media/photos/<album>/` (keeping originals out of git), then run:

```sh
./scripts/build-gallery.py media/photos
```

For example, `media/photos/my-album/` produces `src/photos/my-album.html` and writes thumbnails/large images to `media/photos/my-album/{thumbs,large}/`. Nested album directories mirror their relative paths (e.g. `trips/2024` becomes `src/photos/trips/2024.html` and `media/photos/trips/2024/`).

To copy generated media from your laptop to the VPS website checkout:

```sh
./scripts/deploy-media.sh user@vps:/path/to/website
```

The script uses `rsync` over SSH (falling back to `scp` if rsync is unavailable) to sync `./media/` into the VPS repo's `media/` directory. Since `docker-compose.yml` bind-mounts `./media` into nginx, the copied files are served immediately without restarting Docker. Git operations and container rebuilds do not touch the gitignored `media/` directory.

It uses only the Python standard library plus a local image tool (`sips` on macOS, or ImageMagick/`ffmpeg` on Linux/macOS).

A single album directory can still be generated directly, with optional CLI overrides:

```sh
./scripts/build-gallery.py media/photos/my-album \
  --slug my-album \
  --title "My Album" \
  --description-file my-album-description.txt
```

Default image outputs:

- `thumbs/*.jpg` — thumbnails (max 480px edge, quality 75)
- `large/*.jpg` — larger images (max 1600px edge, quality 82)

Options include `--thumb-size`, `--large-size`, `--thumb-quality`, `--large-quality`, `--media-dir`, `--images-dir` (single album only), `--html-dir`, `--tool`, and `--image-base-url` (default `/media/photos`). Run with `--help` for details.

An optional `album.json` can provide metadata for an album. It may live in the album source directory or in the tracked site tree at `src/photos/<album>/album.json`:

```json
{
  "title": "my album",
  "description": ["first paragraph", "second paragraph"],
  "captions": {"1.jpg": "cover page"}
}
```
