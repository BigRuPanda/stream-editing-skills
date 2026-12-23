"""Verified artwork from this build and an explicitly selected revision."""

import hashlib
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

from PIL import Image, features

from runtime import read_json


def crop_rgba(image: Image.Image) -> tuple[Image.Image, int, int]:
    """Keep the original canvas unless the padded tile is pixel-exact in both exports."""
    if image.mode != 'RGBA' or image.size != (1080, 1920):
        return image, 0, 0
    ink = image.getbbox()
    if not ink:
        return image, 0, 0

    # Even extents prevent half-pixel sampling in Premiere. Centers on the
    # 1/8 by 1/32 grid are exact binary fractions in normalized Motion.
    edges = []
    for lo, hi, limit, divisions in zip(ink[:2], ink[2:], image.size, (8, 32)):
        step = limit // divisions
        center = round((lo + hi) / (2 * step)) * step
        radius = ((max(center - lo, hi - center) + 8 + 7) // 8) * 8
        start, end = center - radius, center + radius
        if start < 0 or end > limit or start % 2:
            return image, 0, 0
        edges.append((start, end))
    (x, right), (y, bottom) = edges
    # FFmpeg restores a zero-filled canvas. Even RGB under transparent
    # pixels must be preserved before conversion to subsampled YUV.
    try:
        left, top, last_x, last_y = image.getbbox(alpha_only=False)
    except TypeError:  # Older Pillow cannot check all four channels this way.
        return image, 0, 0
    if left < x or top < y or last_x > right or last_y > bottom:
        return image, 0, 0
    return image.crop((x, y, right, bottom)), x, y


def layer_key(run_id: str, inputs: dict) -> str:
    payload = json.dumps([run_id, inputs], sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(payload).hexdigest()


def digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def executable_identity(command):
    # A launcher may work even when its binary cannot be read. In that case
    # preserve the original encode path but never match an earlier revision.
    try:
        if command:
            # Explicit paths bypass PATH and must identify the literal file.
            if os.path.dirname(command):
                return digest(Path(command))
            # For a bare command CreateProcess appends .exe, while which also
            # considers other PATHEXT entries the shell-free encoder won't run.
            if os.name == 'nt' and not Path(command).suffix:
                command = os.fspath(command) + '.exe'
            resolved = shutil.which(command)
            if resolved and Path(resolved).name.casefold() == Path(command).name.casefold():
                return digest(Path(resolved))
    except OSError:
        pass
    return 'unverified-' + uuid4().hex


def renderer_versions():
    scripts = Path(__file__).parent
    return [Image.__version__, features.version('freetype2'), features.version('raqm'),
            *(digest(scripts / name) for name in ('graphic_assets.py', 'rendering.py', 'caption_motion.py',
                                                  'hook_effect.py', 'marker_layers.py', 'markers.py', 'privacy.py'))]


class Artwork:
    def __init__(self, manifest, folder, previous=None):
        self.folder = folder
        self.run_id = manifest.get('editorial', {}).get('run_id')
        self.versions = renderer_versions()
        self.hashes = {}
        self.reused = set()
        self.available = {}
        self.assets = manifest['graphic_assets'] = {}
        self.bounds = manifest['graphic_bounds'] = {}
        if previous and self.run_id and previous.resolve() != folder.resolve() and manifest.get('id'):
            self._index(previous, manifest['id'])

    def _index(self, previous, slug):
        try:
            receipt = read_json(previous / f'{slug}.revision.json')
            timeline = previous / 'timeline.json'
            files = receipt['files']
            if receipt['version'] != 1 or digest(timeline) != files['timeline.json']:
                return
            old = read_json(timeline)
            if old['editorial']['run_id'] != self.run_id or old['id'] != slug:
                return
            for path, key in old['graphic_assets'].items():
                source = (previous / path).resolve()
                if source.parent == previous.resolve() / 'media' and path in files:
                    self.available[key] = (source, files[path], old['graphic_bounds'][path])
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            self.available.clear()

    def save(self, path, style, bounds, render, *, files=(), compact=False):
        inputs = []
        for source in map(Path, files):
            if source not in self.hashes:
                self.hashes[source] = digest(source)
            inputs.append(self.hashes[source])
        key = layer_key(self.run_id, dict(renderer=self.versions, style=style, geometry=bounds,
                                          files=inputs, compact=compact))
        target = self.folder / path
        if key in self.available:
            source, expected, placement = self.available[key]
            try:
                if digest(source) == expected:
                    shutil.copyfile(source, target)
                    if digest(target) == expected:
                        self.reused.add(path)
                        self.assets[path], self.bounds[path] = key, placement
                        return
            except OSError:
                pass
        if compact:
            tile, x, y = crop_rgba(render(None))
            tile.save(target)
            bounds = [x, y, *tile.size]
        else:
            render(target)
        self.assets[path], self.bounds[path] = key, list(bounds)
        self.available[key] = (target, digest(target), list(bounds))
