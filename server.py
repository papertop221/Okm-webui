#!/data/data/com.termux/files/usr/bin/python3
"""OKM WebUI — server web sederhana untuk Origami Kernel Manager (Termux + root).

Hanya pakai standard library Python. Semua penulisan ke kernel lewat bridge.sh,
yang memanggil fungsi & database milik OKM sendiri.
"""

import argparse
import glob
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
BASH = shutil.which("bash") or os.path.join(os.environ.get("PREFIX", "/usr"), "bin", "bash")
BRIDGE = os.path.join(HERE, "bridge.sh")
INDEX = os.path.join(HERE, "index.html")

CPU = "/sys/devices/system/cpu"
CPUFREQ = CPU + "/cpufreq"
GED = "/sys/module/ged/parameters"

WRITE_LOCK = threading.Lock()
DET = {}  # hasil deteksi OKM (init_run.sh)
DBINFO = {}  # status database OKM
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


def words(text):
    return (text or "").replace("[", " ").replace("]", " ").split()


def nat_key(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def to_mhz(v):
    """Frekuensi mentah (Hz/KHz/MHz) -> MHz, pakai heuristik besaran angka."""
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
        p = subprocess.run(
            [BASH, BRIDGE, *map(str, args)],
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise BridgeError("bridge timeout")
    if VERBOSE:
        print("[bridge]", args, "->", p.returncode, p.stderr.strip()[:200], file=sys.stderr)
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
    DBINFO.update({k: DET[k] for k in ("db_path", "risk", "execstoredcmd", "execstoredcmd_risky", "boot_flag", "selinux") if k in DET})


def refresh_dbinfo():
    DBINFO.update(parse_kv(bridge("dbinfo")))


def risk_ok():
    return DBINFO.get("risk") == "1"


# ---------------------------------------------------------------- CPU
def policies():
    multi = DET.get("is_big_little") == "1"
    cmap = {}
    for i, name in enumerate(("little", "big", "prime")):
        for c in ints(DET.get("cluster%d" % i)):
            cmap[c] = (name, i)
    paths = sorted(glob.glob(CPUFREQ + "/policy[0-9]*"), key=nat_key)
    out = []
    for p in paths:
        pid = int(re.search(r"(\d+)$", p).group(1))
        cpus = ints(rd(p + "/related_cpus") or rd(p + "/affected_cpus")) or [pid]
        name, idx = cmap.get(cpus[0], (None, None))
        freqs = sorted(set(ints(rd(p + "/scaling_available_frequencies"))))
        if not freqs:
            tis = rd(p + "/stats/time_in_state") or ""
            freqs = sorted({int(l.split()[0]) for l in tis.splitlines() if l.split() and l.split()[0].isdigit()})
        out.append({
            "id": pid, "path": p, "cpus": cpus, "name": name, "idx": idx,
            "single": len(paths) == 1, "multi": multi,
            "governor": rd(p + "/scaling_governor"),
            "governors": words(rd(p + "/scaling_available_governors")),
            "min": first_int(rd(p + "/scaling_min_freq")),
            "max": first_int(rd(p + "/scaling_max_freq")),
            "hw_min": first_int(rd(p + "/cpuinfo_min_freq")),
            "hw_max": first_int(rd(p + "/cpuinfo_max_freq")),
            "freqs": freqs,
        })
    return out


def cpu_key(pol, what):
    if pol["single"]:
        return "cpu.%s" % what
    if pol["multi"] and pol["name"]:
        return "cpu.%s.%s" % (pol["name"], what)
    return "cpu.policy%d.%s" % (pol["id"], what)


def cpu_freq_target(pol, which, freq):
    """Ikuti logika OKM cpu_set_freq: node MTK / PPM / cpufreq biasa."""
    if DET.get("soc") == "Mediatek":
        if pol["multi"] and pol["name"] and os.path.isdir(CPUFREQ + "/mtk"):
            return str(freq), "%s/mtk/%scluster_%s_freq" % (CPUFREQ, pol["name"][0], which)
        if os.path.isdir("/proc/ppm"):
            idx = 0 if pol["single"] else pol["idx"]
            if idx is not None:
                return "%d %d" % (idx, freq), "/proc/ppm/policy/hard_userlimit_%s_cpu_freq" % which
    return str(freq), "%s/scaling_%s_freq" % (pol["path"], which)


def cores():
    res = []
    for d in sorted(glob.glob(CPU + "/cpu[0-9]*"), key=nat_key):
        n = int(re.search(r"cpu(\d+)$", d).group(1))
        on = rd(d + "/online")
        res.append({"cpu": n, "online": on != "0", "toggle": n != 0 and os.path.exists(d + "/online")})
    return res


def mtk_cpu_extras():
    """Status PPM MediaTek: batas frekuensi CPU via PPM butuh PPM + HARD_USER_LIMIT aktif."""
    if DET.get("soc") != "Mediatek" or not os.path.exists("/proc/ppm/enabled") or os.path.isdir(CPUFREQ + "/mtk"):
        return {}
    status = rd("/proc/ppm/policy_status") or ""
    hard = next((l for l in status.splitlines() if "HARD_USER_LIMIT" in l), "")
    return {"ppm": "enabled" in (rd("/proc/ppm/enabled") or "").split(), "ppm_hard_limit": "enabled" in hard}


# ---------------------------------------------------------------- GPU
def gpu_state():
    nid = DET.get("gpu_node_id", "")
    g = {"name": DET.get("gpu") or "Unknown", "node": nid, "backend": None}
    if nid == "0" and DET.get("gpu_devfreq_path"):
        p = DET["gpu_devfreq_path"]
        fr = sorted(set(ints(rd(p + "/available_frequencies"))))
        g.update(backend="devfreq", governor=rd(p + "/governor"),
                 governors=words(rd(p + "/available_governors")),
                 opps=[{"v": f, "mhz": to_mhz(f)} for f in fr],
                 min=first_int(rd(p + "/min_freq")), max=first_int(rd(p + "/max_freq")))
    elif nid in ("1", "2"):
        table = rd("/proc/gpufreq/gpufreq_opp_dump" if nid == "1" else "/proc/gpufreqv2/gpu_working_opp_table") or ""
        opps = {}
        for i, f in re.findall(r"\[\s*(\d+)\s*\]\s*freq\s*[:=]?\s*(\d+)", table):
            opps.setdefault(int(f), int(i))
        opp_list = sorted(({"v": i, "f": f, "mhz": to_mhz(f)} for f, i in opps.items()), key=lambda o: o["f"])
        upper = first_int(rd(GED + "/gpu_cust_upbound_freq"))
        lower = first_int(rd(GED + "/gpu_cust_boost_freq"))
        g.update(backend="mtk_gpufreq" if nid == "1" else "mtk_gpufreqv2", opps=opp_list,
                 max=opps.get(upper), min=opps.get(lower), max_raw=upper, min_raw=lower)
        if nid == "2":
            fix = rd("/proc/gpufreqv2/fix_target_opp_index") or ""
            g["lock"] = {"raw": fix, "active": "fix" in fix.split()}
        else:
            fix = (rd("/proc/gpufreq/gpufreq_opp_freq") or "").splitlines()
            g["lock"] = {"raw": fix[0] if fix else "", "active": bool(fix and "enabled" in fix[0])}
    elif nid == "7":
        b = "/sys/kernel/gpu"
        fr = sorted(set(ints(rd(b + "/gpu_freq_table"))))
        g.update(backend="sysgpu", governor=rd(b + "/gpu_governor"),
                 governors=words(rd(b + "/gpu_available_governor")),
                 opps=[{"v": f, "mhz": to_mhz(f)} for f in fr],
                 min=first_int(rd(b + "/gpu_min_clock")), max=first_int(rd(b + "/gpu_max_clock")))
    return g


# ---------------------------------------------------------------- tunables (data-driven)
def T(sec, tid, label, path, kind, func, desc="", lo=None, hi=None, opts=None, opts_file=None,
      store=True, risky=False, warn=None):
    return dict(sec=sec, id=tid, label=label, path=path, kind=kind, func=func, desc=desc, lo=lo, hi=hi,
                opts=opts, opts_file=opts_file, store=store, risky=risky, warn=warn)


ONOFF = [("Enable", "1", "On"), ("Disable", "0", "Off")]
SV = "/proc/sys/vm/"
NET = "/proc/sys/net/ipv4/"

TUNABLES = [
    # CPU — MediaTek
    T("cpu", "cpu.mtk.sched_boost", "MediaTek sched boost", CPU + "/sched/sched_boost", "select", "mtk_sched_boost",
      opts=[("Disabled", "0", "Disabled"), ("Foreground", "1", "Foreground"), ("Boost-all", "2", "Boost all")]),
    T("cpu", "cpu.mtk.cci_mode", "MediaTek CCI mode", "/proc/cpufreq/cpufreq_cci_mode", "select", "mtk_cpufreq_cci_mode",
      opts=[("Normal", "0", "Normal"), ("Performance", "1", "Performance")]),
    T("cpu", "cpu.mtk.power_mode", "MediaTek CPU power mode", "/proc/cpufreq/cpufreq_power_mode", "select",
      "mtk_cpufreq_power_mode", opts=[("Normal", "0", "Normal"), ("Low-power", "1", "Low power"),
                                      ("Make", "2", "Make"), ("Performance", "3", "Performance")]),
    # GPU — MediaTek GED
    T("gpu", "gpu.ged.dvfs", "GPU DVFS", GED + "/gpu_dvfs_enable", "toggle", "mtk_ged_dvfs", "Matikan = frekuensi GPU tidak diskalakan otomatis."),
    T("gpu", "gpu.ged.boost", "GED boost", GED + "/ged_boost_enable", "toggle", "mtk_ged_boost"),
    T("gpu", "gpu.ged.extra_boost", "GED extra boost", GED + "/boost_extra", "toggle", "mtk_ged_extra_boost"),
    T("gpu", "gpu.ged.gpu_boost", "GED GPU boost", GED + "/boost_gpu_enable", "toggle", "mtk_ged_gpu_boost"),
    T("gpu", "gpu.ged.game_mode", "GED game mode", GED + "/gx_game_mode", "toggle", "mtk_ged_game_mode"),
    # Memory
    T("memory", "vm.swappiness", "Swappiness", SV + "swappiness", "number", "memory_swappiness",
      "Seberapa agresif data RAM dipindah ke swap/zram.", 0, 200),
    T("memory", "vm.vfs_cache_pressure", "VFS cache pressure", SV + "vfs_cache_pressure", "number",
      "memory_vfs_cache_pressure", "Seberapa cepat cache metadata filesystem dibuang.", 8, 1024),
    T("memory", "vm.dirty_ratio", "Dirty ratio (%)", SV + "dirty_ratio", "number", "memory_dirty_ratio",
      "Batas maksimum RAM berisi data 'kotor' sebelum proses dipaksa menulis.", 0, 100),
    T("memory", "vm.dirty_background_ratio", "Dirty background ratio (%)", SV + "dirty_background_ratio", "number",
      "memory_dirty_background_ratio", "Ambang mulai flush data kotor di latar belakang.", 0, 100),
    T("memory", "vm.dirty_writeback_centisecs", "Dirty writeback (cs)", SV + "dirty_writeback_centisecs", "number",
      "memory_dirty_writeback_centisecs", "Interval pengecekan flush, dalam centi-detik.", 10, 10000),
    T("memory", "vm.dirty_expire_centisecs", "Dirty expire (cs)", SV + "dirty_expire_centisecs", "number",
      "memory_dirty_expire_centisecs", "Umur maksimum data kotor sebelum ditulis.", 10, 10000),
    T("memory", "vm.min_free_kbytes", "Min free kbytes", SV + "min_free_kbytes", "number", "memory_min_free_kbytes",
      "RAM bebas minimum yang selalu dicadangkan kernel.", 128, 22520),
    T("memory", "vm.extra_free_kbytes", "Extra free kbytes", SV + "extra_free_kbytes", "number",
      "memory_extra_free_kbytes", "Cadangan RAM ekstra untuk tugas kritis.", 128, 100520),
    T("memory", "vm.overcommit_ratio", "Overcommit ratio (%)", SV + "overcommit_ratio", "number",
      "memory_overcommit_ratio", "", 0, 100),
    T("memory", "vm.oom_kill_allocating_task", "OOM: bunuh task peminta", SV + "oom_kill_allocating_task", "toggle",
      "oom_kill_alloc", opts=[("Yes", "1", "On"), ("No", "0", "Off")]),
    T("memory", "simple_lmk.minfree", "Simple LMK minfree", "/sys/module/simple_lmk/parameters/slmk_minfree",
      "number", "slmk_minfree", "", 8, 512),
    T("memory", "simple_lmk.timeout", "Simple LMK timeout", "/sys/module/simple_lmk/parameters/slmk_timeout",
      "number", "slmk_timeout", "", 50, 1000),
    # Network
    T("net", "net.ipv4.tcp_congestion_control", "TCP congestion", NET + "tcp_congestion_control", "select",
      "tcp_congestion_change", opts_file=NET + "tcp_available_congestion_control"),
    T("net", "net.ipv4.tcp_ecn", "TCP ECN", NET + "tcp_ecn", "select", "tcp_ecn",
      opts=[("0", "0", "0 (off)"), ("1", "1", "1 (on)"), ("2", "2", "2 (bila diminta)")]),
    T("net", "net.ipv4.tcp_fastopen", "TCP Fast Open", NET + "tcp_fastopen", "select", "tcp_fastopen",
      opts=[("0", "0", "0 (off)"), ("1", "1", "1 (client)"), ("2", "2", "2 (server)"), ("3", "3", "3 (keduanya)")]),
    T("net", "net.ipv4.tcp_timestamps", "TCP timestamps", NET + "tcp_timestamps", "select", "tcp_timestamps",
      opts=[("0", "0", "0 (off)"), ("1", "1", "1 (on)"), ("2", "2", "2 (tanpa offset)")]),
    T("net", "net.ipv4.tcp_sack", "TCP SACK", NET + "tcp_sack", "toggle", "tcp_sack"),
    T("net", "net.ipv4.tcp_syncookies", "SYN cookies", NET + "tcp_syncookies", "toggle", "tcp_syncookies"),
    T("net", "net.ipv4.tcp_tw_reuse", "TIME-WAIT reuse", NET + "tcp_tw_reuse", "select", "tcp_reuse_socket",
      opts=[("Disable", "0", "Off"), ("Enable", "1", "On"), ("enable-for-loopback-traffic-only", "2", "Loopback saja")]),
    T("net", "net.ipv4.tcp_keepalive_time", "TCP keepalive (detik)", NET + "tcp_keepalive_time", "number",
      "tcp_keepalive_time", "", 128, 32400),
    T("net", "net.ipv4.tcp_max_syn_backlog", "Max SYN backlog", NET + "tcp_max_syn_backlog", "number",
      "tcp_max_syn_backlog", "", 128, 32400),
    T("net", "net.core.bpf_jit_harden", "BPF JIT harden", "/proc/sys/net/core/bpf_jit_harden", "select",
      "bpf_jit_harden", opts=[("Disable", "0", "Off"), ("enable-for-unprivileged-users", "1", "Unprivileged"),
                              ("enable-for-all-users", "2", "Semua user")]),
    # Misc
    T("misc", "selinux.mode", "SELinux", "/sys/fs/selinux/enforce", "select", "selinux_switch",
      opts=[("enforcing", "1", "Enforcing"), ("permissive", "0", "Permissive")],
      warn="Permissive menurunkan keamanan, dan di kernel yang tidak mendukung bisa bikin sistem crash."),
    T("misc", "thermal.governor", "Thermal governor (semua zona)", "/sys/class/thermal/thermal_zone0/policy", "select",
      "thermal_gov_set", opts_file="/sys/class/thermal/thermal_zone0/available_policies"),
    T("misc", "dt2w.switch", "Double tap to wake", "@dt2w_path", "toggle", "dt2w_switch"),
]
TUN_BY_ID = {t["id"]: t for t in TUNABLES}


def tpath(t):
    p = t["path"]
    return DET.get(p[1:]) if p.startswith("@") else p


def norm(raw):
    w = (raw or "").split()
    if not w:
        return ""
    tok = w[0]
    return {"Y": "1", "y": "1", "N": "0", "n": "0"}.get(tok, tok)


def topts(t):
    if t["opts_file"]:
        return [(w, w, w) for w in words(rd(t["opts_file"]))]
    return t["opts"] or (ONOFF if t["kind"] == "toggle" else [])


def tunable_state(t):
    p = tpath(t)
    if not p or not os.path.exists(p):
        return None
    raw = rd(p, "")
    s = {k: t[k] for k in ("sec", "id", "label", "kind", "desc", "warn")}
    s["raw"] = raw[:200]
    if t["kind"] == "number":
        v = first_int(raw)
        s.update(value=v, lo=t["lo"], hi=max(t["hi"], v or 0))
    else:
        opts = topts(t)
        n = norm(raw)
        cur = next((a for a, m, _ in opts if m == n), None)
        if cur is None and t["opts_file"]:
            cur = next((w for w in words(raw) if w in [o[0] for o in opts]), None)
        s.update(value=cur, opts=[{"v": a, "label": lbl} for a, _, lbl in opts])
    return s


def io_state():
    res = []
    allow = re.compile(r"^(mmcblk[01]|sd[a-z]|dm-0)$")
    for b in sorted(os.listdir("/sys/block"), key=nat_key) if os.path.isdir("/sys/block") else []:
        f = "/sys/block/%s/queue/scheduler" % b
        if allow.match(b) and os.path.exists(f):
            raw = rd(f, "")
            cur = re.search(r"\[([^\]]+)\]", raw)
            res.append({"block": b, "value": cur.group(1) if cur else raw, "opts": words(raw)})
    return res


def build_state():
    refresh_dbinfo()
    tun = [s for s in (tunable_state(t) for t in TUNABLES) if s]
    pols = policies()
    for p in pols:
        p.pop("path", None)
    return {
        "webui": VERSION,
        "device": {
            "model": DET.get("model", ""), "manufacturer": DET.get("manufacturer", ""),
            "android": DET.get("android", ""), "kernel": DET.get("kernel", ""), "chipset": DET.get("chipset", ""),
            "soc": DET.get("soc", ""), "gpu": DET.get("gpu", ""), "arch": DET.get("arch", ""),
            "selinux": DBINFO.get("selinux", ""), "okm": DET.get("okm_version", ""),
        },
        "okm": {
            "db_path": DBINFO.get("db_path"), "risk": risk_ok(),
            "execstoredcmd": DBINFO.get("execstoredcmd") == "1",
            "risky": DBINFO.get("execstoredcmd_risky") == "1",
            "boot_pending": risk_ok() and DBINFO.get("execstoredcmd") == "1" and DBINFO.get("boot_flag") != "1",
        },
        "cpu": {"policies": pols, "cores": cores(), "mtk": mtk_cpu_extras()},
        "gpu": gpu_state(),
        "tunables": tun,
        "io": io_state(),
    }


# ---------------------------------------------------------------- live stats
_prev = {"stat": None}
_stat_lock = threading.Lock()
_thermal = []


def find_thermal():
    pat = re.compile(r"(cpu|soc_max|mtktscpu|cpuss|tsens_tz_sensor)", re.I)
    for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*"), key=nat_key):
        if pat.search(rd(z + "/type", "")):
            _thermal.append(z + "/temp")


def cpu_temp():
    vals = []
    for f in _thermal:
        v = first_int(rd(f))
        if v is None:
            continue
        c = v / 1000 if abs(v) >= 1000 else v
        if 0 < c < 150:
            vals.append(c)
    return round(max(vals), 1) if vals else None


def read_stat():
    res = {}
    for line in (rd("/proc/stat") or "").splitlines():
        if line.startswith("cpu"):
            parts = line.split()
            nums = [int(x) for x in parts[1:9]]
            idle = nums[3] + nums[4]
            res[parts[0]] = (sum(nums), idle)
    return res


def gpu_live():
    nid = DET.get("gpu_node_id", "")
    freq = load = None
    if nid == "0" and DET.get("gpu_devfreq_path"):
        freq = first_int(rd(DET["gpu_devfreq_path"] + "/cur_freq"))
    elif nid in ("1", "2"):
        v = ints(rd("/sys/kernel/ged/hal/current_freqency"))
        freq = v[-1] if v else None
    elif nid == "7":
        freq = first_int(rd("/sys/kernel/gpu/gpu_clock"))
    if freq is None:
        freq = first_int(rd("/sys/class/kgsl/kgsl-3d0/gpuclk"))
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
        "cpu": {"usage": usage("cpu"), "cores": cs, "temp": cpu_temp()},
        "mem": mem,
        "gpu": gpu_live(),
        "battery": {"capacity": first_int(rd(bat + "/capacity")), "status": rd(bat + "/status"),
                    "temp": temp / 10 if temp is not None else None},
    }


# ---------------------------------------------------------------- actions
def _apply(sid, value, path):
    """Tulis node lewat helper `apply` OKM; disimpan ke DB OKM bila sid != '-'."""
    return bridge("apply", sid, value, path), sid != "-"


def _run(sid, risky, func, *args):
    """Jalankan fungsi OKM mode -exec; disimpan ke DB OKM bila sid != '-'."""
    return bridge("run", sid, risky, func, *args), sid != "-"


def find_policy(pid):
    for p in policies():
        if p["id"] == pid:
            return p
    raise BadRequest("policy tidak ada")


def need_int(v, name="nilai"):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        raise BadRequest("%s harus angka" % name)


def do_set(body):
    sid = body.get("id")
    val = body.get("value")
    if sid == "cpu.gov":
        pol = find_policy(need_int(body.get("policy"), "policy"))
        if val not in pol["governors"]:
            raise BadRequest("governor tidak tersedia")
        return _apply(cpu_key(pol, "governor"), val, pol["path"] + "/scaling_governor")
    if sid == "cpu.freq":
        pol = find_policy(need_int(body.get("policy"), "policy"))
        which = body.get("which")
        if which not in ("max", "min"):
            raise BadRequest("which harus max/min")
        f = need_int(val)
        if pol["freqs"] and f not in pol["freqs"]:
            raise BadRequest("frekuensi tidak tersedia")
        if not pol["freqs"] and not (pol["hw_min"] or 0) <= f <= (pol["hw_max"] or f):
            raise BadRequest("frekuensi di luar batas hardware")
        v, path = cpu_freq_target(pol, which, f)
        return _apply(cpu_key(pol, which + "_freq"), v, path)
    if sid == "cpu.online":
        n = need_int(body.get("cpu"), "cpu")
        if n == 0:
            raise BadRequest("cpu0 tidak boleh dimatikan")
        on = "1" if str(val) in ("1", "true", "True") else "0"
        path = "%s/cpu%d/online" % (CPU, n)
        if not os.path.exists(path):
            raise BadRequest("cpu tidak bisa di-hotplug")
        if on == "0" and sum(1 for c in cores() if c["online"]) <= 1:
            raise BadRequest("minimal satu core harus hidup")
        return _apply("cpu.core_ctl.cpu%d" % n, on, path)
    if sid in ("gpu.gov", "gpu.freq", "gpu.lock"):
        return set_gpu(sid, body)
    if sid == "io.sched":
        blk = body.get("block")
        io = next((b for b in io_state() if b["block"] == blk), None)
        if not io or val not in io["opts"]:
            raise BadRequest("block/scheduler tidak valid")
        return _run("io.scheduler.%s" % blk, "FALSE", "io_sched_set", blk, val)
    if sid == "vm.drop_caches":
        if str(val) not in ("1", "2", "3"):
            raise BadRequest("mode 1/2/3")
        return _run("-", "FALSE", "memory_drop_cache", str(val))
    t = TUN_BY_ID.get(sid)
    if not t:
        raise BadRequest("pengaturan tidak dikenal")
    st = tunable_state(t)
    if not st:
        raise BadRequest("node tidak tersedia di perangkat ini")
    if t["kind"] == "number":
        n = need_int(val)
        if not st["lo"] <= n <= st["hi"]:
            raise BadRequest("nilai harus %d–%d" % (st["lo"], st["hi"]))
        arg = str(n)
    else:
        if val not in [o["v"] for o in st["opts"]]:
            raise BadRequest("pilihan tidak valid")
        arg = val
    return _run(t["id"] if t["store"] else "-", "TRUE" if t["risky"] else "FALSE", t["func"], arg)


def set_gpu(sid, body):
    g = gpu_state()
    val = body.get("value")
    be = g["backend"]
    if not be:
        raise BadRequest("backend GPU ini belum didukung WebUI — pakai `okm` di terminal")
    if sid == "gpu.gov":
        if be not in ("devfreq", "sysgpu") or val not in g.get("governors", []):
            raise BadRequest("governor tidak tersedia")
        if be == "devfreq":
            return _run("gpu.devfreq.governor", "FALSE", "gpu_devfreq_set_gov", val)
        return _apply("gpu.sysgpu.governor", val, "/sys/kernel/gpu/gpu_governor")
    if sid == "gpu.freq":
        which = body.get("which")
        if which not in ("max", "min"):
            raise BadRequest("which harus max/min")
        v = need_int(val)
        if v not in [o["v"] for o in g["opps"]]:
            raise BadRequest("frekuensi tidak tersedia")
        if be == "devfreq":
            return _run("gpu.generic.%s_freq" % which, "FALSE", "gpu_devfreq_set_freq", str(v), which)
        if be == "sysgpu":
            return _apply("gpu.sysgpu.%s_freq" % which, str(v), "/sys/kernel/gpu/gpu_%s_clock" % which)
        return _run("gpu.ged.%s_freq" % which, "FALSE", "ged_%s_freq" % which, str(v))
    if sid == "gpu.lock":
        v = need_int(val)
        if be == "mtk_gpufreqv2":
            if v != -1 and v not in [o["v"] for o in g["opps"]]:
                raise BadRequest("OPP tidak valid")
            return _apply("-", str(v), "/proc/gpufreqv2/fix_target_opp_index")
        if be == "mtk_gpufreq":
            if v != 0 and v not in [o["f"] for o in g["opps"]]:
                raise BadRequest("frekuensi tidak valid")
            return _apply("-", str(v), "/proc/gpufreq/gpufreq_opp_freq")
        raise BadRequest("lock frekuensi hanya untuk MediaTek")
    raise BadRequest("aksi GPU tidak dikenal")


def saved_list():
    rows = []
    for line in bridge("db", "list").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            rows.append({"id": parts[0], "command": parts[1], "risky": parts[2] in ("1", "TRUE")})
    return rows


def do_saved(body):
    a = body.get("action")
    if a == "apply":
        bridge("db", "apply", timeout=180)
    elif a == "clear":
        bridge("db", "clear")
    elif a == "del":
        bridge("db", "del", body.get("id", ""))
    elif a == "set" and body.get("key") in ("execstoredcmd", "risky"):
        bridge("db", "set", body["key"], "TRUE" if body.get("value") else "FALSE")
    else:
        raise BadRequest("aksi tidak dikenal")
    refresh_dbinfo()


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "OKM-WebUI/" + VERSION
    token = ""

    def log_message(self, fmt, *args):
        if VERBOSE:
            super().log_message(fmt, *args)

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        got = self.headers.get("X-OKM-Token", "")
        return hmac.compare_digest(got.encode(), self.token.encode())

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
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(html)
            return
        if not path.startswith("/api/"):
            return self._send(404, {"ok": False, "error": "not found"})
        if not self._authed():
            return self._send(401, {"ok": False, "error": "token salah atau tidak ada"})

        if method == "GET" and path == "/api/state":
            return self._send(200, {"ok": True, "state": build_state()})
        if method == "GET" and path == "/api/stats":
            return self._send(200, {"ok": True, "stats": stats()})
        if method == "GET" and path == "/api/saved":
            refresh_dbinfo()
            return self._send(200, {"ok": True, "items": saved_list()})
        if method != "POST":
            return self._send(404, {"ok": False, "error": "not found"})

        body = self._body()
        with WRITE_LOCK:
            if path == "/api/agree":
                if body.get("text", "").strip() != "I AGREE":
                    raise BadRequest("ketik I AGREE")
                bridge("agree")
                refresh_dbinfo()
                return self._send(200, {"ok": True})
            if path == "/api/redetect":
                detect()
                return self._send(200, {"ok": True})
            if not risk_ok():
                return self._send(403, {"ok": False, "error": "setujui disclaimer OKM dulu"})
            if path == "/api/set":
                out, stored = do_set(body)
                stored = stored and DBINFO.get("execstoredcmd") == "1" and DBINFO.get("boot_flag") == "1"
                return self._send(200, {"ok": True, "stored": stored, "readback": (out or "").strip()[:300]})
            if path == "/api/saved":
                do_saved(body)
                return self._send(200, {"ok": True})
            if path == "/api/boot":
                if body.get("action") not in ("apply", "skip"):
                    raise BadRequest("apply/skip")
                bridge("boot", body["action"], timeout=180)
                refresh_dbinfo()
                return self._send(200, {"ok": True})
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
        except Exception as e:  # jangan sampai server mati karena satu request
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
    stats()  # sampel awal untuk hitung pemakaian CPU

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
        httpd.server_close()


if __name__ == "__main__":
    main()
