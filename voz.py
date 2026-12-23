"""Sintese de fala (Edge-TTS) e reproducao (Pygame) em pipeline, com interrupcao.

Fluxo: adicionar(frase) -> [thread de sintese] -> [thread de reproducao].
Enquanto uma frase toca, a proxima ja esta sendo sintetizada, entao a fala sai
quase continua mesmo com o LLM ainda gerando o resto da resposta.
Se o edge-tts falhar (sem internet), cai para a voz offline do Windows (SAPI),
caso exista uma voz em portugues instalada.
"""
import asyncio
import io
import queue
import re
import threading
import time

import edge_tts
import pygame

import config as cfg

_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF️‍]+"
)


_UNIDADES = [
    (r"\bkm/h\b", " quilômetros por hora"), (r"\bm/s\b", " metros por segundo"),
    (r"\bmph\b", " milhas por hora"), (r"\bkm\b", " quilômetros"), (r"\bkg\b", " quilos"),
    (r"\bGB\b", " gigabytes"), (r"\bMB\b", " megabytes"), (r"\bGHz\b", " gigahertz"),
]


def limpar_para_fala(texto: str) -> str:
    """Remove o que o TTS leria em voz alta de forma estranha (markdown, links, emojis)."""
    t = re.sub(r"```.*?```", " ", texto, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = _EMOJI.sub("", t)
    t = re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s+", "", t, flags=re.M)
    t = t.replace("%", " por cento").replace("°C", " graus").replace("&", " e ")
    # Ponto decimal estilo ingles (3.5) vira virgula, senao o TTS leria "tres ponto cinco".
    # Grupos de 3 digitos (490.484) sao ambiguos e ficam como estao: o prompt pede virgula decimal.
    t = re.sub(r"(?<=\d)\.(?=\d{1,2}(?!\d))", ",", t)
    for padrao, falado in _UNIDADES:
        t = re.sub(padrao, falado, t)
    t = re.sub(r"[*_#>~|\\]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class Voz:
    def __init__(self) -> None:
        pygame.mixer.init()
        self._cond = threading.Condition()
        self._geracao = 0          # incrementa a cada parar(); descarta trabalho antigo
        self._pendentes = 0        # frases enfileiradas e ainda nao concluidas
        self._q_texto: queue.Queue = queue.Queue()
        self._q_audio: queue.Queue = queue.Queue(maxsize=3)
        self._loop = asyncio.new_event_loop()
        self._sapi = None          # None = nao tentou, False = indisponivel
        threading.Thread(target=self._trabalho_sintese, daemon=True, name="tts-sintese").start()
        threading.Thread(target=self._trabalho_reproducao, daemon=True, name="tts-play").start()

    # ----------------------------------------------------------------- API
    @property
    def falando(self) -> bool:
        return self._pendentes > 0

    def adicionar(self, texto: str) -> bool:
        """Enfileira uma frase para ser falada. Retorna False se nao havia nada a falar."""
        limpo = limpar_para_fala(texto)
        if not re.search(r"\w", limpo):
            return False
        with self._cond:
            self._pendentes += 1
            gen = self._geracao
        self._q_texto.put((gen, limpo))
        return True

    def esperar(self, timeout: float | None = None) -> bool:
        """Bloqueia ate tudo ter sido falado (ou parar() ser chamado)."""
        with self._cond:
            return self._cond.wait_for(lambda: self._pendentes == 0, timeout)

    def falar(self, texto: str) -> None:
        if self.adicionar(texto):
            self.esperar()

    def parar(self) -> None:
        """Interrompe a fala atual e descarta tudo que estava na fila."""
        with self._cond:
            self._geracao += 1
            self._pendentes = 0
            self._cond.notify_all()
        for fila in (self._q_texto, self._q_audio):
            try:
                while True:
                    fila.get_nowait()
            except queue.Empty:
                pass
        try:
            pygame.mixer.stop()
        except pygame.error:
            pass

    # ------------------------------------------------------------- sintese
    async def _sintetizar_async(self, texto: str) -> bytes:
        com = edge_tts.Communicate(texto, cfg.VOZ, rate=cfg.VELOCIDADE)
        buf = bytearray()
        async for pedaco in com.stream():
            if pedaco["type"] == "audio":
                buf += pedaco["data"]
        if not buf:
            raise RuntimeError("edge-tts nao retornou audio")
        return bytes(buf)

    def _sintetizar(self, texto: str) -> bytes | None:
        for tentativa in range(2):
            try:
                return self._loop.run_until_complete(
                    asyncio.wait_for(self._sintetizar_async(texto), 12)
                )
            except Exception:
                time.sleep(0.2)
        return None

    def _trabalho_sintese(self) -> None:
        asyncio.set_event_loop(self._loop)
        while True:
            gen, texto = self._q_texto.get()
            if gen != self._geracao:
                continue
            audio = self._sintetizar(texto)
            self._q_audio.put((gen, audio, texto))

    # ---------------------------------------------------------- reproducao
    def _trabalho_reproducao(self) -> None:
        while True:
            gen, audio, texto = self._q_audio.get()
            if gen == self._geracao:
                try:
                    if audio:
                        self._tocar(audio, gen)
                    else:
                        self._falar_sapi(texto, gen)
                except Exception:
                    pass
            with self._cond:
                if gen == self._geracao and self._pendentes > 0:
                    self._pendentes -= 1
                    self._cond.notify_all()

    def _tocar(self, audio: bytes, gen: int) -> None:
        # Sound decodifica o MP3 inteiro na memoria. Evitamos mixer.music porque ele faz uma
        # thread nativa do SDL ler de um BytesIO Python durante a reproducao, e isso derrubava
        # o processo (instrucao ilegal / access violation) de forma intermitente.
        som = pygame.mixer.Sound(file=io.BytesIO(audio))
        canal = som.play()
        if canal is None:
            return
        while canal.get_busy() and gen == self._geracao:
            time.sleep(0.02)
        if gen != self._geracao:
            canal.stop()

    def _falar_sapi(self, texto: str, gen: int) -> None:
        """Fallback offline: voz do Windows em portugues, se houver."""
        if self._sapi is None:
            self._sapi = False
            try:
                import comtypes.client

                voz = comtypes.client.CreateObject("SAPI.SpVoice")
                for token in voz.GetVoices():
                    if "portug" in token.GetDescription().lower():
                        voz.Voice = token
                        self._sapi = voz
                        break
            except Exception:
                pass
        if not self._sapi:
            return
        self._sapi.Speak(texto, 1)  # assincrono
        while not self._sapi.WaitUntilDone(30):
            if gen != self._geracao:
                self._sapi.Speak("", 3)  # purge
                return
