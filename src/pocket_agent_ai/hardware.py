"""Look at this computer and suggest which model fits it.

Used by the app's setup screen. Everything here uses only the standard
library, and every check is allowed to fail: if we can't find something
out (e.g. graphics card memory), we just say "unknown" and recommend
conservatively.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

GB = 1024**3


@dataclass
class Specs:
    system: str  # "Windows", "Darwin" (macOS) or "Linux"
    system_label: str  # e.g. "macOS 14.5 (Apple Silicon)"
    cpu: str
    cpu_cores: int
    memory_gb: float | None  # total RAM
    disk_free_gb: float | None  # free space where models are stored
    gpu: str | None = None  # e.g. "NVIDIA GeForce RTX 3060"
    gpu_memory_gb: float | None = None  # dedicated graphics memory
    apple_silicon: bool = False  # M1/M2/...: the GPU shares the normal memory

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Reading the specs
# ---------------------------------------------------------------------------


def memory_gb() -> float | None:
    """Total RAM in GB, or None if we can't tell."""
    system = platform.system()
    try:
        if system == "Linux":
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024 / GB  # the value is in kB
        elif system == "Darwin":
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5
            )
            return int(out.stdout.strip()) / GB
        elif system == "Windows":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.ullTotalPhys / GB
    except Exception:
        pass
    return None


def disk_free_gb(path: Path | None = None) -> float | None:
    """Free disk space where Ollama keeps its models (in your home folder)."""
    path = path or Path(os.environ.get("OLLAMA_MODELS") or Path.home())
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        return shutil.disk_usage(path).free / GB
    except OSError:
        return None


def nvidia_gpu() -> tuple[str | None, float | None]:
    """(name, memory in GB) of the first NVIDIA graphics card, if any."""
    if not shutil.which("nvidia-smi"):
        return None, None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        name, memory_mb = out.stdout.strip().splitlines()[0].rsplit(",", 1)
        return name.strip(), float(memory_mb) / 1024
    except Exception:
        return None, None


def cpu_name() -> str:
    system = platform.system()
    try:
        if system == "Darwin":
            out = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if out.stdout.strip():
                return out.stdout.strip()
        elif system == "Linux":
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine() or "unknown"


def read_specs() -> Specs:
    system = platform.system()
    machine = platform.machine().lower()
    apple_silicon = system == "Darwin" and machine in ("arm64", "aarch64")
    gpu, gpu_memory = nvidia_gpu()
    if apple_silicon and gpu is None:
        gpu = "Apple Silicon (shares the normal memory)"

    if system == "Darwin":
        label = f"macOS {platform.mac_ver()[0]}".strip()
        label += " (Apple Silicon)" if apple_silicon else " (Intel)"
    elif system == "Windows":
        label = f"Windows {platform.release()}"
    else:
        label = f"{system} {platform.release()}"

    return Specs(
        system=system,
        system_label=label,
        cpu=cpu_name(),
        cpu_cores=os.cpu_count() or 1,
        memory_gb=round_or_none(memory_gb()),
        disk_free_gb=round_or_none(disk_free_gb()),
        gpu=gpu,
        gpu_memory_gb=round_or_none(gpu_memory),
        apple_silicon=apple_silicon,
    )


def round_or_none(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None


# ---------------------------------------------------------------------------
# Which model fits?
# ---------------------------------------------------------------------------


@dataclass
class ModelOption:
    name: str  # Ollama model name
    size_gb: float  # download size
    needs_memory_gb: float  # memory to run it comfortably
    about: str


# Smallest first. needs_memory_gb includes room for the system and other apps.
CHAT_MODELS = [
    ModelOption("llama3.2:1b", 1.3, 4, "very small and fast; simple answers"),
    ModelOption("llama3.2", 2.0, 8, "small and fast; good for most documents; supports tools"),
    ModelOption("qwen2.5:7b", 4.7, 16, "clearly better answers; many languages; supports tools"),
    ModelOption("qwen2.5:14b", 9.0, 32, "best answers here; needs a strong computer"),
]
EMBED_MODEL = ModelOption("nomic-embed-text", 0.3, 1, "turns text into searchable numbers")
DISK_MARGIN_GB = 2.0  # keep some space free after downloading


@dataclass
class Recommendation:
    model: str
    reason: str
    options: list[dict] = field(default_factory=list)  # every model, with "fits"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def usable_memory(specs: Specs) -> float | None:
    """How much memory a model can use, in "normal memory" terms.

    A graphics card runs models much faster and needs no room for the system,
    so each GB of its own memory counts double (8 GB card ~ 16 GB of RAM).
    """
    if specs.gpu_memory_gb:
        return max(specs.memory_gb or 0, specs.gpu_memory_gb * 2)
    return specs.memory_gb


def recommend(specs: Specs) -> Recommendation:
    """Pick the biggest chat model that fits the memory and the free disk space."""
    memory = usable_memory(specs)
    disk = specs.disk_free_gb
    warnings = []

    def fits(option: ModelOption) -> bool:
        # 10% slack: a "16 GB" computer reports about 15.5 GB.
        enough_memory = memory is None or memory >= option.needs_memory_gb * 0.9
        needed_disk = option.size_gb + EMBED_MODEL.size_gb + DISK_MARGIN_GB
        enough_disk = disk is None or disk >= needed_disk
        return enough_memory and enough_disk

    fitting = [option for option in CHAT_MODELS if fits(option)]
    if memory is None:
        # Can't tell: the safe middle choice.
        chosen = CHAT_MODELS[1]
        reason = "Couldn't read this computer's memory, so this is the safe all-round choice."
    elif not fitting:
        chosen = CHAT_MODELS[0]
        reason = "This is the smallest model; it may still be slow on this computer."
        warnings.append(
            f"Only {memory:.0f} GB of memory: answers will be slow. "
            "Close other apps while chatting."
        )
    else:
        chosen = fitting[-1]
        where = (
            f"{specs.gpu_memory_gb:.0f} GB graphics memory"
            if specs.gpu_memory_gb and specs.gpu_memory_gb * 2 > (specs.memory_gb or 0)
            else f"{specs.memory_gb:.0f} GB memory"
        )
        reason = f"The best model that runs well with {where}."
        if chosen.name == "qwen2.5:14b" and not (specs.gpu_memory_gb or specs.apple_silicon):
            # Plenty of RAM but no fast graphics: big models get slow.
            chosen = CHAT_MODELS[2]
            reason = (
                f"With {specs.memory_gb:.0f} GB memory but no graphics card, this is the best "
                "balance of quality and speed."
            )

    if disk is not None:
        needed = chosen.size_gb + EMBED_MODEL.size_gb + DISK_MARGIN_GB
        if disk < needed:
            warnings.append(
                f"Only {disk:.1f} GB free disk space; about {needed:.1f} GB is needed. "
                "Free up some space first."
            )

    options = [
        {**asdict(option), "fits": fits(option), "recommended": option.name == chosen.name}
        for option in CHAT_MODELS
    ]
    return Recommendation(model=chosen.name, reason=reason, options=options, warnings=warnings)


# ---------------------------------------------------------------------------
# Ollama: installed? running? how to get it?
# ---------------------------------------------------------------------------

INSTALL_STEPS = {
    "Windows": {
        "download": "https://ollama.com/download/windows",
        "steps": [
            "Download OllamaSetup.exe from the link and run it.",
            "Ollama starts by itself after installing (look for the llama icon near the clock).",
        ],
        "command": "winget install Ollama.Ollama",
    },
    "Darwin": {
        "download": "https://ollama.com/download/mac",
        "steps": [
            "Download Ollama for macOS from the link and open the .zip.",
            "Move Ollama to Applications and open it once (a llama icon appears in the menu bar).",
        ],
        "command": "brew install ollama",
    },
    "Linux": {
        "download": "https://ollama.com/download/linux",
        "steps": ["Run the install command below in a terminal. It asks for your password."],
        "command": "curl -fsSL https://ollama.com/install.sh | sh",
    },
}


def find_ollama() -> str | None:
    """Path of the Ollama program, or None if it isn't installed."""
    found = shutil.which("ollama")
    if found:
        return found
    candidates = [
        Path("/Applications/Ollama.app"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
        Path("/usr/local/bin/ollama"),
    ]
    for candidate in candidates:
        if str(candidate) not in (".", "") and candidate.exists():
            return str(candidate)
    return None


def start_ollama() -> bool:
    """Start Ollama in the background. Returns False if it isn't installed."""
    path = find_ollama()
    if path is None:
        return False
    if path.endswith(".app"):
        command = ["open", "-a", "Ollama"]
    else:
        command = [path, "serve"]
    options = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if platform.system() == "Windows":
        options["creationflags"] = 0x00000008 | 0x00000200  # detached, own process group
    else:
        options["start_new_session"] = True  # keeps running after the app closes
    subprocess.Popen(command, **options)
    return True


def install_help(system: str | None = None) -> dict:
    return INSTALL_STEPS.get(system or platform.system(), INSTALL_STEPS["Linux"])
