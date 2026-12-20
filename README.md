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

## Configurar

Edite `~/ultron/config.env`:

- `GROQ_API_KEY`: chave grátis de https://console.groq.com/keys. As respostas passam a sair em cerca de 1 segundo quando houver internet.
- `ULTRON_MODELO`: modelo local (padrão `llama3.2:3b`).
- `ULTRON_USUARIO`: seu nome.

## Algo deu errado?

```bash
~/ultron/ultron.sh --diagnostico
```

Mostra um relatório com versão, memória, Ollama, nuvem, microfone e interface.

## Peças

- Reconhecimento de fala: [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
- Modelo local: [Ollama](https://ollama.com)
- Voz: [Piper](https://github.com/OHF-Voice/piper1-gpl), voz pt_BR faber
