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
PREVIEW_MAX_WIDTH = 640


class FrameSample:
    """Pin a received frame and its identity for all downstream consumers."""

    def __init__(self, video_frame, metadata):
        self.video_frame = video_frame
        self._metadata = deepcopy(metadata)
        self._image = None
        self._jpegs = {}
        self._lock = RLock()

    @property
    def metadata(self):
        return deepcopy(self._metadata)

    def image(self):
        """Return the shared, read-only original-resolution BGR image."""
        with self._lock:
            if self._image is None:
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
