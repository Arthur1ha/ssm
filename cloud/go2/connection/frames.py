"""Shared, lazy representations of one immutable camera observation.

Conversion methods are synchronous CPU adapters. Call them from a worker;
receiving and forwarding the original video frame never performs conversion.
"""
from copy import deepcopy
import io
from threading import RLock

import numpy as np

JPEG_QUALITY = 90
PREVIEW_JPEG_QUALITY = 70
DEFAULT_PLAYBACK_WIDTH = 1280
PREVIEW_MAX_WIDTH = DEFAULT_PLAYBACK_WIDTH


class FrameSample:
    """Pin a received frame and its identity for all downstream consumers."""

    def __init__(self, video_frame, metadata, *, jpeg: bytes | None = None):
        self.video_frame = video_frame
        self._metadata = deepcopy(metadata)
        self._image = None
        self._jpegs = {False: jpeg} if jpeg is not None else {}
        self._lock = RLock()

    @property
    def metadata(self):
        return deepcopy(self._metadata)

    def image(self):
        """Return the shared, read-only original-resolution BGR image."""
        with self._lock:
            if self._image is None:
                if self.video_frame is None:
                    import cv2
                    image = cv2.imdecode(np.frombuffer(self._jpegs[False], dtype=np.uint8), cv2.IMREAD_COLOR)
                    if image is None:
                        raise ValueError('invalid_camera_image')
                else:
                    image = self.video_frame.to_ndarray(format='bgr24')
                image.setflags(write=False)
                self._image = image
            return self._image

    def jpeg(self, *, preview=False):
        """Encode only a requested representation, once for this exact frame."""
        from PIL import Image

        key = bool(preview)
        with self._lock:
            if key not in self._jpegs:
                image = Image.fromarray(np.ascontiguousarray(self.image()[:, :, ::-1]))
                if preview and image.width > PREVIEW_MAX_WIDTH:
                    image = image.resize(
                        (PREVIEW_MAX_WIDTH, max(1, round(image.height * PREVIEW_MAX_WIDTH / image.width))),
                        Image.Resampling.BILINEAR,
                    )
                output = io.BytesIO()
                image.save(output, format='JPEG', quality=PREVIEW_JPEG_QUALITY if preview else JPEG_QUALITY)
                self._jpegs[key] = output.getvalue()
            return self._jpegs[key]
