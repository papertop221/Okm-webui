#!/data/data/com.termux/files/usr/bin/python3
"""OKM WebUI — server web untuk Origami Kernel Manager (Termux + root).

Menu yang tampil di browser adalah menu OKM yang asli: bridge.sh menjalankan
main_menu milik OKM dan hanya mengganti lapisan fzf/fzy/tuner terminal. Server ini
menjaga satu sesi menu tetap hidup dan meneruskan prompt/jawaban ke browser.
Hanya memakai standard library Python.
"""

import argparse
import glob
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

VERSION = "2.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
BASH = shutil.which("bash") or os.path.join(os.environ.get("PREFIX", "/usr"), "bin", "bash")
BRIDGE = os.path.join(HERE, "bridge.sh")
INDEX = os.path.join(HERE, "index.html")
CPU = "/sys/devices/system/cpu"

DET = {}
VERBOSE = False


# ---------------------------------------------------------------- helpers
def rd(path, default=None):
    try:
        with open(path, "r", errors="replace") as f:
            return f.read().strip()
    except (OSError, TypeError):
        return default


def ints(text):
    return [int(x) for x in re.findall(r"-?\d+", text or "")]


def first_int(text):
    v = ints(text)
    return v[0] if v else None


def nat_key(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def to_mhz(v):
    if v is None:
        return None
    if v >= 10_000_000:
        return round(v / 1_000_000)
    if v >= 10_000:
        return round(v / 1000)
    return v


class BridgeError(Exception):
    pass


class BadRequest(Exception):
    pass


def bridge(*args, timeout=60):
    try:
        p = subprocess.run([BASH, BRIDGE, *map(str, args)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise BridgeError("bridge timeout")
    if p.returncode != 0:
        raise BridgeError((p.stderr or p.stdout).strip()[-600:] or "exit %d" % p.returncode)
    return p.stdout


def parse_kv(out):
    res = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            res[k.strip()] = v.strip()
    return res


def detect():
    DET.clear()
    DET.update(parse_kv(bridge("detect", timeout=180)))


def risk_ok():
    return parse_kv(bridge("dbinfo")).get("risk") == "1"


# ---------------------------------------------------------------- monitor
_prev = {"stat": None}
_stat_lock = threading.Lock()
_thermal = []


def find_thermal():
    pat = re.compile(r"(cpu|soc_max|mtktscpu|cpuss|tsens_tz_sensor)", re.I)
    for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*"), key=nat_key):
        if pat.search(rd(z + "/type", "")):
            _thermal.append(z + "/temp")


def cores():
    res = []
    for d in sorted(glob.glob(CPU + "/cpu[0-9]*"), key=nat_key):
        n = int(re.search(r"cpu(\d+)$", d).group(1))
        res.append({"cpu": n, "online": rd(d + "/online") != "0"})
    return res


def clusters():
    groups = []
    for p in sorted(glob.glob(CPU + "/cpufreq/policy[0-9]*"), key=nat_key):
        cpus = ints(rd(p + "/related_cpus") or rd(p + "/affected_cpus"))
        if cpus:
            groups.append(cpus)
    names = {}
    for i, name in enumerate(("little", "big", "prime")):
        for c in ints(DET.get("cluster%d" % i)):
            names[c] = name
    if len(groups) <= 1:
        return [{"name": "", "cpus": [c["cpu"] for c in cores()]}]
    return [{"name": names.get(g[0], "policy%d" % g[0]), "cpus": g} for g in groups]


def read_stat():
    res = {}
    for line in (rd("/proc/stat") or "").splitlines():
        if line.startswith("cpu"):
            parts = line.split()
            nums = [int(x) for x in parts[1:9]]
            res[parts[0]] = (sum(nums), nums[3] + nums[4])
    return res


def gpu_live():
    nid = DET.get("gpu_node_id", "")
    freq = None
    if nid == "0" and DET.get("gpu_devfreq_path"):
        freq = first_int(rd(DET["gpu_devfreq_path"] + "/cur_freq"))
    elif nid in ("1", "2"):
        v = ints(rd("/sys/kernel/ged/hal/current_freqency"))
        freq = v[-1] if v else None
    elif nid == "7":
        freq = first_int(rd("/sys/kernel/gpu/gpu_clock"))
    if freq is None:
        freq = first_int(rd("/sys/class/kgsl/kgsl-3d0/gpuclk"))
    load = None
    for f in ("/sys/kernel/ged/hal/gpu_utilization", "/sys/class/kgsl/kgsl-3d0/gpu_busy_percentage",
              "/sys/kernel/gpu/gpu_busy"):
        load = first_int(rd(f))
        if load is not None:
            break
    return {"mhz": to_mhz(freq), "load": load}


def stats():
    with _stat_lock:
        now = read_stat()
        prev = _prev["stat"] or {}
        _prev["stat"] = now

    def usage(key):
        if key not in now or key not in prev:
            return None
        dt, di = now[key][0] - prev[key][0], now[key][1] - prev[key][1]
        return round(100 * (dt - di) / dt) if dt > 0 else None

    cs = []
    for c in cores():
        n = c["cpu"]
        cs.append({"cpu": n, "online": c["online"],
                   "mhz": to_mhz(first_int(rd("%s/cpu%d/cpufreq/scaling_cur_freq" % (CPU, n)))) if c["online"] else None,
                   "usage": usage("cpu%d" % n) if c["online"] else None})
    temps = []
    for f in _thermal:
        v = first_int(rd(f))
        if v is not None:
            c = v / 1000 if abs(v) >= 1000 else v
            if 0 < c < 150:
                temps.append(c)
    mem = {}
    for line in (rd("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            mem[k] = first_int(v)
    bat = "/sys/class/power_supply/battery"
    temp = first_int(rd(bat + "/temp"))
    up = rd("/proc/uptime")
    return {
        "uptime": int(float(up.split()[0])) if up else None,
        "cpu": {"usage": usage("cpu"), "cores": cs, "temp": round(max(temps), 1) if temps else None},
        "mem": mem,
        "gpu": gpu_live(),
        "battery": {"capacity": first_int(rd(bat + "/capacity")), "status": rd(bat + "/status"),
                    "temp": temp / 10 if temp is not None else None},
    }


def info():
    return {
        "webui": VERSION,
        "device": {k: DET.get(k, "") for k in ("model", "manufacturer", "android", "kernel", "chipset", "soc",
                                               "gpu", "arch", "okm_version")},
        "clusters": clusters(),
        "risk": risk_ok(),
    }


# ---------------------------------------------------------------- OKM menu session
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\x1b[=>78]")
ART = re.compile(r"^[\s_/\\]+")
# Fungsi OKM yang berupa loop menu (selain *_menu).
MENU_LOOPS = {"cpu_core_ctrl", "mtk_ppm_policy", "mtk_gpu_power_limit", "qcom_cpubus"}


def clean_log(text):
    text = ANSI.sub("", text).replace("\r", "\n")
    lines = [l.rstrip() for l in text.split("\n")]
    out = []
    for l in lines:
        if l or (out and out[-1]):
            out.append(l)
    return "\n".join(out).strip("\n")


def split_header(log):
    """Beberapa menu OKM (mis. devfreq_menu) menggambar header sendiri dengan echo.
    Ambil judul & info-nya dari log supaya tampil seperti header biasa."""
    if "Origami Kernel Manager" not in log or "//////////////" not in log:
        return None, None, log
    title, info_lines, rest, state = None, [], [], 0
    for line in log.split("\n"):
        s = line.strip()
        if state == 0 and s.startswith("Origami Kernel Manager"):
            state = 1
            continue
        if state == 1:
            if s and set(s) <= {"─"}:
                state = 2
                continue
            m = ART.sub("", line).strip()
            if m.startswith("[") and m != "//////////////":
                info_lines.append(m)
            continue
        if state == 2 and s.startswith("[") and title is None:
            title = re.sub(r"^\[[^\]]*\]\s*", "", s)
            state = 3
            continue
        rest.append(line)
    return title, info_lines, "\n".join(rest).strip("\n")


class MenuSession:
    def __init__(self):
        self.lock = threading.RLock()
        self.proc = None
        self.q = None
        self.out = None  # list[str], chunk stdout sejak prompt terakhir
        self.out_lock = threading.Lock()
        self.prompt = None
        self.prev = None  # prompt sebelumnya + jawaban
        self.sites = {}  # site -> recipe (jawaban dari menu utama ke prompt ini)
        self.seq = 0
        self.state = "idle"  # idle | busy | prompt | exited
        self.pending = None  # (prompt, jawaban) yang sedang diproses saat busy
        self.last_menu = None
        self.exit_log = ""

    # -- process
    def _kill(self):
        """Matikan sesi lama sekaligus (shell OKM + semua subshell-nya) sebelum pipanya ditutup,
        supaya OKM tidak sempat menerima jawaban kosong."""
        if self.proc:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            try:
                self.aw.close()
            except (OSError, AttributeError):
                pass
        self.proc = None

    def _start(self):
        self._kill()
        pr, pw = os.pipe()
        ar, aw = os.pipe()
        env = dict(os.environ, OKM_WEBUI_PFD=str(pw), OKM_WEBUI_AFD=str(ar))
        self.proc = subprocess.Popen([BASH, BRIDGE, "menu"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, pass_fds=(pw, ar), env=env, start_new_session=True)
        os.close(pw)
        os.close(ar)
        self.aw = os.fdopen(aw, "w", buffering=1)
        q, out = queue.Queue(), []
        self.q, self.out = q, out
        self.prompt, self.prev, self.state, self.pending = None, None, "busy", None
        threading.Thread(target=self._read_prompts, args=(pr, q), daemon=True).start()
        threading.Thread(target=self._read_stdout, args=(self.proc.stdout, out), daemon=True).start()

    @staticmethod
    def _read_prompts(fd, q):
        block = None
        with os.fdopen(fd, "r", errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                if line == "@@PROMPT":
                    block = {"info": [], "opt": [], "field": []}
                elif line == "@@END" and block is not None:
                    q.put(block)
                    block = None
                elif block is not None and "=" in line:
                    k, v = line.split("=", 1)
                    if k in ("info", "opt", "field"):
                        block[k].append(v)
                    else:
                        block[k] = v
        q.put(None)

    def _read_stdout(self, pipe, out):
        while True:
            chunk = pipe.read1(4096)
            if not chunk:
                break
            with self.out_lock:
                out.append(chunk.decode(errors="replace"))

    def _take_log(self):
        time.sleep(0.05)
        with self.out_lock:
            text = "".join(self.out)
            self.out.clear()
        return clean_log(text)

    def _peek_log(self):
        with self.out_lock:
            return clean_log("".join(self.out))

    # -- prompts
    def _accept(self, blk, answered):
        """blk: blok prompt baru; answered: (prompt, jawaban) sebelumnya atau None."""
        log = self._take_log()
        stack = tuple(blk.get("stack", "").split())
        site = (stack, blk.get("type"), blk.get("style", ""), blk.get("prompt", ""))
        recipe = []
        if answered:
            q, ans = answered
            qs = tuple(q["stack"])
            if site == q["site"]:
                recipe = q["recipe"]  # loop menu kembali ke prompt yang sama
            elif len(stack) >= len(qs) and stack[:len(qs)] == qs:
                recipe = q["recipe"] + [ans]  # masuk lebih dalam / langkah berikutnya
            else:
                recipe = self.sites.get(site, [])  # kembali ke menu induk
        self.sites[site] = recipe

        title, info_lines, log = split_header(log)
        raw_title = blk.get("title", "")
        menu = bool(stack) and (stack[-1].endswith("_menu") or stack[-1] in MENU_LOOPS)
        last = self.last_menu
        if title is None and not menu and last and last["raw_title"] == raw_title and \
                stack[:len(last["stack"])] == tuple(last["stack"]):
            # header tidak digambar ulang -> layar OKM masih menampilkan header menu induk
            title, info_lines = last["title"], last["info"]
        self.seq += 1
        p = {
            "id": self.seq,
            "type": blk.get("type", "select"),
            "style": blk.get("style", ""),
            "prompt": blk.get("prompt", ""),
            "title": title or blk.get("title", ""),
            "info": info_lines if info_lines is not None else blk["info"],
            "stack": list(stack),
            "menu": menu,
            "raw_title": raw_title,
            "recipe": recipe,
            "site": site,
            "log": log,
        }
        if p["type"] == "select":
            p["options"] = blk["opt"]
        elif p["type"] == "value":
            for k in ("max", "min", "step"):
                p[k] = first_int(blk.get(k))
            p["current"] = blk.get("current", "")
            p["desc"] = blk.get("desc", "")
            p["path"] = blk.get("path", "")
        elif p["type"] == "fields":
            fs = []
            for f in blk["field"]:
                parts = f.split("|")
                if len(parts) == 4:
                    fs.append({"label": parts[0], "value": first_int(parts[1]), "min": int(parts[2]), "max": int(parts[3])})
            p["fields"] = fs
        if menu:
            self.last_menu = p
        self.prompt, self.state = p, "prompt"
        return p

    def _wait(self, answered, timeout):
        try:
            blk = self.q.get(timeout=timeout)
        except queue.Empty:
            self.state = "busy"
            self.pending = answered
            return
        if blk is None:
            self.state = "exited"
            self.prompt = None
            self.exit_log = self._take_log()
            return
        self._accept(blk, answered)

    def _send(self, text):
        self.aw.write(text + "\n")
        self.aw.flush()

    def _replay(self, recipe):
        """Mulai sesi baru lalu jalankan ulang jawaban navigasi sampai prompt tujuan."""
        self._start()
        self.pending = None
        self._wait(None, 120)
        for ans in recipe:
            p = self.prompt
            if self.state != "prompt" or p["type"] != "select" or ans not in p["options"]:
                break
            self._send(ans)
            self._wait((p, ans), 60)
        if self.prompt:
            self.prompt["log"] = ""

    # -- public
    def view(self, wait=0.0):
        with self.lock:
            if self.proc is None:
                self._replay([])
            elif self.state == "busy":
                self._wait(self.pending, wait)
            return self._payload()

    def _payload(self):
        res = {"ok": True, "state": self.state}
        if self.state == "prompt":
            p = {k: v for k, v in self.prompt.items() if k not in ("site", "raw_title")}
            res["prompt"] = p
        elif self.state == "busy":
            res["log"] = self._peek_log()
        elif self.state == "exited":
            res["log"] = self.exit_log
        return res

    def answer(self, pid, value):
        with self.lock:
            if self.state != "prompt" or not self.prompt or self.prompt["id"] != pid:
                raise Conflict()
            p = self.prompt
            text = self._validate(p, value)
            self._send(text)
            self.state = "busy"
            self.pending = (p, text)
            self._wait((p, text), 2.5)
            return self._payload()

    @staticmethod
    def _validate(p, value):
        value = "" if value is None else str(value)
        if "\n" in value or "\r" in value:
            raise BadRequest("jawaban tidak valid")
        if value == "":
            return ""
        if p["type"] == "select":
            if value not in p["options"] or not value.strip():
                raise BadRequest("pilihan tidak ada di menu ini")
            return value
        if p["type"] == "value":
            n = first_int(value)
            if n is None or not re.fullmatch(r"-?\d+", value.strip()):
                raise BadRequest("harus angka bulat")
            if not (p["min"] <= n <= p["max"]) and value.strip() != p["current"]:
                raise BadRequest("nilai harus %d sampai %d" % (p["min"], p["max"]))
            return str(n)
        if p["type"] == "fields":
            vals = value.split()
            if len(vals) != len(p["fields"]):
                raise BadRequest("jumlah nilai tidak cocok")
            for v, f in zip(vals, p["fields"]):
                if not re.fullmatch(r"-?\d+", v) or not f["min"] <= int(v) <= f["max"]:
                    raise BadRequest("%s harus %d sampai %d" % (f["label"], f["min"], f["max"]))
            return " ".join(vals)
        raise BadRequest("tipe prompt tidak dikenal")

    def back(self, pid):
        with self.lock:
            if self.state != "prompt" or not self.prompt or self.prompt["id"] != pid:
                raise Conflict()
            p = self.prompt
            if p["type"] == "select" and p["menu"]:
                for o in p["options"]:
                    if o.strip().lower().startswith("back to"):
                        return self.answer(pid, o)
            if not p["recipe"]:
                return self._payload()
            self._replay(p["recipe"][:-1])
            return self._payload()

    def home(self):
        with self.lock:
            self._replay([])
            return self._payload()


class Conflict(Exception):
    pass


SESSION = MenuSession()


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "OKM-WebUI/" + VERSION
    token = ""

    def log_message(self, fmt, *args):
        if VERBOSE:
            super().log_message(fmt, *args)

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        return hmac.compare_digest(self.headers.get("X-OKM-Token", "").encode(), self.token.encode())

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 65536:
            raise BadRequest("body terlalu besar")
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            raise BadRequest("JSON tidak valid")

    def _route(self, method):
        path = urlparse(self.path).path
        if method == "GET" and path in ("/", "/index.html"):
            with open(INDEX, "rb") as f:
                html = f.read()
            return self._send(200, html, "text/html; charset=utf-8", {
                "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                           "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'"})
        if not path.startswith("/api/"):
            return self._send(404, {"ok": False, "error": "not found"})
        if not self._authed():
            return self._send(401, {"ok": False, "error": "token salah atau tidak ada"})

        if method == "GET":
            if path == "/api/info":
                return self._send(200, {"ok": True, "info": info()})
            if path == "/api/stats":
                return self._send(200, {"ok": True, "stats": stats()})
            if path == "/api/menu":
                if not risk_ok():
                    return self._send(403, {"ok": False, "error": "setujui disclaimer OKM dulu", "need_agree": True})
                return self._send(200, SESSION.view(wait=1.0))
            return self._send(404, {"ok": False, "error": "not found"})

        body = self._body()
        if path == "/api/agree":
            if body.get("text", "").strip() != "I AGREE":
                raise BadRequest("ketik I AGREE")
            bridge("agree")
            return self._send(200, {"ok": True})
        if path == "/api/menu":
            if not risk_ok():
                return self._send(403, {"ok": False, "error": "setujui disclaimer OKM dulu", "need_agree": True})
            act = body.get("action")
            try:
                if act == "answer":
                    return self._send(200, SESSION.answer(body.get("id"), body.get("value")))
                if act == "back":
                    return self._send(200, SESSION.back(body.get("id")))
                if act == "home":
                    return self._send(200, SESSION.home())
            except Conflict:
                payload = SESSION.view()
                payload.update(ok=False, error="Menu sudah berubah, tampilan diperbarui.")
                return self._send(409, payload)
            raise BadRequest("aksi tidak dikenal")
        return self._send(404, {"ok": False, "error": "not found"})

    def _safe(self, method):
        try:
            self._route(method)
        except BadRequest as e:
            self._send(400, {"ok": False, "error": str(e)})
        except BridgeError as e:
            self._send(500, {"ok": False, "error": str(e)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # satu request gagal tidak boleh mematikan server
            self._send(500, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})

    def do_GET(self):
        self._safe("GET")

    def do_POST(self):
        self._safe("POST")


def load_token(path):
    if path and os.path.exists(path):
        t = rd(path, "")
        if len(t) >= 16:
            return t
    t = secrets.token_urlsafe(18)
    if path:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(t)
    return t


def main():
    global VERBOSE
    ap = argparse.ArgumentParser(description="OKM WebUI server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8686)
    ap.add_argument("--token-file", default="")
    ap.add_argument("--url-file", default="", help="tulis URL lengkap ke file ini setelah siap")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    VERBOSE = a.verbose

    if os.geteuid() != 0:
        sys.exit("Server harus jalan sebagai root (pakai launcher okm-web).")

    print("[*] Mendeteksi hardware lewat Origami Kernel Manager...", flush=True)
    try:
        detect()
    except BridgeError as e:
        sys.exit("[-] Deteksi gagal: %s" % e)
    find_thermal()
    stats()

    Handler.token = load_token(a.token_file)
    httpd = ThreadingHTTPServer((a.host, a.port), Handler)
    httpd.daemon_threads = True
    shown = "127.0.0.1" if a.host in ("0.0.0.0", "::") else a.host
    url = "http://%s:%d/#t=%s" % (shown, a.port, Handler.token)
    if a.url_file:
        with open(a.url_file, "w") as f:
            f.write(url)
    print("[+] OKM WebUI %s siap — OKM %s, SoC %s" % (VERSION, DET.get("okm_version"), DET.get("soc")))
    print("[+] Buka: %s" % url, flush=True)
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print("[!] Server terbuka ke jaringan (%s). Siapa pun yang punya token bisa mengubah kernel." % a.host)
    print("[*] Ctrl+C untuk berhenti.", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] Berhenti.")
    finally:
        SESSION._kill()
        httpd.server_close()


if __name__ == "__main__":
    main()
