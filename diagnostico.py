"""Diagnostico de audio: lista dispositivos e mostra o nivel do microfone em tempo real.

    python diagnostico.py

Fale normalmente durante os 8 segundos. Use a leitura para ajustar em config.py:
  - RMS_MINIMO       (deve ficar acima do ruido de fundo e abaixo da sua fala)
  - VAD_AGRESSIVIDADE
  - MICROFONE        (indice do dispositivo certo, se o padrao nao for o desejado)
"""
import time

import config as cfg

cfg.preparar_ambiente()

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402

try:
    import webrtcvad
except ImportError:
    webrtcvad = None


def main() -> None:
    print("=== Dispositivos de entrada ===")
    padrao = sd.default.device[0]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            marca = "  <- padrao" if i == padrao else ""
            print(f"[{i}] {d['name']} ({d['hostapi']}){marca}")

    vad = webrtcvad.Vad(cfg.VAD_AGRESSIVIDADE) if webrtcvad else None
    print(f"\nWebRTC VAD: {'ok' if vad else 'indisponivel (usando RMS)'}")
    print(f"RMS_MINIMO atual: {cfg.RMS_MINIMO}\n")
    print("=== Nivel do microfone (8s) - fale agora ===")

    maximos, ruido = [], []
    fim = time.time() + 8
    with sd.InputStream(samplerate=cfg.TAXA, channels=1, dtype="int16", blocksize=cfg.BLOCO,
                        device=cfg.MICROFONE) as fluxo:
        while time.time() < fim:
            bloco, _ = fluxo.read(cfg.BLOCO)
            bloco = bloco[:, 0]
            rms = float(np.sqrt(np.mean(bloco.astype(np.float32) ** 2)))
            fala = False
            if vad:
                b = bloco.tobytes()
                fala = sum(vad.is_speech(b[i:i + 640], cfg.TAXA) for i in range(0, len(b) - 639, 640)) >= 2
            (maximos if fala else ruido).append(rms)
            barra = "#" * min(60, int(rms / 60))
            print(f"\r{rms:7.0f} {'FALA ' if fala else '     '} {barra:<60}", end="", flush=True)
    print()
    if ruido:
        print(f"\nRuido de fundo tipico (RMS): {np.percentile(ruido, 90):.0f}")
    if maximos:
        print(f"Sua fala tipica (RMS):       {np.median(maximos):.0f}")
    else:
        print("Nenhuma fala detectada: aumente o ganho do microfone no Windows ou escolha outro MICROFONE.")


if __name__ == "__main__":
    main()
