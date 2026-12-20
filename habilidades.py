"""
Habilidades do Ultron: o que ele sabe fazer além de conversar.

Cada habilidade reconhece frases em português e executa uma ação no computador
ou na internet. Frases que nenhuma habilidade reconhece vão para o modelo de IA.
Para ensinar sites novos, edite sites.txt (uma linha por site: nome = endereço).
"""
import datetime
import difflib
import glob
import os
import queue
import re
import shlex
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import webbrowser

import requests

from hud import _ler_bateria, _ler_cpu, _ler_mem, _ler_temp

BASE = os.path.dirname(os.path.abspath(__file__))
ARQ_NOTAS = os.path.join(BASE, "notas.txt")
ARQ_SITES = os.path.join(BASE, "sites.txt")
ARQ_MEMORIA = os.path.join(BASE, "memoria.txt")
APP_DOMINIOS = ("chatgpt.com", "chat.openai.com", "claude.ai", "gemini.google.com", "web.whatsapp.com")

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]


# ====================== texto ======================
def normalizar(t):
    t = unicodedata.normalize("NFD", t.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def limpar(t):
    """Minúsculas, sem acento e sem pontuação (mantém ':' de horários)."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9: ]", " ", normalizar(t))).strip()


def compacto(t):
    return limpar(t).replace(" ", "")


def palavras_originais(texto):
    """Palavras do texto original (com acentos), na mesma ordem das palavras de limpar()."""
    return re.findall(r"\d{1,2}:\d{2}|[^\W_]+", texto)


def resto_original(texto, n):
    """O texto original depois das n primeiras palavras (preserva acentos e pontuação)."""
    if n <= 0:
        return texto.strip()
    for i, m in enumerate(re.finditer(r"\d{1,2}:\d{2}|[^\W_]+", texto)):
        if i == n - 1:
            return texto[m.end():].strip(" ,.:;!?-")
    return ""


def tirar_final(t, padrao):
    return re.sub(padrao + r"$", "", t).strip(" ,.!?")


# ====================== números e tempo ======================
UNIDADES = {"zero": 0, "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5,
            "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12, "treze": 13,
            "catorze": 14, "quatorze": 14, "quinze": 15, "dezesseis": 16, "dezessete": 17,
            "dezoito": 18, "dezenove": 19}
DEZENAS = {"vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50, "sessenta": 60,
           "setenta": 70, "oitenta": 80, "noventa": 90, "cem": 100}


def num_palavra(p):
    if p.isdigit():
        return int(p)
    return UNIDADES.get(p, DEZENAS.get(p))


def ler_numero(toks, i):
    """Lê '25' ou 'vinte e cinco' a partir de toks[i]. Devolve (valor, próximo índice) ou (None, i)."""
    if i >= len(toks):
        return None, i
    v = num_palavra(toks[i])
    if v is None:
        return None, i
    j = i + 1
    if v >= 20 and v % 10 == 0 and j + 1 < len(toks) and toks[j] == "e":
        u = num_palavra(toks[j + 1])
        if u is not None and 0 < u < 10:
            return v + u, j + 2
    return v, j


def primeiro_numero(toks):
    for i in range(len(toks)):
        v, _ = ler_numero(toks, i)
        if v is not None:
            return v
    return None


def unidade_tempo(p):
    if p.startswith("segundo") or p == "seg":
        return 1
    if p.startswith("minuto") or p == "min":
        return 60
    if p.startswith("hora") or p == "h":
        return 3600
    return None


CONECTORES_TEMPO = {"em", "de", "por", "daqui", "a", "dentro", "apos", "pra", "para", "durante"}


def achar_duracao(toks):
    """'10 minutos', 'meia hora', 'uma hora e meia', '1 hora e 30 minutos'. Devolve (segundos, índices usados)."""
    total, usados, i = 0, set(), 0
    while i < len(toks):
        if toks[i] == "meia" and i + 1 < len(toks) and unidade_tempo(toks[i + 1]) == 3600:
            total += 1800
            grupo, fim = {i, i + 1}, i + 2
        else:
            v, j = ler_numero(toks, i)
            mult = unidade_tempo(toks[j]) if v is not None and j < len(toks) else None
            if not mult:
                i += 1
                continue
            total += v * mult
            grupo, fim = set(range(i, j + 1)), j + 1
            if mult == 3600 and fim + 1 < len(toks) and toks[fim] == "e" and toks[fim + 1] == "meia":
                total += 1800
                grupo |= {fim, fim + 1}
                fim += 2
        inicio = min(grupo)
        if inicio >= 2 and toks[inicio - 1] == "e" and (inicio - 2) in usados:
            grupo.add(inicio - 1)
        else:
            k = inicio - 1
            while k >= 0 and toks[k] in CONECTORES_TEMPO and k not in usados and inicio - k <= 2:
                grupo.add(k)
                k -= 1
        usados |= grupo
        i = fim
    return total, usados


def achar_horario(toks):
    """'às 15h', 'às 15:30', 'às 3 da tarde', 'às 15 e 30'. Devolve (datetime, índices usados)."""
    for i, t in enumerate(toks):
        if t not in ("as", "a") or i + 1 >= len(toks):
            continue
        if t == "a":  # "à uma", "à 1h": só aceita "a" quando o que vem depois tem cara de horário
            prox = toks[i + 1]
            depois = toks[i + 2] if i + 2 < len(toks) else ""
            if not (prox in ("uma", "1") or re.fullmatch(r"\d{1,2}(h\d{0,2}|:\d{2})", prox)
                    or (num_palavra(prox) is not None and depois in ("da", "h", "hora", "horas"))):
                continue
        j = i + 1
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", toks[j]) or re.fullmatch(r"(\d{1,2})h(\d{2})?", toks[j])
        if m:
            h, mi, k = int(m.group(1)), int(m.group(2) or 0), j + 1
        else:
            h, k = ler_numero(toks, j)
            if h is None:
                continue
            mi = 0
            if k < len(toks) and unidade_tempo(toks[k]) in (1, 60):
                continue  # "às 5 minutos" não é horário
            if k < len(toks) and toks[k] in ("h", "hora", "horas"):
                k += 1
            if k + 1 < len(toks) and toks[k] == "e":
                if toks[k + 1] == "meia":
                    mi, k = 30, k + 2
                else:
                    v, k2 = ler_numero(toks, k + 1)
                    if v is not None and v < 60:
                        mi, k = v, k2
                        if k < len(toks) and toks[k].startswith("minuto"):
                            k += 1
        if k + 1 < len(toks) and toks[k] == "da" and toks[k + 1] in ("tarde", "noite"):
            if h < 12:
                h += 12
            k += 2
        elif k + 1 < len(toks) and toks[k] == "da" and toks[k + 1] in ("manha", "madrugada"):
            k += 2
        if not (0 <= h < 24 and 0 <= mi < 60):
            continue
        agora = datetime.datetime.now()
        alvo = agora.replace(hour=h, minute=mi, second=0, microsecond=0)
        if alvo <= agora:
            alvo += datetime.timedelta(days=1)
        usados = set(range(i, k))
        if i > 0 and toks[i - 1] in ("para", "pra", "hoje"):
            usados.add(i - 1)
        return alvo, usados
    return None, set()


def horas_faladas(h):
    return {1: "uma", 2: "duas", 21: "vinte e uma", 22: "vinte e duas"}.get(h, str(h))


def hora_falada(h, m):
    if h == 0 and m == 0:
        return "meia-noite"
    if h == 12 and m == 0:
        return "meio-dia"
    base = "meia-noite" if h == 0 else "meio-dia" if h == 12 else horas_faladas(h)
    return base if m == 0 else f"{base} e {m}"


def hora_com_sufixo(h, m):
    if m:
        return hora_falada(h, m)
    return {0: "meia-noite", 12: "meio-dia", 1: "uma hora"}.get(h, f"{horas_faladas(h)} horas")


def frase_hora(agora=None):
    a = agora or datetime.datetime.now()
    texto = hora_falada(a.hour, a.minute)
    singular = a.hour in (0, 1, 12)
    if a.minute == 0 and a.hour not in (0, 12):
        return f"{'É' if singular else 'São'} {texto} {'hora' if singular else 'horas'} em ponto."
    return f"{'É' if singular else 'São'} {texto}."


def falar_duracao(s):
    s = int(round(s))
    h, resto = divmod(s, 3600)
    m, seg = divmod(resto, 60)
    partes = []
    if h:
        partes.append(f"{horas_faladas(h)} hora{'s' if h > 1 else ''}")
    if m:
        partes.append(f"{m} minuto{'s' if m > 1 else ''}")
    if seg and not h:
        partes.append(f"{seg} segundo{'s' if seg > 1 else ''}")
    return " e ".join(partes) or "0 segundos"


# ====================== respostas ======================
class Resposta:
    """O que o Ultron faz depois de uma habilidade: falar, mostrar na tela, perguntar ao modelo ou sair."""

    def __init__(self, falar="", mostrar=None, pergunta_llm=None, sair=False):
        self.falar = falar
        self.mostrar = mostrar
        self.pergunta_llm = pergunta_llm
        self.sair = sair

    def __repr__(self):
        return f"Resposta(falar={self.falar!r}, llm={bool(self.pergunta_llm)}, sair={self.sair})"


HESITACOES = {"e", "eh", "ah", "ahn", "ha", "hum", "hmm", "entao", "tipo", "oi", "ola", "ei", "ue", "opa"}

# Começos de frase que são claramente comandos (aceitos mesmo sem dizer "Ultron")
COMECO_COMANDO = re.compile(
    r"^(abre|abra|abrir|abri|abram|abrem|fecha|feche|fechar|fechem|toca|toque|tocar|pausa|pause|pausar|para|pare|parar|continua|"
    r"continue|proxima|pula|pular|aumenta|aumente|abaixa|abaixe|diminui|diminua|sobe|suba|baixa|baixe|volume|"
    r"brilho|silencia|muta|desmuta|volta o som|tira o som|me lembra|me lembre|me avisa|me avise|timer|"
    r"temporizador|pesquisa|pesquise|procura|procure|pergunta|pergunte|que horas|vai pro|vai para|entra no|"
    r"entra na|liga o som|musica anterior|o que (esta|ta|estou|to) (tocando|escutando|ouvindo))\b")


EDUCACAO = re.compile(r"^((voce|vc|ultron) )?(pode|poderia|podia|consegue|conseguiria|da pra|dava pra|daria pra|"
                      r"quero que voce|eu quero que voce|preciso que voce|por favor|por gentileza|faz o favor de|"
                      r"faca o favor de|me faz um favor|tem como|teria como|sera que voce pode|sera que da pra)\s+")

# Começos de frase com cara de pedido de ação (para chamar a IA quando as regras não entendem)
COMECO_ACAO = re.compile(
    COMECO_COMANDO.pattern[:-3] + r"|bota|coloca|coloque|poe|ponha|manda|mande|cria|crie|salva|salve|liga|ligue|"
    r"desliga|desligue|entra|entre|vai|va|mostra|mostre|deixa|deixe|quero (ouvir|escutar|ver|abrir)|"
    r"da uma olhada|procura|busca|busque|acessa|acesse|inicia|inicie|executa|execute|anota|anote|toca)\b")


def tirar_hesitacoes(cmd):
    """Tira 'é...', 'hum', 'pode', 'por favor' do começo. Devolve (comando original sem eles, texto limpo)."""
    for _ in range(3):
        t = limpar(cmd)
        toks = t.split()
        k = 0
        while k < len(toks) - 1 and toks[k] in HESITACOES:
            k += 1
        m = EDUCACAO.match(" ".join(toks[k:]))
        if m and len(toks) - k > len(m.group(0).split()):
            k += len(m.group(0).split())
        if not k:
            return cmd, t
        cmd = resto_original(cmd, k)
    return cmd, limpar(cmd)


def parece_acao(cmd):
    _, t = tirar_hesitacoes(cmd)
    return bool(t) and bool(COMECO_ACAO.match(t))


VERBOS_DIVISAO = ("abre", "abra", "abram", "fecha", "feche", "toca", "toque", "bota", "coloca", "pesquisa",
                  "pesquise", "procura", "aumenta", "aumente", "abaixa", "abaixe", "diminui", "diminua", "pausa",
                  "pause", "para", "pare", "liga", "desliga", "anota", "pergunta", "volume", "brilho", "silencia",
                  "continua", "proxima", "vai", "entra", "mostra", "manda", "cria", "deixa", "deixe", "poe")


def dividir_comandos(cmd):
    """'abre o Spotify e toca Coldplay' -> ['abre o Spotify', 'toca Coldplay']."""
    palavras = list(re.finditer(r"\d{1,2}:\d{2}|[^\W_]+", cmd))
    norm = [limpar(m.group()) for m in palavras]
    cortes = []
    for i, w in enumerate(norm[:-1]):
        if w in ("e", "depois", "tambem") and i > 1:
            j = i + 1
            while j < len(norm) and norm[j] in ("depois", "tambem", "e"):
                j += 1
            seguinte = norm[j] if j < len(norm) else ""
            dois = " ".join(norm[j:j + 2])
            if seguinte in VERBOS_DIVISAO or dois in ("me lembra", "me avisa"):
                cortes.append((palavras[i].start(), palavras[j].start()))
    if not cortes:
        return [cmd]
    partes, inicio = [], 0
    for fim_parte, comeco in cortes:
        partes.append(cmd[inicio:fim_parte].strip(" ,;"))
        inicio = comeco
    partes.append(cmd[inicio:].strip(" ,;"))
    return [p for p in partes if p]


def carregar_memoria(limite=30):
    if not os.path.exists(ARQ_MEMORIA):
        return []
    with open(ARQ_MEMORIA, encoding="utf-8") as f:
        fatos = [l.strip()[2:] if l.startswith("- ") else l.strip() for l in f if l.strip()]
    return fatos[-limite:]


def parece_comando(cmd):
    _, t = tirar_hesitacoes(cmd)
    return bool(t) and len(t.split()) <= 9 and bool(COMECO_COMANDO.match(t))


SIM = {"sim", "pode", "confirmo", "confirma", "claro", "isso", "manda", "vai", "positivo", "ok",
       "beleza", "faz", "quero", "exatamente", "certo"}
NAO = {"nao", "cancela", "cancelar", "deixa", "esquece", "negativo", "nada"}


def eh_sim(t):
    p = t.split()
    return bool(p) and (p[0] in SIM or "com certeza" in t or "pode ser" in t)


def eh_nao(t):
    p = t.split()
    return bool(p) and p[0] in NAO


AJUDA_FALADA = ("Eu abro apps e sites, como o ChatGPT e o YouTube, pesquiso na internet, controlo volume, "
                "brilho e música, crio lembretes e anotações, digo o clima e o estado do notebook. "
                "A lista completa está na tela.")
AJUDA_LISTA = """O QUE O ULTRON SABE FAZER
• "abre o ChatGPT", "abre o Spotify", "fecha o Spotify", "abre a pasta Downloads"
• "pergunta pro GPT como fazer um bolo"
• "pesquisa preço de notebook", "toca lo-fi no YouTube"
• "aumenta o volume", "volume em 30", "diminui o brilho"
• "para", "pausa a música", "próxima música", "o que está tocando?"
• "me lembra de tirar o bolo em 10 minutos", "timer de 5 minutos", "me lembra às 15h de ligar pro João"
• "quanto tempo falta?", "cancela os lembretes"
• "anota comprar pão", "lê minhas notas"
• "como está o tempo?", "vai chover amanhã?"
• "como está a bateria?", "uso de memória", "temperatura do processador"
• "lê o que eu copiei", "resume o que eu copiei", "traduz o que eu copiei"
• "procura o arquivo relatório"
• "bloqueia a tela", "suspende o computador", "desliga o computador"
• "salva o link copiado como TCC" e depois "abre a conversa do TCC"
• "lembra que meu aniversário é em março", "o que você sabe sobre mim?", "esquece que..."
• "abre o Spotify e aumenta o volume" (vários pedidos de uma vez)
• "que horas são?", "repete", "fala mais devagar"
• "desligar" fecha o Ultron
Comandos como "abre o Spotify" ou "pausa a música" funcionam mesmo sem dizer "Ultron".
Depois que ele responde, você tem alguns segundos para continuar sem repetir o nome."""


# ====================== sites ======================
_SITES_PADRAO = [
    (("chatgpt", "chat gpt", "gpt", "gepeto", "jipiti", "chat gepeto", "chat jipiti", "open ai"), "https://chatgpt.com", True),
    (("claude",), "https://claude.ai", True),
    (("gemini",), "https://gemini.google.com/app", True),
    (("youtube", "you tube", "iutubi"), "https://www.youtube.com", False),
    (("gmail", "email", "e mail", "meu email", "meus emails"), "https://mail.google.com", False),
    (("google",), "https://www.google.com", False),
    (("google drive", "drive", "meu drive"), "https://drive.google.com", False),
    (("agenda", "google agenda", "calendario", "minha agenda"), "https://calendar.google.com", False),
    (("whatsapp", "whats", "zap", "zapzap", "whatsapp web"), "https://web.whatsapp.com", True),
    (("instagram", "insta"), "https://www.instagram.com", False),
    (("facebook",), "https://www.facebook.com", False),
    (("github", "git hub"), "https://github.com", False),
    (("netflix",), "https://www.netflix.com", False),
    (("linkedin", "linkedin"), "https://www.linkedin.com", False),
    (("twitter", "x"), "https://x.com", False),
    (("mapa", "mapas", "maps", "google maps"), "https://www.google.com/maps", False),
    (("tradutor", "google tradutor"), "https://translate.google.com", False),
    (("noticias", "google noticias"), "https://news.google.com/?hl=pt-BR&gl=BR&ceid=BR:pt-419", False),
    (("g1",), "https://g1.globo.com", False),
    (("spotify web",), "https://open.spotify.com", False),
]


NOMES_ATALHOS = {}


def carregar_sites():
    sites = {}
    NOMES_ATALHOS.clear()
    for nomes, url, como_app in _SITES_PADRAO:
        for n in nomes:
            sites[compacto(n)] = (url, como_app)
    if os.path.exists(ARQ_SITES):
        with open(ARQ_SITES, encoding="utf-8") as f:
            for linha in f:
                linha = linha.strip()
                if not linha or linha.startswith("#") or "=" not in linha:
                    continue
                nome, url = (x.strip() for x in linha.split("=", 1))
                if not url.startswith("http"):
                    url = "https://" + url
                sites[compacto(nome)] = (url, any(d in url for d in APP_DOMINIOS))
                NOMES_ATALHOS[compacto(nome)] = nome
    return sites


# ====================== apps instalados ======================
PASTAS_APPS = ["~/.local/share/applications", "~/.local/share/flatpak/exports/share/applications",
               "/var/lib/flatpak/exports/share/applications", "/var/lib/snapd/desktop/applications",
               "/usr/local/share/applications", "/usr/share/applications"]

# Palavras genéricas -> programas preferidos (nome do arquivo .desktop, sem extensão)
GENERICOS = {
    "navegador": ["@navegador"], "internet": ["@navegador"], "browser": ["@navegador"],
    "arquivos": ["org.gnome.Nautilus", "nautilus"], "gerenciador de arquivos": ["org.gnome.Nautilus"],
    "explorador de arquivos": ["org.gnome.Nautilus"],
    "terminal": ["org.gnome.Ptyxis", "org.gnome.Terminal", "gnome-terminal"],
    "calculadora": ["org.gnome.Calculator", "gnome-calculator"],
    "configuracoes": ["gnome-control-center", "org.gnome.Settings"], "configuracao": ["gnome-control-center"],
    "ajustes": ["gnome-control-center"],
    "editor": ["org.gnome.TextEditor", "gnome-text-editor", "org.gnome.gedit"],
    "editor de texto": ["org.gnome.TextEditor", "gnome-text-editor", "org.gnome.gedit"],
    "bloco de notas": ["org.gnome.TextEditor", "gnome-text-editor", "org.gnome.gedit"],
    "loja": ["snap-store_snap-store", "io.snapcraft.Store", "org.gnome.Software"],
    "loja de aplicativos": ["snap-store_snap-store", "io.snapcraft.Store", "org.gnome.Software"],
    "camera": ["org.gnome.Snapshot", "cheese", "org.gnome.Cheese"],
    "monitor do sistema": ["gnome-system-monitor", "org.gnome.SystemMonitor"],
    "gerenciador de tarefas": ["gnome-system-monitor", "org.gnome.SystemMonitor"],
    "vs code": ["code", "code_code", "com.visualstudio.code"], "vscode": ["code", "code_code", "com.visualstudio.code"],
    "codigo": ["code", "code_code"],
}


def ler_desktop(caminho):
    campos, secao = {}, None
    try:
        with open(caminho, encoding="utf-8", errors="ignore") as f:
            for linha in f:
                linha = linha.strip()
                if linha.startswith("["):
                    secao = linha
                    continue
                if secao != "[Desktop Entry]" or "=" not in linha:
                    continue
                k, v = linha.split("=", 1)
                campos.setdefault(k.strip(), v.strip())
    except OSError:
        return None
    if campos.get("Type", "Application") != "Application":
        return None
    if campos.get("NoDisplay", "").lower() == "true" or campos.get("Hidden", "").lower() == "true":
        return None
    nomes = [campos[k] for k in ("Name[pt_BR]", "Name[pt]", "Name") if campos.get(k)]
    if not nomes:
        return None
    extras = [campos[k] for k in ("GenericName[pt_BR]", "GenericName[pt]", "GenericName") if campos.get(k)]
    for k in ("Keywords[pt_BR]", "Keywords[pt]", "Keywords"):
        extras += [p for p in campos.get(k, "").split(";") if p]
    return {"id": os.path.basename(caminho)[:-8], "caminho": caminho, "nome": nomes[0],
            "nomes": nomes, "extras": extras, "exec": campos.get("Exec", "")}


class Apps:
    def __init__(self):
        self.itens, self.por_id = [], {}
        self.carregar()

    def carregar(self):
        vistos, itens = set(), []
        for pasta in PASTAS_APPS:
            for arq in sorted(glob.glob(os.path.join(os.path.expanduser(pasta), "*.desktop"))):
                ident = os.path.basename(arq)
                if ident in vistos:
                    continue
                vistos.add(ident)
                info = ler_desktop(arq)
                if info:
                    itens.append(info)
        self.itens = itens
        self.por_id = {i["id"]: i for i in itens}

    @staticmethod
    def _pontuar(alvo, item):
        al, ac = limpar(alvo), compacto(alvo)
        melhor = 0
        for nome in item["nomes"]:
            nl, nc = limpar(nome), compacto(nome)
            if not nc:
                continue
            if ac == nc:
                return 100
            if len(ac) >= 4 and len(nc) >= 3 and (nc.startswith(ac) or ac.startswith(nc)):
                melhor = max(melhor, 90)
            if al and set(al.split()) <= set(nl.split()):
                melhor = max(melhor, 85)
            r = difflib.SequenceMatcher(None, ac, nc).ratio()
            if r >= 0.8:
                melhor = max(melhor, int(r * 85))
        for e in item["extras"]:
            el, ec = limpar(e), compacto(e)
            if ec and ac == ec:
                melhor = max(melhor, 80)
            elif al and len(al) >= 4 and al in el.split():
                melhor = max(melhor, 70)
        return melhor

    def achar(self, alvo):
        melhor, item = 0, None
        for i in self.itens:
            p = self._pontuar(alvo, i)
            if p > melhor:
                melhor, item = p, i
        return melhor, item

    def navegador_padrao(self):
        try:
            ident = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True,
                                   text=True, timeout=3).stdout.strip()
        except Exception:
            ident = ""
        ident = ident[:-8] if ident.endswith(".desktop") else ident
        for i in (ident, "firefox_firefox", "firefox", "google-chrome", "chromium_chromium"):
            if i in self.por_id:
                return self.por_id[i]
        return None

    def generico(self, alvo):
        for ident in GENERICOS.get(limpar(alvo), []):
            if ident == "@navegador":
                nav = self.navegador_padrao()
                if nav:
                    return nav
            elif ident in self.por_id:
                return self.por_id[ident]
        return None


def lancar(cmd):
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def abrir_app_item(item):
    if shutil.which("gio") and lancar(["gio", "launch", item["caminho"]]):
        return True
    if shutil.which("gtk-launch") and lancar(["gtk-launch", item["id"]]):
        return True
    partes = [p for p in shlex.split(item["exec"]) if not re.fullmatch(r"%[a-zA-Z]", p)]
    return bool(partes) and lancar(partes)


WRAPPERS = {"google-chrome": "chrome", "google-chrome-stable": "chrome", "chromium-browser": "chromium",
            "brave-browser": "brave", "microsoft-edge": "msedge", "microsoft-edge-stable": "msedge"}


def processo_do_app(item):
    """Nome do processo para fechar o app: ('proc', nome), ('flatpak', id) ou None se não for seguro."""
    try:
        partes = shlex.split(item["exec"])
    except ValueError:
        partes = item["exec"].split()
    partes = [p for p in partes if not re.fullmatch(r"%[a-zA-Z]", p)]
    while partes and (partes[0] == "env" or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", partes[0])):
        partes.pop(0)
    if not partes:
        return None
    if any(p.startswith(("--app-id=", "--app=")) for p in partes):
        return None  # app web do Chrome: fechar mataria o navegador todo
    exe = os.path.basename(partes[0])
    if exe == "flatpak":
        ident = next((p for p in reversed(partes) if not p.startswith("-") and p != "run" and "." in p), None)
        return ("flatpak", ident) if ident else None
    if exe in ("sh", "bash", "python", "python3", "java"):
        return None
    return ("proc", WRAPPERS.get(exe, exe))


NAVEGADORES_APP = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                   "brave-browser", "microsoft-edge")


def abrir_url(url, como_app=False):
    if como_app:
        for nav in NAVEGADORES_APP:
            if shutil.which(nav):
                return lancar([nav, f"--app={url}"])
    preferido = os.environ.get("ULTRON_NAVEGADOR", "").strip()
    if preferido and shutil.which(preferido):
        return lancar([preferido, url])
    if shutil.which("xdg-open"):
        return lancar(["xdg-open", url])
    return webbrowser.open(url)


PASTAS_XDG = {"downloads": "DOWNLOAD", "download": "DOWNLOAD", "transferencias": "DOWNLOAD",
              "baixados": "DOWNLOAD", "documentos": "DOCUMENTS", "imagens": "PICTURES",
              "fotos": "PICTURES", "musicas": "MUSIC", "musica": "MUSIC", "videos": "VIDEOS",
              "area de trabalho": "DESKTOP", "desktop": "DESKTOP", "pessoal": "HOME",
              "home": "HOME", "inicio": "HOME", "minha pasta": "HOME", "ultron": "ULTRON"}
PASTAS_PADRAO = {"DOWNLOAD": "Downloads", "DOCUMENTS": "Documents", "PICTURES": "Pictures",
                 "MUSIC": "Music", "VIDEOS": "Videos", "DESKTOP": "Desktop"}

TIPOS_ARQUIVO = {"pdf": (".pdf",), "planilha": (".xlsx", ".xls", ".ods", ".csv"),
                 "foto": (".jpg", ".jpeg", ".png", ".heic", ".webp"),
                 "imagem": (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"),
                 "documento": (".pdf", ".docx", ".doc", ".odt", ".txt", ".md"),
                 "video": (".mp4", ".mkv", ".webm", ".avi"), "musica": (".mp3", ".flac", ".ogg", ".m4a")}


def procurar_arquivos(termo, extensoes=None, limite_tempo=3.0):
    raiz = os.path.expanduser("~")
    palavras = limpar(termo).split()
    ignorar = {"node_modules", "__pycache__", "snap", ".venv", "venv", "site-packages"}
    achados, inicio = [], time.time()
    for pasta, subpastas, arquivos in os.walk(raiz):
        if time.time() - inicio > limite_tempo:
            break
        nivel = pasta[len(raiz):].count(os.sep)
        subpastas[:] = [d for d in subpastas if not d.startswith(".") and d not in ignorar
                        and nivel < 6 and not os.path.ismount(os.path.join(pasta, d))]
        for a in arquivos:
            if extensoes and not a.lower().endswith(extensoes):
                continue
            na = limpar(os.path.splitext(a)[0])
            if palavras and all(p in na for p in palavras):
                achados.append(os.path.join(pasta, a))
    achados.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)
    return achados


# ====================== clima ======================
CLIMA_CODIGOS = {0: "céu limpo", 1: "céu quase limpo", 2: "parcialmente nublado", 3: "nublado",
                 45: "com neblina", 48: "com neblina", 51: "com garoa fraca", 53: "com garoa",
                 55: "com garoa forte", 56: "com garoa gelada", 57: "com garoa gelada",
                 61: "com chuva fraca", 63: "com chuva", 65: "com chuva forte", 66: "com chuva gelada",
                 67: "com chuva gelada", 71: "com neve fraca", 73: "com neve", 75: "com neve forte",
                 77: "com granizo fino", 80: "com pancadas de chuva fracas", 81: "com pancadas de chuva",
                 82: "com pancadas de chuva fortes", 85: "com pancadas de neve", 86: "com pancadas de neve",
                 95: "com trovoadas", 96: "com trovoadas e granizo", 99: "com trovoadas e granizo"}


# ====================== lembretes ======================
class Lembretes:
    def __init__(self, hud, avisos):
        self.hud, self.avisos = hud, avisos
        self.lista, self.lock = [], threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    def adicionar(self, segundos, texto_aviso, rotulo):
        with self.lock:
            self.lista.append({"fim": time.time() + segundos, "aviso": texto_aviso, "rotulo": rotulo})
            self.lista.sort(key=lambda l: l["fim"])
        self._mostrar()

    def cancelar_todos(self):
        with self.lock:
            n = len(self.lista)
            self.lista.clear()
        self._mostrar()
        return n

    def ativos(self):
        with self.lock:
            return list(self.lista)

    def _mostrar(self):
        if self.hud:
            self.hud.info(lembretes=[{"texto": l["rotulo"], "fim": l["fim"]} for l in self.ativos()])

    def _loop(self):
        while True:
            time.sleep(1)
            agora = time.time()
            with self.lock:
                vencidos = [l for l in self.lista if l["fim"] <= agora]
                self.lista = [l for l in self.lista if l["fim"] > agora]
            for l in vencidos:
                if shutil.which("notify-send"):
                    lancar(["notify-send", "-a", "Ultron", "-i", os.path.join(BASE, "icone.svg"),
                            "-u", "critical", "Ultron", l["aviso"]])
                self.avisos.put(l["aviso"])
            if vencidos:
                self._mostrar()


# ====================== habilidades ======================
class Habilidades:
    def __init__(self, hud=None):
        self.hud = hud
        self.avisos = queue.Queue()          # avisos de lembretes para o Ultron falar
        self.lembretes = Lembretes(hud, self.avisos)
        self.apps = Apps()
        self.sites = carregar_sites()
        self.pendente = None                 # (função, validade) aguardando "sim"
        self.ultima = ""                     # última coisa falada, para "repete"
        self.reiniciar = False
        self.direto = False
        self.simular = False                 # True: só confere se entende, sem executar nada
        self.velocidade = float(os.environ.get("ULTRON_VELOCIDADE_FALA", "1.0"))
        self._local = None
        self.ordem = [self.h_sair, self.h_ajuda, self.h_repetir, self.h_hora_data, self.h_energia,
                      self.h_volume, self.h_brilho, self.h_midia, self.h_atalho, self.h_memoria,
                      self.h_lembretes, self.h_notas,
                      self.h_clima, self.h_sistema, self.h_copiado, self.h_perguntar_ia,
                      self.h_arquivo, self.h_pesquisar, self.h_tocar, self.h_fechar, self.h_abrir,
                      self.h_velocidade]

    # ---------- utilidades ----------
    SOMENTE_LEITURA = {("pactl", "get-sink-volume"), ("pactl", "get-default-source"), ("playerctl", "metadata"),
                       ("xdg-user-dir",), ("xdg-settings",), ("wl-paste",), ("xclip",), ("xsel",)}

    def simulando(self):
        hab = self

        class _Ctx:
            def __enter__(self):
                hab.simular = True

            def __exit__(self, *a):
                hab.simular = False
        return _Ctx()

    def lancar(self, cmd):
        return True if self.simular else lancar(cmd)

    def abrir_url(self, url, como_app=False):
        return True if self.simular else abrir_url(url, como_app)

    def abrir_app_item(self, item):
        return True if self.simular else abrir_app_item(item)

    def rodar(self, cmd, timeout=5):
        if self.simular and tuple(cmd[:2]) not in self.SOMENTE_LEITURA and (cmd[0],) not in self.SOMENTE_LEITURA:
            return 0, ""
        return self._rodar(cmd, timeout)

    def _rodar(self, cmd, timeout=5):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return r.returncode, r.stdout.strip()
        except Exception as e:
            return 1, str(e)

    def tem(self, programa):
        return shutil.which(programa) is not None

    def confirmar(self, pergunta, acao):
        if not self.simular:
            self.pendente = (acao, time.time() + 25)
        return Resposta(pergunta)

    def esperando_resposta(self):
        return bool(self.pendente and self.pendente[1] > time.time())

    # ---------- entrada principal ----------
    def interpretar(self, cmd, direto=False):
        """Devolve uma Resposta se alguma habilidade entendeu o comando; senão None (vai para o modelo).
        direto=True: frase dita sem "Ultron"; só aceita comandos claros e que deram certo."""
        cmd, t = tirar_hesitacoes(cmd)
        if not t:
            return None
        self.direto = direto
        if direto:
            if not parece_comando(cmd):
                return None
            for h in (self.h_hora_data, self.h_volume, self.h_brilho, self.h_midia, self.h_lembretes,
                      self.h_perguntar_ia, self.h_pesquisar, self.h_tocar, self.h_fechar, self.h_abrir):
                r = h(cmd, t)
                if r is not None:
                    return r
            return None
        if self.pendente:
            acao, validade = self.pendente
            self.pendente = None
            if validade > time.time():
                if eh_sim(t):
                    return Resposta(acao())
                if eh_nao(t):
                    return Resposta("Tudo bem, cancelado.")
        for h in self.ordem:
            r = h(cmd, t)
            if r is not None:
                return r
        return None

    # ---------- básicas ----------
    def h_sair(self, cmd, t):
        if re.fullmatch(r"(reinicia|reiniciar|reinicie|reinicializa)( o)? (ultron|voce|se)( por favor)?", t):
            self.reiniciar = True
            return Resposta("Reiniciando. Já volto.", sair=True)
        if re.fullmatch(r"(pode )?(desligar|desliga|desligue|encerrar|encerra|encerre|sair|tchau|ate mais|"
                        r"vai dormir|dormir|desliga ai|se desliga)( ultron| voce| por favor)?", t):
            return Resposta("Desligando. Até a próxima.", sair=True)
        return None

    def h_ajuda(self, cmd, t):
        if re.search(r"\b(o que (voce )?(sabe|consegue|pode) fazer|quais (sao )?(os )?(seus )?comandos|"
                     r"suas (funcoes|habilidades)|me ajuda com os comandos|lista de comandos)\b", t) \
                or t in ("ajuda", "socorro ultron", "comandos", "help"):
            return Resposta(AJUDA_FALADA, mostrar=AJUDA_LISTA)
        return None

    def h_repetir(self, cmd, t):
        if re.fullmatch(r"(repete|repita|repetir|pode repetir|fala de novo|como|o que voce disse|nao entendi)"
                        r"( isso| ai| por favor| de novo)?", t):
            return Resposta(self.ultima or "Ainda não falei nada.")
        return None

    def h_hora_data(self, cmd, t):
        a = datetime.datetime.now()
        if re.search(r"\bque horas\b|\bhoras? (sao|e agora)\b|\bme diz a hora\b|\bqual (e )?a hora\b", t):
            return Resposta(frase_hora(a))
        if re.search(r"\bque dia (e|eh) hoje\b|\bqual (e )?a data\b|\bdata de hoje\b|\bque dia (da semana )?e hoje\b"
                     r"|\bhoje e que dia\b", t):
            return Resposta(f"Hoje é {DIAS[a.weekday()]}, {a.day} de {MESES[a.month - 1]} de {a.year}.")
        if re.search(r"\bque dia (vai ser|e) amanha\b|\bamanha e que dia\b", t):
            b = a + datetime.timedelta(days=1)
            return Resposta(f"Amanhã é {DIAS[b.weekday()]}, {b.day} de {MESES[b.month - 1]}.")
        return None

    def h_velocidade(self, cmd, t):
        if re.search(r"\bfal(a|e|ar) (um pouco )?(mais )?(rapido|depressa|ligeiro)\b", t):
            self.velocidade = min(1.8, self.velocidade + 0.15)
            return Resposta("Certo, vou falar mais rápido.")
        if re.search(r"\bfal(a|e|ar) (um pouco )?(mais )?(devagar|lento|devagarinho|calmo)\b", t):
            self.velocidade = max(0.6, self.velocidade - 0.15)
            return Resposta("Certo, vou falar mais devagar.")
        if re.search(r"\b(velocidade normal|fala normal)\b", t):
            self.velocidade = 1.0
            return Resposta("Velocidade normal.")
        return None

    # ---------- energia ----------
    def h_energia(self, cmd, t):
        alvo = r"\b(computador|pc|notebook|maquina|sistema|note)\b"
        if re.search(r"\b(som|volume|audio|wifi|bluetooth|alarme|timer|lembrete|musica|brilho)\b", t):
            return None
        if re.search(r"\b(bloqueia|bloquear|bloqueie|trava|travar|trave)\b.*\b(tela|computador|pc|notebook|note)\b", t):
            for c in (["loginctl", "lock-session"], ["xdg-screensaver", "lock"]):
                if self.tem(c[0]) and self.rodar(c)[0] == 0:
                    return Resposta("Tela bloqueada.")
            return Resposta("Não consegui bloquear a tela.")
        if re.search(r"\b(suspende|suspender|suspenda|hiberna|hibernar|modo de suspensao|modo descanso)\b", t):
            return self.confirmar("Quer mesmo suspender o computador? Diga sim para confirmar.",
                                  lambda: self._energia(["systemctl", "suspend"], "Suspendendo."))
        if re.search(r"\b(desliga|desligar|desligue)\b", t) and re.search(alvo, t):
            return self.confirmar("Quer mesmo desligar o computador? Diga sim para confirmar.",
                                  lambda: self._energia(["systemctl", "poweroff"], "Desligando o computador."))
        if re.search(r"\b(reinicia|reiniciar|reinicie|reinicializa)\b", t) and re.search(alvo, t):
            return self.confirmar("Quer mesmo reiniciar o computador? Diga sim para confirmar.",
                                  lambda: self._energia(["systemctl", "reboot"], "Reiniciando."))
        return None

    def _energia(self, cmd, frase):
        if self.simular:
            return frase
        threading.Timer(2.5, lambda: self.lancar(cmd)).start()  # dá tempo de falar antes
        return frase

    # ---------- som ----------
    def volume_atual(self):
        cod, out = self.rodar(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
        m = re.search(r"(\d+)%", out)
        return int(m.group(1)) if cod == 0 and m else None

    def definir_volume(self, v):
        v = max(0, min(100, int(v)))
        self.rodar(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"])
        cod, _ = self.rodar(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{v}%"])
        return v if cod == 0 else None

    def h_volume(self, cmd, t):
        if not re.search(r"\b(volume|som|audio)\b|\bmais (alto|baixo)\b", t):
            return None
        if not self.tem("pactl"):
            return Resposta("Não encontrei o controle de som do sistema.")
        if re.search(r"\b(muta|mutar|mute|silencia|silenciar|tira o som|sem som|desliga o som|corta o som)\b", t):
            self.rodar(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"])
            return Resposta("")  # sem som, não adianta falar
        if re.search(r"\b(desmuta|desmutar|volta o som|liga o som|ativa o som|devolve o som|com som)\b", t):
            self.rodar(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"])
            return Resposta("Som de volta.")
        toks = t.split()
        n = primeiro_numero(toks)
        atual = self.volume_atual()
        if re.search(r"\b(maximo|todo|tudo|cem por cento)\b", t):
            return Resposta(f"Volume em {self.definir_volume(100)} por cento.")
        if re.search(r"\b(minimo)\b", t):
            return Resposta(f"Volume em {self.definir_volume(10)} por cento.")
        subir = re.search(r"\b(aumenta|aumentar|aumente|sobe|subir|suba|mais alto|aumenta ai|levanta)\b", t)
        descer = re.search(r"\b(abaixa|abaixar|abaixe|diminui|diminuir|diminua|baixa|baixar|mais baixo|reduz|reduzir)\b", t)
        if subir or descer:
            passo = n if n else 10
            base = atual if atual is not None else 50
            v = self.definir_volume(base + passo if subir else base - passo)
            return Resposta(f"Volume em {v} por cento." if v is not None else "Não consegui mudar o volume.")
        if n is not None:
            v = self.definir_volume(n)
            return Resposta(f"Volume em {v} por cento." if v is not None else "Não consegui mudar o volume.")
        if re.search(r"\b(qual|quanto|como esta)\b", t) and atual is not None:
            return Resposta(f"O volume está em {atual} por cento.")
        return None

    # ---------- brilho ----------
    def _brilho_gnome(self, metodo, *args):
        return self.rodar(["gdbus", "call", "--session", "--dest", "org.gnome.SettingsDaemon.Power",
                           "--object-path", "/org/gnome/SettingsDaemon/Power", "--method", metodo, *args])[0] == 0

    def h_brilho(self, cmd, t):
        if not re.search(r"\b(brilho|luminosidade)\b|\btela mais (clara|escura)\b", t):
            return None
        toks = t.split()
        n = primeiro_numero(toks)
        subir = re.search(r"\b(aumenta|aumentar|aumente|sobe|subir|mais|clara|clarear)\b", t) and \
            not re.search(r"\bmais escura\b", t)
        descer = re.search(r"\b(abaixa|abaixar|diminui|diminuir|diminua|baixa|baixar|menos|escura|escurecer|reduz)\b", t)
        ok = False
        if n is not None and not (subir or descer):
            n = max(5, min(100, n))
            ok = self._brilho_gnome("org.freedesktop.DBus.Properties.Set", "org.gnome.SettingsDaemon.Power.Screen",
                                    "Brightness", f"<int32 {n}>")
            if not ok and self.tem("brightnessctl"):
                ok = self.rodar(["brightnessctl", "set", f"{n}%"])[0] == 0
            return Resposta(f"Brilho em {n} por cento." if ok else "Não consegui mudar o brilho.")
        if subir or descer:
            metodo = "org.gnome.SettingsDaemon.Power.Screen." + ("StepUp" if subir and not descer else "StepDown")
            ok = self._brilho_gnome(metodo) and self._brilho_gnome(metodo)
            if not ok and self.tem("brightnessctl"):
                passo = f"{n or 15}%{'+' if subir and not descer else '-'}"
                ok = self.rodar(["brightnessctl", "set", passo])[0] == 0
            if ok:
                return Resposta("Brilho aumentado." if subir and not descer else "Brilho diminuído.")
            return Resposta("Não consegui mudar o brilho.")
        return None

    # ---------- música e vídeo ----------
    def h_midia(self, cmd, t):
        acao = None
        if re.search(r"\b(o que (esta|ta) tocando|que musica (e essa|e esta|ta tocando|esta tocando)|qual (e )?essa musica|"
                     r"o que (eu )?(estou|to|esto) (escutando|ouvindo)|que (som|musica) (e|eh) esse)\b", t):
            if not self.tem("playerctl"):
                return Resposta("Preciso do playerctl para isso. Rode o atualizar.")
            cod, out = self.rodar(["playerctl", "metadata", "--format", "{{artist}} - {{title}}"])
            if cod != 0 or not out.strip(" -"):
                return Resposta("Não tem nada tocando agora.")
            return Resposta(f"Está tocando {out.strip(' -')}.")
        if re.fullmatch(r"(pausa|pausar|pause|para|pare|parar|para ai|pare ai|para a musica|pare a musica|para o video|"
                        r"pausa a musica|pausa o video|pausa ai|para de tocar|pare de tocar|pausar a musica|pausa a midia|"
                        r"para tudo|silencio)", t):
            acao = ("pause", "")
        elif re.fullmatch(r"(continua|continuar|continue|despausa|play|da play|volta a tocar|toca de novo|"
                          r"continua a musica|continua o video|solta a musica|retoma)", t):
            acao = ("play", "")
        elif re.fullmatch(r"(toca a |vai pra |vai para a )?(proxima|pula|pular|avanca|avancar|passa|passar)"
                          r"( a| essa| pra| pro| para a)?( musica| faixa| video| proxima| essa)?( ai)?", t):
            acao = ("next", "")
        elif re.search(r"\b(musica|faixa|video) anterior\b", t) or t == "anterior" or \
                re.fullmatch(r"(volta|voltar)( a| uma)? (musica|faixa)", t):
            acao = ("previous", "")
        if not acao:
            return None
        if not self.tem("playerctl"):
            return Resposta("Preciso do programa playerctl para controlar a música. Rode o atualizar.")
        cod, _ = self.rodar(["playerctl", acao[0]])
        return Resposta(acao[1] if cod == 0 else "Não achei nenhum player tocando.")

    # ---------- lembretes ----------
    def h_lembretes(self, cmd, t):
        if re.search(r"\b(cancela|cancelar|cancele|apaga|apagar|para|parar|desliga|desligar)\b.*"
                     r"\b(timers?|temporizador(es)?|lembretes?|alarmes?|cronometro)\b", t):
            n = self.lembretes.cancelar_todos()
            return Resposta("Lembretes cancelados." if n else "Não tinha nenhum lembrete ativo.")
        if re.search(r"\b(quanto (tempo )?falta|quais (sao )?(os )?(meus )?lembretes|tenho (algum )?lembrete|"
                     r"lista (os )?lembretes)\b", t):
            ativos = self.lembretes.ativos()
            if not ativos:
                return Resposta("Você não tem lembretes ativos.")
            partes = [f"{l['rotulo']} em {falar_duracao(max(1, l['fim'] - time.time()))}" for l in ativos[:3]]
            return Resposta("Faltam: " + "; ".join(partes) + ".")
        if not re.search(r"\b(lembra|lembre|lembrar|lembrete|avisa|avise|avisar|alarme|timer|temporizador|"
                         r"cronometro|despertador|desperta|me chama)\b", t):
            return None
        orig = palavras_originais(cmd)
        norm = [limpar(p) for p in orig]
        segundos, usados = achar_duracao(norm)
        alvo = None
        if not segundos:
            alvo, usados = achar_horario(norm)
            if alvo:
                segundos = (alvo - datetime.datetime.now()).total_seconds()
        if not segundos or segundos <= 0:
            if re.match(r"^(me )?(lembra|lembre|avisa|avise|chama)\b|^(cria|crie|coloca|coloque|bota|define|"
                        r"programa)( um| uma)? (lembrete|timer|alarme|temporizador)|^(timer|alarme|temporizador|"
                        r"lembrete|cronometro|despertador)\b", t):
                return None if self.direto else Resposta("Para quando? Diga, por exemplo: me lembra de beber água em 20 minutos.")
            return None
        texto = self._texto_lembrete(orig, norm, usados)
        if self.simular:
            return Resposta("ok")
        if not texto:
            self.lembretes.adicionar(segundos, f"Seu timer de {falar_duracao(segundos)} acabou.",
                                     f"Timer {falar_duracao(segundos)}")
            return Resposta(f"Timer de {falar_duracao(segundos)} começando agora.")
        self.lembretes.adicionar(segundos, f"Lembrete: {texto}.", texto)
        verbo = re.match(r"^[a-z]+(ar|er|ir|or)\b", limpar(texto))
        if alvo:
            quando = hora_com_sufixo(alvo.hour, alvo.minute)
            prefixo = "À" if quando in ("meia-noite",) else "Ao" if quando == "meio-dia" else "Às"
            if quando == "uma hora" or quando.startswith("uma e"):
                prefixo = "À"
            return Resposta(f"Combinado. {prefixo} {quando} eu te lembro " + (f"de {texto}." if verbo else f"disto: {texto}."))
        return Resposta(f"Combinado. Daqui a {falar_duracao(segundos)} eu te lembro " + (f"de {texto}." if verbo else f"disto: {texto}."))

    @staticmethod
    def _texto_lembrete(orig, norm, usados):
        inicio = {"me", "lembra", "lembre", "lembrar", "lembrete", "avisa", "avise", "avisar", "alarme", "um",
                  "uma", "cria", "crie", "criar", "coloca", "coloque", "bota", "define", "programa", "de",
                  "para", "pra", "que", "do", "da", "timer", "temporizador", "cronometro", "desperta",
                  "despertador", "chama", "por", "favor", "ultron", "e", "em", "daqui", "a", "o"}
        final = {"de", "para", "pra", "que", "em", "daqui", "a", "e", "por", "favor"}
        idx = [i for i in range(len(orig)) if i not in usados]
        while idx and norm[idx[0]] in inicio:
            idx.pop(0)
        while idx and norm[idx[-1]] in final:
            idx.pop()
        return " ".join(orig[i] for i in idx)

    # ---------- notas ----------
    def h_notas(self, cmd, t):
        m = re.match(r"^(anota|anote|anotar|salva uma nota|salve uma nota|cria uma nota|crie uma nota|"
                     r"faz uma nota|faca uma nota|escreve uma nota|nova nota|nota)( ai| isso| que)?\b", t)
        if m:
            texto = resto_original(cmd, len(m.group(0).split()))
            if not texto:
                return Resposta("O que eu anoto? Diga, por exemplo: anota comprar pão.")
            if not self.simular:
                with open(ARQ_NOTAS, "a", encoding="utf-8") as f:
                    f.write(f"{datetime.datetime.now():%d/%m/%Y %H:%M} - {texto}\n")
            return Resposta("Anotado.")
        if re.search(r"\bnotas\b|\banotacoes\b", t) and re.search(r"\b(le|ler|leia|quais|mostra|mostrar|minhas|tenho)\b", t) \
                and not re.search(r"\b(apaga|apagar|limpa|limpar)\b", t):
            if not os.path.exists(ARQ_NOTAS):
                return Resposta("Você ainda não tem notas.")
            with open(ARQ_NOTAS, encoding="utf-8") as f:
                linhas = [l.strip() for l in f if l.strip()]
            if not linhas:
                return Resposta("Você ainda não tem notas.")
            ultimas = [l.split(" - ", 1)[-1] for l in linhas[-5:]]
            falar = "Suas últimas notas: " + ". ".join(f"{i + 1}, {n}" for i, n in enumerate(ultimas)) + "."
            return Resposta(falar, mostrar="NOTAS\n" + "\n".join("• " + l for l in linhas[-20:]))
        if re.search(r"\b(apaga|apagar|limpa|limpar)\b.*\b(notas|anotacoes)\b", t):
            def apagar():
                open(ARQ_NOTAS, "w").close()
                return "Notas apagadas."
            return self.confirmar("Quer mesmo apagar todas as notas? Diga sim para confirmar.", apagar)
        return None

    # ---------- clima ----------
    def local(self):
        if self._local:
            return self._local
        cidade = os.environ.get("ULTRON_CIDADE", "").strip()
        try:
            if cidade:
                r = requests.get("https://geocoding-api.open-meteo.com/v1/search",
                                 params={"name": cidade, "count": 1, "language": "pt", "format": "json"}, timeout=6)
                res = (r.json().get("results") or [None])[0]
                if res:
                    self._local = (res["latitude"], res["longitude"], res["name"])
            else:
                for url, la, lo, ci in (("https://ipapi.co/json/", "latitude", "longitude", "city"),
                                        ("http://ip-api.com/json/", "lat", "lon", "city")):
                    try:
                        d = requests.get(url, timeout=5).json()
                        if d.get(la) is not None:
                            self._local = (d[la], d[lo], d.get(ci) or "sua região")
                            break
                    except Exception:
                        continue
        except Exception:
            pass
        return self._local

    def h_clima(self, cmd, t):
        if re.search(r"\b(processador|cpu|notebook|computador|pc|maquina|sistema)\b", t):
            return None
        if not re.search(r"\b(tempo|clima|chover|chuva|chovendo|temperatura|calor|frio|previsao|graus)\b", t):
            return None
        if re.search(r"\btempo\b", t) and not re.search(r"\b(como (esta|ta|vai estar|fica)|previsao|"
                                                        r"o tempo (hoje|amanha|agora|la fora))\b", t):
            return None  # "quanto tempo falta" etc.
        loc = self.local()
        if not loc:
            return Resposta("Não consegui descobrir sua cidade. Coloque ULTRON_CIDADE no arquivo config.env.")
        lat, lon, nome = loc
        try:
            d = requests.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 2,
                "current": "temperature_2m,apparent_temperature,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            }, timeout=8).json()
        except Exception:
            return Resposta("Não consegui ver a previsão agora. Confira a internet.")
        return Resposta(self.frase_clima(d, nome, "amanha" in t, bool(re.search(r"\bchov|\bchuva", t))))

    @staticmethod
    def frase_clima(d, nome, amanha=False, so_chuva=False):
        dia = d.get("daily", {})
        i = 1 if amanha else 0
        try:
            tmax = round(dia["temperature_2m_max"][i])
            tmin = round(dia["temperature_2m_min"][i])
            chuva = dia.get("precipitation_probability_max", [None, None])[i]
            desc = CLIMA_CODIGOS.get(dia["weather_code"][i], "com tempo variável")
        except (KeyError, IndexError, TypeError):
            return "A previsão veio incompleta. Tente de novo daqui a pouco."
        quando = "Amanhã" if amanha else "Hoje"
        dica = ""
        if chuva is not None and chuva >= 60:
            dica = " Vale levar guarda-chuva."
        if so_chuva:
            if chuva is None:
                return f"{quando} o tempo em {nome} fica {desc}."
            return f"{quando} a chance de chuva em {nome} é de {chuva} por cento.{dica}"
        if amanha:
            texto = f"Amanhã em {nome}: {desc}, mínima de {tmin} e máxima de {tmax} graus"
            return texto + (f", com {chuva} por cento de chance de chuva." if chuva is not None else ".") + dica
        atual = d.get("current", {})
        temp = atual.get("temperature_2m")
        desc_agora = CLIMA_CODIGOS.get(atual.get("weather_code"), desc)
        texto = f"Agora faz {round(temp)} graus em {nome}, {desc_agora}." if temp is not None else f"Hoje em {nome}: {desc}."
        texto += f" A máxima hoje é de {tmax} graus"
        return texto + (f" e a chance de chuva é de {chuva} por cento." if chuva is not None else ".") + dica

    # ---------- estado do notebook ----------
    def h_sistema(self, cmd, t):
        quer_bat = re.search(r"\bbateria\b|\bcarga\b", t)
        quer_mem = re.search(r"\b(memoria|ram)\b", t)
        quer_cpu = re.search(r"\b(processador|cpu)\b", t) and not re.search(r"\b(temperatura|quente|esquentando)\b", t)
        quer_temp = re.search(r"\b(temperatura|quente|esquentando)\b", t) and \
            re.search(r"\b(processador|cpu|notebook|computador|pc|maquina|note)\b", t)
        quer_disco = re.search(r"\b(disco|armazenamento|espaco livre|hd|ssd)\b", t)
        geral = re.search(r"\bcomo (esta|ta) (o )?(notebook|computador|pc|sistema|note)\b", t)
        if not (quer_bat or quer_mem or quer_cpu or quer_temp or quer_disco or geral):
            return None
        partes = []
        if quer_bat or geral:
            cap, status = _ler_bateria()
            if cap is None:
                partes.append("Não encontrei a bateria.")
            else:
                st = {"Charging": ", carregando", "Discharging": ", na bateria", "Full": ", carregada",
                      "Not charging": ", na tomada"}.get(status, "")
                partes.append(f"A bateria está em {cap} por cento{st}.")
        if quer_mem or geral:
            total, livre = _ler_mem()
            usado = (total - livre) / 1048576
            fmt = lambda x: f"{x:.1f}".replace(".", ",")
            partes.append(f"Você está usando {fmt(usado)} de {fmt(total / 1048576)} gigas de memória.")
        if quer_cpu or geral:
            a = _ler_cpu()
            time.sleep(0.4)
            b = _ler_cpu()
            uso = 100 * (1 - (b[0] - a[0]) / max(1, b[1] - a[1]))
            partes.append(f"O processador está com {round(uso)} por cento de uso.")
        if quer_temp or quer_cpu or geral:
            temp = _ler_temp()
            if temp is not None:
                partes.append(f"A temperatura do processador é de {temp} graus.")
            elif quer_temp:
                partes.append("Não consegui ler a temperatura do processador.")
        if quer_disco:
            d = shutil.disk_usage("/")
            partes.append(f"Você tem {round(d.free / 1e9)} gigas livres no disco.")
        return Resposta(" ".join(partes))

    # ---------- área de transferência ----------
    def ler_copiado(self):
        opcoes = []
        if os.environ.get("WAYLAND_DISPLAY"):
            opcoes.append(["wl-paste", "--no-newline"])
        opcoes += [["xclip", "-selection", "clipboard", "-o"], ["xsel", "-bo"], ["wl-paste", "--no-newline"]]
        for c in opcoes:
            if self.tem(c[0]):
                cod, out = self.rodar(c, timeout=3)
                if cod == 0 and out.strip():
                    return out.strip()
        return None

    def h_copiado(self, cmd, t):
        if not re.search(r"\b(copiei|copiado|copiada|area de transferencia|clipboard|que eu copiei)\b", t):
            return None
        texto = self.ler_copiado()
        if not texto:
            return Resposta("Não achei nada copiado. Copie um texto e peça de novo.")
        pedidos = [
            (r"\b(resume|resumir|resuma|resumo)\b", "Resuma em até três frases curtas, em português do Brasil, o texto abaixo."),
            (r"\b(traduz|traduzir|traduza|traducao)\b", "Traduza o texto abaixo para o português do Brasil. "
                                                        "Se ele já estiver em português, traduza para o inglês. Diga só a tradução."),
            (r"\b(explica|explicar|explique)\b", "Explique de forma simples, em até três frases, o texto abaixo."),
            (r"\b(corrige|corrigir|corrija|revisa|revisar)\b", "Corrija os erros de português do texto abaixo e diga só o texto corrigido."),
        ]
        for padrao, instrucao in pedidos:
            if re.search(padrao, t):
                return Resposta(pergunta_llm=f"{instrucao}\n\n{texto[:3000]}", mostrar="TEXTO COPIADO\n" + texto[:600])
        trecho = texto if len(texto) <= 400 else texto[:400].rsplit(" ", 1)[0] + ". O texto continua."
        return Resposta(trecho, mostrar="TEXTO COPIADO\n" + texto[:1500])

    # ---------- IA no navegador ----------
    def h_perguntar_ia(self, cmd, t):
        m = re.match(r"^(pergunta|pergunte|perguntar|pede|peca|pedir|manda)\s+(pro|pra|para o|para a|ao|a|o|no|na)?\s*"
                     r"(chat ?gpt|gpt|gepeto|jipiti|chat gepeto|claude|gemini)\b", t)
        if not m:
            return None
        pergunta = resto_original(cmd, len(m.group(0).split()))
        pergunta = re.sub(r"^(se|sobre|que|pra|para)\s+", "", pergunta, flags=re.I)
        ia = m.group(3).replace(" ", "")
        if ia in ("claude",):
            url, nome = "https://claude.ai/new", "Claude"
            if pergunta:
                url += "?q=" + urllib.parse.quote(pergunta)
        elif ia == "gemini":
            url, nome = "https://gemini.google.com/app", "Gemini"
        else:
            url, nome = "https://chatgpt.com/", "ChatGPT"
            if pergunta:
                url += "?q=" + urllib.parse.quote(pergunta)
        self.abrir_url(url, como_app=True)
        return Resposta(f"Perguntando ao {nome}." if pergunta else f"Abrindo o {nome}.")

    # ---------- pesquisar e tocar ----------
    def h_pesquisar(self, cmd, t):
        m = re.match(r"^(pesquisa|pesquise|pesquisar|procura|procure|procurar|busca|busque|buscar|googla|"
                     r"da um google|joga no google)\s+(sobre |por |no google |na internet |no youtube )?", t)
        if not m:
            return None
        q = resto_original(cmd, len(m.group(0).split()))
        no_youtube = bool(re.search(r"\b(no|na) (youtube|you tube)\b", t))
        q = re.sub(r"\s+(no|na)\s+(google|internet|youtube|you tube|web)\s*$", "", q, flags=re.I).strip()
        if not q:
            return Resposta("O que eu pesquiso?")
        if no_youtube:
            self.abrir_url("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q))
            return Resposta(f"Procurando {q} no YouTube.")
        self.abrir_url("https://www.google.com/search?q=" + urllib.parse.quote_plus(q))
        return Resposta(f"Pesquisando {q}.")

    def h_tocar(self, cmd, t):
        m = re.match(r"^(toca|toque|tocar|bota|coloca|coloque|poe|ponha|reproduz|reproduza)\s+"
                     r"(a musica |uma musica |musica |o video |um video |video |o som |um som )?", t)
        if not m or re.fullmatch(r"(toca|tocar) (de novo|a musica|musica)", t):
            return None
        q = resto_original(cmd, len(m.group(0).split()))
        no_spotify = bool(re.search(r"\bno spotify\b", t))
        q = re.sub(r"\s+no\s+(youtube|you tube|spotify)\s*$", "", q, flags=re.I).strip()
        q = re.sub(r"^(aquela |alguma |uma |um |a |o )?(m[uú]sica|som|can[cç][aã]o|v[ií]deo|coisa)( do| da| de| dos| das)?\s+",
                   "", q, flags=re.I)
        q = re.sub(r"\s+(pra tocar|para tocar|pra mim|para mim|a[ií]|por favor)$", "", q, flags=re.I).strip()
        if not q or limpar(q) in ("volume", "som"):
            return None
        if no_spotify:
            if any("spotify" in i["id"].lower() for i in self.apps.itens) and self.tem("xdg-open"):
                self.lancar(["xdg-open", "spotify:search:" + urllib.parse.quote(q)])
            else:
                self.abrir_url("https://open.spotify.com/search/" + urllib.parse.quote(q))
            return Resposta(f"Procurando {q} no Spotify.")
        self.abrir_url("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q))
        return Resposta(f"Procurando {q} no YouTube.")

    # ---------- arquivos ----------
    def h_arquivo(self, cmd, t):
        m = re.match(r"^(procura|procure|procurar|acha|ache|achar|encontra|encontre|encontrar|abre|abra|abrir)\s+"
                     r"(o |a |meu |minha |um |uma )?(arquivo|documento|pdf|planilha|foto|imagem|video|musica)\s+"
                     r"(do |da |de |chamado |chamada |com nome |com o nome |sobre )?", t)
        if not m:
            return None
        termo = resto_original(cmd, len(m.group(0).split()))
        if not termo:
            return Resposta("Qual o nome do arquivo?")
        tipo = m.group(3)
        achados = procurar_arquivos(termo, TIPOS_ARQUIVO.get(tipo) if tipo != "arquivo" else None)
        if not achados:
            return Resposta(f"Não achei nenhum arquivo com {termo} no nome.")
        self.lancar(["xdg-open", achados[0]])
        nome = os.path.basename(achados[0])
        lista = "ARQUIVOS ENCONTRADOS\n" + "\n".join("• " + a.replace(os.path.expanduser("~"), "~") for a in achados[:8])
        if len(achados) == 1:
            return Resposta(f"Abrindo {nome}.", mostrar=lista)
        return Resposta(f"Achei {len(achados)} arquivos. Abrindo o mais recente, {nome}.", mostrar=lista)

    # ---------- atalhos (links salvos) ----------
    def h_atalho(self, cmd, t):
        m = re.match(r"^(salva|salve|salvar|grava|grave|guarda|guarde|memoriza|cria um atalho (para|pro|pra))\s+"
                     r"(o |esse |este |a |essa |esta )?(link|endereco|site|pagina|url|atalho)"
                     r"( copiado| que eu copiei| da area de transferencia| desta pagina| dessa pagina)?\s+"
                     r"(como|com o nome( de)?|chamado|de nome|pra|para)\s+", t)
        if m:
            nome = resto_original(cmd, len(m.group(0).split())).strip(" .")
            nome = re.sub(r"^(a |o )?(conversa|projeto|pagina|site)( do| da| de)?\s+", "", nome, flags=re.I) or nome
            if not nome:
                return Resposta("Com qual nome eu salvo?")
            copiado = (self.ler_copiado() or "").strip()
            url = copiado.split()[0] if copiado else ""
            if not re.match(r"https?://\S+\.\S+", url):
                return Resposta("Não achei um link copiado. Copie o endereço da página e peça de novo.")
            if not self.simular:
                with open(ARQ_SITES, "a", encoding="utf-8") as f:
                    f.write(f"{nome} = {url}\n")
                self.sites = carregar_sites()
            return Resposta(f"Pronto. Agora é só dizer: abre {nome}.")
        if re.search(r"\b(quais|que) (atalhos|links|sites)\b|\bmeus atalhos\b|\batalhos salvos\b", t):
            if not os.path.exists(ARQ_SITES):
                return Resposta("Você ainda não salvou atalhos.")
            with open(ARQ_SITES, encoding="utf-8") as f:
                meus = [l.split("=", 1)[0].strip() for l in f if "=" in l and not l.lstrip().startswith("#")]
            if not meus:
                return Resposta("Você ainda não salvou atalhos. Copie um link e diga: salva o link copiado como um nome.")
            return Resposta("Seus atalhos: " + ", ".join(meus[-8:]) + ".", mostrar="ATALHOS\n" + "\n".join("• " + n for n in meus))
        return None

    # ---------- memória sobre o usuário ----------
    def h_memoria(self, cmd, t):
        if re.search(r"\bo que (voce )?(sabe|lembra|guardou|conhece) (sobre|de|a respeito de) mim\b|\bsua memoria\b|"
                     r"\bo que voce sabe de mim\b", t):
            fatos = carregar_memoria()
            if not fatos:
                return Resposta("Ainda não sei nada sobre você. Diga, por exemplo: lembra que meu aniversário é em março.")
            return Resposta("Eu sei que " + "; ".join(fatos[-5:]) + ".",
                            mostrar="O QUE O ULTRON SABE SOBRE VOCÊ\n" + "\n".join("• " + f for f in fatos))
        m = re.match(r"^(lembra|lembre|lembre se|grava|guarda|memoriza|aprende|saiba|fica sabendo|registra)( de)? "
                     r"(que|disso que|isso que|disso|isso)\s+", t)
        if m:
            norm = [limpar(p) for p in palavras_originais(cmd)]
            if achar_duracao(norm)[0] or achar_horario(norm)[0]:
                return None  # tem horário: é lembrete
            fato = resto_original(cmd, len(m.group(0).split())).strip(" .")
            if not fato:
                return Resposta("O que eu devo lembrar?")
            if not self.simular:
                with open(ARQ_MEMORIA, "a", encoding="utf-8") as f:
                    f.write(f"- {fato}\n")
            return Resposta("Pode deixar, vou lembrar disso.")
        m = re.match(r"^(esquece|esqueca|esquecer|apaga da memoria|apague da memoria|tira da memoria)"
                     r"( que| isso que| de que| sobre| o que eu disse sobre)?\s+(.+)$", t)
        if m:
            alvo = m.group(3)
            if re.fullmatch(r"(tudo|tudo sobre mim|tudo que eu te falei|tudo o que eu disse|tudo que voce sabe)", alvo):
                def apagar():
                    open(ARQ_MEMORIA, "w").close()
                    return "Pronto, esqueci tudo."
                return self.confirmar("Quer mesmo que eu esqueça tudo o que sei sobre você? Diga sim para confirmar.", apagar)
            palavras = [p for p in alvo.split() if len(p) > 3] or alvo.split()
            fatos = carregar_memoria(limite=10000)
            restantes = [f for f in fatos if not all(p in limpar(f) for p in palavras)]
            if len(restantes) == len(fatos):
                return Resposta("Não achei isso na minha memória.")
            if not self.simular:
                with open(ARQ_MEMORIA, "w", encoding="utf-8") as f:
                    f.writelines(f"- {x}\n" for x in restantes)
            return Resposta("Pronto, esqueci.")
        return None

    # ---------- ações vindas do modelo de IA ----------
    def executar_acoes(self, acoes, direto=False):
        """Executa a lista de ações que a IA entendeu, reaproveitando as habilidades."""
        frases = []
        ias = {limpar(a.get("detalhe") or "chatgpt") for a in acoes if a.get("acao") == "perguntar_ia"}
        for a in acoes[:3]:
            acao = (a.get("acao") or "").strip().lower()
            alvo = str(a.get("alvo") or "").strip()
            det = str(a.get("detalhe") or "").strip()
            val = str(a.get("valor") or "").strip()
            ld, lv = limpar(det), limpar(val)
            frase = None
            if acao == "abrir" and alvo:
                if any(compacto(alvo) in compacto(i) or compacto(i) in compacto(alvo) for i in ias):
                    continue
                frase = f"abre {alvo}" + (f" na {det}" if det and limpar(det) not in limpar(alvo) else "")
            elif acao == "fechar" and alvo:
                frase = f"fecha {alvo}"
            elif acao == "pesquisar" and alvo:
                frase = f"pesquisa {alvo}" + (" no youtube" if "youtube" in ld else "")
            elif acao == "tocar" and alvo:
                frase = f"toca {alvo}" + (" no spotify" if "spotify" in ld else " no youtube")
            elif acao == "perguntar_ia" and alvo:
                frase = f"pergunta pro {ld if ld in ('claude', 'gemini') else 'gpt'} {alvo}"
            elif acao == "volume":
                n = re.search(r"\d+", lv)
                if re.search(r"mudo|silencio|silenciar|mutar", lv):
                    frase = "silencia o som"
                elif re.search(r"\bsom\b|desmutar|voltar", lv):
                    frase = "volta o som"
                elif val.startswith("+") or "mais" in lv or "aument" in lv:
                    frase = f"aumenta o volume em {n.group() if n else 10}"
                elif val.startswith("-") or "menos" in lv or "baix" in lv or "diminu" in lv:
                    frase = f"abaixa o volume em {n.group() if n else 10}"
                elif n:
                    frase = f"volume em {n.group()}"
            elif acao == "brilho":
                n = re.search(r"\d+", lv)
                if val.startswith("+") or "mais" in lv or "aument" in lv:
                    frase = "aumenta o brilho"
                elif val.startswith("-") or "menos" in lv or "diminu" in lv or "baix" in lv:
                    frase = "diminui o brilho"
                elif n:
                    frase = f"brilho em {n.group()}"
            elif acao == "musica":
                frase = {"pausar": "pausa", "pause": "pausa", "parar": "pausa", "continuar": "continua",
                         "play": "continua", "tocar": "continua", "proxima": "proxima musica",
                         "anterior": "musica anterior"}.get(lv.split()[0] if lv else "", None)
            elif acao == "lembrete" and val:
                quando = val if re.search(r"\d|meia|uma|duas|tres|dez|vinte|trinta|hora|minuto", lv) else ""
                if quando and alvo:
                    frase = f"me lembra {quando} de {alvo}" if lv.startswith(("as ", "a ")) else f"me lembra de {alvo} em {quando}"
                elif quando:
                    frase = f"timer de {quando}"
            elif acao == "nota" and alvo:
                frase = f"anota {alvo}"
            elif acao == "clima":
                frase = "vai chover amanha" if "amanha" in ld else "como esta o tempo"
            if not frase:
                continue
            r = self.interpretar(frase, direto=direto)
            if r is not None:
                frases.append(r)
        if not frases:
            return None
        return Resposta(" ".join(r.falar for r in frases if r.falar),
                        mostrar="\n\n".join(r.mostrar for r in frases if r.mostrar) or None)

    # ---------- fechar apps ----------
    def h_fechar(self, cmd, t):
        m = re.match(r"^(fecha|feche|fechar|fechem|fecham|encerra|encerre|encerrar|mata|mate|matar|finaliza|finalize|finalizar|"
                     r"sai do|sair do|sai da|sair da)\s+(.+)$", t)
        if not m:
            return None
        alvo = m.group(2)
        anterior = None
        while anterior != alvo:
            anterior = alvo
            alvo = re.sub(r"^(o|a|os|as|esse|essa|este|esta|meu|minha)\s+", "", alvo)
            alvo = re.sub(r"^(app|aplicativo|programa|janela)\s+(do |da |de |o |a )?", "", alvo)
            alvo = re.sub(r"\s+(pra mim|para mim|por favor|agora|ai)$", "", alvo)
        if re.fullmatch(r"(ultron|voce|o ultron|assistente)", alvo):
            return None if self.direto else Resposta("Desligando. Até a próxima.", sair=True)
        if "terminal" in alvo:
            return Resposta("Se eu fechar o terminal, eu fecho junto. Feche pelo X da janela.")
        if re.fullmatch(r"(essa |esta |a )?(aba|abas|guia|guias)", alvo):
            return Resposta("Ainda não consigo fechar abas. Use Control W no navegador.")
        item = self.apps.generico(alvo)
        if not item:
            pontos, achado = self.apps.achar(alvo)
            item = achado if pontos >= 80 else None
        if not item:
            if self.achar_site(alvo)[0]:
                return Resposta("Esse abre no navegador. Para fechar, use Control W na aba.")
            return None if self.direto else Resposta("Não encontrei esse programa para fechar.")
        proc = processo_do_app(item)
        if not proc:
            return Resposta(f"Não consigo fechar o {item['nome']} sem fechar o navegador inteiro.")
        cmd_fechar = ["flatpak", "kill", proc[1]] if proc[0] == "flatpak" else ["pkill", "-x", proc[1][:15]]
        cod, _ = self.rodar(cmd_fechar)
        return Resposta(f"Fechei o {item['nome']}." if cod == 0 else f"O {item['nome']} não parece estar aberto.")

    # ---------- abrir apps, sites e pastas ----------
    def h_abrir(self, cmd, t):
        m = re.match(r"^(abre|abra|abrir|abri|abram|abrem|abro|inicia|inicie|iniciar|executa|execute|executar|roda|rode|"
                     r"entra|entre|entrar|acessa|acesse|acessar|vai|va|mostra|mostre|liga|ligue)\s+(.+)$", t)
        if not m:
            return None
        return self.abrir_alvo(m.group(2), bruto=resto_original(cmd, 1))

    def abrir_alvo(self, alvo, bruto=None):
        """Abre pasta, app instalado ou site pelo nome. Usado também pelos botões da interface."""
        a = limpar(alvo)
        anterior = None
        while anterior != a:
            anterior = a
            a = re.sub(r"^(no|na|nos|nas|em|para|pro|pra|o|a|os|as|um|uma|meu|minha|ai|ali)\s+", "", a)
            a = re.sub(r"\s+(pra mim|para mim|por favor|agora|ai|rapidinho)$", "", a)
            a = re.sub(r"^(app|aplicativo|programa|site|pagina|janela)\s+(do |da |de |o |a )?", "", a)
        if not a:
            return None if self.direto else Resposta("Abrir o quê?")
        if re.fullmatch(r"(nova |outra )?(aba|janela|guia)( nova)?( do| no| de)?( navegador| internet| firefox| chrome)?", a):
            self.abrir_url("https://www.google.com")
            return Resposta("Abrindo uma janela do navegador.")
        partes = [p for p in re.split(r"\s+(?:no|na|nos|nas|em|pelo|pela|dentro do|dentro da)\s+", a) if p]
        if len(partes) > 1 and not a.startswith("pasta "):
            r = self._abrir_com_detalhe(partes)
            if r is not None:
                return r
        pasta = re.sub(r"^pasta\s+(de |do |da |dos |das )?", "", a)
        if pasta in PASTAS_XDG:
            return self._abrir_pasta(PASTAS_XDG[pasta])
        if a.startswith("pasta "):
            return Resposta("Não conheço essa pasta.")

        generico = self.apps.generico(a)
        if generico and self.abrir_app_item(generico):
            return Resposta(f"Abrindo {generico['nome']}.")
        pontos, item = self.apps.achar(a)
        site, _ = self.achar_site(a)
        if item and pontos >= 90 and self.abrir_app_item(item):
            return Resposta(f"Abrindo {item['nome']}.")
        if site:
            self.abrir_url(site[0], como_app=site[1])
            chave = self.achar_site(a)[1]
            return Resposta(f"Abrindo {NOMES_ATALHOS.get(chave) or self._nome_site(a)}.")
        if item and pontos >= 60:
            # app novo pode ter sido instalado depois: o índice é recarregado só se não achar
            if self.abrir_app_item(item):
                return Resposta(f"Abrindo {item['nome']}.")
        endereco = re.search(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?)", (bruto or alvo).lower())
        if endereco and re.search(r"\.[a-z]{2,}", endereco.group(1)):
            self.abrir_url("https://" + endereco.group(1))
            return Resposta(f"Abrindo {endereco.group(1)}.")
        self.apps.carregar()
        pontos, item = self.apps.achar(a)
        if item and pontos >= 60 and self.abrir_app_item(item):
            return Resposta(f"Abrindo {item['nome']}.")
        if self.direto:
            return None
        busca = a
        return self.confirmar("Não encontrei esse programa nem site. Quer que eu pesquise na internet?",
                              lambda: (self.abrir_url("https://www.google.com/search?q=" + urllib.parse.quote_plus(busca)),
                                       "Pesquisando.")[1])

    NAVEGADORES_NOMES = {"navegador", "internet", "chrome", "google chrome", "firefox", "browser", "web"}

    def achar_site(self, alvo):
        """Site padrão ou atalho salvo pelo nome, tolerando 'conversa do', 'site do' etc."""
        c = compacto(alvo)
        if c in self.sites:
            return self.sites[c], c
        sem = re.sub(r"\b(conversa|conversas|chat|projeto|pagina|site|link|aba|atalho|do|da|de|dos|das|no|na|o|a|"
                     r"meu|minha)\b", " ", limpar(alvo))
        c2 = compacto(sem)
        if c2 and c2 in self.sites:
            return self.sites[c2], c2
        base = c2 or c
        if len(base) >= 4:
            melhor = max(self.sites, key=lambda k: difflib.SequenceMatcher(None, base, k).ratio())
            if len(melhor) >= 4 and difflib.SequenceMatcher(None, base, melhor).ratio() >= 0.88:
                return self.sites[melhor], melhor
        return None, None

    def _abrir_com_detalhe(self, partes):
        """'navegador no site chatgpt na conversa tcc': abre o atalho da parte mais específica que conhecer."""
        limpas = [re.sub(r"^(site|pagina|app|aplicativo|programa|o|a)\s+(do |da |de |o |a )?", "", p).strip() for p in partes]
        ultimo = limpas[-1]
        site, chave = self.achar_site(ultimo)
        if site and ultimo not in self.NAVEGADORES_NOMES:
            self.abrir_url(site[0], como_app=site[1])
            return Resposta(f"Abrindo {NOMES_ATALHOS.get(chave) or self._nome_falado(ultimo)}.")
        pedaco = re.search(r"\b(conversa|projeto|chat|pagina)\b", ultimo)
        nome_detalhe = re.sub(r"^(a |o )?(conversa|projeto|chat|pagina)( do| da| de| sobre)?\s*", "", ultimo).strip()
        for p in limpas[:-1] if pedaco else limpas:
            if p in self.NAVEGADORES_NOMES:
                continue
            site, _ = self.achar_site(p)
            if site:
                self.abrir_url(site[0], como_app=site[1])
                fala = f"Abrindo {self._nome_site(p)}."
                if pedaco and nome_detalhe:
                    n = self._nome_falado(nome_detalhe)
                    fala += (f" Para eu abrir direto a {pedaco.group(1)} {n}, abra ela, copie o endereço "
                             f"e diga: salva o link copiado como {n}.")
                return Resposta(fala)
        return None

    @staticmethod
    def _nome_falado(nome):
        nome = nome.strip()
        return nome.upper() if len(nome) <= 4 else nome

    @staticmethod
    def _nome_site(a):
        nomes = {"chatgpt": "o ChatGPT", "gpt": "o ChatGPT", "chatgpt ": "o ChatGPT", "gepeto": "o ChatGPT",
                 "jipiti": "o ChatGPT", "youtube": "o YouTube", "whatsapp": "o WhatsApp", "zap": "o WhatsApp",
                 "gmail": "o Gmail", "email": "o Gmail", "claude": "o Claude", "gemini": "o Gemini",
                 "instagram": "o Instagram", "netflix": "a Netflix", "github": "o GitHub", "agenda": "a agenda",
                 "drive": "o Google Drive", "google drive": "o Google Drive", "mapa": "o mapa", "maps": "o mapa"}
        return nomes.get(compacto(a), nomes.get(a, a))

    def _abrir_pasta(self, chave):
        if chave == "HOME":
            caminho = os.path.expanduser("~")
        elif chave == "ULTRON":
            caminho = BASE
        else:
            cod, out = self.rodar(["xdg-user-dir", chave]) if self.tem("xdg-user-dir") else (1, "")
            caminho = out if cod == 0 and out else os.path.join(os.path.expanduser("~"), PASTAS_PADRAO.get(chave, ""))
        if not os.path.isdir(caminho):
            return Resposta("Não encontrei essa pasta.")
        self.lancar(["xdg-open", caminho])
        return Resposta(f"Abrindo a pasta {os.path.basename(caminho) or 'pessoal'}.")
