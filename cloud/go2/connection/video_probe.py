"""Read-only camera diagnostics; never expose raw SDP, credentials or pictures."""
import asyncio
from dataclasses import dataclass
import io
import time
import uuid

from PIL import Image
from unitree_webrtc_connect.constants import DATA_CHANNEL_TYPE, RTC_TOPIC

_inflight = set()
SAMPLE_TIMEOUT_S = 1.5
MAX_IMAGE_BYTES = 8 * 1024 * 1024


class CameraImageUnavailable(ValueError):
    def __init__(self, reason, code=None):
        super().__init__(reason)
        self.code = code


@dataclass(frozen=True)
class CameraImage:
    jpeg: bytes
    width: int
    height: int
    format: str
    request_started_at: float
    request_started_unix: float
    response_received_at: float


def _dimensions(data):
    if not isinstance(data, (bytes, bytearray, list)) or not 0 < len(data) <= MAX_IMAGE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(bytes(data))) as image:
            if image.format not in {'JPEG', 'PNG'} or not 0 < max(image.size) <= 4096:
                return None
            return {'width': image.width, 'height': image.height, 'format': image.format}
    except (ValueError, TypeError, OSError, Image.DecompressionBombError):
        return None


def _guard_late_camera_replies(pub):
    """The SDK otherwise buffers late chunks even after their read times out."""
    if getattr(pub, '_ssm_camera_reply_guard', False):
        return
    original = pub.run_resolve
    def resolve(message):
        if (isinstance(message, dict)
                and message.get('type') == DATA_CHANNEL_TYPE['RESPONSE']
                and message.get('topic') in {'rt/api/videohub/response', RTC_TOPIC['FRONT_PHOTO_REQ']}):
            packet = message.get('data')
            header = packet.get('header') if isinstance(packet, dict) else None
            identity = header.get('identity') if isinstance(header, dict) else None
            request_id = identity.get('id') if isinstance(identity, dict) else None
            if request_id not in pub.future_resolver.pending_callbacks:
                return
        original(message)
    pub.run_resolve = resolve
    pub._ssm_camera_reply_guard = True


async def read_camera_image(robot):
    """One bounded official image read, without claiming a camera capture clock."""
    connection = getattr(robot, '_conn', None)
    if not robot.is_connected or connection is None:
        raise ValueError('video_source_disconnected')
    session = robot._odom_session_id
    if connection in _inflight:
        raise ValueError('video_source_probe_busy')
    pub = connection.datachannel.pub_sub
    _guard_late_camera_replies(pub)
    _inflight.add(connection)
    resolver = pub.future_resolver
    request_id = uuid.uuid4().int & 0x7fffffff
    while not request_id or request_id in resolver.pending_callbacks:
        request_id = uuid.uuid4().int & 0x7fffffff
    # Official VideoClient.GetImageSample: videohub/1001, empty parameter
    # and binary. This reads a separate still image, not a quality-setting RPC.
    payload = {'header': {'identity': {'id': request_id, 'api_id': 1001}},
               'parameter': '', 'binary': []}
    started, started_unix = time.monotonic(), time.time()
    try:
        response = await asyncio.wait_for(pub.publish(
            RTC_TOPIC['FRONT_PHOTO_REQ'], payload, DATA_CHANNEL_TYPE['REQUEST']),
            timeout=SAMPLE_TIMEOUT_S)
        received = time.monotonic()
        if (not robot.is_connected or robot._conn is not connection
                or robot._odom_session_id != session):
            raise ValueError('video_source_connection_changed')
        packet = response.get('data') if isinstance(response, dict) else None
        packet = packet if isinstance(packet, dict) else {}
        header = packet.get('header')
        status = header.get('status') if isinstance(header, dict) else None
        code = status.get('code') if isinstance(status, dict) else None
        code = code if type(code) is int else None
        dimensions = await asyncio.to_thread(_dimensions, packet.get('data')) if code == 0 else None
        if dimensions is None:
            raise CameraImageUnavailable('unavailable', code)
        image = CameraImage(bytes(packet['data']), **dimensions, request_started_at=started,
                            request_started_unix=started_unix, response_received_at=received)
    except TimeoutError:
        raise CameraImageUnavailable('timeout') from None
    finally:
        # SDK wait_for cancels its future; remove this exact read's resolver
        # entries so a late reply cannot call set_result on that cancelled future.
        resolver.pending_callbacks.pop(request_id, None)
        resolver.chunk_data_storage.pop(request_id, None)
        _inflight.discard(connection)
    if (not robot.is_connected or robot._conn is not connection
            or robot._odom_session_id != session):
        raise ValueError('video_source_connection_changed')
    return image


async def inspect_video_source(robot, *, sample=False):
    connection = getattr(robot, '_conn', None)
    if not robot.is_connected or connection is None:
        raise ValueError('video_source_disconnected')
    codecs = []
    for transceiver in connection.pc.getTransceivers():
        if transceiver.kind == 'video':
            codecs = [{'mime_type': codec.mimeType, 'clock_rate': codec.clockRate,
                       'parameters': dict(codec.parameters)}
                      for codec in getattr(transceiver, '_codecs', [])
                      if codec.mimeType.lower() != 'video/rtx']
    result = {'video': robot.video_diagnostics(), 'negotiated_video': codecs}
    if sample:
        try:
            image = await read_camera_image(robot)
            result['image_sample'] = {'status': 'ok', 'request_status_code': 0,
                                     'width': image.width, 'height': image.height, 'format': image.format}
        except CameraImageUnavailable as exc:
            result['image_sample'] = {'status': str(exc), 'request_status_code': exc.code}
    return result
