"""Interface (HUD) do Ultron: servidor local que alimenta a página hud.html."""
import glob
import json
import os
import queue
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PASTA = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(PASTA, "hud.html")
PORTA = int(os.environ.get("ULTRON_PORTA", "8765"))


class HUD:
    def __init__(self, ativo=True):
        self.ativo = ativo
        self.clientes = []
        self.lock = threading.Lock()
        self.comandos = queue.Queue()      # comandos digitados na interface
        self.ao_app = None                 # função chamada quando clicam num app
        self.estado_atual = "aguardando"
        self.info_atual = {}
        self.stats_atual = None
        self.historico = []

    # ---------- envio de eventos ----------
    def _enviar(self, msg):
        if not self.ativo:
            return
        dados = json.dumps(msg, ensure_ascii=False)
        with self.lock:
            for q in self.clientes:
                try:
                    q.put_nowait(dados)
                except queue.Full:
                    pass

    def estado(self, valor):
        self.estado_atual = valor
        self._enviar({"tipo": "estado", "valor": valor})

    def nivel(self, valor):
        self._enviar({"tipo": "nivel", "valor": round(float(valor), 3)})

    def msg(self, quem, texto):
        m = {"tipo": "msg", "quem": quem, "texto": texto}
        if quem != "ouvido":
            self.historico = (self.historico + [m])[-40:]
        self._enviar(m)

    def info(self, **kw):
        self.info_atual.update(kw)
        self._enviar({"tipo": "info", **self.info_atual})

    # ---------- clientes ----------
    def _registrar(self, q):
        with self.lock:
            self.clientes.append(q)
        q.put(json.dumps({"tipo": "estado", "valor": self.estado_atual}))
        q.put(json.dumps({"tipo": "info", **self.info_atual}, ensure_ascii=False))
        if self.stats_atual:
            q.put(json.dumps(self.stats_atual))
        for m in self.historico:
            q.put(json.dumps(m, ensure_ascii=False))

    def _remover(self, q):
        with self.lock:
            if q in self.clientes:
                self.clientes.remove(q)

    # ---------- servidor ----------
    def iniciar(self, abrir=True):
        if not self.ativo:
            return
        hud = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path in ("/", "/index.html"):
                    with open(HTML, "rb") as f:
                        corpo = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(corpo)))
                    self.end_headers()
                    self.wfile.write(corpo)
                elif self.path == "/eventos":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    q = queue.Queue(maxsize=500)
                    hud._registrar(q)
                    try:
                        while True:
                            try:
                                d = q.get(timeout=15)
                                self.wfile.write(f"data: {d}\n\n".encode("utf-8"))
                            except queue.Empty:
                                self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                    except OSError:
                        pass
                    finally:
                        hud._remover(q)
                else:
                    self.send_error(404)

            def do_POST(self):
                try:
                    n = int(self.headers.get("Content-Length", 0))
                    dados = json.loads(self.rfile.read(n) or b"{}")
                except Exception:
                    dados = {}
                if self.path == "/comando":
                    texto = str(dados.get("texto", "")).strip()
                    if texto:
                        hud.comandos.put(texto)
                elif self.path == "/app" and hud.ao_app:
                    resultado = hud.ao_app(str(dados.get("nome", "")))
                    if resultado:
                        hud.msg("sistema", resultado)
                self.send_response(204)
                self.end_headers()

        try:
            servidor = ThreadingHTTPServer(("127.0.0.1", PORTA), Handler)
        except OSError as e:
            print(f"[hud] não consegui abrir a porta {PORTA}: {e}")
            self.ativo = False
            return
        servidor.daemon_threads = True
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        threading.Thread(target=self._loop_stats, daemon=True).start()
        url = f"http://127.0.0.1:{PORTA}/"
        print(f"[hud] interface em {url}  (se a janela não aparecer, abra esse endereço no navegador)")
        if abrir:
            abrir_janela(url)

    # ---------- dados do sistema ----------
    def _loop_stats(self):
        cpu_ant = _ler_cpu()
        rede, ultimo_teste = False, 0.0
        while True:
            time.sleep(2)
            cpu_atual = _ler_cpu()
            d_total = cpu_atual[1] - cpu_ant[1]
            cpu = 100.0 * (1 - (cpu_atual[0] - cpu_ant[0]) / d_total) if d_total else 0.0
            cpu_ant = cpu_atual
            if time.time() - ultimo_teste > 10:
                rede, ultimo_teste = _tem_rede(), time.time()
            mem_total, mem_livre = _ler_mem()
            disco = shutil.disk_usage("/")
            bat, bat_status = _ler_bateria()
            self.stats_atual = {
                "tipo": "stats",
                "cpu": round(cpu),
                "ram": round(100 * (1 - mem_livre / mem_total)) if mem_total else 0,
                "ram_usada": round((mem_total - mem_livre) / 1048576, 1),
                "ram_total": round(mem_total / 1048576, 1),
                "temp": _ler_temp(),
                "bat": bat,
                "bat_status": bat_status,
                "disco": round(100 * disco.used / disco.total),
                "disco_livre": round(disco.free / 1e9),
                "uptime": int(float(open("/proc/uptime").read().split()[0])),
                "rede": rede,
            }
            self._enviar(self.stats_atual)


def _ler_cpu():
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    return v[3] + v[4], sum(v)


def _ler_mem():
    m = {}
    with open("/proc/meminfo") as f:
        for linha in f:
            k, val = linha.split(":")
            m[k] = int(val.split()[0])
    return m.get("MemTotal", 0), m.get("MemAvailable", 0)


def _ler_temp():
    melhor = None
    for zona in glob.glob("/sys/class/thermal/thermal_zone*"):
        try:
            tipo = open(f"{zona}/type").read().strip()
            t = int(open(f"{zona}/temp").read()) / 1000
        except Exception:
            continue
        if tipo == "x86_pkg_temp":
            return round(t)
        melhor = t if melhor is None else max(melhor, t)
    return round(melhor) if melhor is not None else None


def _ler_bateria():
    for b in glob.glob("/sys/class/power_supply/BAT*"):
        try:
            return int(open(f"{b}/capacity").read()), open(f"{b}/status").read().strip()
        except Exception:
            pass
    return None, ""


def _tem_rede():
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=1.5).close()
        return True
    except OSError:
        return False


def abrir_janela(url):
    """Abre a interface numa janela. Tenta Chrome/Chromium em modo app, depois Firefox, depois o padrão."""
    preferido = os.environ.get("ULTRON_NAVEGADOR", "").strip()
    opcoes = []
    if preferido:
        opcoes.append([preferido, url])
    for nav in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                "brave-browser", "microsoft-edge"):
        opcoes.append([nav, f"--app={url}", "--window-size=1500,900"])
    opcoes.append(["firefox", "--new-window", url])
    opcoes.append(["xdg-open", url])
    for cmd in opcoes:
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                print(f"[hud] abrindo a interface com {cmd[0]}")
                return
            except OSError:
                continue
    print("[hud] não achei navegador; abra o endereço acima manualmente")
    webbrowser.open(url)
