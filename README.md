# Ultron

Assistente de voz pessoal para Ubuntu, com interface em estilo de painel futurista. Funciona sem internet (modelo local no Ollama) e fica bem mais rápido com uma chave grátis do Groq.

## Instalar ou atualizar

Cole no terminal:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/CarloRenan/ultron/main/instalar.sh)
```

O mesmo comando serve para atualizar. Depois de instalado, também dá para usar `~/ultron/atualizar.sh`.

## Usar

```bash
~/ultron/ultron.sh
```

Ou procure **Ultron** na lista de aplicativos. A interface abre numa janela do navegador (F11 deixa em tela cheia). Se ela não aparecer, abra http://127.0.0.1:8765.

Fale "Ultron, ..." ou digite no campo da interface:

- "Ultron, que horas são?"
- "Ultron, abre o navegador" (também: terminal, arquivos, calculadora, vs code)
- "Ultron, desligar"

## O que ele sabe fazer

- **Abrir qualquer app instalado** (inclusive snap, flatpak e apps web do Chrome) e **sites por nome**: "abre o ChatGPT", "abre o Spotify", "vai pro WhatsApp"
- **Perguntar ao ChatGPT ou ao Claude no navegador**: "pergunta pro GPT como fazer um bolo"
- **Pesquisar e tocar**: "pesquisa preço de notebook", "toca lo-fi no YouTube", "toca Coldplay no Spotify"
- **Som, brilho e música**: "aumenta o volume", "volume em 30", "diminui o brilho", "pausa a música", "próxima música"
- **Lembretes e timers** com notificação e contagem na interface: "me lembra de tirar o bolo em 10 minutos", "me lembra às 15h de ligar pro João"
- **Notas**: "anota comprar pão", "lê minhas notas"
- **Clima**: "como está o tempo?", "vai chover amanhã?"
- **Estado do notebook**: "como está a bateria?", "uso de memória"
- **Texto copiado**: "lê o que eu copiei", "resume o que eu copiei", "traduz o que eu copiei"
- **Arquivos e pastas**: "abre a pasta Downloads", "procura o arquivo relatório"
- **Energia** (pede confirmação): "bloqueia a tela", "suspende o computador", "desliga o computador"
- **Outros**: "que horas são?", "repete", "fala mais devagar", "reinicia o Ultron", "o que você sabe fazer?"

## Mais inteligente

- **Pedidos do seu jeito:** quando as regras não entendem um pedido de ação ("dá uma olhada no YouTube em vídeos de eletrônica"), a IA traduz o pedido em ações e o Ultron executa. Com a chave do Groq isso leva menos de 1 segundo; só com o modelo local, alguns segundos.
- **Vários pedidos de uma vez:** "abre o Spotify e aumenta o volume".
- **Educado também funciona:** "pode abrir o YouTube?", "por favor pausa a música".
- **Atalhos que você ensina:** abra uma página (por exemplo, uma conversa do ChatGPT), copie o endereço e diga "salva o link copiado como TCC". Depois é só dizer "abre a conversa do TCC".
- **Memória:** "lembra que meu aniversário é em março". Ele usa isso nas respostas. "O que você sabe sobre mim?" mostra tudo; "esquece que..." apaga.
- **Respostas mais certas:** perguntas como "quem foi Santos Dumont?" ou "o que é um laser?" usam o resumo da Wikipédia quando há internet.

Para ensinar sites novos à mão, edite `~/ultron/sites.txt`.

## Configurar

Edite `~/ultron/config.env`:

- `GROQ_API_KEY`: chave grátis de https://console.groq.com/keys. As respostas passam a sair em cerca de 1 segundo quando houver internet.
- `ULTRON_MODELO`: modelo local (padrão `llama3.2:3b`).
- `ULTRON_USUARIO`: seu nome.
- `ULTRON_CIDADE`: sua cidade, para a previsão do tempo.

## Algo deu errado?

```bash
~/ultron/ultron.sh --diagnostico
```

Mostra um relatório com versão, memória, Ollama, nuvem, microfone e interface.

## Falar com ele

- Diga **"Ultron"** antes da pergunta: "Ultron, que horas são?"
- Comandos claros funcionam **sem o nome**: "abre o Spotify", "pausa a música", "aumenta o volume".
- Depois que ele responde, você tem **8 segundos** para continuar sem repetir "Ultron".
- Ele entende bem melhor com uma chave grátis do Groq (`GROQ_API_KEY` no `config.env`).

## Peças

- Reconhecimento de fala: [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
- Modelo local: [Ollama](https://ollama.com)
- Voz: [Piper](https://github.com/OHF-Voice/piper1-gpl), voz pt_BR faber
