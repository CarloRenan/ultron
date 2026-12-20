#!/usr/bin/env bash
# Atualiza o Ultron.
# 1) Se houver um ultron-v*.zip na pasta Downloads, usa o mais novo.
# 2) Senão, tenta baixar do GitHub (CarloRenan/ultron).
ZIP="$(ls -t "$HOME"/Downloads/ultron-v*.zip 2>/dev/null | head -1)"
if [ -n "$ZIP" ]; then
  echo "==> Atualizando a partir de $ZIP"
  TMP="$(mktemp -d)"
  unzip -q -o "$ZIP" -d "$TMP" && exec bash "$TMP/ultron/instalar.sh"
fi
SCRIPT="$(curl -fsSL "https://raw.githubusercontent.com/CarloRenan/ultron/main/instalar.sh?$(date +%s)" 2>/dev/null)"
if [ -z "$SCRIPT" ]; then
  echo "Não achei atualização. Baixe o ultron-vX.zip mais novo para a pasta Downloads e rode de novo."
  exit 1
fi
exec bash <(printf '%s\n' "$SCRIPT")
