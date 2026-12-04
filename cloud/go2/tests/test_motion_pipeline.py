"""The existing sampler shares frames and rejects late optional motion facts."""

import asyncio
from types import SimpleNamespace

import pytest

from cloud.go2.perception import vision
from cloud.go2.vision_pipeline_checks import pipeline


@pytest.fixture
def motion(pipeline, monkeypatch):
    facts, inputs, resets = [], [], []
    revision = {'value': 4}
    def analyze(image, frame, event):
        inputs.append((image, dict(frame)))
        return {**frame, 'observations': {event: None}, 'events': []}
    detector = SimpleNamespace(
        analyze_gesture=lambda image, frame: analyze(image, frame, 'vision.hand_gesture'),
        analyze_posture=lambda image, frame: analyze(image, frame, 'vision.body_posture'),
        reset=lambda: resets.append(True), availability=lambda: {})
    monkeypatch.setattr(vision, 'motion_detector', detector)
    monkeypatch.setattr(vision, '_goal_revision', lambda: revision['value'])
    pipeline.loop.add_motion_callback(facts.append)
    return SimpleNamespace(**vars(pipeline), facts=facts, inputs=inputs, resets=resets,
                           revision=revision, detector=detector)


async def test_optional_motion_reuses_one_decode_and_original_sample(motion, monkeypatch):
    f = motion
    calls = []
    decode = vision.cv2.imdecode
    def shared(*args):
        calls.append(True)
        return decode(*args)
    monkeypatch.setattr(vision.cv2, 'imdecode', shared)
    ts = await f.sample()
    assert calls == [True]
    assert len(f.raw) == len(f.people) == 1 and len(f.facts) == 2
    assert f.facts[0]['ts'] == ts
    assert f.facts[0]['source_frame_id'] == f.people[0]['source_frame_id'] == 1
    assert f.facts[0]['goal_revision'] == 4
    assert f.inputs[0][0].shape == (120, 160, 3)
    assert f.loop.interval == .2


async def test_motion_failure_preserves_raw_people_and_sends_unknown(motion):
    f = motion
    def broken(*args):
        raise RuntimeError('optional native failure')
    f.detector.analyze_gesture = broken
    f.detector.analyze_posture = broken
    await f.sample()
    assert len(f.raw) == len(f.people) == 1 and len(f.facts) == 2
    assert all(fact['events'] == [] for fact in f.facts)
    assert {key for fact in f.facts for key, value in fact['observations'].items() if value is None} == {
        'vision.hand_gesture', 'vision.body_posture'}


async def test_person_failure_does_not_skip_independent_motion(motion, monkeypatch):
    f = motion
    def broken(*args):
        raise RuntimeError('person failure')
    monkeypatch.setattr(vision, 'detect', broken)
    with pytest.raises(RuntimeError, match='person failure'):
        await f.sample()
    assert len(f.raw) == 1 and len(f.facts) == 2 and f.people == []


async def test_goal_revision_changes_during_inference_discard_motion(motion):
    f = motion
    analyze = f.detector.analyze_gesture
    def stale(image, frame):
        result = analyze(image, frame)
        f.revision['value'] = 5
        return result
    f.detector.analyze_gesture = stale
    await f.sample()
    assert f.inputs[0][1]['goal_revision'] == 4
    assert f.facts == [] and f.loop.latest_motion is None
    # Each detector owns its goal transition; a late sibling must not reset
    # current evidence already accumulated by another branch.


async def test_stop_during_optional_inference_retires_result(motion, monkeypatch):
    f = motion
    entered, finish = asyncio.Event(), asyncio.Event()
    async def work(callback, *args):
        if callback == f.loop._detect_sample and args[0] in ('gesture', 'posture'):
            entered.set()
            await finish.wait()
        return callback(*args)
    monkeypatch.setattr(vision, 'image_work', work)
    task = asyncio.create_task(f.sample())
    await entered.wait()
    f.loop.stop()
    finish.set()
    await task
    assert f.facts == [] and f.loop.latest_motion is None


async def test_motion_only_consumer_and_callback_removal(motion):
    f = motion
    f.loop.remove_callback(f.people.append)
    await f.sample()
    assert len(f.facts) == 2 and not f.people
    f.loop.remove_motion_callback(f.facts.append)
    await f.sample()
    assert len(f.inputs) == 2 and len(f.raw) == 2
