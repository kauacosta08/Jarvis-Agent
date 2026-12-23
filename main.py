"""Jarvis - loop principal de orquestracao.

Uso:
    python main.py              # wake word "hey jarvis" + atalho de teclado
    python main.py --tecla      # so o atalho (sem wake word)
    python main.py --texto      # digita em vez de falar (depuracao do cerebro/ferramentas)
    python main.py --texto --mudo
    python main.py --acordado   # comeca com os modelos ja carregados (sem esperar o primeiro wake word)
"""
import argparse
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import config as cfg

cfg.preparar_ambiente()  # antes de importar libs de audio/CUDA

from rich.console import Console  # noqa: E402
from rich.panel import Panel  # noqa: E402
from rich.text import Text  # noqa: E402

import cache_disco  # noqa: E402
import ferramentas  # noqa: E402
from cerebro import Cerebro, CerebroErro  # noqa: E402

console = Console()

_ENCERRAR = re.compile(
    r"^(?:(?:pode |vamos )?(?:encerrar|desligar|fechar|sair)(?: o)?(?: jarvis)?|tchau(?: jarvis)?|"
    r"ate logo(?: jarvis)?|jarvis,? (?:encerrar|desligar|tchau))$"
)


def _norm(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto)
    sem = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"[^\w\s]", "", sem.lower()).strip()


_CHAMADA = re.compile(r"^[\W_]*(?:(?:hey|hei|ei|ey|oi|olá|ola|e aí)[\W_]+)*jarvis[\W_]*", re.I)


def tirar_chamada(texto: str) -> str:
    """Remove "hey jarvis" do inicio da frase (o wake word as vezes vaza para a gravacao)."""
    return _CHAMADA.sub("", texto).strip()


def eh_encerramento(texto: str) -> bool:
    return bool(_ENCERRAR.match(_norm(texto)))


def eh_esquecer(texto: str) -> bool:
    return _norm(texto) in ("esqueca tudo", "limpar memoria", "esqueca a conversa", "nova conversa")


_DORMIR = re.compile(
    r"^(?:pode |vai |vamos )?(?:dormir|dorme|descansar|descansa|hibernar)(?: agora)?(?: jarvis)?$|"
    r"^modo (?:jogo|descanso|sono)$|^libera(?:r)? (?:a )?(?:gpu|vram|memoria)(?: de video)?$"
)


def eh_dormir(texto: str) -> bool:
    return bool(_DORMIR.match(_norm(texto)))


class Reiniciar(Exception):
    """Pede ao iniciar.bat para abrir o Jarvis de novo (codigo de saida 75)."""


CODIGO_REINICIAR = 75


def acordar(cerebro, ouvido, estado) -> None:
    """Comeca a carregar Whisper e Qwen na GPU. Roda em paralelo com o bip e a sua fala."""
    if estado["acordado"]:
        return
    estado["acordado"] = True
    console.print("[dim]  acordando: carregando Whisper e Qwen na GPU...[/]")
    ouvido.precarregar_whisper()
    cerebro.aquecer_em_segundo_plano()


def dormir(cerebro, ouvido, estado) -> None:
    """Descarrega Whisper e Qwen da VRAM. So o detector de 'hey jarvis' continua (CPU)."""
    if not estado["acordado"]:
        return
    ouvido.descarregar_whisper()
    cerebro.descarregar()
    cache_disco.aquecer()    # no maximo a cada CACHE_DISCO_REAQUECER_S
    estado["acordado"] = False
    estado["ciclos"] += 1
    console.print("[dim]Dormindo: GPU liberada. Diga \"hey jarvis\" para acordar.[/]")
    if estado["ciclos"] >= cfg.CICLOS_ATE_REINICIAR:
        raise Reiniciar()


def banner(args) -> None:
    ativ = []
    if not args.texto:
        if not args.tecla:
            ativ.append(f'diga [bold]"hey jarvis"[/]')
        ativ.append(f"ou use [bold]{cfg.TECLA_ATIVACAO}[/]")
    corpo = "Modo texto: digite sua mensagem." if args.texto else " ".join(ativ).capitalize() + "."
    sono = ""
    if not args.texto and cfg.SONO_APOS_S > 0:
        sono = f"\nDorme apos {cfg.SONO_APOS_S}s sem uso (GPU livre); \"pode dormir\" dorme na hora."
    console.print(Panel(
        Text.from_markup(f"[bold cyan]J.A.R.V.I.S.[/]  assistente local\n[dim]{corpo}{sono}\n"
                         f"Diga \"tchau\" para encerrar.[/]"),
        border_style="cyan", expand=False))


def carregar(args):
    """Carrega cerebro, voz e ouvido em paralelo e mostra o progresso."""
    from voz import Voz

    cerebro = Cerebro()
    voz = None
    ouvido = None
    erros = []

    # IMPORTANTE: tudo que toca em dispositivos de audio/teclado (pygame/SDL, stream do
    # microfone, hook do teclado) precisa ser criado na THREAD PRINCIPAL. No Windows isso usa
    # COM; se for criado numa thread de pool que depois termina, threads nativas ficam
    # apontando para objetos destruidos e o processo cai (instrucao ilegal / access violation).
    # Nas threads fica so o carregamento pesado e "puro" (Ollama, Whisper, modelos).
    try:
        if not args.mudo:
            voz = Voz()
            console.print(f"[green]ok[/] voz      {cfg.VOZ} {cfg.VELOCIDADE}")
        else:
            console.print("[green]ok[/] voz      desligada (--mudo)")
    except Exception as e:
        erros.append(f"voz: {type(e).__name__}: {e}")

    comeca_acordado = args.texto or args.acordado or cfg.SONO_APOS_S <= 0

    # Modo voz dormindo: le os modelos do disco para o cache do Windows enquanto o programa abre, para que o
    # primeiro "hey jarvis" nao espere o disco. Nao usa VRAM.
    if not args.texto and not comeca_acordado:
        cache_disco.aquecer(lambda b, s: console.print(f"[dim]  (cache dos modelos aquecido: {b / 1e9:.1f} GB em {s:.1f}s)[/]"))

    # Ensina ao Whisper os nomes dos aplicativos instalados (ele acerta mais "Obsidian", "Spotify"...).
    try:
        nomes = ferramentas.nomes_de_apps_para_voz()
        if nomes:
            cfg.WHISPER_PROMPT_INICIAL += " Aplicativos: " + nomes + "."
    except Exception:
        pass

    def t_cerebro():
        modelo = cerebro.verificar()
        if not comeca_acordado:
            return f"cérebro  {modelo} disponível (carrega ao acordar)"
        seg = cerebro.aquecer()
        return f"cérebro  {modelo} pronto ({seg:.1f}s)"

    def t_ouvido():
        nonlocal ouvido
        if args.texto:
            return "ouvido   desligado (--texto)"
        from ouvido import Ouvido

        ouvido = Ouvido(usar_wakeword=not args.tecla, log=lambda m: console.print(f"[yellow]{m}[/]"))
        wake = f"wake word '{cfg.WAKEWORD}'" if ouvido.wakeword_ativo else "sem wake word"
        if comeca_acordado:
            ouvido.carregar_whisper()
            return f"ouvido   whisper {ouvido.whisper_info}, {wake}"
        return f"ouvido   {wake} (Whisper {cfg.WHISPER_MODELO} carrega ao acordar)"

    # So o aquecimento do Ollama (HTTP puro) roda em thread. Whisper e wake word sao criados
    # na thread principal: bibliotecas nativas (onnxruntime/CTranslate2) criadas numa thread
    # de pool que depois termina causavam crashes nativos intermitentes.
    with console.status("[cyan]Carregando componentes...[/]"):
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut_cerebro = pool.submit(t_cerebro)
            try:
                console.print(f"[green]ok[/] {t_ouvido()}")
            except Exception as e:
                erros.append(f"{type(e).__name__}: {e}")
            try:
                console.print(f"[green]ok[/] {fut_cerebro.result()}")
            except CerebroErro as e:
                erros.append(str(e))
            except Exception as e:
                erros.append(f"{type(e).__name__}: {e}")
    if not erros and ouvido is not None:
        try:
            ouvido.iniciar()  # microfone + atalho: thread principal
        except Exception as e:
            erros.append(f"microfone: {type(e).__name__}: {e}")
    if erros:
        for e in erros:
            console.print(f"[bold red]erro[/] {e}")
        sys.exit(1)
    return cerebro, voz, ouvido


def aguardar_fala(voz, ouvido, args) -> None:
    """Espera o Jarvis terminar de falar; atalho ou 'hey jarvis' interrompem."""
    if voz is None:
        return
    while voz.falando:
        interromper = False
        if ouvido is not None:
            if ouvido.tecla_pressionada():
                interromper = True          # a tecla segue marcada: ja vamos ouvir em seguida
            elif cfg.INTERROMPER_POR_VOZ and ouvido.wakeword_ativo and ouvido.checar_wakeword_pendente():
                ouvido.ativar()
                interromper = True
        if interromper:
            voz.parar()
            console.print("[yellow]  (interrompido)[/]")
            return
        time.sleep(0.04)


def responder(texto, cerebro, voz, ouvido, args) -> None:
    ultimo = {"t": None}
    t0 = time.monotonic()

    def ao_falar(frase: str) -> None:
        if ultimo["t"] is None:
            ultimo["t"] = time.monotonic() - t0
        console.print(f"[bold magenta]Jarvis[/] {frase}")
        if voz is not None:
            voz.adicionar(frase)

    def ao_ferramenta(nome: str, argumentos: dict, resultado: str) -> None:
        console.print(f"[dim]  ferramenta {nome}({argumentos}) -> {resultado[:90]}[/]")

    cancelar = (lambda: ouvido.tecla_pressionada()) if ouvido is not None else (lambda: False)
    try:
        cerebro.responder(texto, ao_falar, cancelar, ao_ferramenta)
    except CerebroErro as e:
        console.print(f"[red]{e}[/]")
        if voz is not None:
            voz.falar("Desculpe, não consegui acessar meu cérebro local agora.")
        return
    if ultimo["t"] is not None:
        console.print(f"[dim]  1ª frase em {ultimo['t']:.1f}s[/]")
    aguardar_fala(voz, ouvido, args)


def capturar_texto(ouvido, manter_fila: bool = False, espera_inicio: float | None = None,
                   ignorar_blocos: int = 0, pode_repetir: bool = True) -> tuple[str, str]:
    """Grava e transcreve uma fala. Retorna (texto, mensagem_se_vazio)."""
    vazio = "[dim]  não ouvi nada.[/]"
    for tentativa in range(2 if pode_repetir else 1):
        audio = ouvido.gravar_fala(espera_inicio=espera_inicio, manter_fila=manter_fila and tentativa == 0,
                                   ignorar_blocos=ignorar_blocos if tentativa == 0 else 0)
        if audio is None:
            return "", vazio
        ouvido.bip_fim()
        t0 = time.monotonic()
        bruto = ouvido.transcrever(audio)
        texto = tirar_chamada(bruto)
        if texto:
            console.print(f"[bold blue]Você[/] {texto} [dim]({time.monotonic() - t0:.1f}s para transcrever)[/]")
            return texto, ""
        vazio = "[dim]  não entendi.[/]"
        if bruto and pode_repetir and tentativa == 0:   # so captou a chamada ("hey jarvis"): ouve de novo
            console.print("[dim]  (pode falar)[/]")
            ouvido.bip_ativacao()
    return "", vazio


def tratar(texto, cerebro, voz, ouvido, args, estado, nunca_dorme) -> str:
    """Comandos locais (sair/esquecer/dormir) ou resposta normal. Retorna 'sair', 'outro' ou 'respondeu'."""
    if eh_encerramento(texto):
        if voz is not None:
            voz.falar("Até logo.")
        return "sair"
    if eh_esquecer(texto):
        cerebro.esquecer()
        if voz is not None:
            voz.falar("Conversa reiniciada.")
        return "outro"
    if eh_dormir(texto) and not nunca_dorme:
        if voz is not None:
            voz.falar("Até já.")
        dormir(cerebro, ouvido, estado)
        return "outro"
    responder(texto, cerebro, voz, ouvido, args)
    estado["ultima"] = time.monotonic()
    return "respondeu"


def loop_voz(cerebro, voz, ouvido, args) -> None:
    dica = cfg.TECLA_ATIVACAO if args.tecla else f'"hey jarvis" ou {cfg.TECLA_ATIVACAO}'
    nunca_dorme = cfg.SONO_APOS_S <= 0
    estado = {"acordado": args.acordado or nunca_dorme, "ultima": time.monotonic(), "ciclos": 0}
    mostrar_dica = True
    while True:
        if mostrar_dica:
            console.print(f"\n[dim]Aguardando {dica}...[/]")
            mostrar_dica = False
        # Acordado: acorda a cada 5s para checar se ja pode dormir. Dormindo: espera sem timeout.
        verificar_sono = estado["acordado"] and not nunca_dorme
        origem = ouvido.esperar_ativacao(timeout=5.0 if verificar_sono else None)
        if origem is None:
            if time.monotonic() - estado["ultima"] >= cfg.SONO_APOS_S:
                dormir(cerebro, ouvido, estado)
            continue
        mostrar_dica = True
        estado["ultima"] = time.monotonic()
        acordar(cerebro, ouvido, estado)   # em paralelo com o bip e com a sua fala
        wake = origem == "wakeword"
        # Pelo wake word NAO se descarta o audio capturado: quem fala "hey jarvis, que horas sao" de
        # uma vez nao perde o comeco da frase. O bip nao bloqueia e seus 3 primeiros blocos sao ignorados.
        # "hey jarvis" no inicio da frase e removido depois por tirar_chamada().
        ouvido.bip_ativacao(bloquear=not wake)
        console.print(f"[bold green]Ouvindo...[/] [dim]({origem})[/]")

        texto, vazio = capturar_texto(ouvido, manter_fila=wake, ignorar_blocos=3 if wake else 0, pode_repetir=True)
        if not texto:
            console.print(vazio)
            continue

        acao = tratar(texto, cerebro, voz, ouvido, args, estado, nunca_dorme)
        if acao == "sair":
            return
        # Conversa continua: segue ouvindo por alguns segundos, sem precisar do "hey jarvis".
        while acao == "respondeu" and cfg.JANELA_CONVERSA_S > 0 and not ouvido.tecla_pressionada():
            time.sleep(0.3)                     # deixa a cauda da voz do Jarvis (eco) passar
            console.print(f"[dim]  (ouvindo por mais {cfg.JANELA_CONVERSA_S:.0f}s, sem precisar do hey jarvis)[/]")
            ouvido.bip_escuta()
            texto, _ = capturar_texto(ouvido, manter_fila=False, espera_inicio=cfg.JANELA_CONVERSA_S,
                                      pode_repetir=False)
            if not texto:
                break
            estado["ultima"] = time.monotonic()
            acao = tratar(texto, cerebro, voz, ouvido, args, estado, nunca_dorme)
            if acao == "sair":
                return


def loop_texto(cerebro, voz, args) -> None:
    while True:
        try:
            texto = console.input("\n[bold blue]Você[/] ").strip()
        except EOFError:
            return
        if not texto:
            continue
        if eh_encerramento(texto):
            return
        if eh_esquecer(texto):
            cerebro.esquecer()
            console.print("[dim]memória limpa[/]")
            continue
        responder(texto, cerebro, voz, None, args)


def main() -> None:
    ap = argparse.ArgumentParser(description="Jarvis - assistente de voz local")
    ap.add_argument("--tecla", action="store_true", help="ativa so pelo atalho (sem wake word)")
    ap.add_argument("--texto", action="store_true", help="entrada por teclado, sem microfone")
    ap.add_argument("--mudo", action="store_true", help="nao fala em voz alta")
    ap.add_argument("--acordado", action="store_true", help="ja inicia com Whisper e Qwen carregados")
    args = ap.parse_args()

    banner(args)
    cerebro, voz, ouvido = carregar(args)
    codigo = 0
    try:
        if args.texto:
            loop_texto(cerebro, voz, args)
        else:
            loop_voz(cerebro, voz, ouvido, args)
    except Reiniciar:
        console.print("[dim]Reiniciando para liberar a memoria da GPU...[/]")
        codigo = CODIGO_REINICIAR
    except KeyboardInterrupt:
        console.print("\n[dim]Encerrando...[/]")
    finally:
        if voz is not None:
            voz.parar()
        if ouvido is not None:
            ouvido.fechar()
        cerebro.descarregar(esperar=True)   # nao deixa o Qwen na VRAM depois de fechar o Jarvis
    if codigo:
        sys.exit(codigo)
    console.print("[cyan]Até logo.[/]")


if __name__ == "__main__":
    main()
