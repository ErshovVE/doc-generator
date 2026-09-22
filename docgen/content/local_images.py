"""
Local image folder pool -- an image source independent of content_source,
alongside whatever Wikipedia/Faker themselves produce. Configured via
`modules.images.local_dirs` in config.yaml: when set, generate.py's
page-assembly loop rolls `modules.images.probability_per_page` at the same
checkpoints tables get inserted at, and pulls a random file from these
directories rather than (or in addition to) whatever the content source
already put in the block stream.
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import List, Optional

from .base import ImageContent

_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}


def list_local_images(dirs: List[str]) -> List[Path]:
    """Scan `dirs` (recursively) for image files. Silently skips a
    directory that doesn't exist rather than raising -- a typo'd path in
    config.yaml should degrade to "no local images," not crash a whole
    generation run."""
    paths: List[Path] = []
    for d in dirs:
        base = Path(d)
        if not base.is_dir():
            continue
        for candidate in base.rglob("*"):
            if candidate.is_file() and candidate.suffix.lower() in _IMAGE_EXTENSIONS:
                paths.append(candidate)
    # Sorted: rglob's order is filesystem-dependent (differs between NTFS
    # and ext4, even between two copies of the same folder), and
    # pick_local_image's seeded rng.choice indexes into this list -- the
    # same seed must pick the same file on every machine.
    return sorted(paths)


def pick_local_image(paths: List[Path], rng: random.Random) -> Optional[ImageContent]:
    if not paths:
        return None
    path = rng.choice(paths)
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if not data:
        return None
    return ImageContent(source_url=path.resolve().as_uri(), alt_text=path.stem, data=data)
