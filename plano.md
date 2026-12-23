# Plano de Arquitetura: Projeto Jarvis (Assistente de Voz Local)

## 1. Objetivo do Projeto
Criar um assistente pessoal estilo "Jarvis" rodando localmente no Windows, com ativação por voz (*wake word*), transcrição offline, processamento inteligente via LLM local e resposta falada natural. O foco é latência baixa (1 a 3 segundos), zero custo de API/tokens no uso diário e arquitetura modular para adicionar automações (abrir apps, controle do PC, pesquisas web e futuras ligações VoIP).

## 2. Ambiente e Hardware Alvo
- **Sistema Operacional:** Windows 11 (execução nativa no Windows para acesso direto e sem latência ao microfone e dispositivos de áudio).
- **Hardware:** GPU dedicada NVIDIA (suporte a CUDA para transcrição instantânea e inferência rápida) + 32 GB RAM.
- **Linguagem:** Python 3.10 ou 3.11.

## 3. Stack Tecnológica (100% Gratuita / Open Source)
- **Wake Word (Escuta passiva):** `openwakeword` (leve, roda em CPU em segundo plano) ou ativação alternativa por tecla de atalho (`keyboard`) como fallback imediato.
- **VAD (Detecção de Fim de Fala):** `webrtcvad` ou cálculo de RMS/silêncio via `numpy` + `sounddevice` (para saber exatamente quando o usuário parou de falar).
- **STT (Voz para Texto):** `faster-whisper` (modelo `small` ou `medium`, configurado para rodar em CUDA/float16 com fallback automático para CPU/int8).
- **Cérebro (LLM Local):** `Ollama` rodando localmente na porta padrão (`http://localhost:11434`), utilizando o modelo `qwen3:14b` com o modo de pensar desligado (`think: false`); começou como `qwen2.5:7b` (ver seção 8, "Troca de modelo").
- **TTS (Texto para Voz):** `edge-tts` (voz neural gratuita `pt-BR-AntonioNeural` com ajuste de velocidade `+10%`) + `pygame` para reprodução de áudio sem travar a thread principal.

## 4. Estrutura de Pastas e Módulos
O projeto deve seguir esta estrutura limpa:
```text
jarvis/
├── plano.md            # Este documento de referência
├── requirements.txt    # Dependências Python
├── config.py           # Configurações (modelo Whisper, modelo Ollama, voz, limiar de silêncio, prompt de sistema)
├── ouvido.py           # Captura de microfone, wake word, gravação com detecção de silêncio (VAD) e transcrição (Faster-Whisper)
├── cerebro.py          # Comunicação com Ollama, gerenciamento de memória curta (últimas 6 mensagens) e Tool Calling
├── ferramentas.py      # Funções locais que o Jarvis pode executar (hora/data, abrir programas/sites, controle de mídia/volume)
├── voz.py              # Síntese de fala (Edge-TTS) e reprodução de áudio (Pygame) com suporte a interrupção
├── main.py             # Loop principal de orquestração e feedback visual colorido no terminal (usando rich)
├── memoria.py          # Notas pessoais (memória de longo prazo): "lembra que...", "o que você sabe sobre mim", "esquece que..."
├── memoria_pessoal.md  # (criado na 1ª nota) uma nota por linha; editável à mão; fora do alcance das ferramentas do LLM
├── iniciar.bat         # Atalho de execução (usa o Python do venv; reinicia sozinho quando o main pede)
└── diagnostico.py      # Lista microfones e mostra o nível do mic em tempo real (para calibrar o VAD)
```

## 5. Regras de Comportamento e Prompt do Sistema
- O Jarvis deve responder em **Português do Brasil**, com tom inteligente, direto, educado e levemente formal (estilo mordomo tecnológico).
- **Regra de ouro de latência:** As respostas faladas devem ser curtas e objetivas (máximo de 2 a 3 frases curtas), sem listas longas em markdown, asteriscos ou emojis (pois o TTS leria esses caracteres).
- **Memória deslizante:** Manter apenas as últimas 6 interações no histórico enviado ao Ollama para manter a velocidade alta e o contexto focado.

## 6. Roadmap de Implementação (Passo a Passo para o Claude)

### Fase 1: Setup e Core de Voz (MVP)
1. Gerar o `requirements.txt` com todas as bibliotecas necessárias (`faster-whisper`, `openwakeword`, `sounddevice`, `numpy`, `scipy`, `edge-tts`, `pygame`, `requests`, `rich`, `keyboard`).
2. Implementar `config.py`, `voz.py`, `ouvido.py`, `cerebro.py` e `main.py`.
3. Incluir um modo de teste rápido (ex: apertar `Espaço` ou falar `"hey jarvis"`) para gravar a pergunta, transcrever, consultar o Ollama e falar a resposta.
4. Adicionar feedback sonoro curto (um "bip" discreto gerado via `numpy`/`sounddevice`) quando o Jarvis detectar a ativação e começar a ouvir.

### Fase 2: Poderes Locais (Tool Calling)
1. Criar `ferramentas.py` e integrar com o suporte de *tools* do `qwen2.5:7b` no Ollama.
2. Implementar ferramentas iniciais:
   - Informar data e hora atuais.
   - Abrir aplicativos do Windows (Chrome, VS Code, Spotify, etc.) e URLs.
   - Controlar mídia/volume do sistema (`pycaw` / `pyautogui`).
   - Fazer pesquisas rápidas na web (`duckduckgo-search`) e resumir o resultado em voz alta.

### Fase 3: Expansão Futura (Super Agent & Telefonia)
- Integração com `browser-use` ou `n8n` local para tarefas complexas em sites/planilhas.
- Integração com `Pipecat` ou `OpenRing` + tronco SIP/Twilio para realizar ligações telefônicas reais.

## 7. Pré-requisitos no Windows (Já verificados ou a instalar pelo usuário)
- [x] Python 3.11 instalado (o `python` do PATH era o do MSYS2 3.14, sem pip). Usar um venv (o `iniciar.bat` procura `.venv` na pasta do projeto ou `%USERPROFILE%\venvs\jarvis`, de preferência fora do OneDrive).
- [x] Ollama instalado (`ollama pull qwen3:14b` feito; o `qwen2.5:7b` fica como plano B). Não precisa de conta.
- [x] FFmpeg instalado.

## 8. Status e decisões (Fases 1 e 2 concluídas)

**Como rodar:** `iniciar.bat` (opções: `--tecla`, `--texto`, `--mudo`, `--acordado`). Instalar dependências com
`pip install --use-feature=truststore -r requirements.txt` (a rede/antivírus intercepta HTTPS).

**Modo adormecido (decisão de VRAM).** Acordado, o Jarvis usa ~11,1 GB de VRAM de 12,2 (Qwen3 14B ~9,4 + Whisper medium 1,7;
com o antigo Qwen 7B eram ~6,4 GB). Não cabe ao lado de um jogo pesado, mas o usuário só usa o Jarvis com o Chrome
aberto (nunca junto com jogos), então isso não é problema na prática. Se um dia precisar, o plano B é o `qwen2.5:7b`.
Para não pesar em jogos: dormindo, só o detector de "hey jarvis" roda (CPU, ~230 MB de RAM, ~5% de um núcleo)
e a GPU fica em ~150 MiB (contexto CUDA). Ao ouvir a chamada, Whisper e Qwen carregam enquanto o usuário fala
(fim da fala → 1ª frase ≈ 1,3 s). Dorme após `SONO_APOS_S` (120 s) sem uso ou ao dizer "pode dormir".
`SONO_APOS_S = 0` desliga o sono. Reinicia sozinho (código 75) após `CICLOS_ATE_REINICIAR` sonos porque o CUDA
vaza ~8 MB por ciclo. Limite: com o disco "frio", a 1ª carga do Qwen após dormir pode levar bem mais que 1,3 s.

**Mudanças em relação ao plano original**
- Atalho `Ctrl+Alt+J` em vez de `Espaço` (Espaço global atrapalharia a digitação). Também interrompe a fala.
- Respostas em streaming, frase a frase para o TTS (a 1ª frase sai em ~0,4 s). Limite de 3 frases faladas.
- Ollama em `127.0.0.1`, não `localhost`: no Windows o IPv6 custava ~2 s por conexão nova.
- `webrtcvad-wheels` no lugar de `webrtcvad`; CUDA via pacotes pip `nvidia-cublas-cu12`/`nvidia-cudnn-cu12`.
- `ddgs` no lugar de `duckduckgo-search` (renomeado), com fallback de região/modo (o DuckDuckGo falha às vezes).
- Whisper `medium` (acerta mais nomes próprios que o `small`; ~+0,1 s).
- Ferramentas extras: abrir site, buscar no YouTube, status do sistema (CPU/RAM/bateria/GPU).
- **Atalhos determinísticos** (hora, volume, mídia, status) rodam sem o LLM: instantâneos e confiáveis.
- **Pesquisa forçada** para perguntas de informação atual (cotação, notícias, placar, "quando é a final"...).
  Motivo: o Qwen 7B às vezes "finge" que pesquisou e inventa a resposta. Tool calling medido: 27/27 nos testes.
- Segurança: nenhuma ferramenta executa comando arbitrário (apps vêm de lista permitida ou do Menu Iniciar;
  sites só http/https), por causa de *prompt injection* via resultados de pesquisa.
- Interrupção por voz ("hey jarvis" enquanto fala), bip de ativação/fim, fallback de voz offline (SAPI).
- Tratamento do usuário (`TRATAMENTO` em `config.py`) vem vazio: defina "senhor"/"senhora"/nome se quiser.
- **Janela de conversa** (`JANELA_CONVERSA_S = 6`): depois de responder, o Jarvis segue ouvindo 6 s (um tom discreto
  avisa) sem precisar de novo "hey jarvis". Silêncio na janela → volta a aguardar a chamada. `0` desliga.
- Frase dita de uma vez ("hey jarvis, que horas são?") não perde o começo: o áudio após o wake word não é
  descartado e o bip não bloqueia. `SILENCIO_FIM_MS` caiu de 900 para 750 ms (resposta mais rápida).
- Números na fala: o prompt pede vírgula decimal/valores arredondados e `voz.py` converte `490.5 km/h` em
  "490,5 quilômetros por hora" (ponto de milhar como "490.484" é ambíguo e fica por conta do prompt).
- Perguntas sobre lojas/empresas/endereços/horários ("você conhece a loja X?") pesquisam direto. Rede de segurança:
  se o modelo ainda oferecer "quer que eu pesquise?", a frase é descartada e a pesquisa é feita.
- Ideogramas chineses que o Qwen às vezes solta são removidos antes da fala.
- **Pasta Jarvis** (`Documentos\Jarvis`, definida por `PASTA_JARVIS`): único lugar onde ele cria, acrescenta, lista,
  lê e abre arquivos (`criar_arquivo`, `acrescentar_ao_arquivo`, `listar_arquivos`, `ler_arquivo`, `abrir_arquivo`).
  Regras de segurança: nunca sobrescreve (cria "nome (2).txt"), nunca apaga, nunca executa o que criou, só tipos de
  texto/código (`EXTENSOES_PERMITIDAS`, sem .bat/.exe/.ps1/.js), nomes sem caminho (`..` e `C:\` viram só o nome),
  máx. 200 KB. Motivo: ele lê páginas da internet (risco de *prompt injection*) e o Qwen 7B é facilmente induzido.
  O Qwen 7B **não chamava** essas ferramentas (dizia "criei" sem criar), então `intencao_arquivo()` roteia o pedido e
  `Cerebro._extrair_arquivo()` obtém nome/conteúdo por saída estruturada (JSON com schema); a ferramenta roda no código.
  `num_predict` subiu de 220 para 900 (a fala continua limitada por `MAX_FRASES`).
- **Catálogo de aplicativos** (`apps_instalados.json`, gerado por `Get-StartApps`): 171 apps (Store, Win32, jogos) com
  o ID de lançamento (`shell:AppsFolder\<ID>`). "abre o X" é atalho determinístico quando X está no catálogo; há apelidos
  em `APELIDOS_APLICATIVOS` ("zap", "vscode", "cmd"...). Só abre o que está no catálogo (o nome falado nunca vira
  comando). Atualiza sozinho após 7 dias ou ao dizer "atualiza a lista de aplicativos" (rode após instalar algo novo).
  Antes só havia atalhos `.lnk`, por isso apps da Store/Electron (WhatsApp, Claude, Obsidian...) não abriam.
  Os nomes dos apps também entram no vocabulário do Whisper (`nomes_de_apps_para_voz`).
- Apps abrem **destacados** (via `explorer.exe`, não `os.startfile`): assim não viram filhos do Jarvis. Antes, apps Electron
  (Antigravity, VS Code) se penduravam no console do Jarvis, despejavam logs nele e fechariam junto com a janela.
- **Acordar mais rápido:** o Whisper já começava a carregar no instante do "hey jarvis" (em paralelo com a fala). O que
  atrasava a 1ª vez (6 s+) era o disco "frio". `cache_disco.py` lê Whisper (1,5 GB) e Qwen (4,7 GB) para o cache do
  Windows ao abrir e ao dormir (no máximo a cada 30 min); não usa VRAM. Medido com cache quente: Whisper ~3 s, Qwen ~6 s,
  em paralelo (carregar em fila é pior). `float16` mantido (`int8_float16` poupa 0,8 GB de VRAM mas carrega mais devagar).
  Alternativa descartada por ora: Whisper residente na GPU dormindo (+1,9 GB de VRAM o tempo todo).
- Busca web mais rápida: as variantes (BR e global) correm em paralelo, vale a primeira que responder (antes: em fila,
  3–8 s; agora ~0,5–3 s na busca, ~4–6 s no total com o resumo). O DuckDuckGo continua sendo o gargalo e varia.
- `WHISPER_PROMPT_INICIAL` enviesa a transcrição para os comandos comuns. O filtro anti-eco só descarta ecos longos.
- `OLLAMA_KEEP_ALIVE = 5m` é rede de segurança caso o Jarvis seja fechado pelo X (o Qwen sai da VRAM sozinho).
- Atalho `Jarvis.lnk` na Área de Trabalho. **Sem início automático com o Windows** (decisão do usuário, por causa da VRAM).

**Troca de modelo: `qwen2.5:7b` → `qwen3:14b` (dez/2026).** Medido em 3 repetições por caso, no modelo bruto (sem os atalhos):
chamada de ferramenta certa e no formato certo 60/60 (7B: 49/60); conversa 21/21 dentro das regras de fala (7B: 3 de 21 respostas passaram de 3 frases e 2 de 21 violaram o formato);
extração de arquivo 9/9 nos dois. Custo: geração 42 tok/s (7B: 81), 1ª frase ~0,55 s (7B: ~0,42 s), carga ~5-7 s.
- **`qwen2.5:14b` NÃO serve:** com o prompt do Jarvis ele escolhe a ferramenta certa (59/60), mas escreve a chamada em
  formato quebrado (`_icall_function_...`, às vezes com texto em chinês/tailandês) e o Ollama não a reconhece; ele então
  "confirma" ações que não fez. Não é GPU (mesmo erro na CPU), nem temperatura, nem template (idêntico ao do 7B).
  Prompts mais curtos pioraram. O `qwen3:14b` não tem o defeito.
- **`think: false` é obrigatório** (`OLLAMA_PENSAR` em `config.py`, enviado pelo `cerebro.py`): o qwen3 raciocina antes de responder.
  O 7B aceita o parâmetro, então voltar ao plano B é só trocar `OLLAMA_MODELO`.
- Injeção de prompt: o qwen3 não obedeceu nenhuma instrução escondida em resultado de pesquisa (0/6), mas nesses casos recusa
  em vez de responder o que foi perguntado.
- Whisper `medium` mantido (acerta mais nomes próprios). Com o `small` a VRAM total cai ~1 GB (10,1 GB).
- Teste em modo texto (`main.py --texto --mudo`): hora, conversa, pesquisa, status do sistema e criar/listar/acrescentar arquivo OK.

**Notas pessoais (memória de longo prazo, `memoria.py`).** A conversa recente (6 interações, RAM) some ao fechar; as notas
persistem em `memoria_pessoal.md` e entram no prompt do sistema a cada resposta (releitura a cada turno: edição manual vale na hora).
- Comandos falados, resolvidos no código (não pelo LLM): "lembra que eu moro em Curitiba" (também "guarda/memoriza/não esquece que"),
  "o que você sabe sobre mim", "esquece que eu tenho um cachorro" (apaga a nota que casar; se casar mais de uma, pede mais palavras).
  "esqueça tudo" continua limpando só a conversa recente, não as notas. Pergunta ("lembra que horas são?") não vira nota.
- **Segurança:** o arquivo fica fora de `Documentos\Jarvis`, então `criar_arquivo`/`ler_arquivo`/etc. não o alcançam; só se grava
  com as palavras do usuário (nunca texto do modelo ou de pesquisa web, para a injeção de prompt não plantar "memórias").
  Recusa senhas, cartões, CPF, tokens. Limites: 40 notas, 300 caracteres cada; ~2500 caracteres vão ao prompt (as mais recentes).
- Dica de uso: uma ideia por nota ("moro em Curitiba" e "gosto de café sem açúcar" separadas), senão "esquece que moro em
  Curitiba" apaga a nota inteira. O arquivo está numa pasta sincronizada com o OneDrive (texto puro).

**Pendências / observações**
- O `openwakeword` só tem modelos em inglês ("hey jarvis"); em português exigiria treinar um modelo.
- Houve crashes nativos intermitentes só no meu simulador de áudio (instrução ilegal em memória dinâmica fora de
  DLL); no uso real não caiu. Causa não identificada. Se o Jarvis fechar sozinho, anotar o momento.
- Fase 3 (browser-use / n8n / Pipecat + SIP) continua como expansão futura.
