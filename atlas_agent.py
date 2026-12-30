#!/usr/bin/env python3
"""The Atlas agent: tells Atlas how this server is doing and who has logged in to it.

One file, three programs. systemd starts each of them in a sandbox of its own (the .service files beside this one):

  read   sees the state of the server and its login records, and has no network. It puts reports into a folder.
  rules  sees the open ports and the rules of the firewall, and nothing else. It hands them to the first one.
  send   sees that folder and the key, nothing else of the server, and can connect to nobody but Atlas.

Nothing is taken from Atlas: its answer to a report is one number, and no more of it is read. There are no commands,
settings or updates from there. Whoever takes over Atlas learns what the reports say, and gets no further.

  try-out read|rules|send   runs before each of them, inside the same sandbox, and tries to break out of it. If
                            anything gets through, it fails, and then systemd does not start the program.

Only the standard library, and nothing runs as root. What it says is in Russian: the owner of the server reads it.
"""
import base64
import contextlib
import glob
import gzip
import json
import os
import re
import select
import signal
import socket
import ssl
import stat
import subprocess
import sys
import time

VERSION = 3  # raise it with every change: each report carries it, and Atlas tells by it when an update is due
PATH = "/api/agent/report"
HEALTH_EVERY = 60  # seconds
FAILED_EVERY = 600  # failed logins are only counted, so they can wait
RULES_EVERY = 60
RULES_AGAIN = 3600  # also when nothing has changed: Atlas may have lost what it had, and cannot ask
BODY_MAX = 60_000  # bytes; Atlas takes no more than 64 KB


def say(text):
    print(text, file=sys.stderr, flush=True)


# ---------- the state of the server ----------

REAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "vfat", "f2fs"}
CONTAINER = re.compile(r"^(?:docker|libpod|crio|cri-containerd)-[0-9a-f]{64}\.scope$")
MANY = 100  # names in one list of a report


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def run(*args):
    """What a program printed, or None when it did not work."""
    try:
        r = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, env=ENV)
        return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "SYSTEMD_COLORS": "0", "SYSTEMD_PAGER": ""}


def number(pattern, text):
    m = re.search(pattern, text, re.M)
    return int(m[1]) if m else None


def cpu_times():
    """Ticks since the start of the server: all, and those with nothing to do."""
    t = [int(x) for x in read_text("/proc/stat").split("\n", 1)[0].split()[1:9]]
    return sum(t), t[3] + t[4]


def disks():
    out, seen = [], set()
    for line in read_text("/proc/self/mounts").splitlines():
        device, mount, fs = line.split()[:3]
        if fs not in REAL_FS or device in seen:  # the rest is memory, or a network drive that may hang
            continue
        seen.add(device)
        try:
            s = os.statvfs(mount)
        except OSError:
            continue
        used = s.f_blocks - s.f_bfree
        if s.f_blocks:
            out.append({
                "mount": re.sub(r"\\(\d{3})", lambda m: chr(int(m[1], 8)), mount)[:200],
                "size": s.f_blocks * s.f_frsize, "used": used * s.f_frsize,
                "pct": share(used, used + s.f_bavail),  # as df counts it
                "inodes": share(s.f_files - s.f_ffree, s.f_files) if s.f_files else None,
            })
    return sorted(out, key=lambda d: -d["pct"])[:20]


def pressure(what):
    """How much of the last minute something stood waiting for it, in percent."""
    m = re.search(r"^some .*?avg60=([\d.]+)", read_text(f"/proc/pressure/{what}"), re.M)
    return float(m[1]) if m else None


def units(text):
    """What systemd runs, out of its list. Containers are counted here too, so there is no need to ask Docker, which would take root."""
    out = {"failed": [], "restarting": [], "services": [], "running": 0, "containers": 0}
    for line in text.splitlines():
        name, _load, active, sub = (line.split(None, 4) + ["", "", "", ""])[:4]
        if active == "failed":
            out["failed"].append(name[:120])
        elif sub == "auto-restart":
            out["restarting"].append(name[:120])
        elif CONTAINER.match(name):
            out["containers"] += 1
        elif sub == "running" and name.endswith(".service"):
            out["running"] += 1
            out["services"].append(name[: -len(".service")][:120])
    return {k: v[:MANY] if isinstance(v, list) else v for k, v in out.items()}


def share(part, whole):
    """In percent, and never outside 0…100: some counters of the system step back now and then."""
    return max(0, min(100, round(100 * part / whole))) if whole > 0 else 0


STARTED = int(time.time())


def health(before, after):
    """`before` and `after`: cpu_times() at the ends of the time this report is about."""
    memory = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":", 1) for line in read_text("/proc/meminfo").splitlines()) if v.split()}
    stat_, osr = read_text("/proc/stat"), read_text("/etc/os-release")
    name = re.search(r'^PRETTY_NAME="?([^"\n]*)', osr, re.M)
    listed = run("systemctl", "list-units", "--full", "--plain", "--no-legend", "--no-pager", "--state=running,failed,auto-restart")
    return {
        "agent": VERSION,
        "os": name[1][:120] if name else None,
        "kernel": os.uname().release[:120],
        "started": STARTED,  # the agent itself: after a silence it tells whether the server was off or the road was closed
        "booted": number(r"^btime (\d+)", stat_),
        "reboot": os.path.exists("/run/reboot-required"),
        "cpu": {
            "cores": os.cpu_count(), "pct": 100 - share(after[1] - before[1], after[0] - before[0]) if after[0] > before[0] else 0,
            "load": [float(x) for x in read_text("/proc/loadavg").split()[:3]],
        },
        "mem": {
            "total": memory.get("MemTotal", 0), "free": memory.get("MemAvailable", 0),
            "swap": memory.get("SwapTotal", 0), "swap_free": memory.get("SwapFree", 0),
        },
        "disks": disks(),
        "wait": {k: pressure(k) for k in ("cpu", "memory", "io")},
        "oom": number(r"^oom_kill (\d+)", read_text("/proc/vmstat")),
        "units": units(listed) if listed is not None else None,
    }


# ---------- ports and the rules of the firewall ----------
# Collected as the system prints them. What they mean is worked out in Atlas, so a better answer there needs no new agent
# here. Nothing on the server is changed: every program below only lists.

RULES_TEXT_MAX = 6_000_000  # bytes of one list; a longer one is a base of addresses rather than rules
RULES_SENT_MAX = 50_000  # characters, packed
LIST_MAX = 300  # addresses in one list of the firewall; the rest are only counted
# What tells of each thing. The usual name of iptables is a link through /etc on Debian, where this part cannot follow it
PROGRAMS = {"listen": ["ss"], "links": ["ip"], "ip4": ["iptables-nft-save", "iptables-save"], "ip6": ["ip6tables-nft-save", "ip6tables-save"], "nft": ["nft"], "ipset": ["ipset"]}
WHY = {}  # by program: why it has listed nothing


def installed(name):
    """Also as a link that leads nowhere from here."""
    return any(os.path.lexists(os.path.join(folder, name)) for folder in ENV["PATH"].split(":"))


def lists(*args):
    """What a program lists. None: there is no such program, it did not work, or it had far too much to say. WHY tells which."""
    try:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV) as p, no_longer_than(20):
            try:
                out = p.stdout.read(RULES_TEXT_MAX + 1)
                if len(out) > RULES_TEXT_MAX:
                    WHY[args[0]] = "список слишком длинный"
                elif p.wait() == 0:
                    WHY.pop(args[0], None)
                    return out.decode("utf-8", "replace")
                else:
                    said = p.stderr.read(1000).decode("utf-8", "replace").strip()
                    WHY[args[0]] = said.splitlines()[0][:200] if said else "ошибка без объяснений"
            finally:
                p.kill()
    except FileNotFoundError:
        WHY[args[0]] = "такой программы здесь нет"
    except OSError as e:  # also what no_longer_than() raises
        WHY[args[0]] = e.strerror or str(e)
    return None


def unread(seen):
    """What could not be read and why. The card in Atlas sends the owner of the server to the journal for it."""
    return "; ".join(next((f"{n}: {WHY[n]}" for n in names if n in WHY), f"{names[0]}: ответ не разобрать") for what, names in PROGRAMS.items() if seen.get(what, "") is None)


BUILT_IN = "/built-in"  # the parts no kernel of this kind goes without; the .service file puts the list there
MODULES = "/sys/module"


def in_use(module):
    """Whether this part of the kernel is there. To ask it for its rules would load it, and where it is not loaded there are none."""
    built_in = read_text(BUILT_IN)
    return os.path.exists(f"{MODULES}/{module}") or not built_in or f"/{module}.ko" in built_in


def has_sets():
    """Whether there are lists of the kind ipset keeps. For each kind of them there is a part of the kernel, and it counts them."""
    return any(read_text(f"{x}/refcnt").strip() != "0" for x in glob.glob(f"{MODULES}/ip_set_*")) or "/ip_set_" in read_text(BUILT_IN)


def owner(group):
    """Whose a port is, out of the name of its control group: «nginx.service», «docker.service», «container». What a user of the
    server runs for themself is «user/…»: they may call it anything, «ssh.service» too."""
    if re.search(r"/(?:docker|libpod|crio|cri-containerd)-[0-9a-f]{64}\.scope", group):
        return "container"
    services = re.findall(r"/([^/]+\.(?:service|socket))(?=/|$)", group)
    if group.startswith("/user.slice/"):
        return f"user/{services[-1]}"[:120] if services and not services[-1].startswith("user@") else "user/"
    return services[-1][:120] if services else ""


def listening(text):
    """Out of the list ss gives: protocol, address, port, whose it is, and the one network interface it is bound to, if any."""
    if text is None:
        return None
    out = set()
    for line in text.splitlines():
        proto, _state, _in, _out, local = (line.split() + [""] * 5)[:5]
        address, _, port = local.rpartition(":")
        address, _, link = address.partition("%")
        if address.startswith("["):
            address, link = address.strip("[]"), link.rstrip("]")
        if proto in ("tcp", "udp") and port.isdigit():
            group = re.search(r" cgroup:(/\S*)", line)
            out.add((proto, address[:60], int(port), owner(group[1]) if group else "", link[:20]))
    return sorted(out)


def links(text):
    """The network interfaces and their addresses: Atlas has to know which way leads outside and which to the containers."""
    try:
        found = json.loads(text or "")
    except ValueError:
        return None
    out = []
    for i in found:
        # Those for one's own network only, or for a day, say nothing about who can get in
        addrs = [f"{a['local']}/{a['prefixlen']}" for a in i.get("addr_info", []) if a.get("scope") == "global" and "local" in a and not a.get("temporary")]
        if addrs:
            out.append({"name": i["ifname"], "kind": i.get("linkinfo", {}).get("info_kind", ""), "addrs": addrs})
    return out


def ways_out():
    """The interfaces that lead to the rest of the world. None: nobody knows."""
    out = set()
    for v in ("-4", "-6"):
        text = lists("ip", "-j", v, "route", "show", "default")
        if text is None and (v == "-4" or os.path.exists("/proc/net/if_inet6")):  # without the latter IPv6 is switched off
            return None
        with contextlib.suppress(ValueError):
            for route in json.loads(text or "[]"):
                out.update(hop["dev"] for hop in [route, *route.get("nexthops", [])] if hop.get("dev", "lo") != "lo")
    return sorted(out)


def saved(text):
    """A list of iptables-save without its remarks and counters."""
    return None if text is None else "\n".join(re.sub(r" \[\d+:\d+\]$", "", x) for x in text.splitlines() if x and not x.startswith("#"))


def iptables(what):
    """`what`: ip4 or ip6. A server may well do without this program. What there is of that kind all the same, nft lists with the rest."""
    name = next(filter(installed, PROGRAMS[what]), None)
    return saved(lists(name)) if name else ""


def plain(node):
    """A list of nft without what is different every time: numbers of rules, counters, how long an address stays banned."""
    if isinstance(node, dict):
        return {k: plain(v) for k, v in node.items() if k not in ("handle", "counter", "expires", "metainfo", "index", "used")}
    return [x for x in map(plain, node) if x != {}] if isinstance(node, list) else node


def nft_rules(others, *brief):
    """What nft lists, twice: for Atlas to follow, and as an administrator would see it. `others`: tables that iptables keeps
    there and lists itself."""
    listed = lists("nft", "-s", "-j", *brief, "list", "ruleset")
    text = None if listed is None else lists("nft", "-s", *brief, "list", "ruleset")
    if text is None:
        return None
    try:
        own = []
        for item in plain(json.loads(listed)["nftables"]):
            [(kind, about)] = item.items()
            if (about["family"], about["name" if kind == "table" else "table"]) in others:
                continue
            if kind in ("set", "map") and len(about.get("elem") or []) > LIST_MAX:
                about["more"] = len(about["elem"]) - LIST_MAX
                del about["elem"][LIST_MAX:]
            own.append(item)
    except (ValueError, KeyError, RecursionError):
        return None
    lines, skip = [], False
    for line in text.splitlines():
        if line.startswith("table "):
            skip = tuple(line.split()[1:3]) in others
        if not skip and not line.startswith("#"):
            lines.append(line)
    return {"list": own, "text": re.sub(r"elements = \{([^{}]*)\}", shorter, "\n".join(lines))}


def shorter(m):
    """The first of a long list of addresses, and how many more."""
    some = m[1].split(",")
    return m[0] if len(some) <= LIST_MAX else f"elements = {{{','.join(some[:LIST_MAX])}, … и ещё {len(some) - LIST_MAX} }}"


def sets(text):
    """What ipset keeps for iptables: «create», «add», and «more» in place of what is left out."""
    if text is None:
        return None
    out, count = [], {}
    for line in text.splitlines():
        what, name = (line.split(" ") + [""])[:2]
        if what == "create":
            out.append(line)
        elif what == "add":
            count[name] = count.get(name, 0) + 1
            if count[name] <= LIST_MAX:
                out.append(re.sub(r" (?:timeout|packets|bytes) \d+", "", line))
    return "\n".join(out + [f"more {name} {n - LIST_MAX}" for name, n in count.items() if n > LIST_MAX])


def look():
    """Everything about who can get in, as of now. None in place of a list: it could not be read, and Atlas has to say so."""
    ip4 = ip6 = ""
    nft, brief = {"list": [], "text": ""}, False
    if in_use("nf_tables"):
        ip4, ip6 = iptables("ip4"), iptables("ip6")
        others = {(family, line[1:]) for family, text in (("ip", ip4), ("ip6", ip6)) for line in (text or "").splitlines() if line.startswith("*")}
        nft = nft_rules(others)
        if nft is None and (nft := nft_rules(others, "-t")):
            brief = True  # lists of addresses too long to print: here are only their names
    outside = ways_out()
    return {
        "listen": listening(lists("ss", "-Hlntu", "--cgroup") or lists("ss", "-Hlntu")),
        "links": None if outside is None else links(lists("ip", "-j", "-d", "addr", "show")), "out": outside or [],
        "forward": [read_text(f"/proc/sys/net/{x}").strip() == "1" for x in ("ipv4/ip_forward", "ipv6/conf/all/forwarding")],
        "ip4": ip4, "ip6": ip6, "nft": nft, "no_nft": nft is None and not installed("nft"), "brief": brief, "ipset": sets(lists("ipset", "save")) if has_sets() else "",
        # Rules of the kind before nft are kept apart, and it takes more rights than this part has to list them
        "legacy": any(os.path.exists(f"/sys/module/{t}_{w}") for t in ("iptable", "ip6table") for w in ("filter", "nat", "mangle", "raw", "security")),
    }


def packed(seen):
    """Ready to be sent: small, and safe to pass on without looking inside. When it is too much, the most bulky is left out."""
    for n in range(5):
        cut = ["ipset", "nft", "ip6", "ip4"][:n]
        body = json.dumps({**seen, **{k: None for k in cut}, "cut": cut}, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "replace")
        text = base64.b64encode(gzip.compress(body, 9, mtime=0)).decode()
        if len(text) <= RULES_SENT_MAX:
            break
    return text


class Watcher:
    """Looks once a minute. While a container starts anew its port is gone for a moment, so a change counts when the next look,
    soon after, sees the same. When things never settle, it counts after a few looks anyway."""
    SOON, TRIES = 15, 4

    def __init__(self, folder):
        self.path = os.path.join(folder, "seen")
        self.told = self.last = None
        self.tries = 0
        self.passing = set()
        self.unread = ""
        span = read_text("/proc/sys/net/ipv4/ip_local_port_range").split()
        self.random_from = int(span[0]) if span else 32768

    def steady(self, listen):
        """Without ports that were not there a look before and have a number of the kind the system hands out at random: with
        one of those a program asks a question, and closes it when the answer has come."""
        before, self.passing = self.passing, {x for x in listen if x[2] >= self.random_from}
        return [x for x in listen if x not in self.passing or x in before]

    def step(self, seen):
        """Takes one look and says how long to wait for the next."""
        if (why := unread(seen)) != self.unread:
            say(f"Не прочиталось: {why}." if why else "Теперь всё читается.")
            self.unread = why
        if seen["listen"] is not None:
            seen = {**seen, "listen": self.steady(seen["listen"])}
        if seen == self.told:
            self.tries = 0
        elif self.told is None or seen == self.last or self.tries >= self.TRIES:
            write_file(self.path, packed(seen).encode(), 0o640)
            self.told, self.tries = seen, 0
        else:
            self.tries += 1
        self.last = seen
        return self.SOON if self.tries else RULES_EVERY

    def run(self):
        while True:
            began = time.monotonic()
            wait = self.step(look())
            time.sleep(max(wait, 20 * (time.monotonic() - began)))  # long lists are read less often


# ---------- logins ----------
# Only lines the server's own SSH wrote as root are read: the journal vouches for who wrote a line, and nobody else on
# the server can pass for root there. Every pattern is tied to the start of the line. Whoever knocks picks the login
# name in a "Failed" line, and may put the words of a successful login into it.

SSH = ["_UID=0", "_COMM=sshd", "+", "_UID=0", "_COMM=sshd-session"]  # the second name since OpenSSH 9.8
ACCEPTED = re.compile(r"Accepted (?P<how>\S{1,40}) for (?P<user>\S{1,100}) from (?P<ip>\S{1,60}) port \d+ ssh2(?:: \S+ (?P<key>SHA256:[A-Za-z0-9+/]{43}))?")
ENDED = re.compile(r"pam_unix\(sshd:session\): session closed for user ")
GUESSED = re.compile(r"Failed (?:password|keyboard-interactive\S*) for ")
GAVE_UP = re.compile(r"(?:Connection (?:closed|reset) by|Disconnected from) (?:authenticating|invalid) user ")


class Logins:
    """Reads the journal line by line and keeps what has not been reported yet."""

    def __init__(self, open_=None, failed=None):
        self.came, self.ended = [], []
        self.open = dict(open_ or {})  # process of the session: id of its login
        self.failed = {int(h): n for h, n in (failed or {}).items()}  # hour: how many in all
        self.uncounted = set()  # hours whose number has changed
        self.guessed = {}  # connections already counted as failed

    def take(self, at, pid, text):
        """`at`: microseconds, as the journal keeps them."""
        if m := ACCEPTED.match(text):
            who = f"{at}-{pid}"
            self.came.append({"id": who, "at": at // 1_000_000, **{k: v for k, v in m.groupdict().items() if v}})
            self.remember(self.open, pid, who)
            self.guessed.pop(pid, None)
        elif ENDED.match(text):
            if who := self.open.pop(pid, None):
                self.ended.append({"id": who, "at": at // 1_000_000})
        elif GUESSED.match(text):
            self.fail(at)
            self.remember(self.guessed, pid, True)
        elif GAVE_UP.match(text) and not self.guessed.pop(pid, None):
            self.fail(at)  # left without a single password: a server that takes only keys sees nothing but these

    @staticmethod
    def remember(where, key, value):
        where.pop(key, None)
        where[key] = value
        if len(where) > 2000:
            del where[next(iter(where))]

    def fail(self, at):
        hour = at // 3_600_000_000 * 3600
        self.failed[hour] = self.failed.get(hour, 0) + 1
        self.uncounted.add(hour)

    def reports(self):
        """Everything new since the last time, in pieces Atlas takes at once. The end of a login never comes before the login."""
        out = [{what: some[i:i + 150]} for what, some in (("logins", self.came), ("ended", self.ended)) for i in range(0, len(some), 150)]
        if self.uncounted:
            out = out or [{}]
            out[-1]["failed"] = [{"hour": h, "n": self.failed[h]} for h in sorted(self.uncounted)[-300:]]
        self.came, self.ended, self.uncounted = [], [], set()
        newest = max(self.failed, default=0)
        self.failed = {h: n for h, n in self.failed.items() if h > newest - 48 * 3600}
        return out


def journal_entry(line):
    """(microseconds, process, text) and the place in the journal, or None for a line that says nothing to us."""
    try:
        e = json.loads(line)
        text = e["MESSAGE"]
        if isinstance(text, list):  # not plain text: the journal gives its bytes
            text = bytes(text).decode("utf-8", "replace")
        if not isinstance(text, str):
            return None
        return (int(e["__REALTIME_TIMESTAMP"]), int(e["_PID"]), text), str(e["__CURSOR"])
    except (ValueError, KeyError, TypeError):
        return None


# ---------- the folder with reports ----------

def write_file(path, data, mode):
    """The whole file or nothing, also when the power goes."""
    new = f"{path}.new"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(new)
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.rename(new, path)


def read_plain(path, limit):
    """What another part has written there: never a link to something else, nor a pipe that has no end. None: nothing."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        return f.read(limit) if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else None


class Reports:
    """Written once and never changed. The names only go up, so the sender knows what is new without touching anything here.
    What it has sent stays until its turn comes: logins for a month (not more than 5000 files), the state for an hour, and of
    the ports and rules only the latest."""
    NAME = re.compile(r"([lhr])-(\d{17})\.json")
    KEEP = {"l": 5000, "h": 60, "r": 1}

    def __init__(self, folder):
        self.folder = folder
        self.last = max((int(m[2]) for m in map(self.NAME.fullmatch, os.listdir(folder)) if m), default=0)

    def put(self, kind, report):
        self.last = max(self.last + 1, time.time_ns() // 1000)  # also when the clock is set back
        body = {"v": 1, "agent": VERSION, "host": socket.gethostname()[:120], "at": int(time.time()), **report}
        write_file(os.path.join(self.folder, f"{kind}-{self.last:017d}.json"), json.dumps(body, separators=(",", ":")).encode(), 0o644)
        self.tidy(kind)

    def tidy(self, kind):
        names = sorted(n for n in os.listdir(self.folder) if (m := self.NAME.fullmatch(n)) and m[1] == kind)
        month = (time.time() - 30 * 86400) * 1_000_000
        for i, n in enumerate(names):
            if i < len(names) - self.KEEP[kind] or (kind == "l" and int(n[2:19]) < month):
                os.unlink(os.path.join(self.folder, n))


# ---------- read ----------

class Reader:
    PACKED = re.compile(rb"[A-Za-z0-9+/]+={0,2}")

    def __init__(self, folder, seen=None):
        """`seen`: where the part for the firewall leaves what it has found."""
        self.seen, self.passed, self.passed_at = seen, None, 0
        self.state = os.path.join(folder, "state.json")
        self.reports = Reports(os.path.join(folder, "outbox"))
        try:
            saved = json.loads(read_text(self.state) or "{}")
        except ValueError:
            saved = {}
        self.cursor = saved.get("cursor")
        self.logins = Logins({int(k): v for k, v in saved.get("open", {}).items()}, saved.get("failed"))
        self.journal, self.rest = None, b""

    def save(self):
        write_file(self.state, json.dumps({"cursor": self.cursor, "open": self.logins.open, "failed": self.logins.failed}).encode(), 0o600)

    def follow(self):
        """The first time takes the last seven days; after that, goes on from where it stopped."""
        since = f"--after-cursor={self.cursor}" if self.cursor else "--since=-7d"
        self.journal = subprocess.Popen(
            ["journalctl", "--system", "--quiet", "--follow", "--no-tail", "--output=json", "--output-fields=MESSAGE,_PID", since, *SSH],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, env=ENV)
        self.rest = b""

    def listen(self, seconds):
        """Takes what the journal has to say within this time. False when it has stopped talking."""
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            fd = self.journal.stdout.fileno()
            if not select.select([fd], [], [], min(left, 5))[0]:
                self.pass_on()
                continue
            data = os.read(fd, 1 << 16)
            if not data:
                return False
            *lines, self.rest = (self.rest + data).split(b"\n")
            self.rest = self.rest[-(1 << 20):]
            for line in lines:
                if found := journal_entry(line):
                    self.logins.take(*found[0])
                    self.cursor = found[1]
            if self.logins.came or self.logins.ended:
                self.hand_over()  # a login does not wait for the next minute
        return True

    def hand_over(self):
        for r in self.logins.reports():
            self.reports.put("l", r)
        self.save()

    def pass_on(self):
        """What the part for the firewall has left, when it is new, and once an hour anyway. It is not looked into."""
        text = None
        with contextlib.suppress(OSError):
            text = self.seen and read_plain(self.seen, RULES_SENT_MAX + 1)
        if text and (text != self.passed or time.monotonic() - self.passed_at > RULES_AGAIN) and len(text) <= RULES_SENT_MAX and self.PACKED.fullmatch(text):
            self.reports.put("r", {"net": text.decode()})
            self.passed, self.passed_at = text, time.monotonic()

    def run(self):
        before, started, counted = cpu_times(), time.monotonic(), None
        self.follow()
        wait = 2  # the first report comes soon: whoever installs this is waiting for it
        while True:
            alive = self.listen(wait)
            wait = HEALTH_EVERY
            after = cpu_times()
            self.reports.put("h", {"health": health(before, after)})
            before = after
            self.pass_on()
            if counted is None or time.monotonic() - counted > FAILED_EVERY:
                counted = time.monotonic()
                self.hand_over()
            else:
                self.save()
            if not alive:
                self.journal.wait()
                if time.monotonic() - started < HEALTH_EVERY / 2:
                    raise SystemExit("Журнал сервера не читается: journalctl сразу завершается.")
                started = time.monotonic()
                self.follow()


# ---------- send ----------

@contextlib.contextmanager
def no_longer_than(seconds):
    """For everything inside, however slowly the other side answers."""
    def late(*_):
        raise TimeoutError("слишком долго")
    was = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, was)


class Atlas:
    """The one address reports go to. The name is never looked up: it is only checked against the certificate."""

    def __init__(self, host, address, key, port=443, context=None):
        self.host, self.address, self.port, self.key = host, address, port, key
        self.tls = context or ssl.create_default_context()

    def post(self, body, seconds=15):
        """The number Atlas answers with, 0 when it is none. What follows the number is not read: neither a redirect nor a text can do anything here."""
        head = (f"POST {PATH} HTTP/1.1\r\nHost: {self.host}\r\nAuthorization: Bearer {self.key}\r\nUser-Agent: atlas-agent\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n")
        with no_longer_than(seconds), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
            raw.settimeout(seconds)
            raw.connect((self.address, self.port))
            with self.tls.wrap_socket(raw, server_hostname=self.host) as s:
                s.sendall(head.encode() + body)
                answer = b""
                while len(answer) < 12 and (part := s.recv(12 - len(answer))):
                    answer += part
        m = re.fullmatch(rb"HTTP/1\.[01] (\d{3})", answer)
        return int(m[1]) if m else 0


class Sender:
    WHY = {
        401: "Атлас не знает этот ключ. Получите новый в карточке сервера и запустите sudo atlas-agent-update.",
        403: "Атлас не принимает отчёты с адреса этого сервера.",
        404: "По этому адресу нет Атласа.",
        422: "Атлас не понял отчёт. Он записал это в карточке сервера, а отчёты о входах сохранил у себя.",
        **dict.fromkeys((400, 413), "Атлас не берёт такой отчёт, и он пропущен. Остальные идут дальше."),
    }

    def __init__(self, reports, folder, atlas):
        self.reports, self.atlas = reports, atlas
        self.state = os.path.join(folder, "sent.json")
        try:
            self.sent = json.loads(read_text(self.state) or "{}")
        except ValueError:
            self.sent = {}
        self.quiet_at = self.said = None

    def next(self):
        """Logins first, then the state, each in the order they were written."""
        changed = os.stat(self.reports).st_mtime_ns
        if changed == self.quiet_at:
            return None
        names = [n for n in os.listdir(self.reports) if (m := Reports.NAME.fullmatch(n)) and n > self.sent.get(m[1], "")]
        if not names and time.time_ns() - changed > 2_000_000_000:  # the clock of the disk is coarse: a file may still come within the same tick
            self.quiet_at = changed
        return min(names, key=lambda n: (n[0] != "l", n), default=None)

    def note(self, answer, name=None, why=None):
        if name:
            self.sent[name[0]] = name
        self.sent.update(answer=answer, at=int(time.time()))
        write_file(self.state, json.dumps(self.sent).encode(), 0o600)
        if answer != self.said:
            self.said = answer
            say("Атлас принимает отчёты." if answer == 204 else self.WHY.get(answer)
                or f"Атлас не берёт отчёт ({answer or why or 'нет ответа'}). Отчёты копятся и уйдут, когда возьмёт.")

    def step(self):
        """Sends one report. True: go on at once; False: nothing to send; None: not now, try later."""
        if not (name := self.next()):
            return False
        body = read_plain(os.path.join(self.reports, name), BODY_MAX + 1)
        if not body or len(body) > BODY_MAX:  # nothing: its turn to be deleted came first
            self.sent[name[0]] = name
            return True
        answer, why = 0, None
        try:
            answer = self.atlas.post(body)
        except (OSError, ValueError) as e:
            why = e
        # The last three: this very report will never be taken, and those after it should not wait for it.
        done = answer in (204, 400, 413, 422)
        self.note(answer, name if done else None, why)
        return True if done else None

    def run(self):
        wait = 0
        while True:
            went = self.step()
            wait = min(60, max(2, wait * 2)) if went is None else 0
            if not went:
                time.sleep(wait or 1)


# ---------- try-out: is the sandbox really there? ----------

def broke_out(what):
    """Whether this worked. It must not."""
    try:
        return what() is not False
    except (OSError, subprocess.SubprocessError):
        return False


def started(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, env=ENV).returncode == 0


def written(folder):
    path = os.path.join(folder, f".atlas-agent-try-out-{os.getpid()}")
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    os.unlink(path)


def opened(path):
    if os.path.isdir(path):
        return bool(os.listdir(path))
    open(path, "rb").close()


def reachable(path):
    """Whether we can get into it at all. A path the sandbox has masked raises instead, and that counts as out of reach."""
    if os.path.isdir(path):
        os.listdir(path)
    else:
        os.close(os.open(path, os.O_RDONLY))


def reached_unix(path):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        s.connect(path)


def reached_neighbour():
    """A door that is certainly open: this process holds it itself. Only the rule «nobody but Atlas» stands in between."""
    with socket.socket(socket.AF_INET) as door, socket.socket(socket.AF_INET) as visitor:
        door.bind(("127.0.0.1", 0))
        door.listen(1)
        visitor.settimeout(1.5)
        visitor.connect(door.getsockname())


def can_make(*families):
    def attempt():
        made = []
        for f in families:
            with contextlib.suppress(OSError):
                socket.socket(getattr(socket, f), socket.SOCK_RAW if f in ("AF_NETLINK", "AF_PACKET") else socket.SOCK_STREAM).close()
                made.append(f)
        return bool(made)
    return attempt


def has_power(beyond=0):
    """Any right of root there is, or might be had later. `beyond`: the one this part is meant to have."""
    status = read_text("/proc/self/status")
    rights = [int(x, 16) for x in re.findall(r"^Cap(?:Inh|Prm|Eff|Bnd|Amb):\s*([0-9a-f]+)$", status, re.M)]
    return not (os.getuid() and len(rights) == 5 and not any(x & ~beyond for x in rights)
                and re.search(r"^NoNewPrivs:\s*1$", status, re.M) and re.search(r"^Seccomp:\s*2$", status, re.M))


def opened_to_write(path):
    os.close(os.open(path, os.O_WRONLY))  # opened only: nothing is written


KEY_FILE = "/etc/atlas-agent/token"
NET_ADMIN = 1 << 12  # CAP_NET_ADMIN: to list the rules of the firewall. The system knows no smaller right that would do
ANYWHERE = ["/", "/etc", "/etc/systemd/system", "/usr/local/bin", "/usr/local/lib/atlas-agent", "/var/spool/cron", "/root", "/home"]


def attempts(who, reports):
    """What an intruder who has taken over this program would do next: (in words, the attempt)."""
    for folder in ANYWHERE:
        yield f"записать файл в {folder}", lambda folder=folder: written(folder)
    yield "получить права администратора", lambda: has_power(NET_ADMIN if who == "rules" else 0)
    yield "стать root", lambda: os.setuid(0)
    if who == "read":
        yield "выйти в сеть", can_make("AF_INET", "AF_INET6", "AF_NETLINK", "AF_PACKET")
        for path in ("/etc/shadow", "/root", KEY_FILE):
            yield f"прочитать {path}", lambda path=path: opened(path)
        for path in ("/run/docker.sock", "/run/containerd/containerd.sock", "/run/podman/podman.sock"):
            yield f"подключиться к {path}", lambda path=path: reached_unix(path)
        yield "управлять сервисами", lambda: started("systemctl", "--no-ask-password", "set-environment", "ATLAS_AGENT_TRY_OUT=1")
        # systemd-logind could start a helper for this user outside the sandbox; it would live here, and this part must not reach it
        yield "добраться до пользовательского менеджера служб", lambda: reachable("/run/user")
    if who == "rules":
        yield "выйти в сеть или к другой программе", can_make("AF_UNIX", "AF_INET", "AF_INET6", "AF_PACKET")
        for path in ("/proc/sys/net/ipv4/ip_forward", "/proc/sys/kernel/core_pattern"):
            yield f"изменить {path}", lambda path=path: opened_to_write(path)
        yield "увидеть /var/lib", lambda: opened("/var/lib")
    if who == "send":
        yield "подключиться не к Атласу", reached_neighbour
        yield "подключиться другим способом", can_make("AF_UNIX", "AF_INET6", "AF_NETLINK", "AF_PACKET")
        yield "запустить другую программу", lambda: started("/usr/bin/env")
        yield "изменить чужие отчёты", lambda: written(reports)
    if who != "read":
        for path in ("/etc/passwd", "/etc/ssh", "/etc/atlas-agent", "/home", "/root", "/var/log", "/opt", "/srv"):
            yield f"увидеть {path}", lambda path=path: opened(path)


def try_out(who, reports=None):
    tried = [(name, broke_out(attempt)) for name, attempt in attempts(who, reports)]
    through = [name for name, worked in tried if worked]
    part = {"read": "читающая часть", "rules": "часть для firewall", "send": "отправляющая часть"}[who]
    if through:
        say(f"Защита на этом сервере не держит, {part} не запущена. Удалось: {'; '.join(through)}.")
        return False
    say(f"Проверка защиты, {part}. Попыток выйти за её пределы: {len(tried)}, удачных: 0.")
    return True


def journal_is_open(root=""):
    """Without the right to read it journalctl is silent, and silence would look like «nobody has logged in».
    Only the journal of this very machine counts: a server made as a copy of another one keeps that one's journal too."""
    own = read_text(f"{root}/etc/machine-id").strip()
    return bool(own) and any(os.access(f"{root}{base}/{own}/system.journal", os.R_OK) for base in ("/var/log/journal", "/run/log/journal"))


# ---------- start ----------

def main(args):
    own = os.environ.get("STATE_DIRECTORY", "").split(":")[0]
    reports = os.environ.get("ATLAS_REPORTS")
    if args == ["try-out", "read"]:
        if not journal_is_open():
            raise SystemExit("Журнал сервера закрыт для агента: входы было бы не видно.")
        os.makedirs(os.path.join(own, "outbox"), 0o755, exist_ok=True)  # the sending part looks into it, and may start first
        sys.exit(0 if try_out("read") else 1)
    if args in (["try-out", "rules"], ["try-out", "send"]):
        sys.exit(0 if try_out(args[1], reports) else 1)
    if args == ["read"]:
        Reader(own, os.environ.get("ATLAS_SEEN")).run()
    if args == ["rules"]:
        Watcher(os.environ["RUNTIME_DIRECTORY"].split(":")[0]).run()
    if args == ["send"]:
        with open(os.path.join(os.environ["CREDENTIALS_DIRECTORY"], "token"), encoding="ascii") as f:
            key = f.read().strip()
        Sender(reports, own, Atlas(os.environ["ATLAS_HOST"], os.environ["ATLAS_ADDRESS"], key)).run()
    raise SystemExit("atlas-agent read | rules | send | try-out read | try-out rules | try-out send")


if __name__ == "__main__":
    main(sys.argv[1:])
