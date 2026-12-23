# Jarvis — assistente de voz local para Windows

Assistente pessoal por voz que roda **inteiramente no seu PC**: escuta, entende, age e responde falando, sem custo de API
no uso diário. Escuta com Whisper na GPU, raciocina com um LLM local (Ollama), chama ferramentas do Windows
(abrir apps, volume, mídia, pesquisa, arquivos) e fala em português do Brasil.

> **EN, em uma linha:** a local, voice-first desktop agent for Windows (faster-whisper + Ollama `qwen3:14b` with tool
> calling + edge-tts), designed around prompt-injection safety and VRAM-aware sleep/wake. Includes a measured LLM comparison
> in [`benchmarks/`](benchmarks/RESULTADOS.md).

```
 "hey jarvis"            Whisper (GPU)          Ollama (GPU)                ferramentas
 ou Ctrl+Alt+J  ──►  voz ─► texto  ──►  LLM com tool calling  ──►  apps · volume · mídia · web · arquivos · notas
 (CPU, sempre ligado)  (carrega ao acordar)  (carrega ao acordar)                │
                                                                                 ▼
                                      fala em streaming, frase a frase  ◄──  resposta curta (máx. 3 frases)
```

## O que ele faz

- **Voz natural, baixa latência:** a 1ª frase fica pronta em ~0,6 s depois que a pergunta chega ao modelo (medido em uma RTX
  5070 Ti Laptop); a resposta é falada enquanto o resto ainda está sendo escrito. Dá para interrompê-lo falando "hey jarvis" ou com `Ctrl+Alt+J`.
- **Ferramentas locais:** hora e data, abrir qualquer app instalado (catálogo gerado do Menu Iniciar) e sites, tocar no
  YouTube, controlar volume e mídia, status do sistema (CPU, RAM, bateria, GPU), pesquisa na web (DuckDuckGo) e uma pasta
  de arquivos própria (criar, acrescentar, listar, ler, abrir).
- **Notas pessoais** (memória de longo prazo): "lembra que minha esposa se chama Ana", "o que você sabe sobre mim", "esquece
  que...". Ficam num arquivo de texto que você pode editar.
- **Modo adormecido:** sem uso, Whisper e LLM saem da VRAM (só o detector de "hey jarvis" fica, na CPU) e voltam em segundos
  quando ele é chamado. Pensado para uma GPU que também é usada para outras coisas.
- **Conversa contínua:** depois de responder, ele segue ouvindo por alguns segundos, sem novo "hey jarvis".

## Decisões de projeto que valem a leitura

- **Segurança contra *prompt injection* desde o início.** O assistente lê páginas da web, e um LLM pequeno é fácil de enganar.
  Por isso nenhuma ferramenta executa comando arbitrário (apps vêm de uma lista permitida ou do Menu Iniciar; sites só
  `http/https`), os arquivos ficam confinados a uma pasta, nunca sobrescrevem nem apagam, e o arquivo de notas pessoais fica
  **fora** do alcance das ferramentas do modelo e só é gravado por comando falado com as palavras do usuário.
- **Determinístico onde dá, LLM onde precisa.** Hora, volume, mídia e status rodam por regras, sem o modelo: instantâneo e
  confiável. Pesquisas de informação atual e criação de arquivos têm rota forçada, porque o modelo pequeno às vezes "finge"
  que fez e inventa o resultado.
- **Escolha do modelo medida, não presumida.** O comparativo 7B × 14B está em [`benchmarks/RESULTADOS.md`](benchmarks/RESULTADOS.md).
  Achado principal: o `qwen2.5:14b`, escolha óbvia, quebra o formato das chamadas de ferramenta com este prompt; o `qwen3:14b`
  com o modo de pensar desligado acerta 60/60.

| (3 repetições, modelo bruto) | qwen2.5:7b | **qwen3:14b** |
|---|---|---|
| Chamada de ferramenta certa e no formato certo | 49/60 | **60/60** |
| Respostas de conversa com mais de 3 frases (de 21) | 3 | **0** |
| Respostas de conversa com formato errado (de 21) | 2 | **0** |
| Geração | 81 tok/s | 42 tok/s |
| VRAM acordado (com Whisper `medium`) | 6,4 GB | 11,1 GB |

## Requisitos

- Windows 11 (usa APIs do Windows para volume, apps e atalhos globais)
- GPU NVIDIA com CUDA. **~12 GB de VRAM** para o `qwen3:14b` + Whisper `medium`; com menos, use `qwen2.5:7b` (~6,4 GB) ou
  Whisper `small`
- [Ollama](https://ollama.com), Python 3.11 e FFmpeg
- Microfone e caixas de som

## Instalação

```
ollama pull qwen3:14b            # ~9,3 GB. Plano B para GPUs menores: ollama pull qwen2.5:7b
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
iniciar.bat                      # opções: --tecla | --texto | --mudo | --acordado
```

- `iniciar.bat --texto --mudo` roda sem microfone nem voz, ótimo para testar o cérebro e as ferramentas.
- O modelo é escolhido em `config.py` (`OLLAMA_MODELO`). Com `qwen3`, mantenha `OLLAMA_PENSAR = False`.
- A primeira execução baixa o modelo do Whisper (~1,5 GB para o `medium`).
- Se um proxy/antivírus interceptar HTTPS, use `pip install --use-feature=truststore -r requirements.txt`.

## Estrutura

```
main.py           loop principal: ativação, sono/despertar, interrupção, interface no terminal (rich)
ouvido.py         microfone, wake word (openwakeword), VAD e transcrição (faster-whisper)
cerebro.py        Ollama em streaming, memória curta (6 interações), tool calling e rotas determinísticas
ferramentas.py    ferramentas locais e a política de segurança delas
memoria.py        notas pessoais (memória de longo prazo)
voz.py            síntese (edge-tts, com voz offline SAPI de reserva) e reprodução
config.py         todos os ajustes e o prompt de sistema
cache_disco.py    pré-carrega os modelos no cache do Windows para acordar mais rápido
diagnostico.py    lista microfones e mostra o nível do mic (para calibrar o VAD)
benchmarks/       comparativo dos LLMs e scripts para reproduzir
plano.md          arquitetura, decisões e histórico do projeto
```

## Limitações conhecidas

- O wake word pré-treinado só existe em inglês ("hey jarvis"); em português exigiria treinar um modelo.
- **Não é 100% offline:** a escuta e o raciocínio são locais, mas a voz (`edge-tts`) envia o texto das respostas aos servidores
  da Microsoft e a busca web usa o DuckDuckGo. Há uma voz offline de reserva (SAPI).
- Com o 14B acordado, a VRAM fica quase toda ocupada: não é para usar junto com jogos pesados (diga "dormir").
- Só Windows.

## Licenças e créditos

Código sob [licença MIT](LICENSE). Os modelos e serviços de terceiros têm licenças e termos próprios (Qwen, Whisper, o modelo
"hey jarvis" do openWakeWord, o serviço de voz do Edge): confira antes de qualquer uso comercial. "J.A.R.V.I.S." é um nome
da Marvel e aqui é só uma homenagem em projeto pessoal, sem fins lucrativos.

Desenvolvido em parceria com o [Claude Code](https://claude.com/claude-code).
