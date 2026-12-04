"""Only exact file versions reuse validation; every caller gets isolation."""
import json
import os

import pytest

from cloud.agents.common.training import store
from cloud.agents.common.training.models import Partition


@pytest.fixture
def partition(tmp_path):
    path = tmp_path / 'go2.json'
    value = Partition(unit_id='go2', space_id='main').model_dump()
    path.write_text(json.dumps(value))
    return path, value


def test_same_file_is_validated_once_but_snapshots_cannot_mutate_cache(partition, monkeypatch):
    path, _ = partition
    store._validated_version.cache_clear()
    calls = []
    original = store.Partition.model_validate
    def validate(value):
        calls.append(True)
        return original(value)
    monkeypatch.setattr(store.Partition, 'model_validate', validate)
    first = store._read(path, 'go2', 'main')
    first['cursor'] = 99
    assert store._read(path, 'go2', 'main')['cursor'] == 0
    assert calls == [True]


@pytest.mark.parametrize('atomic', [False, True])
def test_changes_and_same_size_corruption_never_reuse_old_validation(partition, atomic):
    path, value = partition
    assert store._read(path, 'go2', 'main')['cursor'] == 0
    value['cursor'] = 1
    if atomic:
        replacement = path.with_suffix('.new')
        replacement.write_text(json.dumps(value))
        os.replace(replacement, path)
    else:
        path.write_text(json.dumps(value))
    assert store._read(path, 'go2', 'main')['cursor'] == 1
    text = path.read_text()
    path.write_text('!' + text[1:])
    with pytest.raises(store.StorageError):
        store._read(path, 'go2', 'main')


def test_removal_and_wrong_partition_do_not_reuse_saved_data(partition):
    path, _ = partition
    store._read(path, 'go2', 'main')
    with pytest.raises(store.StorageError):
        store._read(path, 'other', 'main')
    path.unlink()
    assert store._read(path, 'go2', 'main')['cursor'] == 0
