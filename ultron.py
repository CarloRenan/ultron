#!/usr/bin/env python3
"""
Ultron - assistente de voz para Ubuntu, com interface (HUD).

Fale "Ultron, <pergunta>" ou digite na interface.
- Ouvido: faster-whisper (local)
- Cérebro: nuvem (Groq grátis, Anthropic ou outro compatível) quando houver
           chave e internet; senão, modelo local no Ollama
- Voz: Piper (local)
- Interface: hud.html, aberta numa janela do navegador

Opções:  --diagnostico  verifica tudo e mostra um relatório
         --testar-mic   mede o nível do microfone
         --sem-hud      roda sem a interface
Configuração: edite config.env (ao lado deste arquivo).
"""
import datetime
import difflib
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import wave
from collections import deque

BASE = os.path.dirname(os.path.abspath(__file__))


def carregar_config():
    """Lê config.env (CHAVE=valor). O que já estiver definido no terminal tem prioridade."""
    caminho = os.path.join(BASE, "config.env")
    if not os.path.exists(caminho):
        return
    with open(caminho, encoding="utf-8") as f:
        for linha in f:
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            chave, valor = linha.split("=", 1)
            valor = valor.strip().strip('"').strip("'")
            if valor:
                os.environ.setdefault(chave.strip(), valor)


carregar_config()

import numpy as np  # noqa: E402
import requests  # noqa: E402
import sounddevice as sd  # noqa: E402

from habilidades import (Habilidades, Resposta, carregar_memoria, dividir_comandos, limpar,  # noqa: E402
                         parece_acao, parece_comando)
from hud import HUD  # noqa: E402

VERSAO = "8"

# ---------- Configurações (mude em config.env) ----------
WHISPER_MODELO = os.environ.get("ULTRON_WHISPER", "small")         # tiny, base, small, medium
OLLAMA_MODELO = os.environ.get("ULTRON_MODELO", "llama3.2:3b")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
ANTHROPIC_MODELO = os.environ.get("ULTRON_MODELO_ANTHROPIC", "claude-haiku-5-5")
VOZ = os.environ.get("ULTRON_VOZ", os.path.join(BASE, "vozes", "pt_BR-faber-medium.onnx"))
MIC = os.environ.get("ULTRON_MIC", "")                    # número do microfone (normalmente vazio)
LIMIAR_FIXO = float(os.environ.get("ULTRON_LIMIAR", "0"))  # 0 = calibrar sozinho
USUARIO = os.environ.get("ULTRON_USUARIO", "").strip()
JANELA_CONVERSA = float(os.environ.get("ULTRON_JANELA_CONVERSA", "8"))   # segundos para continuar sem "Ultron"
COMANDO_DIRETO = os.environ.get("ULTRON_COMANDO_DIRETO", "1") != "0"     # "abre o Spotify" sem "Ultron"
GROQ_WHISPER = os.environ.get("ULTRON_GROQ_WHISPER", "whisper-large-v3-turbo")

TAXA = 16000
BLOCO = 480  # 30 ms

# Botões da interface: (rótulo, nome que o Ultron entende em "abre ...")
APPS_HUD = [("ChatGPT", "chatgpt"), ("YouTube", "youtube"), ("WhatsApp", "whatsapp"), ("Gmail", "gmail"),
            ("Navegador", "navegador"), ("Arquivos", "arquivos"), ("Terminal", "terminal"), ("VS Code", "vs code")]

# A hora fica no fim para o começo do texto ser sempre igual (o Ollama reaproveita e responde mais rápido)
SISTEMA = (
    "Você é o Ultron, assistente de voz pessoal{usuario}, rodando num notebook com Ubuntu. "
    "Responda sempre em português do Brasil, com no máximo duas frases curtas e diretas, "
    "porque a resposta será falada em voz alta. Nunca use listas, markdown, emojis ou palavras em inglês. "
    "Personalidade: confiante e levemente irônico, mas útil. "
    "Ações como abrir apps, lembretes e volume são feitas por outra parte do sistema; se alguém pedir uma ação "
    "e ela chegou até você, diga que ainda não sabe fazer isso, sem fingir que fez.{memoria} Agora é {agora}."
)

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
        "sexta-feira", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]

hud = HUD(ativo=not any(a in sys.argv for a in ("--sem-hud", "--testar-mic", "--diagnostico")))


def normalizar(txt):
    txt = unicodedata.normalize("NFD", txt.lower())
    return "".join(c for c in txt if unicodedata.category(c) != "Mn")


def agora_texto():
    a = datetime.datetime.now()
    return f"{DIAS[a.weekday()]}, {a.day} de {MESES[a.month - 1]} de {a.year}, {a:%H:%M}"


def sistema():
    fatos = carregar_memoria()
    memoria = (" O que você sabe sobre o usuário (use quando ajudar): " + "; ".join(fatos)[:1500] + ".") if fatos else ""
    return SISTEMA.format(usuario=f" do {USUARIO}" if USUARIO else "", memoria=memoria, agora=agora_texto())


def texto_para_fala(t):
    """Deixa o texto natural para a voz: tira símbolos e escreve horas, % e graus por extenso."""
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF]", "", t)          # emojis
    t = re.sub(r"[*#_`>\[\]{}|~^]", "", t)
    t = re.sub(r"\b(\d{1,2}):00\b", r"\1 horas", t)
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", r"\1 e \2", t)
    t = re.sub(r"\bR\$\s?(\d+(?:[.,]\d+)?)", r"\1 reais", t)
    t = t.replace("%", " por cento").replace("°C", " graus").replace("°", " graus")
    t = t.replace("km/h", " quilômetros por hora").replace("&", " e ")
    t = re.sub(r"\.{2,}|…", ".", t)
    return re.sub(r"\s+", " ", t).strip()


# ---------- Microfone ----------
class Ouvido:
    def __init__(self):
        self.q = queue.Queue()
        self.pausado = False
        self.limiar = 500.0
        self.ruido = None
        self._n = 0
        self.stream = self._abrir()

    def _abrir(self):
        dispositivo = int(MIC) if MIC.isdigit() else (MIC or None)
        return sd.InputStream(samplerate=TAXA, channels=1, dtype="int16",
                              blocksize=BLOCO, callback=self._cb, device=dispositivo)

    def reabrir(self):
        self.stream.stop()
        self.stream.close()
        self.stream = self._abrir()
        self.stream.start()

    def _cb(self, indata, frames, t, status):
        if self.pausado:
            return
        b = indata[:, 0].copy()
        self.q.put(b)
        self._n += 1
        if self._n % 2 == 0:
            hud.nivel(min(1.0, self._rms(b) / (self.limiar * 4)))

    def iniciar(self):
        self.stream.start()

    def limpar(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass

    @staticmethod
    def _rms(b):
        x = b.astype(np.float32)
        x -= x.mean()  # tira o nível DC que alguns microfones internos têm
        return float(np.sqrt(np.mean(x ** 2)))

    def calibrar(self, seg=2.0):
        if LIMIAR_FIXO:
            self.limiar, self.ruido = LIMIAR_FIXO, LIMIAR_FIXO / 3
            print(f"[mic] limiar fixo {self.limiar:.0f}")
            return
        self.limpar()
        niveis, fim = [], time.time() + seg
        while time.time() < fim:
            niveis.append(self._rms(self.q.get()))
        self.ruido = float(np.median(niveis))
        self.limiar = min(max(250.0, self.ruido * 2.0 + 150.0), 4000.0)
        print(f"[mic] ruído {self.ruido:.0f}, limiar {self.limiar:.0f}")
        if self.ruido > 1500:
            print("[mic] AVISO: ruído muito alto. Baixe o ganho do microfone nas Configurações de Som.")

    def ouvir_frase(self, timeout=None, silencio_fim=0.9, max_seg=15):
        """Espera alguém falar e devolve o áudio da frase (float32) ou None no timeout."""
        pre = deque(maxlen=10)
        falando, audio, silencio = False, [], 0.0
        inicio = time.time()
        while True:
            try:
                b = self.q.get(timeout=0.3)
            except queue.Empty:
                if timeout and not falando and time.time() - inicio > timeout:
                    return None
                continue
            alto = self._rms(b) > self.limiar
            if not falando:
                pre.append(b)
                if alto:
                    falando, audio, silencio = True, list(pre), 0.0
                    hud.estado("ouvindo")
                    print("[mic] ouvindo...", flush=True)
                elif timeout and time.time() - inicio > timeout:
                    return None
                continue
            audio.append(b)
            silencio = 0.0 if alto else silencio + BLOCO / TAXA
            dur = len(audio) * BLOCO / TAXA
            if silencio >= silencio_fim or dur >= max_seg:
                if dur - silencio < 0.35:  # estalo/ruído curto
                    falando, audio = False, []
                    pre.clear()
                    hud.estado("aguardando")
                    continue
                return np.concatenate(audio).astype(np.float32) / 32768.0


def rodar(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return ""


def fontes_de_microfone():
    """Microfones de verdade vistos pelo PipeWire (sem os 'monitor' e sem o EasyEffects)."""
    saida = rodar(["pactl", "list", "short", "sources"]) if shutil.which("pactl") else ""
    return [l.split("\t")[1] for l in saida.splitlines()
            if l.count("\t") >= 1 and l.split("\t")[1].startswith("alsa_input")]


def consertar_microfone():
    """Se o microfone padrão está mudo (ex.: o EasyEffects pegou), troca para o microfone real."""
    if not shutil.which("pactl"):
        return False
    atual = rodar(["pactl", "get-default-source"])
    for fonte in fontes_de_microfone():
        if fonte != atual:
            rodar(["pactl", "set-default-source", fonte])
            rodar(["pactl", "set-source-mute", fonte, "0"])
            print(f"[mic] microfone padrão estava sem som; troquei para {fonte}")
            return True
    if atual:
        rodar(["pactl", "set-source-mute", atual, "0"])
        rodar(["pactl", "set-source-volume", atual, "70%"])
        print("[mic] microfone estava sem som; tirei do mudo e ajustei o volume")
        return True
    return False


# ---------- Voz ----------
class Voz:
    def __init__(self, caminho):
        try:
            from piper_tts import PiperVoice
        except ImportError:
            from piper import PiperVoice
        try:
            from piper_tts import SynthesisConfig
        except ImportError:
            try:
                from piper import SynthesisConfig
            except ImportError:
                SynthesisConfig = None
        self.v = PiperVoice.load(caminho)
        self._config = SynthesisConfig
        self.velocidade = 1.0  # maior = mais rápido

    def falar(self, texto, ouvido=None):
        texto = texto_para_fala(texto)
        if not texto:
            return
        print(f"Ultron: {texto}")
        hud.msg("ultron", texto)
        if ouvido:
            ouvido.pausado = True
        try:
            self._tocar(self._sintetizar(texto))
        finally:
            self._fim(ouvido)

    def _sintetizar(self, texto):
        fd, nome = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        with wave.open(nome, "wb") as w:
            if hasattr(self.v, "synthesize_wav"):
                if self._config and abs(self.velocidade - 1.0) > 0.01:
                    try:
                        self.v.synthesize_wav(texto, w, syn_config=self._config(length_scale=1 / self.velocidade))
                        return nome
                    except TypeError:
                        pass
                self.v.synthesize_wav(texto, w)
            else:
                self.v.synthesize(texto, w)
        return nome

    def _tocar(self, nome):
        try:
            niveis = self._envelope(nome)
            hud.estado("falando")
            p = subprocess.Popen(["aplay", "-q", nome])
            t0 = time.time()
            while p.poll() is None:
                i = int((time.time() - t0) / 0.05)
                if i < len(niveis):
                    hud.nivel(niveis[i])
                time.sleep(0.05)
            hud.nivel(0)
        finally:
            os.remove(nome)

    def _fim(self, ouvido):
        hud.estado("aguardando")
        if ouvido:
            time.sleep(0.2)
            ouvido.limpar()
            ouvido.pausado = False

    def falar_stream(self, frases, ouvido=None):
        """Fala as frases à medida que chegam: prepara a próxima enquanto toca a atual."""
        if ouvido:
            ouvido.pausado = True
        fila = queue.Queue(maxsize=3)
        ditas, erros = [], []

        def produtor():
            try:
                for frase in frases:
                    frase = texto_para_fala(frase)
                    if not frase:
                        continue
                    print(f"Ultron: {frase}", flush=True)
                    ditas.append(frase)
                    fila.put(self._sintetizar(frase))
            except Exception as e:
                erros.append(e)
            finally:
                fila.put(None)

        threading.Thread(target=produtor, daemon=True).start()
        try:
            while True:
                nome = fila.get()
                if nome is None:
                    break
                self._tocar(nome)
        finally:
            if ditas:
                hud.msg("ultron", " ".join(ditas))
            self._fim(ouvido)
        if erros and not ditas:
            raise erros[0]
        return " ".join(ditas)

    @staticmethod
    def _envelope(nome):
        """Volume da fala a cada 50 ms, para a animação da interface."""
        try:
            with wave.open(nome, "rb") as w:
                taxa = w.getframerate()
                dados = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
            passo = max(1, int(taxa * 0.05))
            n = len(dados) // passo
            if n == 0:
                return []
            rms = np.sqrt(np.mean(dados[: n * passo].reshape(n, passo) ** 2, axis=1))
            return list(np.clip(rms / (rms.max() + 1e-6), 0, 1))
        except Exception:
            return []


# ---------- Entender a fala ----------
# Frases de exemplo que ensinam ao reconhecimento os nomes e comandos mais usados
PROMPT_VOZ = ("Ultron, abre o ChatGPT. Ultron, abre o Spotify, o WhatsApp, o YouTube e o navegador. "
              "Fecha o Spotify. Pausa a música. Aumenta o volume. Me lembra em 10 minutos. Que horas são?")

# Erros comuns do reconhecimento -> palavra certa
CORRECOES = [
    (r"\bchat[\s-]*(g[\s.-]*p[\s.-]*t[eê]?|gpt|gepet[eo]|jipiti|jepeti|de\s*pete|ce\s*pt)\b|\bchatice\s*pt\b|"
     r"\b(seis|6)\s+de\s+pete\b|\bchatgp\b|\bxet\s*gpt\b", "ChatGPT"),
    (r"\b(espotif\w*|spotif\w*|spotfy|espotfai|esporto|isporto|spot\s+fai)\b", "Spotify"),
    (r"\bna\s+vegador\b|\bnave\s+gador\b|\bnavegado\b", "navegador"),
    (r"\b(u[aá]ts?\s*ap\w*|whats?\s*ap\w*|w[aá]ts?\s*ap\w*|zap\s*zap)\b", "WhatsApp"),
    (r"\b(iu\s*tubi?|you\s+tube|iutube|yutubi)\b", "YouTube"),
    (r"\b(ul\s+trom|ultrão|útron|utron|ultrom|ultran|ultrum)\b", "Ultron"),
    (r"\b(vis\s*code|vs\s+code|visco\s+de)\b", "VS Code"),
    (r"\b(g[eê]\s*mail|ji\s*mail|jimail)\b", "Gmail"),
]


def corrigir_transcricao(texto):
    for padrao, certo in CORRECOES:
        texto = re.sub(padrao, certo, texto, flags=re.IGNORECASE)
    return texto


def eh_alucinacao(texto):
    """O reconhecimento às vezes 'repete' as frases de exemplo quando o áudio é ruído."""
    t = limpar(texto)
    return len(t.split()) >= 5 and t in limpar(PROMPT_VOZ)


_internet = {"ate": 0.0, "ok": False}


def internet_rapida():
    if time.time() > _internet["ate"]:
        _internet["ok"], _internet["ate"] = tem_internet(), time.time() + 30
    return _internet["ok"]


def transcrever_groq(audio):
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TAXA)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    for modelo in (GROQ_WHISPER, "whisper-large-v3"):
        r = requests.post("https://api.groq.com/openai/v1/audio/transcriptions",
                          headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
                          files={"file": ("fala.wav", buf.getvalue(), "audio/wav")},
                          data={"model": modelo, "language": "pt", "prompt": PROMPT_VOZ,
                                "temperature": "0", "response_format": "json"}, timeout=8)
        if r.status_code in (400, 404) and modelo != "whisper-large-v3":
            continue
        r.raise_for_status()
        return r.json().get("text", "")
    return None


def transcrever(modelo, audio):
    texto = None
    if os.environ.get("GROQ_API_KEY") and internet_rapida():
        try:
            texto = transcrever_groq(audio)
        except Exception as e:
            print(f"[groq] reconhecimento falhou, usando o local: {e}")
    if texto is None:
        segs, _ = modelo.transcribe(audio, language="pt", beam_size=1, initial_prompt=PROMPT_VOZ,
                                    condition_on_previous_text=False, without_timestamps=True)
        texto = " ".join(s.text for s in segs if s.no_speech_prob < 0.6)
    texto = corrigir_transcricao(texto.strip())
    return "" if eh_alucinacao(texto) else texto


def decidir(texto, conversa_ativa):
    """Devolve (comando, modo): 'ultron' (disse o nome), 'conversa' (logo depois de uma resposta),
    'direto' (comando claro sem o nome) ou (None, None) para ignorar."""
    cmd = achar_ativacao(texto)
    if cmd is not None:
        return cmd, "ultron"
    if conversa_ativa:
        return texto, "conversa"
    if COMANDO_DIRETO and parece_comando(texto):
        return texto, "direto"
    return None, None


def texto_antes_da_ativacao(texto):
    """'Que horas são, Ultron?' -> 'Que horas são'."""
    for m in re.finditer(r"[\wÀ-ÿ]+", texto):
        p = normalizar(m.group())
        if p.startswith("ultron") or difflib.SequenceMatcher(None, p, "ultron").ratio() >= 0.8:
            return texto[:m.start()].strip(" ,.!?;:")
    return ""


def achar_ativacao(texto):
    """Se a frase tem 'Ultron', devolve o que veio depois (pode ser ''). Senão None."""
    for m in re.finditer(r"[\wÀ-ÿ]+", texto):
        p = normalizar(m.group())
        if p.startswith("ultron") or difflib.SequenceMatcher(None, p, "ultron").ratio() >= 0.8:
            return texto[m.end():].strip(" ,.!?;:")
    return None


# ---------- Cérebro: nuvem ----------
def tem_internet():
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=1.5).close()
        return True
    except OSError:
        return False


def provedor_nuvem():
    if os.environ.get("GROQ_API_KEY"):
        return "groq"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("ULTRON_NUVEM_URL") and os.environ.get("ULTRON_NUVEM_CHAVE"):
        return "outra"
    return None


# Modelos do Groq em ordem de preferência; o Ultron usa o primeiro que estiver disponível na sua conta
PREFERIDOS_GROQ = ["llama-3.3-70b-versatile", "meta-llama/llama-4-maverick-17b-128e-instruct",
                   "meta-llama/llama-4-scout-17b-16e-instruct", "openai/gpt-oss-120b",
                   "openai/gpt-oss-20b", "qwen/qwen3-32b", "llama-3.1-8b-instant"]
_modelo_groq = None


def modelo_groq():
    global _modelo_groq
    if os.environ.get("ULTRON_NUVEM_MODELO"):
        return os.environ["ULTRON_NUVEM_MODELO"]
    if _modelo_groq:
        return _modelo_groq
    r = requests.get("https://api.groq.com/openai/v1/models",
                     headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"}, timeout=10)
    r.raise_for_status()
    ids = [m["id"] for m in r.json().get("data", []) if m.get("active", True)]
    for p in PREFERIDOS_GROQ:
        if p in ids:
            _modelo_groq = p
            break
    else:
        ruins = ("whisper", "guard", "tts", "orpheus", "prompt", "compound", "allam", "playai")
        candidatos = [i for i in ids if not any(x in i.lower() for x in ruins)]
        _modelo_groq = candidatos[0] if candidatos else None
    print(f"[nuvem] usando o modelo do Groq: {_modelo_groq}")
    return _modelo_groq


def chat_compativel(url, chave, modelo, historico):
    if not url.rstrip("/").endswith("/chat/completions"):
        url = url.rstrip("/") + "/chat/completions"
    payload = {"model": modelo, "messages": [{"role": "system", "content": sistema()}] + historico,
               "max_tokens": 400, "temperature": 0.7}
    if "gpt-oss" in modelo:
        payload["reasoning_effort"] = "low"
    if "qwen3" in modelo and "groq.com" in url:
        payload["reasoning_format"] = "hidden"
    r = requests.post(url, headers={"Authorization": f"Bearer {chave}"}, json=payload, timeout=20)
    r.raise_for_status()
    return r.json()["choices"][0]["message"].get("content") or ""


def perguntar_nuvem(prov, historico):
    if prov == "groq":
        return chat_compativel("https://api.groq.com/openai/v1", os.environ["GROQ_API_KEY"],
                               modelo_groq(), historico)
    if prov == "anthropic":
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": ANTHROPIC_MODELO, "max_tokens": 300, "system": sistema(), "messages": historico},
            timeout=20,
        )
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json()["content"])
    return chat_compativel(os.environ["ULTRON_NUVEM_URL"], os.environ["ULTRON_NUVEM_CHAVE"],
                           os.environ.get("ULTRON_NUVEM_MODELO", ""), historico)


# ---------- Cérebro: local (Ollama) ----------
class Raciocinio(Exception):
    pass


def limpar_resposta(txt):
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S)
    if "</think>" in txt:
        txt = txt.split("</think>")[-1]
    if "<think>" in txt:
        txt = txt.split("<think>")[0]
    return txt.strip()


def parece_raciocinio(txt):
    baixo = txt.lower()
    return any(k in baixo for k in ("the user", "i need to", "let me", "okay,", "wait,", "hmm", "i should"))


def dividir_frases(txt):
    return [f for f in re.split(r"(?<=[.!?])\s+", txt.strip()) if f]


def encurtar(txt, max_frases=3, max_chars=350):
    curto = " ".join(dividir_frases(txt)[:max_frases])
    return curto if len(curto) <= max_chars else curto[:max_chars].rsplit(" ", 1)[0] + "."


def opcoes_ollama(n=160):
    return {"num_predict": n, "num_ctx": 2048, "temperature": 0.6}


def frases_ollama(historico, max_frases=3):
    """Pede ao Ollama em streaming e devolve frase por frase, assim que ficam prontas."""
    msgs = [dict(m) for m in historico]
    if "qwen3" in OLLAMA_MODELO:
        msgs[-1]["content"] += " /no_think"
    with requests.post(
        f"{OLLAMA_URL}/api/chat",
        json={"model": OLLAMA_MODELO, "messages": [{"role": "system", "content": sistema()}] + msgs,
              "stream": True, "keep_alive": -1, "options": opcoes_ollama()},
        stream=True, timeout=240,
    ) as r:
        r.raise_for_status()
        buf, n = "", 0
        for linha in r.iter_lines():
            if not linha:
                continue
            d = json.loads(linha)
            buf += d.get("message", {}).get("content", "")
            if "<think>" in buf:
                if "</think>" not in buf:
                    continue
                buf = buf.split("</think>")[-1]
            while True:
                m = re.search(r"[.!?…]+\s", buf)
                if not m and len(buf) > 100 and "," in buf[40:]:
                    corte = buf.rfind(",") + 1
                    frase, buf = buf[:corte].strip(), buf[corte:]
                elif m:
                    frase, buf = buf[:m.end()].strip(), buf[m.end():]
                else:
                    break
                if not frase:
                    continue
                if n == 0 and parece_raciocinio(frase):
                    raise Raciocinio()
                yield frase
                n += 1
                if n >= max_frases:
                    return
            if d.get("done"):
                break
        resto = buf.strip()
        if resto:
            if n == 0 and parece_raciocinio(resto):
                raise Raciocinio()
            yield resto


def perguntar_local(historico):
    msgs = [dict(m) for m in historico]
    msgs[-1]["content"] += " Responda só a resposta final, em português, em uma frase."
    r = requests.post(
        f"{OLLAMA_URL}/api/chat",
        json={"model": OLLAMA_MODELO, "messages": [{"role": "system", "content": sistema()}] + msgs,
              "stream": False, "keep_alive": -1, "options": opcoes_ollama(100)},
        timeout=240,
    )
    r.raise_for_status()
    txt = limpar_resposta(r.json()["message"]["content"])
    return txt if txt and not parece_raciocinio(txt) else "Me enrolei. Pode perguntar de novo?"


def com_wikipedia(historico):
    """Se a última pergunta for de conhecimento ('quem foi', 'o que é'), junta o resumo da Wikipédia."""
    if not historico or historico[-1].get("role") != "user" or not internet_rapida():
        return historico
    pergunta = historico[-1]["content"]
    if "Informações da Wikipédia" in pergunta:
        return historico
    ctx = contexto_wikipedia(pergunta)
    if not ctx:
        return historico
    print(f"[wikipédia] {ctx[0]}")
    novo = [dict(m) for m in historico]
    novo[-1]["content"] = (f"{pergunta}\n\n(Informações da Wikipédia sobre {ctx[0]}; use para responder certo, "
                           f"com suas palavras e em no máximo duas frases: {ctx[1]})")
    return novo


def frases_resposta(historico, info):
    """Usa a nuvem se houver chave e internet; senão o modelo local. Devolve frases."""
    t0 = time.time()
    prov = provedor_nuvem()
    if prov and tem_internet():
        historico = com_wikipedia(historico)
        txt = ""
        try:
            txt = encurtar(limpar_resposta(perguntar_nuvem(prov, historico)))
        except Exception as e:
            print(f"[nuvem falhou, usando o modelo local] {e}")
        if txt:
            info["origem"] = prov
            print(f"[{prov}, {time.time() - t0:.1f}s]")
            yield from dividir_frases(txt)
            return
    info["origem"] = "local"
    primeira = True
    historico = com_wikipedia(historico)
    try:
        for frase in frases_ollama(historico):
            if primeira:
                print(f"[local, primeira frase em {time.time() - t0:.1f}s]")
                primeira = False
            yield frase
    except Raciocinio:
        print("[aviso] o modelo começou a raciocinar; pedindo resposta direta")
        yield from dividir_frases(perguntar_local(historico))


# ---------- Entender pedidos de ação com a IA ----------
PROMPT_ACOES = """Você transforma pedidos falados em português em ações de um assistente de computador.
Responda só com JSON: {"acoes": [{"acao": "...", "alvo": "...", "detalhe": "...", "valor": "..."}]}
Ações:
- abrir: alvo = app ou site; detalhe = página, conversa ou parte específica, se houver
- fechar: alvo = app
- pesquisar: alvo = o que pesquisar; detalhe = google ou youtube
- tocar: alvo = música, artista ou estilo; detalhe = youtube ou spotify
- perguntar_ia: alvo = a pergunta; detalhe = chatgpt, claude ou gemini
- volume: valor = +10, -10, número de 0 a 100, mudo ou som
- brilho: valor = +, - ou número
- musica: valor = pausar, continuar, proxima ou anterior
- lembrete: alvo = do que lembrar; valor = quando (10 minutos, meia hora, às 15h)
- nota: alvo = texto para anotar
- clima: detalhe = hoje ou amanha
- nenhuma: pergunta, conversa ou pedido que nenhuma ação faz
No máximo 3 ações. Campos sem valor ficam "". Nunca invente app ou site que o usuário não pediu."""

EXEMPLOS_ACOES = [
    ("abra o navegador no site do ChatGPT na conversa do TCC",
     [{"acao": "abrir", "alvo": "ChatGPT", "detalhe": "conversa do TCC", "valor": ""}]),
    ("bota um som do Coldplay no Spotify e aumenta o volume",
     [{"acao": "tocar", "alvo": "Coldplay", "detalhe": "spotify", "valor": ""},
      {"acao": "volume", "alvo": "", "detalhe": "", "valor": "+10"}]),
    ("me avisa daqui a meia hora pra tirar a roupa do varal",
     [{"acao": "lembrete", "alvo": "tirar a roupa do varal", "detalhe": "", "valor": "meia hora"}]),
    ("qual a capital da França?", [{"acao": "nenhuma", "alvo": "", "detalhe": "", "valor": ""}]),
]

ESQUEMA_ACOES = {
    "type": "object",
    "properties": {"acoes": {"type": "array", "maxItems": 3, "items": {
        "type": "object",
        "properties": {
            "acao": {"type": "string", "enum": ["abrir", "fechar", "pesquisar", "tocar", "perguntar_ia", "volume",
                                                "brilho", "musica", "lembrete", "nota", "clima", "nenhuma"]},
            "alvo": {"type": "string"}, "detalhe": {"type": "string"}, "valor": {"type": "string"}},
        "required": ["acao", "alvo", "detalhe", "valor"]}}},
    "required": ["acoes"],
}


def entender_acao(texto):
    """Pede à IA para transformar um pedido em ações. Devolve a lista (vazia se for só conversa)."""
    msgs = [{"role": "system", "content": PROMPT_ACOES}]
    for pedido, acoes in EXEMPLOS_ACOES:
        msgs += [{"role": "user", "content": pedido},
                 {"role": "assistant", "content": json.dumps({"acoes": acoes}, ensure_ascii=False)}]
    msgs.append({"role": "user", "content": texto})
    t0 = time.time()
    try:
        conteudo = None
        if os.environ.get("GROQ_API_KEY") and internet_rapida():
            try:
                modelo = modelo_groq()
                payload = {"model": modelo, "messages": msgs, "temperature": 0, "max_tokens": 300,
                           "response_format": {"type": "json_object"}}
                if "gpt-oss" in modelo:
                    payload["reasoning_effort"] = "low"
                r = requests.post("https://api.groq.com/openai/v1/chat/completions",
                                  headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
                                  json=payload, timeout=10)
                r.raise_for_status()
                conteudo = r.json()["choices"][0]["message"].get("content")
            except Exception as e:
                print(f"[groq] não entendeu pela nuvem, tentando local: {e}")
        if conteudo is None:
            r = requests.post(f"{OLLAMA_URL}/api/chat", json={
                "model": OLLAMA_MODELO, "messages": msgs, "format": ESQUEMA_ACOES, "stream": False,
                "keep_alive": -1, "options": {"temperature": 0, "num_predict": 160, "num_ctx": 2048}}, timeout=90)
            r.raise_for_status()
            conteudo = r.json()["message"]["content"]
        dados = json.loads(conteudo)
        acoes = [a for a in dados.get("acoes", []) if isinstance(a, dict) and a.get("acao") not in (None, "", "nenhuma")]
        print(f"[ia entendeu em {time.time() - t0:.1f}s] {acoes if acoes else 'nenhuma ação'}")
        return acoes
    except Exception as e:
        print(f"[ia] não consegui entender o pedido: {e}")
        return []


# ---------- Wikipédia para perguntas de conhecimento ----------
PADRAO_SABER = re.compile(
    r"^(quem (e|eh|foi|sao|eram|era)|o que (e|eh|foi|sao|significa|era)|o que quer dizer|"
    r"qual (e|foi) (a|o) (historia|origem|significado) (de|do|da|dos|das)|me (fala|explica|conta) (sobre|o que e|"
    r"quem foi|quem e|a historia de|a historia do|a historia da)|fala sobre|explica)\s+(.+)$")
UA = {"User-Agent": "Ultron/8 (assistente pessoal; https://github.com/CarloRenan/ultron)"}


def contexto_wikipedia(pergunta):
    m = PADRAO_SABER.match(limpar(pergunta))
    if not m:
        return None
    termo = re.sub(r"\s+(pra mim|para mim|por favor|ultron|rapidinho)$", "", m.group(m.lastindex)).strip()
    termo = re.sub(r"^(o|a|os|as|um|uma)\s+", "", termo)
    if len(termo) < 3:
        return None
    try:
        busca = requests.get("https://pt.wikipedia.org/w/api.php", headers=UA, timeout=3, params={
            "action": "query", "list": "search", "srsearch": termo, "format": "json", "srlimit": 1}).json()
        achados = busca.get("query", {}).get("search", [])
        if not achados:
            return None
        titulo = achados[0]["title"]
        resumo = requests.get("https://pt.wikipedia.org/api/rest_v1/page/summary/"
                              + urllib.parse.quote(titulo.replace(" ", "_")), headers=UA, timeout=3).json()
        texto = (resumo.get("extract") or "").strip()
        return (titulo, texto[:900]) if texto else None
    except Exception:
        return None


def modelos_instalados():
    r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
    r.raise_for_status()
    return [m["name"] for m in r.json().get("models", [])]


def modelo_presente(nomes):
    alvo = OLLAMA_MODELO if ":" in OLLAMA_MODELO else OLLAMA_MODELO + ":latest"
    return alvo in nomes


def garantir_modelo():
    """Confere se o Ollama está rodando e se o modelo está baixado; baixa se faltar."""
    try:
        nomes = modelos_instalados()
    except Exception:
        print("[aviso] O Ollama não está respondendo. Tente: sudo systemctl start ollama")
        return False
    if modelo_presente(nomes):
        return True
    print(f"Baixando o modelo {OLLAMA_MODELO} (só na primeira vez)...")
    hud.msg("sistema", f"Baixando o modelo {OLLAMA_MODELO}...")
    try:
        with requests.post(f"{OLLAMA_URL}/api/pull", json={"model": OLLAMA_MODELO},
                           stream=True, timeout=3600) as r:
            ultimo = -1
            for linha in r.iter_lines():
                d = json.loads(linha) if linha else {}
                if d.get("total") and d.get("completed"):
                    pct = int(100 * d["completed"] / d["total"])
                    if pct // 10 != ultimo // 10:
                        print(f"  {pct}%", flush=True)
                        ultimo = pct
        return True
    except Exception as e:
        print(f"[aviso] não consegui baixar o modelo: {e}")
        return False


def aquecer_ollama():
    """Carrega o modelo na memória e já processa o texto de sistema, para a 1ª resposta sair rápida."""
    try:
        requests.post(f"{OLLAMA_URL}/api/chat",
                      json={"model": OLLAMA_MODELO, "keep_alive": -1, "stream": False,
                            "messages": [{"role": "system", "content": sistema()},
                                         {"role": "user", "content": "oi"}],
                            "options": opcoes_ollama(1)},
                      timeout=300)
        print("[ollama] modelo carregado e pronto")
    except Exception as e:
        print(f"[aviso] Ollama não respondeu: {e}")


def descarregar_ollama():
    try:
        requests.post(f"{OLLAMA_URL}/api/generate", json={"model": OLLAMA_MODELO, "keep_alive": 0}, timeout=5)
    except Exception:
        pass


# ---------- Diagnóstico ----------
def testar_mic():
    print(sd.query_devices())
    print(f"\nMicrofone padrão: {sd.default.device[0]}   (troque com ULTRON_MIC=<número>)")
    print("Medindo nível. Fique 3 s em silêncio, depois fale 'Ultron'. Ctrl+C para parar.\n")
    ouvido = Ouvido()
    ouvido.iniciar()
    try:
        while True:
            n = max(Ouvido._rms(ouvido.q.get()) for _ in range(10))  # 0,3 s
            print(f"{n:7.0f} " + "#" * min(60, int(n / 100)), flush=True)
    except KeyboardInterrupt:
        print("\nOK. Silêncio deve ficar baixo (< 500) e a fala bem acima.")


def diagnostico():
    def ok(cond):
        return "OK   " if cond else "FALHA"

    print(f"===== DIAGNÓSTICO DO ULTRON (versão {VERSAO}) =====")
    print(f"Pasta: {BASE}")
    for arq in ("hud.py", "hud.html", "config.env", VOZ):
        print(f"  {ok(os.path.exists(os.path.join(BASE, arq)))} {os.path.basename(arq)}")

    mem = {}
    with open("/proc/meminfo") as f:
        for linha in f:
            k, v = linha.split(":")
            mem[k] = int(v.split()[0]) / 1048576
    print(f"Memória: {mem['MemAvailable']:.1f} GB livres de {mem['MemTotal']:.1f} GB; "
          f"swap em uso {mem['SwapTotal'] - mem['SwapFree']:.1f} GB")
    if mem["MemAvailable"] < 2.5:
        print("  AVISO: pouca memória livre. Feche abas do navegador para o Ultron ficar rápido.")

    print(f"Modelo local: {OLLAMA_MODELO}")
    try:
        nomes = modelos_instalados()
        print(f"  {ok(True)} Ollama rodando. Modelos baixados: {', '.join(nomes) or 'nenhum'}")
        presente = modelo_presente(nomes)
        print(f"  {ok(presente)} modelo escolhido baixado" + ("" if presente else " (rode ~/ultron/atualizar.sh)"))
        if presente:
            print("  testando velocidade (pode levar até 1 minuto na primeira vez)...", flush=True)
            t0 = time.time()
            d = requests.post(f"{OLLAMA_URL}/api/chat", json={
                "model": OLLAMA_MODELO, "stream": False, "keep_alive": "5m",
                "messages": [{"role": "user", "content": "Responda só: olá, tudo pronto."}],
                "options": {"num_predict": 12}}, timeout=300).json()
            tps = d.get("eval_count", 0) / max(d.get("eval_duration", 1) / 1e9, 1e-6)
            print(f"  resposta: '{d.get('message', {}).get('content', '').strip()}' em {time.time() - t0:.1f}s "
                  f"(carregar {d.get('load_duration', 0) / 1e9:.1f}s, {tps:.1f} tokens por segundo)")
    except Exception as e:
        print(f"  {ok(False)} Ollama não responde ({type(e).__name__}). Tente: sudo systemctl start ollama")

    prov = provedor_nuvem()
    internet = tem_internet()
    print(f"Internet: {'sim' if internet else 'não'}   Nuvem configurada: {prov or 'não'}")
    if prov and internet:
        try:
            t0 = time.time()
            txt = perguntar_nuvem(prov, [{"role": "user", "content": "Diga só: olá."}])
            print(f"  {ok(True)} nuvem respondeu '{limpar_resposta(txt)[:60]}' em {time.time() - t0:.1f}s")
        except Exception as e:
            print(f"  {ok(False)} nuvem falhou: {e}")

    print("Microfone:")
    if shutil.which("pactl"):
        print(f"  padrão: {rodar(['pactl', 'get-default-source']) or '?'}")
        print(f"  microfones reais: {', '.join(fontes_de_microfone()) or 'nenhum'}")
    try:
        ouvido = Ouvido()
        ouvido.iniciar()
        niveis = [Ouvido._rms(ouvido.q.get()) for _ in range(50)]
        ouvido.stream.stop()
        print(f"  {ok(max(niveis) > 1)} nível medido em 1,5 s: médio {np.median(niveis):.0f}, máximo {max(niveis):.0f}")
    except Exception as e:
        print(f"  {ok(False)} não consegui abrir o microfone: {e}")

    ferramentas = {"pactl": "volume", "playerctl": "música", "wl-paste": "copiado", "brightnessctl": "brilho",
                   "notify-send": "notificações", "gio": "abrir apps", "xdg-open": "abrir sites"}
    faltando = [f"{p} ({uso})" for p, uso in ferramentas.items() if not shutil.which(p)]
    print(f"Habilidades: {'todas as ferramentas instaladas' if not faltando else 'faltam ' + ', '.join(faltando)}")
    navs = [n for n in ("google-chrome", "chromium", "chromium-browser", "brave-browser",
                        "microsoft-edge", "firefox", "xdg-open") if shutil.which(n)]
    print(f"Navegadores para a interface: {', '.join(navs) or 'nenhum'}")
    try:
        s = socket.socket()
        s.bind(("127.0.0.1", int(os.environ.get("ULTRON_PORTA", "8765"))))
        s.close()
        print(f"  {ok(True)} porta da interface livre")
    except OSError:
        print(f"  {ok(False)} porta da interface ocupada (outro Ultron aberto?)")
    print("===== FIM. Copie tudo acima e mande para o Claude =====")


# ---------- Processar um comando ----------
def juntar_respostas(rs):
    if any(r.pergunta_llm or r.sair for r in rs):
        return None
    return Resposta(" ".join(r.falar for r in rs if r.falar),
                    mostrar="\n\n".join(r.mostrar for r in rs if r.mostrar) or None)


def entender(cmd, hab, direto=False):
    """Regras primeiro (rápidas); depois vários pedidos na mesma frase; por fim a IA para pedidos de ação."""
    partes = dividir_comandos(cmd)
    if len(partes) > 1:
        with hab.simulando():  # confere todas as partes antes de executar qualquer uma
            entende_tudo = all(hab.interpretar(p, direto=direto) is not None for p in partes)
        if entende_tudo:
            junto = juntar_respostas([hab.interpretar(p, direto=direto) for p in partes])
            if junto is not None:
                return junto
        # frase com vários pedidos que as regras não entenderam inteira: a IA separa melhor
    else:
        r = hab.interpretar(cmd, direto=direto)
        if r is not None:
            return r
    if (direto and parece_comando(cmd)) or (not direto and (parece_acao(cmd) or len(partes) > 1)):
        hud.estado("pensando")
        acoes = entender_acao(cmd)
        if acoes:
            return hab.executar_acoes(acoes, direto=direto)
    return None


def processar(cmd, voz, ouvido, historico, hab, direto=False):
    """Executa um comando. Devolve False para desligar, True se fez algo, None se ignorou (modo direto)."""
    voz.velocidade = hab.velocidade
    r = entender(cmd, hab, direto=direto)
    if r is None and direto:
        hud.estado("aguardando")
        return None
    hud.msg("voce", cmd)
    voz.velocidade = hab.velocidade
    if r is not None:
        if r.mostrar:
            hud.msg("sistema", r.mostrar)
        if r.sair:
            voz.falar(r.falar or "Desligando.", ouvido)
            return False
        if r.pergunta_llm:
            hud.estado("pensando")
            info = {}
            try:
                resposta = voz.falar_stream(frases_resposta([{"role": "user", "content": r.pergunta_llm}], info), ouvido)
            except Exception as e:
                print(f"[erro] {e}")
                resposta = "Meu cérebro não respondeu agora."
                voz.falar(resposta, ouvido)
            hab.ultima = resposta or hab.ultima
            return True
        if r.falar:
            voz.falar(r.falar, ouvido)
            hab.ultima = r.falar
        return True

    hud.estado("pensando")
    historico.append({"role": "user", "content": cmd})
    info, t0 = {}, time.time()
    try:
        resposta = voz.falar_stream(frases_resposta(historico[-5:], info), ouvido)
    except Exception as e:
        historico.pop()
        print(f"[erro] {e}")
        voz.falar("Meu cérebro não respondeu. Rode o diagnóstico para ver o que houve.", ouvido)
        return True
    hud.info(origem=f"{info.get('origem', '?').upper()} · {time.time() - t0:.1f}S")
    if not resposta:
        historico.pop()
        return True
    hab.ultima = resposta
    historico.append({"role": "assistant", "content": resposta})
    return True


def preparar_alerta():
    """Cria um 'plim' curto para tocar antes dos lembretes."""
    caminho = os.path.join(tempfile.gettempdir(), "ultron_alerta.wav")
    if os.path.exists(caminho):
        return caminho
    taxa = 22050
    partes = []
    for freq in (880, 1320, 880, 1320):
        t = np.arange(int(taxa * 0.14)) / taxa
        onda = np.sin(2 * np.pi * freq * t) * np.exp(-t * 9)
        partes += [onda, np.zeros(int(taxa * 0.04))]
    dados = (np.concatenate(partes) * 0.6 * 32767).astype(np.int16)
    with wave.open(caminho, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(taxa)
        w.writeframes(dados.tobytes())
    return caminho


# ---------- Loop principal ----------
def main():
    if "--testar-mic" in sys.argv:
        return testar_mic()
    if "--diagnostico" in sys.argv:
        return diagnostico()

    print(f"=== ULTRON versão {VERSAO} ===")
    if not os.path.exists(VOZ):
        sys.exit(f"Voz não encontrada em {VOZ}. Rode ~/ultron/atualizar.sh")
    if not os.path.exists(os.path.join(BASE, "hud.html")):
        print("[aviso] hud.html não encontrado; a interface não vai abrir. Rode ~/ultron/atualizar.sh")

    prov = provedor_nuvem()
    hab = Habilidades(hud)
    print(f"[habilidades] {len(hab.apps.itens)} apps instalados reconhecidos")
    hud.ao_app = lambda nome: hab.abrir_alvo(nome).falar
    hud.info(cerebro=f"{prov.upper()} + LOCAL" if prov else "LOCAL", modelo=OLLAMA_MODELO.upper(),
             versao=VERSAO, mic="INICIANDO", apps=APPS_HUD)
    hud.iniciar()

    if garantir_modelo():
        threading.Thread(target=aquecer_ollama, daemon=True).start()

    print(f"Carregando ouvido (Whisper {WHISPER_MODELO})...")
    from faster_whisper import WhisperModel
    whisper = WhisperModel(WHISPER_MODELO, device="cpu", compute_type="int8")
    print("Carregando voz (Piper)...")
    voz = Voz(VOZ)

    ouvido = Ouvido()
    ouvido.iniciar()
    print("Calibrando microfone, fique em silêncio...")
    hud.info(mic="CALIBRANDO")
    ouvido.calibrar()
    if ouvido.ruido is not None and ouvido.ruido < 1 and consertar_microfone():
        time.sleep(0.5)
        ouvido.reabrir()
        ouvido.calibrar()
    if ouvido.ruido is not None and ouvido.ruido < 1:
        print("[mic] AVISO: o microfone continua sem som. Rode: ~/ultron/ultron.sh --diagnostico")
        hud.info(mic="SEM SOM")
    else:
        hud.info(mic=f"ATIVO · LIMIAR {ouvido.limiar:.0f}")

    voz.falar("Ultron online.", ouvido)
    print("Pronto. Diga: 'Ultron, ...' ou digite na interface   (Ctrl+C para sair)")
    if COMANDO_DIRETO:
        print("Comandos como 'abre o Spotify' e 'pausa a música' funcionam também sem dizer 'Ultron'.")
    print()

    alerta = preparar_alerta()
    historico = []
    conversa_ate = 0.0
    try:
        while True:
            # lembretes que venceram
            try:
                aviso = hab.avisos.get_nowait()
                ouvido.pausado = True
                subprocess.run(["aplay", "-q", alerta])
                voz.falar(aviso, ouvido)
                continue
            except queue.Empty:
                pass

            # comandos digitados na interface
            try:
                cmd = hud.comandos.get_nowait()
                if processar(cmd, voz, ouvido, historico, hab) is False:
                    break
                continue
            except queue.Empty:
                pass

            # depois de uma pergunta do Ultron ("diga sim para confirmar"), aceita a resposta sem "Ultron"
            if hab.esperando_resposta():
                audio = ouvido.ouvir_frase(timeout=8)
                if audio is None:
                    hab.pendente = None
                    hud.estado("aguardando")
                    continue
                hud.estado("transcrevendo")
                texto = transcrever(whisper, audio)
                print(f"Ouvi: {texto}")
                if texto:
                    resto = achar_ativacao(texto)
                    res = processar(resto if resto else texto, voz, ouvido, historico, hab)
                    if res is False:
                        break
                    conversa_ate = time.time() + JANELA_CONVERSA
                continue

            audio = ouvido.ouvir_frase(timeout=1.0)
            if audio is None:
                continue
            hud.estado("transcrevendo")
            texto = transcrever(whisper, audio)
            if not texto:
                hud.estado("aguardando")
                continue
            print(f"Ouvi: {texto}")
            hud.msg("ouvido", texto)
            cmd, modo = decidir(texto, time.time() < conversa_ate)
            if modo is None:
                hud.estado("aguardando")
                continue
            if modo == "ultron" and not cmd:
                antes = texto_antes_da_ativacao(texto)
                if antes and (parece_comando(antes) or len(antes.split()) >= 3):
                    cmd = antes
            if modo == "ultron" and not cmd:
                voz.falar("Sim?", ouvido)
                audio = ouvido.ouvir_frase(timeout=6)
                if audio is None:
                    hud.estado("aguardando")
                    continue
                hud.estado("transcrevendo")
                cmd = transcrever(whisper, audio)
                print(f"Ouvi: {cmd}")
                if not cmd:
                    hud.estado("aguardando")
                    continue
            if modo != "ultron":
                print(f"[{modo}] {cmd}")
            res = processar(cmd, voz, ouvido, historico, hab, direto=(modo == "direto"))
            if res is False:
                break
            if res is None:
                hud.estado("aguardando")
                continue
            conversa_ate = time.time() + JANELA_CONVERSA
    finally:
        if not hab.reiniciar:
            descarregar_ollama()
    if hab.reiniciar:
        print("Reiniciando o Ultron...")
        os.execv(sys.executable, [sys.executable] + sys.argv)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nTchau.")
