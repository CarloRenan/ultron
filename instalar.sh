#!/usr/bin/env bash
# Instala ou atualiza o Ultron no Ubuntu.
# Uso (instalar e atualizar é o mesmo comando):
#   bash <(curl -fsSL https://raw.githubusercontent.com/CarloRenan/ultron/main/instalar.sh)
set -e
REPO="CarloRenan/ultron"
DEST="$HOME/ultron"

echo "==> Baixando a versão mais nova do Ultron"
TMP="$(mktemp -d)"
curl -fsSL "https://github.com/$REPO/archive/refs/heads/main.tar.gz" | tar xz -C "$TMP"
mkdir -p "$DEST"
cp -r "$TMP/ultron-main/." "$DEST/"
rm -rf "$TMP"
cd "$DEST"

# Configuração: criada só na primeira vez; suas edições em config.env são mantidas
[ -f config.env ] || cp config.exemplo.env config.env
ler_config() { grep -E "^$1=" config.env | tail -1 | cut -d= -f2- | tr -d '"' ; }
MODELO="$(ler_config ULTRON_MODELO)"; MODELO="${MODELO:-llama3.2:3b}"
WHISPER="$(ler_config ULTRON_WHISPER)"; WHISPER="${WHISPER:-base}"

echo "==> Pacotes do sistema"
FALTA=""
for p in python3-venv python3-pip portaudio19-dev alsa-utils pulseaudio-utils curl; do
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
ollama pull "$MODELO"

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
.venv/bin/python -c "from faster_whisper import WhisperModel; WhisperModel('$WHISPER', device='cpu', compute_type='int8')" 2>/dev/null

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
