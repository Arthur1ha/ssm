"""Optional native model lifecycle never runs on the shared async loop."""
import threading

from cloud.go2 import service


async def test_startup_prepares_off_loop_then_publishes_card(monkeypatch):
    loop_thread = threading.get_ident()
    steps = []
    def prepare():
        assert threading.get_ident() != loop_thread
        steps.append('prepared')
    monkeypatch.setattr(service.motion_detector, 'prepare', prepare)
    monkeypatch.setattr(service, '_publish_go2_card', lambda: steps.append('published'))
    await service.initialize_motion_vision()
    assert steps == ['prepared', 'published']


async def test_failed_optional_preparation_still_publishes_unavailable_card(monkeypatch):
    published = []
    def broken():
        raise OSError('native library unavailable')
    monkeypatch.setattr(service.motion_detector, 'prepare', broken)
    monkeypatch.setattr(service, '_publish_go2_card', lambda: published.append(True))
    await service.initialize_motion_vision()
    assert published == [True]


async def test_shutdown_revokes_frames_before_native_resources_close(monkeypatch):
    loop_thread = threading.get_ident()
    steps = []
    def close():
        assert threading.get_ident() != loop_thread
        steps.append('closed')
    monkeypatch.setattr(service.vision_loop, 'stop', lambda: steps.append('revoked'))
    monkeypatch.setattr(service.motion_detector, 'close', close)
    await service.close_motion_vision()
    assert steps == ['revoked', 'closed']
