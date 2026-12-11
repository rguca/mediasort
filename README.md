# mediasort

Turn a flat, messy media dump into a clean **Plex / Jellyfin** library.

`mediasort` scans a directory full of scene-release folders and loose files, then
moves (or, with `--hardlink`, hard-links) movies into
`Movies/Title (Year)/Title (Year).ext` and TV episodes into
`TV Shows/Show/Season NN/Show - SxxEyy - Title.ext`. Subtitles come along and get
language-tagged, junk is cleaned up, and duplicates are handled. **It is a dry run
by default** — nothing moves until you pass `--apply`.

![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![python: 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)

## Features

- **Movies, TV and anime** naming: dotted (`Movie.2024.1080p...`) and spaced
  (`Show S02E05 Title 1080p...`) release names, season packs (`Show.S02`,
  `"Season 1"`, `...S01.COMPLETE`) and simple anime numbering (`... - 01`).
- **Subtitles** (`.srt .ass .ssa .sub .idx .vtt .sup`, including inside `Subs/`)
  are moved next to the video and renamed to match with a language tag, e.g.
  `Movie (2024).en.srt`, `.fr.forced.srt`, `.en.sdh.srt`. Untagged subtitles stay
  untagged (no guessing).
- **NFO** files are moved beside the video.
- **Junk cleanup**: `.aria2`/`.torrent` download markers and scene clutter
  (release-info `.txt`, site `.jpg`/`.png`, `.xml` resume files, `.exe`,
  checksum `.sfv`/`.md5`/`.sha1`, `.url`) are deleted once a folder's videos have
  moved. Local Plex artwork (`poster.jpg`, `fanart.png`, `folder.jpg`, ...) is
  preserved.
- **Duplicates** (same title+year, or same show+season+episode) keep the newest
  file by default; losers go to `_Duplicates/`.
- **Empty source folders** are pruned after moving (opt out with
  `--no-prune-empty`).
- **Torrent-friendly hard links** (`--hardlink`): place files into the library as
  hard links instead of moving them, so active torrents keep seeding and no data
  is copied. Source and destination must be on the same filesystem. Source
  folders are left fully intact (no junk cleanup, no pruning), and duplicate
  losers stay in the source with a note.
- **Live output on `--apply`**: every move/subtitle/nfo/delete is printed just
  before it runs. A dry run prints the full plan, including each subtitle
  mapping.
- **No dependencies** — Python standard library only.

## Requirements

- Python 3.8+
- No third-party packages

## Usage

```bash
# Dry run (default): show what would happen, change nothing
python3 mediasort.py --source /path/to/dump

# Actually move files
python3 mediasort.py --source /path/to/dump --apply
```

The default `--source` is `/mnt/media`.

### Options

| Option | Default | Description |
| --- | --- | --- |
| `--source DIR` | `/mnt/media` | Directory to scan. |
| `--dest DIR` | same as `--source` | Library root (where `Movies/` and `TV Shows/` are created). |
| `--movies-dir NAME` | `Movies` | Movie subfolder name. |
| `--tv-dir NAME` | `TV Shows` | TV subfolder name. |
| `--duplicates MODE` | `keep-newest` | `keep-newest`, `keep-largest`, `quarantine`, or `skip`. |
| `--apply` | off | Actually move files (otherwise a dry run). |
| `--hardlink` | off | Hard-link instead of move (keeps torrents seeding; same filesystem only, no copy fallback). |
| `--no-prune-empty` | off | Keep directories that become empty (by default they are pruned). |
| `--no-tv` | off | Leave all TV/anime episodes untouched. |

### Examples

```bash
# Standard dry run, then apply
python3 mediasort.py --source /mnt/media
python3 mediasort.py --source /mnt/media --apply

# Keep the biggest copy of duplicates instead of the newest
python3 mediasort.py --source /mnt/media --duplicates keep-largest --apply

# Keep seeding: hard-link into the library instead of moving
python3 mediasort.py --source /mnt/media --hardlink --apply

# Build a library somewhere else, and don't remove emptied source folders
python3 mediasort.py --source /mnt/incoming --dest /mnt/library --no-prune-empty --apply

# Movies only, leave TV/anime alone
python3 mediasort.py --source /mnt/media --no-tv
```

### Sample output (dry run)

```
Scanning /mnt/media ...
Mode: DRY RUN   |   duplicates: keep-newest   |   3 item(s) planned
------------------------------------------------------------------------------
[MOVE      ] /mnt/media/Movie (2024) [1080p] [WEBRip]/Movie.2024.1080p.mkv
             -> /mnt/media/Movies/Movie (2024)/Movie (2024).mkv
             + subtitle: .../Subs/SDH.eng.HI.srt -> .../Movie (2024).en.sdh.srt (lang=en.sdh)
[DELETE JUNK] /mnt/media/Movie (2024) [1080p] [WEBRip]/site.txt
------------------------------------------------------------------------------
MOVE: 3  QUARANTINE: 0  SKIP: 0  JUNK: 1  NOTES: 0

This was a DRY RUN. Re-run with --apply to move files.
```

With `--apply`, the plan is skipped and each operation is printed live as it is
performed (`[MOVE]`/`[LINK]`, `[QUARANTINE]`, `[SUBTITLE]`, `[NFO]`, `[DELETE]`,
`[SKIP]`).

## Safety

- **Dry run by default.** Nothing is changed without `--apply`.
- **Never overwrites.** If a destination already exists, an identical
  (same-size) source is skipped, and a different one is moved to `_Duplicates/`.
- Moves use `shutil.move`: a rename on the same filesystem, or copy-then-delete
  across filesystems.
- **`--hardlink` never copies.** It uses `os.link`, which only works within one
  filesystem; cross-device files fail with a clear message instead of falling
  back to a copy. Source folders are left untouched (no junk deletion, no
  pruning) so torrents keep seeding.
- Warnings (guessed episodes, no-year titles, orphan/leftover files, failures)
  are printed to stdout after the run. The script writes no log files.

## License

MIT © 2026 Rene Guca. See [LICENSE](LICENSE).
