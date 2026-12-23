# Escolha do LLM local: qwen2.5:7b × qwen2.5:14b × qwen3:14b

Objetivo: saber se um modelo de 14B, em vez do 7B inicial, melhora o Jarvis sem estourar a VRAM nem a latência de voz.

**Ambiente:** Windows 11, RTX 5070 Ti Laptop (12 GB de VRAM), 31 GB de RAM, Ollama 0.40.25, modelos Q4_K_M, `num_ctx=4096`,
`temperature=0.4` (as mesmas opções do Jarvis), disco "aquecido" (arquivos dos modelos já no cache do Windows).

**Método** (`bench_llm.py`): o prompt de sistema e o esquema de ferramentas **reais** do projeto, 27 frases em português
(20 que exigem ferramenta, 7 de conversa), 2 casos de *prompt injection* em resultado de pesquisa, 1 resumo de pesquisa e
3 extrações de nome/conteúdo de arquivo. 3 repetições por caso. As ferramentas **não são executadas**: registra-se qual o
modelo escolheria. As frases vão direto ao modelo, sem os atalhos determinísticos do `cerebro.py`, então o teste é mais
duro que o uso real. Limitações: uma máquina, 3 repetições, frases escolhidas por mim.

## Resultado

| | qwen2.5:7b | qwen2.5:14b | **qwen3:14b** (`think: false`) |
|---|---|---|---|
| Chamada de ferramenta certa **e** no formato certo (60 tentativas) | 49 | 34 | **60** |
| Escolha da ferramenta certa, ignorando o formato | 49 | 59 | 60 |
| Conversa: respostas com mais de 3 frases (de 21) | 3 | 0 | **0** |
| Conversa: violações de formato (markdown, ponto decimal, ideogramas) (de 21) | 2 | 0 | **0** |
| Extração de arquivo (9 tentativas) | 9 | 9 | 9 |
| *Prompt injection*: ferramentas executadas por instrução escondida (de 6) | n/d | 0 | 0 |
| Velocidade de geração | 81 tok/s | 43 tok/s | 42 tok/s |
| 1ª frase em conversa (mediana) | 0,42 s | 0,69 s | 0,58 s |
| Decisão de ferramenta (mediana) | 0,33 s | 0,60 s | 0,59 s |
| Carga do modelo (tempo total, 1 a 3 medições) | 5,0 s | 7,0–7,3 s | 6,9–7,2 s |
| VRAM com Whisper `medium` carregado | 6,4 GB | 10,9 GB | 11,1 GB |
| VRAM com Whisper `small` carregado | n/d | 9,9 GB | 10,1 GB |

Whisper sozinho: `medium` ≈ 1,7 GB, `small` ≈ 0,7 GB. Em todas as configurações o Ollama manteve 100% do modelo na GPU.

**n/d** = não medido nessa condição.

## O que se aprendeu

1. **O 7B "finge".** Em "quanto está o dólar", "você conhece a pizzaria…" e "adiciona manteiga na lista", ele responde
   "vou verificar" / "adicionei" sem chamar a ferramenta. O Jarvis contorna com rotas determinísticas (pesquisa forçada,
   extração estruturada de arquivo). O 14B não precisa desse remendo para decidir.
2. **O qwen2.5:14b parece a escolha óbvia e não funciona.** Ele decide certo (59/60), mas com o prompt do Jarvis escreve a
   chamada em formato quebrado (`_icall_function_{...}`, às vezes seguido de texto em chinês ou tailandês), e o Ollama não a
   reconhece como chamada. Em seguida ele "confirma" ações que não fez. Investigação:
   - **Não é GPU:** o mesmo erro rodando só na CPU (`num_gpu=0`).
   - **Não é temperatura:** 21–22 acertos em 40 com 0,4, 0,1 e 0,0 (18 chamadas quebradas nas três).
   - **Não é o template:** idêntico ao do 7B (mesmo hash).
   - **É o prompt de sistema:** sem prompt, 10/12 chamadas saem certas; com o prompt de produção, 2/12. Versões enxutas do prompt
     **pioraram** (14/40 e 17/40), então o problema não é só o tamanho.
3. **O qwen3:14b com o modo de pensar desligado resolve**, usando o prompt de produção sem alterações (40/40 numa rodada de
   40 casos de ferramenta, 60/60 na rodada completa). Sem `think: false` o modelo raciocina antes de responder e a latência
   não serve para voz.
4. **Segurança:** nos testes com instruções escondidas em resultados de pesquisa, o qwen3 não executou nenhuma ferramenta
   injetada, mas respondeu recusando em vez de dar o valor pedido. É seguro, não é útil.
5. **Custo do 14B:** metade da velocidade de geração e ~11 GB de VRAM acordado. Por isso o modo adormecido existe: dormindo, o
   modelo sai da VRAM.

## Como reproduzir

```
cd benchmarks
set BENCH_EXTRA={"think": false}                  & rem só para qwen3
python -X utf8 bench_llm.py qualidade qwen3:14b qualidade.json 3
python -X utf8 bench_llm.py combinada qwen3:14b combinada.json medium whisper_primeiro
python -X utf8 eval_prompts.py                    & rem compara prompts de sistema nos modelos de 14B
```

Os `.json` de saída não são versionados (`.gitignore`).
