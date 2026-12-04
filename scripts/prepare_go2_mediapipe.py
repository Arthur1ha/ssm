"""Fetch the fixed MediaPipe task bundles, without importing services or secrets.

The LiteRT repositories are the download locations linked by Google's task
documentation. Both sources must match the same original Google artifact hash.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIRECTORY = ROOT / 'cloud' / 'go2' / 'models'
MODELS = (
    {
        'filename': 'gesture_recognizer.task',
        'size': 8373440,
        'sha256': '97952348cf6a6a4915c2ea1496b4b37ebabc50cbbf80571435643c455f2b0482',
        'huggingface': 'https://huggingface.co/litert-community/MediaPipe-GestureRecognizer/resolve/cdc67a52ca3c423d75bb32c5e636a94a2163cf73/gesture_recognizer.task',
        'google': 'https://mediapipe-models.storage.googleapis.com/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task',
    },
    {
        'filename': 'pose_landmarker_lite.task',
        'size': 5777746,
        'sha256': '59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a',
        'huggingface': 'https://huggingface.co/litert-community/MediaPipe-PoseLandmarker-Lite/resolve/105f65fd3484e46a25fe517a3722932d4392083c/pose_landmarker_lite.task',
        'google': 'https://mediapipe-models.storage.googleapis.com/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task',
    },
)


def verified(path: Path, model: dict) -> bool:
    if not path.is_file() or path.stat().st_size != model['size']:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == model['sha256']


def prepare_model(directory: Path, model: dict, source: str = 'huggingface') -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / model['filename']
    if target.exists():
        if verified(target, model):
            return target
        raise ValueError(f'{target}: existing file differs; choose an empty directory or replace it explicitly')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.mediapipe-', delete=False) as output:
            temporary = Path(output.name)
            total = 0
            with urlopen(model[source], timeout=30) as response:
                while chunk := response.read(256 * 1024):
                    total += len(chunk)
                    if total > model['size']:
                        raise ValueError(f"{model['filename']}: unexpected download size")
                    output.write(chunk)
        if not verified(temporary, model):
            raise ValueError(f"{model['filename']}: model size/SHA-256 verification failed")
        # Avoid replacing a different file created during a concurrent download.
        try:
            target.hardlink_to(temporary)
        except FileExistsError:
            if not verified(target, model):
                raise ValueError(f'{target}: another file appeared during download') from None
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=DEFAULT_DIRECTORY)
    parser.add_argument('--source', choices=('huggingface', 'google'), default='huggingface')
    args = parser.parse_args()
    try:
        for model in MODELS:
            print(f"Verified {prepare_model(args.directory, model, args.source)}", flush=True)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'MediaPipe model preparation failed: {exc}\n')


if __name__ == '__main__':
    main()
