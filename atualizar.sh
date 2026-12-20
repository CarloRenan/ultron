#!/usr/bin/env bash
# Atualiza o Ultron a partir do GitHub (CarloRenan/ultron).
# Sem internet para o GitHub, usa o ultron-v*.zip mais novo da pasta Downloads, se houver.
SCRIPT="$(curl -fsSL "https://raw.githubusercontent.com/CarloRenan/ultron/main/instalar.sh?$(date +%s)" 2>/dev/null)"
if [ -n "$SCRIPT" ]; then
  exec bash <(printf '%s\n' "$SCRIPT")
fi
ZIP="$(ls -t "$HOME"/Downloads/ultron-v*.zip 2>/dev/null | head -1)"
if [ -n "$ZIP" ]; then
  echo "==> Sem acesso ao GitHub; atualizando a partir de $ZIP"
  TMP="$(mktemp -d)"
  unzip -q -o "$ZIP" -d "$TMP" && exec bash "$TMP/ultron/instalar.sh"
fi
echo "Não consegui atualizar: sem acesso ao GitHub e sem ultron-vX.zip na pasta Downloads."
exit 1
