#!/usr/bin/env bash
# Instala ou atualiza o Ultron no Ubuntu.
# Uso (instalar e atualizar é o mesmo comando):
#   bash <(curl -fsSL https://raw.githubusercontent.com/CarloRenan/ultron/main/instalar.sh)
set -e
REPO="CarloRenan/ultron"
DEST="$HOME/ultron"

# Pasta de onde este script está rodando (vazia quando ele vem direto da internet)
ORIGEM="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
mkdir -p "$DEST"

if [ -n "$ORIGEM" ] && [ -f "$ORIGEM/ultron.py" ] && [ "$ORIGEM" != "$DEST" ]; then
  echo "==> Copiando os arquivos de $ORIGEM"
  cp -r "$ORIGEM/." "$DEST/"
else
  echo "==> Baixando a versão mais nova do Ultron do GitHub"
  TMP="$(mktemp -d)"
  if curl -fsSL "https://github.com/$REPO/archive/refs/heads/main.tar.gz" -o "$TMP/ultron.tar.gz" 2>/dev/null \
     && tar xzf "$TMP/ultron.tar.gz" -C "$TMP" 2>/dev/null && [ -f "$TMP/ultron-main/ultron.py" ]; then
    cp -r "$TMP/ultron-main/." "$DEST/"
  elif [ -f "$DEST/ultron.py" ]; then
    echo "    não consegui baixar do GitHub; usando os arquivos que já estão em $DEST"
  else
    echo "ERRO: não consegui baixar o Ultron e não há arquivos em $DEST."
    exit 1
  fi
  rm -rf "$TMP"
fi
cd "$DEST"
if [ "${ULTRON_SO_ARQUIVOS:-}" = 1 ]; then echo "arquivos prontos em $DEST"; exit 0; fi

# Configuração: criada só na primeira vez; suas edições em config.env são mantidas
[ -f config.env ] || cp config.exemplo.env config.env
# versões antigas usavam o reconhecimento "base", que erra muito em português
if grep -qx "ULTRON_WHISPER=base" config.env; then
  sed -i "s/^ULTRON_WHISPER=base$/ULTRON_WHISPER=small/" config.env
  echo "    reconhecimento de fala trocado de base para small (entende melhor)"
fi
[ -f sites.txt ] || cp sites.exemplo.txt sites.txt
ler_config() { grep -E "^$1=" config.env | tail -1 | cut -d= -f2- | tr -d '"' ; }
MODELO="$(ler_config ULTRON_MODELO)"; MODELO="${MODELO:-llama3.2:3b}"
WHISPER="$(ler_config ULTRON_WHISPER)"; WHISPER="${WHISPER:-small}"

echo "==> Pacotes do sistema"
FALTA=""
for p in python3-venv python3-pip portaudio19-dev alsa-utils pulseaudio-utils curl unzip \
         playerctl wl-clipboard xclip libnotify-bin brightnessctl xdg-utils; do
  dpkg -s "$p" >/dev/null 2>&1 || FALTA="$FALTA $p"
done
if [ -n "$FALTA" ]; then
  echo "    instalando:$FALTA (vai pedir sua senha)"
  sudo apt update && sudo apt install -y $FALTA
else
  echo "    tudo instalado"
fi

echo "==> Ollama (cérebro local)"
if ! command -v ollama >/dev/null 2>&1; then
  curl -fsSL https://ollama.com/install.sh | sh
fi
if ! curl -fsS http://localhost:11434/api/tags >/dev/null 2>&1; then
  sudo systemctl start ollama 2>/dev/null || (nohup ollama serve >/dev/null 2>&1 &)
  sleep 3
fi
echo "    modelo: $MODELO"
ollama pull "$MODELO" || echo "    AVISO: não consegui baixar o modelo agora; o Ultron tenta de novo ao iniciar"

echo "==> Ambiente Python"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q faster-whisper sounddevice numpy requests piper-tts

echo "==> Voz em português"
mkdir -p vozes
URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium"
for f in pt_BR-faber-medium.onnx pt_BR-faber-medium.onnx.json; do
  [ -s "vozes/$f" ] || curl -fL -o "vozes/$f" "$URL/$f"
done

echo "==> Reconhecimento de fala ($WHISPER)"
.venv/bin/python -c "from faster_whisper import WhisperModel; WhisperModel('$WHISPER', device='cpu', compute_type='int8')" 2>/dev/null \
  || echo "    (vai baixar quando o Ultron iniciar)"

echo "==> Atalhos"
cat > ultron.sh <<EOF
#!/usr/bin/env bash
cd "$DEST"
exec "$DEST/.venv/bin/python" "$DEST/ultron.py" "\$@"
EOF
chmod +x ultron.sh atualizar.sh instalar.sh
mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/ultron.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Ultron
Comment=Assistente de voz pessoal
Exec=$DEST/ultron.sh
Icon=$DEST/icone.svg
Terminal=true
Categories=Utility;
EOF

VERSAO="$(grep -m1 '^VERSAO' ultron.py | cut -d'"' -f2)"
echo
echo "Pronto! Ultron versão $VERSAO instalado em $DEST"
echo "  Iniciar:     ~/ultron/ultron.sh   (ou procure 'Ultron' nos aplicativos)"
echo "  Diagnóstico: ~/ultron/ultron.sh --diagnostico"
echo "  Atualizar:   ~/ultron/atualizar.sh"
echo "  Configurar:  gedit ~/ultron/config.env"
