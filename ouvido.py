"""Captura de microfone, wake word, gravacao com VAD e transcricao (faster-whisper).

Um unico InputStream fica aberto o tempo todo e alimenta tudo (wake word e gravacao),
entao nao ha atraso de abrir/fechar o microfone entre "hey jarvis" e a sua pergunta.
"""
import queue
import re
import threading
import time
import unicodedata
from collections import deque

import keyboard
import numpy as np
import sounddevice as sd

import config as cfg

try:
    import webrtcvad
except ImportError:  # cai para o calculo de energia (RMS)
    webrtcvad = None

# Frases que o Whisper "alucina" em silencio/ruido.
_ALUCINACOES = (
    "legendas pela comunidade", "obrigado por assistir", "inscreva-se", "tchau tchau",
    "amara.org", "transcricao e legendas", "e ai pessoal", "ate a proxima",
)


def _norm(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto)
    sem = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"[^\w\s]", "", sem.lower()).strip()


def _tom(freqs: list[float], ms: int, volume: float = 0.18, taxa: int = 44100) -> np.ndarray:
    """Gera uma sequencia de tons curtos com fade in/out (sem estalos)."""
    partes = []
    n = int(taxa * ms / 1000)
    t = np.arange(n) / taxa
    fade = np.minimum(1.0, np.minimum(np.arange(n) / (0.008 * taxa), (n - np.arange(n)) / (0.02 * taxa)))
    for f in freqs:
        partes.append(np.sin(2 * np.pi * f * t) * volume * fade)
    return np.concatenate(partes).astype(np.float32)


class Ouvido:
    def __init__(self, usar_wakeword: bool = True, log=print) -> None:
        self._log = log
        self._q: queue.Queue = queue.Queue(maxsize=250)
        self._tecla = threading.Event()
        self._stream: sd.InputStream | None = None
        self.whisper = None
        self.whisper_info = ""
        self._oww = None
        self.wakeword_ativo = False
        self.hotkey_ativo = False
        self._vad = webrtcvad.Vad(cfg.VAD_AGRESSIVIDADE) if webrtcvad else None

        self._lock_whisper = threading.Lock()
        self._th_whisper: threading.Thread | None = None
        # O Whisper NAO e carregado aqui: ele so fica na VRAM enquanto o Jarvis esta acordado.
        if usar_wakeword:
            self._carregar_wakeword()
        # O atalho global e o stream do microfone sao criados em iniciar(), na thread principal.

    # ------------------------------------------------------- inicializacao
    # ------------------------------------------------ ciclo de vida do Whisper
    @property
    def whisper_carregado(self) -> bool:
        return self.whisper is not None

    def carregar_whisper(self) -> None:
        with self._lock_whisper:
            if self.whisper is None:
                self._carregar_whisper()

    def precarregar_whisper(self) -> None:
        """Comeca a carregar o Whisper em segundo plano (esconde a latencia enquanto voce fala)."""
        if self.whisper is None and (self._th_whisper is None or not self._th_whisper.is_alive()):
            self._th_whisper = threading.Thread(target=self._precarregar_seguro, daemon=True, name="whisper-load")
            self._th_whisper.start()

    def _precarregar_seguro(self) -> None:
        try:
            self.carregar_whisper()
        except Exception as e:  # sera tentado de novo, de forma sincrona, em garantir_whisper()
            self._log(f"[aviso] carga do Whisper falhou: {str(e)[:100]}")

    def garantir_whisper(self) -> None:
        if self._th_whisper is not None:
            self._th_whisper.join()
        self.carregar_whisper()

    def descarregar_whisper(self) -> None:
        """Libera o Whisper da VRAM (sobra so o contexto CUDA, ~150 MB)."""
        if self._th_whisper is not None:
            self._th_whisper.join()
            self._th_whisper = None
        with self._lock_whisper:
            self.whisper = None
        import gc

        gc.collect()

    def _carregar_whisper(self) -> None:
        from faster_whisper import WhisperModel

        tentativas = [(cfg.WHISPER_DISPOSITIVO, cfg.WHISPER_PRECISAO)]
        if cfg.WHISPER_DISPOSITIVO != "cpu":
            tentativas.append(("cpu", "int8"))
        ultimo_erro = None
        for dispositivo, precisao in tentativas:
            try:
                try:  # cache local primeiro: inicia mais rapido e funciona offline
                    modelo = WhisperModel(cfg.WHISPER_MODELO, device=dispositivo,
                                          compute_type=precisao, local_files_only=True)
                except Exception:
                    modelo = WhisperModel(cfg.WHISPER_MODELO, device=dispositivo, compute_type=precisao)
                # Aquecimento: forca a inferencia real (detecta DLL CUDA ausente agora, nao na 1a fala)
                ruido = (np.random.randn(cfg.TAXA) * 0.01).astype(np.float32)
                list(modelo.transcribe(ruido, language=cfg.IDIOMA, vad_filter=False)[0])
                self.whisper = modelo
                self.whisper_info = f"{cfg.WHISPER_MODELO} em {dispositivo}/{precisao}"
                return
            except Exception as e:
                ultimo_erro = e
                self._log(f"[aviso] Whisper em {dispositivo}/{precisao} falhou: {str(e)[:120]}")
        raise RuntimeError(f"Nao foi possivel carregar o Whisper: {ultimo_erro}")

    def _carregar_wakeword(self) -> None:
        try:
            from openwakeword.model import Model

            self._oww = Model(wakeword_models=[cfg.WAKEWORD], inference_framework="onnx")
            self.wakeword_ativo = True
        except Exception as e:
            self._log(f"[aviso] Wake word indisponivel ({str(e)[:100]}). Use {cfg.TECLA_ATIVACAO}.")

    def _registrar_atalho(self) -> None:
        try:
            keyboard.add_hotkey(cfg.TECLA_ATIVACAO, self._tecla.set)
            self.hotkey_ativo = True
        except Exception as e:
            self._log(f"[aviso] Atalho {cfg.TECLA_ATIVACAO} indisponivel: {str(e)[:100]}")

    # ------------------------------------------------------------- stream
    def _callback(self, indata, frames, tempo, status) -> None:
        bloco = indata[:, 0].copy()
        try:
            self._q.put_nowait(bloco)
        except queue.Full:  # descarta o mais antigo: preferimos audio recente
            try:
                self._q.get_nowait()
                self._q.put_nowait(bloco)
            except queue.Empty:
                pass

    def iniciar(self) -> None:
        """Abre o microfone e registra o atalho. Chame na thread principal."""
        self._registrar_atalho()
        self._stream = sd.InputStream(
            samplerate=cfg.TAXA, channels=1, dtype="int16", blocksize=cfg.BLOCO,
            device=cfg.MICROFONE, callback=self._callback,
        )
        self._stream.start()

    def fechar(self) -> None:
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def _limpar_fila(self) -> None:
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    # ------------------------------------------------------- ativacao
    def tecla_pressionada(self) -> bool:
        return self._tecla.is_set()

    def ativar(self) -> None:
        """Forca a proxima esperar_ativacao() a retornar imediatamente."""
        self._tecla.set()

    def _resetar_wakeword(self) -> None:
        if self._oww is not None and hasattr(self._oww, "reset"):
            self._oww.reset()

    def _detectou_wakeword(self, bloco: np.ndarray) -> bool:
        if self._oww is None:
            return False
        pontos = self._oww.predict(bloco)
        return pontos.get(cfg.WAKEWORD, 0.0) >= cfg.WAKEWORD_LIMIAR

    def checar_wakeword_pendente(self) -> bool:
        """Usado enquanto o Jarvis fala: consome o audio acumulado procurando o wake word."""
        if self._oww is None:
            self._limpar_fila()
            return False
        achou = False
        try:
            while True:
                if self._detectou_wakeword(self._q.get_nowait()):
                    achou = True
        except queue.Empty:
            pass
        if achou:
            self._resetar_wakeword()
        return achou

    def esperar_ativacao(self, timeout: float | None = None) -> str | None:
        """Bloqueia ate o wake word ou o atalho. Retorna 'wakeword', 'tecla' ou None (timeout)."""
        self._limpar_fila()
        self._resetar_wakeword()
        limite = None if timeout is None else time.monotonic() + timeout
        while True:
            if limite is not None and time.monotonic() > limite:
                return None
            if self._tecla.is_set():
                self._tecla.clear()
                return "tecla"
            try:
                bloco = self._q.get(timeout=0.1)
            except queue.Empty:
                continue
            if self._detectou_wakeword(bloco):
                self._resetar_wakeword()
                return "wakeword"

    # --------------------------------------------------------- gravacao
    def _eh_fala(self, bloco: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(bloco.astype(np.float32) ** 2)))
        if self._vad is None:
            return rms >= cfg.LIMIAR_RMS_SEM_VAD
        if rms < cfg.RMS_MINIMO:
            return False
        bruto = bloco.tobytes()
        passo = 640  # 20 ms de int16 a 16 kHz
        votos = sum(
            self._vad.is_speech(bruto[i:i + passo], cfg.TAXA)
            for i in range(0, len(bruto) - passo + 1, passo)
        )
        return votos >= 2

    def gravar_fala(self, espera_inicio: float | None = None, manter_fila: bool = False,
                    ignorar_blocos: int = 0) -> np.ndarray | None:
        """Grava ate o usuario terminar de falar. Retorna float32 mono 16 kHz, ou None.

        espera_inicio: quanto esperar pelo inicio da fala (padrao: cfg.ESPERA_INICIO_S).
        manter_fila:   nao descarta o audio ja capturado. Usado apos o wake word, para nao perder o
                       comeco da frase de quem fala "hey jarvis, que horas sao" de uma vez.
        ignorar_blocos: descarta os N primeiros blocos (80 ms cada), onde fica o bip de ativacao.
        """
        espera = cfg.ESPERA_INICIO_S if espera_inicio is None else espera_inicio
        ms_bloco = 1000 * cfg.BLOCO / cfg.TAXA
        blocos_silencio = int(cfg.SILENCIO_FIM_MS / ms_bloco)
        blocos_inicio = max(1, int(cfg.INICIO_FALA_MS / ms_bloco))
        pre = deque(maxlen=max(1, int(cfg.PRE_ROLL_MS / ms_bloco)))
        gravado: list[np.ndarray] = []
        falando = False
        seguidos = 0
        silencio = 0
        inicio = time.monotonic()
        inicio_fala = inicio

        if not manter_fila:
            self._limpar_fila()
        for _ in range(ignorar_blocos):
            try:
                self._q.get(timeout=0.3)
            except queue.Empty:
                break
        inicio = time.monotonic()
        while True:
            agora = time.monotonic()
            if self._tecla.is_set():       # apertar o atalho de novo encerra/cancela
                self._tecla.clear()
                break
            if not falando and agora - inicio > espera:
                return None
            if falando and agora - inicio_fala > cfg.MAX_GRAVACAO_S:
                break
            try:
                bloco = self._q.get(timeout=0.2)
            except queue.Empty:
                continue

            fala = self._eh_fala(bloco)
            if not falando:
                pre.append(bloco)
                seguidos = seguidos + 1 if fala else 0
                if seguidos >= blocos_inicio:
                    falando = True
                    inicio_fala = agora
                    gravado = list(pre)
            else:
                gravado.append(bloco)
                silencio = 0 if fala else silencio + 1
                if silencio >= blocos_silencio:
                    break

        if not falando:
            return None
        return np.concatenate(gravado).astype(np.float32) / 32768.0

    # ----------------------------------------------------- transcricao
    def transcrever(self, audio: np.ndarray) -> str:
        self.garantir_whisper()
        segmentos, _ = self.whisper.transcribe(
            audio,
            language=cfg.IDIOMA,
            beam_size=cfg.WHISPER_BEAM,
            temperature=0.0,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 300},
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            initial_prompt=cfg.WHISPER_PROMPT_INICIAL,
        )
        texto = " ".join(s.text.strip() for s in segmentos).strip()
        norm = _norm(texto)
        if not norm:
            return ""
        prompt_norm = _norm(cfg.WHISPER_PROMPT_INICIAL)
        # So descarta se for um eco LONGO do prompt; frases curtas ("que horas sao") sao pedidos validos.
        eco_do_prompt = len(norm) >= 0.5 * len(prompt_norm) and norm in prompt_norm
        if any(a in norm for a in _ALUCINACOES) or eco_do_prompt:
            return ""  # ecoou o prompt inicial ou alucinou em ruido
        return texto

    # -------------------------------------------------------------- bips
    @staticmethod
    def _tocar_tom(onda: np.ndarray, bloquear: bool) -> None:
        try:
            sd.play(onda, 44100, blocking=bloquear)
        except Exception:
            pass

    def bip_ativacao(self, bloquear: bool = True) -> None:
        """Dois tons subindo: 'pode falar'. Com bloquear=False nao atrasa a gravacao."""
        self._tocar_tom(_tom([784, 1175], 70), bloquear=bloquear)

    def bip_escuta(self) -> None:
        """Tom unico e discreto: 'continuo ouvindo' (janela de conversa, sem precisar do wake word)."""
        self._tocar_tom(_tom([698], 45, volume=0.08), bloquear=True)

    def bip_fim(self) -> None:
        """Tom curto descendo: 'entendi, processando'."""
        self._tocar_tom(_tom([880, 660], 55, volume=0.12), bloquear=False)
