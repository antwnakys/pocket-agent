"""Tests for hardware.py: reading specs and picking a model that fits."""

import pytest

from pocket_agent_ai import hardware
from pocket_agent_ai.hardware import Specs, recommend


def specs(memory=16.0, disk=100.0, gpu_memory=None, apple=False, gpu=None):
    return Specs(
        system="Darwin" if apple else "Linux",
        system_label="test",
        cpu="test cpu",
        cpu_cores=8,
        memory_gb=memory,
        disk_free_gb=disk,
        gpu=gpu or ("Apple Silicon" if apple else None),
        gpu_memory_gb=gpu_memory,
        apple_silicon=apple,
    )


@pytest.mark.parametrize(
    "memory, expected",
    [(3.8, "llama3.2:1b"), (7.6, "llama3.2"), (15.6, "qwen2.5:7b"), (64, "qwen2.5:7b")],
)
def test_model_grows_with_memory(memory, expected):
    assert recommend(specs(memory=memory)).model == expected


def test_big_model_only_with_fast_graphics():
    assert recommend(specs(memory=64, apple=True)).model == "qwen2.5:14b"
    assert recommend(specs(memory=16, gpu_memory=24, gpu="RTX 4090")).model == "qwen2.5:14b"


def test_graphics_memory_counts_double():
    rec = recommend(specs(memory=8, gpu_memory=8, gpu="RTX 3060"))
    assert rec.model == "qwen2.5:7b" and "graphics memory" in rec.reason


def test_tiny_computer_gets_smallest_model_with_a_warning():
    rec = recommend(specs(memory=2))
    assert rec.model == "llama3.2:1b" and "slow" in rec.warnings[0]


def test_low_disk_space_lowers_the_choice_and_warns():
    rec = recommend(specs(memory=32, disk=5))  # 7b needs 4.7 + 0.3 + 2 GB
    assert rec.model == "llama3.2"
    rec = recommend(specs(memory=32, disk=2))
    assert any("disk space" in w for w in rec.warnings)


def test_unknown_memory_gives_safe_choice():
    rec = recommend(specs(memory=None, disk=None))
    assert rec.model == "llama3.2" and "Couldn't read" in rec.reason


def test_options_list_every_model_once():
    options = recommend(specs()).options
    assert [o["name"] for o in options] == [m.name for m in hardware.CHAT_MODELS]
    assert sum(o["recommended"] for o in options) == 1


def test_read_specs_works_here():
    found = hardware.read_specs()
    assert found.cpu_cores >= 1 and found.system_label
    assert found.memory_gb is None or found.memory_gb > 0


def test_nvidia_smi_output_is_parsed(monkeypatch):
    class Done:
        stdout = "NVIDIA GeForce RTX 3060, 12288\n"

    monkeypatch.setattr(hardware.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(hardware.subprocess, "run", lambda *a, **k: Done())
    assert hardware.nvidia_gpu() == ("NVIDIA GeForce RTX 3060", 12.0)


def test_no_nvidia_card(monkeypatch):
    monkeypatch.setattr(hardware.shutil, "which", lambda name: None)
    assert hardware.nvidia_gpu() == (None, None)


def test_install_help_for_every_system():
    for system in ("Windows", "Darwin", "Linux", "Plan9"):
        help_ = hardware.install_help(system)
        assert help_["download"].startswith("https://ollama.com/") and help_["steps"]


def test_start_ollama_when_missing(monkeypatch):
    monkeypatch.setattr(hardware, "find_ollama", lambda: None)
    assert hardware.start_ollama() is False


def test_start_ollama_runs_serve_in_the_background(monkeypatch):
    started = []
    monkeypatch.setattr(hardware, "find_ollama", lambda: "/usr/bin/ollama")
    monkeypatch.setattr(hardware.subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
    assert hardware.start_ollama() is True
    assert started == [["/usr/bin/ollama", "serve"]]
