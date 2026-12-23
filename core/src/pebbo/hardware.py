"""What this computer can run, without loading a model."""

from __future__ import annotations


def has_cuda() -> bool:
    import ctranslate2

    try:
        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:  # No CUDA runtime at all.
        return False


def speech_model(name: str, device: str, compute_type: str, cpu_name: str) -> tuple[str, str, str]:
    """Whisper model, device and precision for this computer: the large model on an NVIDIA GPU,
    a small one on the CPU of a computer without one."""
    if device == "cpu" or (device == "auto" and not has_cuda()):
        return cpu_name, "cpu", "int8"
    return name, device, compute_type
