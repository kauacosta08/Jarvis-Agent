"""Aquece o cache de arquivos do Windows com os modelos (Whisper e Qwen).

Por que: acordar carrega ~6 GB de modelos do disco. Com os arquivos no cache do Windows (RAM) isso leva ~3-6 s;
com o disco "frio" (primeira vez depois de abrir o programa, ou depois de horas de uso pesado) pode passar de 20 s.
Ler os arquivos de antemao, em segundo plano, nao usa VRAM: o cache e memoria "em espera" que o Windows devolve
na hora se um jogo precisar dela.
"""
import glob
import json
import os
import threading
import time
from pathlib import Path

import config as cfg

_CHUNK = 16 << 20
_lock = threading.Lock()
_ultimo_aquecimento = 0.0
_thread: threading.Thread | None = None


def _arquivo_whisper() -> Path | None:
    base = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface") / "hub"
    achados = glob.glob(str(base / f"models--*faster-whisper-{cfg.WHISPER_MODELO}" / "snapshots" / "*" / "model.bin"))
    return Path(achados[0]) if achados else None


def _arquivo_qwen() -> Path | None:
    """Blob de pesos do modelo do Ollama, achado pelo manifesto (nome:tag)."""
    nome, _, tag = cfg.OLLAMA_MODELO.partition(":")
    raiz = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
    manifesto = raiz / "manifests" / "registry.ollama.ai" / "library" / nome / (tag or "latest")
    try:
        camadas = json.loads(manifesto.read_text(encoding="utf-8"))["layers"]
        digest = next(c["digest"] for c in camadas if c["mediaType"].endswith("image.model"))
    except (OSError, ValueError, KeyError, StopIteration):
        return None
    blob = raiz / "blobs" / digest.replace(":", "-")
    return blob if blob.exists() else None


def _ler(caminho: Path) -> int:
    total = 0
    with open(caminho, "rb", buffering=0) as f:
        while True:
            bloco = f.read(_CHUNK)
            if not bloco:
                return total
            total += len(bloco)


def _baixa_prioridade() -> None:
    try:  # prioridade de CPU abaixo do normal (nao mexe na prioridade de memoria/IO, que manteria o cache vivo)
        import ctypes
        ctypes.windll.kernel32.SetThreadPriority(ctypes.windll.kernel32.GetCurrentThread(), -1)
    except Exception:
        pass


def aquecer(ao_terminar=None, incluir_qwen: bool = True) -> None:
    """Le os modelos para o cache do Windows, em segundo plano. Ignora se ja rodou ha pouco."""
    global _thread, _ultimo_aquecimento
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        if time.monotonic() - _ultimo_aquecimento < cfg.CACHE_DISCO_REAQUECER_S and _ultimo_aquecimento > 0:
            return

        def _run() -> None:
            global _ultimo_aquecimento
            _baixa_prioridade()
            t0 = time.monotonic()
            total = 0
            try:
                for arq in (_arquivo_whisper(), _arquivo_qwen() if incluir_qwen else None):
                    if arq is not None:
                        total += _ler(arq)
            except OSError:
                pass
            _ultimo_aquecimento = time.monotonic()
            if ao_terminar and total:
                ao_terminar(total, time.monotonic() - t0)

        _thread = threading.Thread(target=_run, daemon=True, name="cache-modelos")
        _thread.start()
