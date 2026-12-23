"""Comunicacao com o Ollama: streaming, memoria curta e tool calling.

O texto chega em streaming e e entregue ao TTS frase por frase, entao o Jarvis
comeca a falar enquanto o modelo ainda esta gerando o resto da resposta.
"""
import json
import re
import subprocess
import threading
import time
from typing import Callable

import requests

import config as cfg
import ferramentas
import memoria


class CerebroErro(Exception):
    """Falha de comunicacao com o Ollama (mensagem ja amigavel)."""


_FIM_FRASE = re.compile(r"(?<=[.!?…])\s+|\n+")
_TOOL_CALL_TEXTO = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


class Cerebro:
    def __init__(self) -> None:
        self._http = requests.Session()
        self._turnos: list[list[dict]] = []   # cada turno = mensagens de uma interacao
        self._sistema = self._montar_sistema()
        self.tempo_primeira_frase: float | None = None
        self._th_aquecer: threading.Thread | None = None
        self._th_descarregar: threading.Thread | None = None

    # ------------------------------------------------------- preparacao
    def verificar(self) -> str:
        """Garante que o Ollama esta no ar (tenta inicia-lo) e que o modelo existe."""
        if not self._ollama_no_ar():
            try:
                subprocess.Popen(["ollama", "serve"], creationflags=0x08000000,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                raise CerebroErro("Ollama não está instalado ou não está no PATH.")
            for _ in range(30):
                time.sleep(0.5)
                if self._ollama_no_ar():
                    break
            else:
                raise CerebroErro("O Ollama não respondeu em http://localhost:11434.")
        modelos = [m["name"] for m in self._http.get(f"{cfg.OLLAMA_URL}/api/tags", timeout=5).json()["models"]]
        if not any(m == cfg.OLLAMA_MODELO or m.startswith(cfg.OLLAMA_MODELO + ":") for m in modelos):
            raise CerebroErro(f"Modelo ausente. Rode: ollama pull {cfg.OLLAMA_MODELO}")
        return cfg.OLLAMA_MODELO

    def _ollama_no_ar(self) -> bool:
        try:
            return self._http.get(cfg.OLLAMA_URL, timeout=2).ok
        except requests.RequestException:
            return False

    def aquecer(self) -> float:
        """Carrega o modelo na VRAM e prepara o cache do prompt (mesmas opcoes das chamadas reais)."""
        t0 = time.monotonic()
        payload = self._payload([self._sistema, {"role": "user", "content": "oi"}])
        payload["options"] = {**cfg.OLLAMA_OPCOES, "num_predict": 1}
        payload["stream"] = False
        try:  # requests.post (e nao self._http): pode rodar em thread enquanto a sessao principal e usada
            requests.post(f"{cfg.OLLAMA_URL}/api/chat", json=payload, timeout=180).raise_for_status()
        except requests.RequestException as e:
            raise CerebroErro(f"Falha ao carregar o modelo: {e}")
        return time.monotonic() - t0

    def aquecer_em_segundo_plano(self) -> None:
        """Dispara o carregamento do modelo sem bloquear (usado ao acordar)."""
        if self._th_aquecer is not None and self._th_aquecer.is_alive():
            return

        anterior = self._th_descarregar   # mantem a ordem: descarregar -> carregar

        def _run() -> None:
            if anterior is not None:
                anterior.join(timeout=120)
            try:
                self.aquecer()
            except CerebroErro:
                pass  # a primeira pergunta tentara de novo e mostrara o erro

        self._th_aquecer = threading.Thread(target=_run, daemon=True, name="ollama-aquecer")
        self._th_aquecer.start()

    def descarregar(self, esperar: bool = False) -> None:
        """Tira o modelo da VRAM (libera ~9 GB com o qwen3:14b). Ele volta sozinho no proximo uso.

        Roda em segundo plano (o Jarvis continua ouvindo) e sempre DEPOIS de um carregamento
        que ainda esteja em andamento: se o pedido de descarga chegasse antes, o Ollama o
        ignoraria e o modelo ficaria preso na VRAM.
        """
        anterior = self._th_aquecer

        def _run() -> None:
            if anterior is not None:
                anterior.join(timeout=120)
            try:
                requests.post(f"{cfg.OLLAMA_URL}/api/generate",
                              json={"model": cfg.OLLAMA_MODELO, "keep_alive": 0}, timeout=15)
            except requests.RequestException:
                pass

        self._th_descarregar = threading.Thread(target=_run, daemon=True, name="ollama-descarregar")
        self._th_descarregar.start()
        if esperar:
            self._th_descarregar.join(timeout=130)

    # ----------------------------------------------------------- memoria
    @staticmethod
    def _montar_sistema() -> dict:
        """Prompt do sistema + notas pessoais (relidas a cada resposta: vale a edicao manual do arquivo e o "lembra que")."""
        return {"role": "system", "content": cfg.prompt_sistema() + memoria.bloco_prompt()}

    def esquecer(self) -> None:
        """Limpa a conversa recente (as ultimas interacoes). NAO apaga as notas pessoais (memoria.py)."""
        self._turnos.clear()

    def _mensagens(self, turno_atual: list[dict]) -> list[dict]:
        historico = [m for turno in self._turnos for m in turno]
        return [self._sistema, *historico, *turno_atual]

    # --------------------------------------------------------- conversa
    def _payload(self, mensagens: list[dict]) -> dict:
        return {
            "model": cfg.OLLAMA_MODELO,
            "messages": mensagens,
            "tools": ferramentas.esquemas(),
            "stream": True,
            "think": cfg.OLLAMA_PENSAR,
            "keep_alive": cfg.OLLAMA_KEEP_ALIVE,
            "options": cfg.OLLAMA_OPCOES,
        }

    def responder(self, texto: str, ao_falar: Callable[[str], None],
                  cancelar: Callable[[], bool] = lambda: False,
                  ao_usar_ferramenta: Callable[[str, dict, str], None] | None = None) -> str:
        """Processa uma fala do usuario. Chama ao_falar(frase) a cada frase pronta.

        Retorna o texto completo falado. `cancelar()` permite interromper no meio.
        """
        self.tempo_primeira_frase = None
        t0 = time.monotonic()
        if self._th_descarregar is not None:   # nao deixa uma descarga atrasada derrubar esta resposta
            self._th_descarregar.join(timeout=130)

        def emitir(frase: str) -> None:
            if self.tempo_primeira_frase is None:
                self.tempo_primeira_frase = time.monotonic() - t0
            ao_falar(frase)

        turno: list[dict] = [{"role": "user", "content": texto}]
        falado: list[str] = []
        self._sistema = self._montar_sistema()   # inclui as notas pessoais atuais

        # Notas pessoais: comandos falados deterministicos ("lembra que...", "o que voce sabe sobre mim", "esquece que...").
        # Ficam fora do alcance do LLM de proposito (ver memoria.py).
        resposta_nota = memoria.comando(texto)
        if resposta_nota is not None:
            emitir(resposta_nota)
            turno.append({"role": "assistant", "content": resposta_nota})
            self._guardar(turno)
            return resposta_nota

        # Atalho: comandos curtos e inequivocos nao precisam do LLM (instantaneo e confiavel).
        direto = ferramentas.comando_direto(texto)
        if direto:
            nome, args = direto
            resposta = ferramentas.executar(nome, args)
            if ao_usar_ferramenta:
                ao_usar_ferramenta(nome, args, resposta)
            emitir(resposta)
            turno.append({"role": "assistant", "content": resposta})
            self._guardar(turno)
            return resposta

        # Arquivos (pasta Jarvis): acoes locais deterministicas, sem depender do modelo "lembrar" de chamar a ferramenta.
        arq = ferramentas.intencao_arquivo(texto)
        forcada = None                       # (ferramenta, args) a executar antes de o LLM responder
        if arq:
            nome_arq, args_arq = arq
            resposta = None
            if nome_arq == "recusar":
                resposta = "Por segurança eu não apago arquivos. Se quiser, abro a pasta Jarvis para você apagar."
            elif nome_arq == "criar_arquivo" and re.search(
                    r"(?i)\b(?:[aá]rea de trabalho|desktop|downloads?|disco|pendrive)\b|\b[a-z]:\\", texto):
                resposta = "Eu só salvo arquivos na pasta Jarvis, dentro de Documentos. Peça de novo sem o local que eu salvo lá."
            elif nome_arq in ("criar_arquivo", "acrescentar_ao_arquivo"):
                dados = self._extrair_arquivo(texto, nome_arq)
                if dados is None:
                    resposta = "Não entendi o que escrever no arquivo. Pode repetir?"
                else:
                    args_arq = dados
                    if nome_arq == "criar_arquivo" and "." not in args_arq["nome"]:
                        for rx, ext in ((r"markdown|\bmd\b", ".md"), (r"\bcsv\b|planilha", ".csv"), (r"\bjson\b", ".json"),
                                        (r"\bhtml\b|p[áa]gina", ".html"), (r"python|\bscript\b|\bpy\b", ".py")):
                            if re.search(rx, texto, re.I):
                                args_arq["nome"] += ext
                                break
            if resposta is None and nome_arq in ("ler_arquivo",):
                forcada = (nome_arq, args_arq)
            elif resposta is None:
                resposta = ferramentas.executar(nome_arq, args_arq)
                if ao_usar_ferramenta:
                    ao_usar_ferramenta(nome_arq, args_arq, resposta)
                resposta = re.sub(r"^Erro ao executar \w+: ", "", resposta)
            if resposta is not None:
                emitir(resposta)
                turno.append({"role": "assistant", "content": resposta})
                self._guardar(turno)
                return resposta

        def avisar_espera(nome: str) -> None:
            if nome == "pesquisar_web" and not falado:
                falado.append("Um instante.")
                emitir("Um instante.")

        # Pesquisa de informacao atual: a chamada e forcada (o modelo as vezes inventa a resposta).
        # Monta a troca assistant->tool sinteticamente e o LLM so resume o resultado real.
        pesquisa = ferramentas.intencao_pesquisa(texto)
        if pesquisa:
            avisar_espera("pesquisar_web")
            resultado = ferramentas.executar("pesquisar_web", pesquisa)
            if ao_usar_ferramenta:
                ao_usar_ferramenta("pesquisar_web", pesquisa, resultado)
            turno.append({"role": "assistant", "content": "",
                          "tool_calls": [{"function": {"name": "pesquisar_web", "arguments": pesquisa}}]})
            turno.append({"role": "tool", "tool_name": "pesquisar_web", "content": resultado})

        if forcada:
            f_nome, f_args = forcada
            f_res = ferramentas.executar(f_nome, f_args)
            if ao_usar_ferramenta:
                ao_usar_ferramenta(f_nome, f_args, f_res)
            turno.append({"role": "assistant", "content": "",
                          "tool_calls": [{"function": {"name": f_nome, "arguments": f_args}}]})
            turno.append({"role": "tool", "tool_name": f_nome, "content": f_res})

        frases_modelo = [0]
        pesquisou = [bool(pesquisa)]
        ofereceu = [False]

        def falar_frase(f: str) -> None:
            # O Qwen as vezes solta ideogramas chineses no meio da frase; o TTS em portugues os leria mal.
            f = re.sub(r"[　-〿㐀-䶿一-鿿＀-￯]+", "", f).strip()
            if not f:
                return
            # "Quer que eu pesquise?" nunca e dita: se o modelo oferece, a pesquisa e feita (abaixo).
            if not pesquisou[0] and ferramentas.eh_oferta_de_pesquisa(f):
                ofereceu[0] = True
                return
            frases_modelo[0] += 1
            falado.append(f)
            emitir(f)

        def parar_stream() -> bool:  # cancelamento externo OU limite de frases atingido
            return cancelar() or frases_modelo[0] >= cfg.MAX_FRASES

        for volta in range(cfg.MAX_ITERACOES_FERRAMENTA):
            conteudo, chamadas, cancelado = self._transmitir(
                self._mensagens(turno), falar_frase, parar_stream
            )
            msg: dict = {"role": "assistant", "content": conteudo}
            if chamadas:
                msg["tool_calls"] = chamadas
            turno.append(msg)
            if cancelado:
                break
            if not chamadas:
                if ofereceu[0] and not pesquisou[0]:
                    # O modelo ofereceu pesquisar em vez de pesquisar: faz a pesquisa e deixa-o responder.
                    ofereceu[0] = False
                    chamadas = [{"function": {"name": "pesquisar_web",
                                              "arguments": ferramentas.pesquisa_forcada(texto)}}]
                    msg["tool_calls"] = chamadas
                else:
                    break
            for ch in chamadas:
                nome = ch["function"]["name"]
                args = ch["function"].get("arguments") or {}
                if nome == "pesquisar_web":
                    pesquisou[0] = True
                avisar_espera(nome)
                resultado = ferramentas.executar(nome, args)
                if ao_usar_ferramenta:
                    ao_usar_ferramenta(nome, args if isinstance(args, dict) else {}, resultado)
                turno.append({"role": "tool", "tool_name": nome, "content": resultado})
        else:
            # Estourou as voltas de ferramenta sem resposta final.
            emitir("Não consegui concluir isso agora.")
            falado.append("Não consegui concluir isso agora.")

        if not falado:
            emitir("Pronto.")
            falado.append("Pronto.")
            turno.append({"role": "assistant", "content": "Pronto."})

        self._guardar(turno)
        return " ".join(falado)

    def _extrair_arquivo(self, texto: str, acao: str) -> dict | None:
        """Pede ao LLM so os DADOS (nome e conteudo) em JSON garantido por schema; a ferramenta roda no codigo.

        O Qwen 7B nao chama as ferramentas de arquivo sozinho (diz "criei" e nao cria). Com saida
        estruturada ele nao tem como fingir.
        """
        existentes = ""
        if acao == "acrescentar_ao_arquivo":
            try:
                nomes = [a.name for a in ferramentas._pasta_jarvis().iterdir() if a.is_file()]
            except OSError:
                nomes = []
            existentes = " Arquivos existentes: " + ("; ".join(nomes[:30]) or "nenhum") + "."
            instrucao = ("nome = o arquivo existente a que o usuario se refere (um dos existentes). "
                         "conteudo = SOMENTE o texto novo a acrescentar (ex.: 'manteiga'), sem explicacoes.")
        else:
            instrucao = ("nome = nome curto do arquivo, sem extensao e sem caminho (ex.: 'lista de compras'; use .md "
                         "na ponta apenas se pedirem markdown). conteudo = o texto COMPLETO do arquivo: use os itens "
                         "ditados pelo usuario, um por linha; se ele pediu para voce escrever algo (ideias, poema, "
                         "resumo, texto), escreva voce mesmo o conteudo completo e util.")
        schema = {"type": "object", "properties": {"nome": {"type": "string"}, "conteudo": {"type": "string"}},
                  "required": ["nome", "conteudo"]}
        payload = {
            "model": cfg.OLLAMA_MODELO,
            "messages": [
                {"role": "system", "content": "Voce extrai dados de um pedido falado para criar/editar um arquivo "
                                              "de texto. Responda apenas em JSON. " + instrucao + existentes},
                {"role": "user", "content": texto},
            ],
            "format": schema, "stream": False, "think": cfg.OLLAMA_PENSAR,
            "keep_alive": cfg.OLLAMA_KEEP_ALIVE, "options": cfg.OLLAMA_OPCOES,
        }
        try:
            r = self._http.post(f"{cfg.OLLAMA_URL}/api/chat", json=payload, timeout=(5, 120))
            r.raise_for_status()
            dados = json.loads(r.json()["message"]["content"])
        except (requests.RequestException, ValueError, KeyError):
            return None
        nome, conteudo = str(dados.get("nome", "")).strip(), str(dados.get("conteudo", "")).strip()
        return {"nome": nome, "conteudo": conteudo} if nome and conteudo else None

    def _guardar(self, turno: list[dict]) -> None:
        self._turnos.append(turno)
        self._turnos = self._turnos[-cfg.MEMORIA_TURNOS:]

    def _transmitir(self, mensagens, ao_frase, cancelar):
        """Uma chamada em streaming. Retorna (texto, tool_calls, cancelado)."""
        try:
            r = self._http.post(f"{cfg.OLLAMA_URL}/api/chat", json=self._payload(mensagens),
                                stream=True, timeout=(5, 120))
            r.raise_for_status()
        except requests.RequestException as e:
            raise CerebroErro(f"Não consegui falar com o Ollama: {e}")

        buffer = ""
        completo = ""
        chamadas: list[dict] = []
        cancelado = False
        try:
            for linha in r.iter_lines():
                if cancelar():
                    cancelado = True
                    break
                if not linha:
                    continue
                dados = json.loads(linha)
                msg = dados.get("message", {})
                pedaco = msg.get("content", "")
                if pedaco:
                    buffer += pedaco
                    completo += pedaco
                    if "<tool_call>" not in buffer:
                        buffer = self._despachar(buffer, ao_frase, final=False)
                chamadas.extend(msg.get("tool_calls") or [])
                if dados.get("done"):
                    break
        except (requests.RequestException, ValueError) as e:
            raise CerebroErro(f"A resposta do Ollama foi interrompida: {e}")
        finally:
            r.close()

        # Alguns modelos emitem a chamada como texto <tool_call>{...}</tool_call>.
        if not chamadas and "<tool_call>" in completo:
            for m in _TOOL_CALL_TEXTO.finditer(completo):
                try:
                    dado = json.loads(m.group(1))
                    chamadas.append({"function": {"name": dado["name"], "arguments": dado.get("arguments", {})}})
                except (ValueError, KeyError):
                    pass
            completo = _TOOL_CALL_TEXTO.sub("", completo).strip()
            buffer = ""

        if not cancelado and not chamadas_textuais(completo):
            self._despachar(buffer, ao_frase, final=True)
        return completo.strip(), chamadas, cancelado

    @staticmethod
    def _despachar(buffer: str, ao_frase, final: bool) -> str:
        """Entrega ao TTS as frases completas do buffer; devolve o que sobrou."""
        while True:
            m = _FIM_FRASE.search(buffer, cfg.FRASE_MINIMA)
            if m:
                frase, buffer = buffer[:m.start()].strip(), buffer[m.end():]
                if frase:
                    ao_frase(frase)
                continue
            if len(buffer) > cfg.FRASE_MAXIMA:  # frase longa sem pontuacao: corta na ultima virgula/espaco
                corte = max(buffer.rfind(",", 0, cfg.FRASE_MAXIMA), buffer.rfind(" ", 0, cfg.FRASE_MAXIMA))
                if corte > cfg.FRASE_MINIMA:
                    ao_frase(buffer[:corte].strip(" ,"))
                    buffer = buffer[corte + 1:]
                    continue
            break
        if final and buffer.strip():
            ao_frase(buffer.strip())
            buffer = ""
        return buffer


def chamadas_textuais(texto: str) -> bool:
    return "<tool_call>" in texto
