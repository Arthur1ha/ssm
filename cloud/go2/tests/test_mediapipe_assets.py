"""Model download verification uses temporary files and no network."""
import hashlib
import io

import pytest

from scripts import prepare_go2_mediapipe as assets


def model(data=b'model'):
    return {'filename': 'test.task', 'size': len(data),
            'sha256': hashlib.sha256(data).hexdigest(), 'huggingface': 'https://example.invalid/model'}


def test_verified_download_is_reusable_without_network(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(assets, 'urlopen', lambda *args, **kwargs: calls.append(args) or io.BytesIO(b'model'))
    target = assets.prepare_model(tmp_path, model())
    assert target.read_bytes() == b'model'
    assert assets.prepare_model(tmp_path, model()) == target
    assert len(calls) == 1
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize('data', [b'wrong', b'much longer', b''])
def test_bad_download_never_becomes_a_model(tmp_path, monkeypatch, data):
    monkeypatch.setattr(assets, 'urlopen', lambda *args, **kwargs: io.BytesIO(data))
    with pytest.raises(ValueError):
        assets.prepare_model(tmp_path, model())
    assert list(tmp_path.iterdir()) == []


def test_existing_different_model_is_never_overwritten(tmp_path, monkeypatch):
    target = tmp_path / 'test.task'
    target.write_bytes(b'custom-model')
    monkeypatch.setattr(assets, 'urlopen', lambda *_args, **_kwargs: pytest.fail('unexpected download'))
    with pytest.raises(ValueError, match='existing file differs'):
        assets.prepare_model(tmp_path, model())
    assert target.read_bytes() == b'custom-model'
