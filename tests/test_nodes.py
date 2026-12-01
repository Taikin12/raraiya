"""Node registry and GPU slot allocation."""

import json
import os
from pathlib import Path

import pytest

from mi import nodes


@pytest.fixture()
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("MI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(nodes, "CONFIG_DIR", tmp_path / "cfg")
    return tmp_path / "cfg"


def test_missing_file_means_local_only(registry):
    loaded = nodes.load()
    assert list(loaded) == ["local"]
    assert loaded["local"].kind == "local"


def test_write_and_reload(registry):
    gpu = nodes.Node(name="gpu1", kind="ssh", host="gpu-box", workdir="~/run", gpus=(0, 1))
    nodes.write({"local": nodes.Node(name="local"), "gpu1": gpu}, default="gpu1")
    loaded = nodes.load()
    assert set(loaded) == {"local", "gpu1"}
    assert loaded["gpu1"].host == "gpu-box"
    assert loaded["gpu1"].gpus == (0, 1)
    assert nodes.default_node() == "gpu1"


def test_registry_always_has_local(registry):
    nodes.write({"gpu1": nodes.Node(name="gpu1", kind="ssh", host="h", workdir="w")})
    assert "local" in nodes.load()


def test_unknown_node_lists_the_known_ones(registry):
    nodes.write({"local": nodes.Node(name="local"),
                 "gpu1": nodes.Node(name="gpu1", kind="ssh", host="h", workdir="w")})
    with pytest.raises(nodes.NodeError, match="gpu1"):
        nodes.get("nope")


def test_bad_kind_is_rejected(registry):
    path = nodes.nodes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nodes": {"x": {"kind": "slurm"}}}))
    with pytest.raises(nodes.NodeError, match="unsupported kind"):
        nodes.load()


def test_gpus_must_be_a_list(registry):
    path = nodes.nodes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nodes": {"x": {"kind": "ssh", "gpus": 0}}}))
    with pytest.raises(nodes.NodeError, match="gpus"):
        nodes.load()


# ---------------------------------------------------------------- gpu slots

def test_gpu_allocator_hands_out_distinct_indices(tmp_path):
    node = nodes.Node(name="g", kind="ssh", host="h", workdir="w", gpus=(0, 1))
    alloc = nodes.GpuAllocator(tmp_path)
    a = alloc.acquire(node, owner="job1")
    b = alloc.acquire(node, owner="job2")
    c = alloc.acquire(node, owner="job3")
    assert {a, b} == {0, 1}
    assert c is None  # no slot left
    alloc.release(node, a)
    assert alloc.acquire(node, owner="job3") == a


def test_gpu_allocator_is_shared_across_instances(tmp_path):
    """Two processes must not both take GPU 0 — the lock is a file."""
    node = nodes.Node(name="g", kind="ssh", host="h", workdir="w", gpus=(0,))
    first = nodes.GpuAllocator(tmp_path)
    second = nodes.GpuAllocator(tmp_path)
    assert first.acquire(node, owner="a") == 0
    assert second.acquire(node, owner="b") is None
    first.release(node, 0)
    assert second.acquire(node, owner="b") == 0


def test_stale_gpu_lock_is_reclaimed(tmp_path):
    node = nodes.Node(name="g", kind="ssh", host="h", workdir="w", gpus=(0,))
    alloc = nodes.GpuAllocator(tmp_path)
    slot = alloc._slot_file("g", 0)
    slot.parent.mkdir(parents=True, exist_ok=True)
    slot.write_text("dead-job\n999999\n0\n")   # pid 999999 does not exist
    assert alloc.acquire(node, owner="new") == 0


def test_node_without_gpus_never_allocates(tmp_path):
    node = nodes.Node(name="cpu", kind="ssh", host="h", workdir="w")
    assert nodes.GpuAllocator(tmp_path).acquire(node, owner="x") is None
