#!/usr/bin/env bash
# Baixa a versão mais nova do Ultron do GitHub e reinstala o que faltar.
exec bash <(curl -fsSL "https://raw.githubusercontent.com/CarloRenan/ultron/main/instalar.sh?$(date +%s)")
