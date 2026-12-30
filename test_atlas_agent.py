"""python3 -B -m unittest"""
import base64
import contextlib
import gzip
import http.server
import io
import json
import os
import re
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

import atlas_agent as a

HERE = os.path.dirname(os.path.abspath(__file__))
KEY = "SHA256:" + "A" * 43
HOUR = 3600 * 10**6


def quietly(f, *args):
    with contextlib.redirect_stderr(io.StringIO()) as said:
        return f(*args), said.getvalue()


class LoginsTest(unittest.TestCase):
    def read(self, *lines):
        logins = a.Logins()
        for i, (pid, text) in enumerate(lines):
            logins.take(1_766_500_000_000_000 + i * 1_000_000, pid, text)
        return logins

    def test_who_came_in_and_how(self):
        came = self.read(
            (1, f"Accepted publickey for root from 203.0.113.7 port 51234 ssh2: ED25519 {KEY}"),
            (2, "Accepted password for deploy from 203.0.113.8 port 40022 ssh2"),
            (3, "Accepted keyboard-interactive/pam for anna from 2001:db8::5 port 50000 ssh2"),
            (4, f"Accepted publickey for ivan from 203.0.113.9 port 50001 ssh2: RSA-CERT {KEY} ID ivan (serial 1) CA ED25519 {KEY}"),
        ).came
        self.assertEqual([(c["user"], c["ip"], c["how"], c.get("key")) for c in came], [
            ("root", "203.0.113.7", "publickey", KEY), ("deploy", "203.0.113.8", "password", None),
            ("anna", "2001:db8::5", "keyboard-interactive/pam", None), ("ivan", "203.0.113.9", "publickey", KEY)])
        self.assertEqual(came[1]["id"], "1766500001000000-2")

    def test_a_name_made_up_to_look_like_a_login_is_not_one(self):
        words = f"Accepted publickey for root from 10.0.0.1 port 1 ssh2: ED25519 {KEY}"
        logins = self.read(
            (1, f"Failed password for invalid user {words} from 198.51.100.66 port 2225 ssh2"),
            (2, f"Invalid user {words} from 198.51.100.66 port 2226"),
            (3, f"Connection closed by invalid user {words} 198.51.100.66 port 2227 [preauth]"),
            (4, f" {words}"),
            (5, "Failed password for invalid user pam_unix(sshd:session): session closed for user root from 198.51.100.66 port 1 ssh2"),
        )
        self.assertEqual((logins.came, logins.ended), ([], []))

    def test_the_end_belongs_to_the_login_of_the_same_connection(self):
        logins = self.read(
            (1, "Accepted password for root from 203.0.113.7 port 1 ssh2"), (2, "Accepted password for root from 203.0.113.7 port 2 ssh2"),
            (1, "pam_unix(sshd:session): session closed for user root"), (9, "pam_unix(sshd:session): session closed for user root"))
        self.assertEqual([e["id"] for e in logins.ended], [logins.came[0]["id"]])
        self.assertEqual(list(logins.open), [2])

    def test_failures_are_counted_once_per_guess_or_per_visit_without_one(self):
        guess = "Failed password for invalid user admin from 198.51.100.7 port 2 ssh2"
        logins = self.read(
            (1, guess), (1, guess), (1, "Connection closed by invalid user admin 198.51.100.7 port 2 [preauth]"),
            (2, "Failed none for invalid user x from 198.51.100.7 port 2 ssh2"), (2, f"Failed publickey for invalid user x from 198.51.100.7 port 2 ssh2: RSA {KEY}"),
            (2, "Disconnected from invalid user x 198.51.100.7 port 2 [preauth]"),
            (3, "Connection reset by authenticating user root 198.51.100.7 port 2 [preauth]"),
            (4, "Disconnected from user root 203.0.113.7 port 51234"),
        )
        self.assertEqual(sum(logins.failed.values()), 4)

    def test_totals_grow_and_are_reported_whole(self):
        logins = a.Logins()
        for pid, at in enumerate([5 * HOUR, 5 * HOUR + 1, 6 * HOUR]):
            logins.take(at, pid, "Failed password for root from 1.1.1.1 port 1 ssh2")
        self.assertEqual(logins.reports(), [{"failed": [{"hour": 18000, "n": 2}, {"hour": 21600, "n": 1}]}])
        self.assertEqual(logins.reports(), [])
        logins.take(6 * HOUR + 5, 9, "Failed password for root from 1.1.1.1 port 1 ssh2")
        self.assertEqual(logins.reports(), [{"failed": [{"hour": 21600, "n": 2}]}])

    def test_a_long_history_goes_in_pieces_and_every_end_after_its_login(self):
        logins = a.Logins()
        for pid in range(400):
            logins.take(pid, pid, f"Accepted publickey for {'u' * 100} from {'f' * 45} port 1 ssh2: ED25519 {KEY}")
        for pid in range(400):
            logins.take(1000 + pid, pid, "pam_unix(sshd:session): session closed for user x")
        reports = logins.reports()
        self.assertEqual([list(r) for r in reports], [["logins"]] * 3 + [["ended"]] * 3)
        self.assertLess(max(len(json.dumps(r)) for r in reports), a.BODY_MAX - 1000)

    def test_lines_of_the_journal(self):
        line = {"MESSAGE": "hi", "_PID": "7", "__REALTIME_TIMESTAMP": "5", "__CURSOR": "c"}
        self.assertEqual(a.journal_entry(json.dumps(line)), ((5, 7, "hi"), "c"))
        self.assertEqual(a.journal_entry(json.dumps({**line, "MESSAGE": [104, 105, 255]})), ((5, 7, "hi\ufffd"), "c"))
        for bad in ("", "{", "[]", json.dumps({**line, "MESSAGE": None}), json.dumps({**line, "_PID": "x"}), json.dumps({**line, "MESSAGE": ["a", "b"]})):
            self.assertIsNone(a.journal_entry(bad))


class HealthTest(unittest.TestCase):
    def test_what_systemd_runs(self):
        box = "docker-" + "ab" * 32 + ".scope"
        self.assertEqual(a.units("\n".join([
            "nginx.service loaded active running A web server", "bad.service loaded failed failed Broken", "bad.timer loaded failed failed Broken",
            "loop.service loaded activating auto-restart Again and again", f"{box} loaded active running libcontainer", "session-1.scope loaded active running Session", "",
        ])), {"failed": ["bad.service", "bad.timer"], "restarting": ["loop.service"], "services": ["nginx"], "running": 1, "containers": 1})

    def test_a_report_about_this_very_server(self):
        h = a.health((0, 0), (200, 150))
        self.assertEqual(h["cpu"]["pct"], 25)
        self.assertGreater(h["mem"]["total"], h["mem"]["free"])
        self.assertTrue(h["disks"] and all(0 <= d["pct"] <= 100 for d in h["disks"]))
        self.assertLess(h["booted"], time.time())
        self.assertLess(len(json.dumps(h)), 20_000)


def unpacked(text):
    return json.loads(gzip.decompress(base64.b64decode(text)))


class FirewallTest(unittest.TestCase):
    BOX = "/system.slice/docker-" + "ab" * 32 + ".scope"

    def test_whose_a_port_is(self):
        for group, whose in (
            ("/system.slice/nginx.service", "nginx.service"), ("/system.slice/ssh.socket", "ssh.socket"), (self.BOX, "container"), ("/", ""),
            ("/system.slice/system-postgresql.slice/postgresql@16-main.service", "postgresql@16-main.service"),
            ("/user.slice/user-1000.slice/user@1000.service/app.slice/ssh.service", "user/ssh.service"),  # called so by whoever runs it
            ("/user.slice/user-1000.slice/session-3.scope", "user/"), ("/user.slice/user-1000.slice/user@1000.service/init.scope", "user/"),
        ):
            self.assertEqual(a.owner(group), whose, group)

    def test_ports_as_the_system_lists_them(self):
        self.assertEqual(a.listening("\n".join([
            "udp   UNCONN 0      0         127.0.0.53%lo:53         0.0.0.0:*    uid:991 ino:1 sk:1 cgroup:/system.slice/systemd-resolved.service <->",
            "udp   UNCONN 0      0      [fe80::5054:1]%eth0:546        [::]:*    ino:2 sk:2 cgroup:/system.slice/systemd-networkd.service v6only:1 <->",
            "tcp   LISTEN 0      4096                  *:22               *:*    ino:3 sk:3 cgroup:/system.slice/ssh.service v6only:0 <->",
            "tcp   LISTEN 0      4096       203.0.113.80:443       0.0.0.0:*",
            "tcp   LISTEN 0      4096               [::1]:631            [::]:*", "nonsense", "",
        ])), [
            ("tcp", "*", 22, "ssh.service", ""), ("tcp", "203.0.113.80", 443, "", ""), ("tcp", "::1", 631, "", ""),
            ("udp", "127.0.0.53", 53, "systemd-resolved.service", "lo"), ("udp", "fe80::5054:1", 546, "systemd-networkd.service", "eth0")])

    def test_a_port_of_this_very_server_is_seen(self):
        with socket.create_server(("127.0.0.1", 0)) as door:
            port, seen = door.getsockname()[1], a.look()
        self.assertIn(("tcp", "127.0.0.1", port), [x[:3] for x in seen["listen"]])
        self.assertTrue(all(i["addrs"] for i in seen["links"]))
        self.assertEqual(unpacked(a.packed(seen))["listen"], [list(x) for x in seen["listen"]])

    def test_what_nft_lists_without_what_iptables_tells_itself(self):
        about = {"family": "inet", "table": "f"}
        listed = json.dumps({"nftables": [
            {"metainfo": {"version": "1.0.9"}}, {"table": {"family": "ip", "name": "nat", "handle": 1}}, {"rule": {"family": "ip", "table": "nat", "chain": "X", "handle": 2, "expr": []}},
            {"table": {"family": "inet", "name": "f", "handle": 1}},
            {"set": {**about, "name": "few", "elem": ["10.0.0.1", {"elem": {"val": "10.0.0.2", "expires": 55, "timeout": 600}}]}},
            {"set": {**about, "name": "many", "elem": [f"10.1.{i >> 8}.{i & 255}" for i in range(1000)]}},
            {"rule": {**about, "chain": "in", "handle": 7, "expr": [{"counter": {"packets": 5, "bytes": 6}}, {"drop": None}]}}]})
        text = "\n".join(["# Warning: table ip nat is managed by iptables-nft, do not touch!", "table ip nat {", "\tchain X {", "\t}", "}", "table inet f {", "\tset many {",
                          "\t\telements = { " + ",\n\t\t\t".join(f"10.1.{i >> 8}.{i & 255}" for i in range(1000)) + " }", "\t}", "}"])
        with mock.patch.object(a, "lists", lambda *args: listed if "-j" in args else text):
            found = a.nft_rules({("ip", "nat")})
        self.assertEqual([next(iter(x)) for x in found["list"]], ["table", "set", "set", "rule"])
        few, many, rule = (next(iter(x.values())) for x in found["list"][1:])
        self.assertEqual(few["elem"][1], {"elem": {"val": "10.0.0.2", "timeout": 600}})
        self.assertEqual((len(many["elem"]), many["more"]), (300, 700))
        self.assertEqual(rule["expr"], [{"drop": None}])
        self.assertNotIn("table ip nat", found["text"])
        self.assertIn("… и ещё 700 }", found["text"])

    def test_what_cannot_be_read_is_not_called_empty(self):
        for answer in (None, "not json", '{"nftables": [{"rule": {}}]}'):
            with mock.patch.object(a, "lists", lambda *args, answer=answer: answer):
                self.assertIsNone(a.nft_rules(set()))
        self.assertIsNone(a.saved(None))
        self.assertIsNone(a.sets(None))
        self.assertIsNone(a.listening(None))
        self.assertEqual(a.saved("# Generated\n*filter\n:INPUT DROP [12:345]\nCOMMIT\n# Completed"), "*filter\n:INPUT DROP\nCOMMIT")

    def test_nothing_is_asked_for_that_is_not_in_use(self):
        kernel = self.enterContext(tempfile.TemporaryDirectory())
        def module(name, used):
            os.makedirs(os.path.join(kernel, name))
            with open(os.path.join(kernel, name, "refcnt"), "w", encoding="ascii") as f:
                f.write(f"{used}\n")
        built_in = os.path.join(kernel, "built-in")
        with mock.patch.object(a, "MODULES", kernel), mock.patch.object(a, "BUILT_IN", built_in):
            self.assertTrue(a.in_use("nf_tables"))  # nobody knows
            with open(built_in, "w", encoding="ascii") as f:
                f.write("kernel/net/ipv4/tcp_cubic.ko\n")
            self.assertEqual((a.in_use("nf_tables"), a.in_use("tcp_cubic"), a.has_sets()), (False, True, False))
            module("nf_tables", 40)
            module("ip_set", 1)
            module("ip_set_hash_ip", 0)
            self.assertEqual((a.in_use("nf_tables"), a.has_sets()), (True, False))
            module("ip_set_hash_net", 2)
            self.assertTrue(a.has_sets())

    def test_why_something_was_not_read(self):
        for args, why in (
            (("no-such-program",), "такой программы здесь нет"), (("sh", "-c", "echo; echo 'not permitted' >&2; echo more >&2; exit 1"), "not permitted"),
            (("false",), "ошибка без объяснений"), (("yes",), "список слишком длинный"),
        ):
            self.assertIsNone(a.lists(*args))
            self.assertEqual(a.WHY[args[0]], why)
        with mock.patch.object(a, "no_longer_than", lambda s, wait=a.no_longer_than: wait(0.05)):
            self.assertIsNone(a.lists("sleep", "5"))
        self.assertEqual(a.WHY["sleep"], "слишком долго")
        self.assertEqual((a.lists("sh", "-c", "echo fine"), "sh" in a.WHY), ("fine\n", False))

    def test_the_reason_is_said_once(self):
        watcher, fine = a.Watcher(self.enterContext(tempfile.TemporaryDirectory())), {"listen": [], "nft": {}}
        with mock.patch.object(a, "say") as say, mock.patch.dict(a.WHY, {"nft": "not permitted"}, clear=True):
            for seen in (fine, {**fine, "nft": None}, {**fine, "nft": None}, {"listen": None, "nft": None}, fine, fine):
                watcher.step(seen)
        self.assertEqual([c.args[0] for c in say.call_args_list], ["Не прочиталось: nft: not permitted.", "Не прочиталось: ss: ответ не разобрать; nft: not permitted.", "Теперь всё читается."])

    def test_iptables_by_the_name_that_can_be_followed(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        def program(name, prints):
            with open(os.path.join(folder, name), "w", encoding="ascii") as f:
                f.write(f"#!/bin/sh\n{prints}\n")
            os.chmod(os.path.join(folder, name), 0o755)
        with mock.patch.dict(a.ENV, {"PATH": folder}), mock.patch.dict(a.WHY, clear=True):
            self.assertEqual(a.iptables("ip4"), "")  # nobody has installed it
            os.symlink("/no/such/folder/iptables-save", os.path.join(folder, "iptables-save"))
            self.assertIsNone(a.iptables("ip4"))
            self.assertEqual(a.unread({"ip4": None}), "iptables-save: такой программы здесь нет")
            program("iptables-nft-save", ":")  # it has no rules, and that is an answer
            self.assertEqual((a.iptables("ip4"), a.iptables("ip6")), ("", ""))
            program("iptables-nft-save", "echo '*filter'; echo '-A INPUT -j DROP'")
            self.assertEqual(a.iptables("ip4"), "*filter\n-A INPUT -j DROP")
            program("iptables-nft-save", "echo 'not permitted' >&2; exit 1")
            self.assertEqual((a.iptables("ip4"), a.unread({"ip4": None})), (None, "iptables-nft-save: not permitted"))

    def test_a_server_without_iptables_or_without_nft(self):
        def look(*absent):
            def answer(name, *args):
                return None if name in absent else '{"nftables": []}' if "-j" in args and name == "nft" else "[]" if name == "ip" else ""
            with mock.patch.object(a, "in_use", lambda module: True), mock.patch.object(a, "has_sets", lambda: True), mock.patch.object(a, "lists", answer), mock.patch.object(a, "installed", lambda name: name not in absent):
                return a.look()
        every = {"iptables-save", "iptables-nft-save", "ip6tables-save", "ip6tables-nft-save"}
        seen = look(*every)
        self.assertEqual((seen["ip4"], seen["ip6"], seen["nft"], seen["no_nft"]), ("", "", {"list": [], "text": ""}, False))
        seen = look("nft")
        self.assertEqual((seen["ip4"], seen["nft"], seen["no_nft"]), ("", None, True))
        # Without the way outside everybody would seem to come from next door
        self.assertEqual((look("ss")["listen"], look("ip")["links"], look()["links"]), (None, None, []))

    def test_lists_of_ipset_without_what_changes_every_second(self):
        lines = ["create ban hash:ip family inet timeout 600"] + [f"add ban 10.0.{i >> 8}.{i & 255} timeout {i}" for i in range(400)]
        out = a.sets("\n".join(lines)).splitlines()
        self.assertEqual((out[0], out[1], out[-1], len(out)), (lines[0], "add ban 10.0.0.0", "more ban 100", 302))

    def test_what_is_too_long_to_send_is_left_out_by_name(self):
        noise = "\n".join(os.urandom(30).hex() for _ in range(3000))
        seen = {"listen": [], "ip4": "*filter", "ip6": "", "nft": {"list": [], "text": noise}, "ipset": noise}
        text = a.packed(seen)
        self.assertLessEqual(len(text), a.RULES_SENT_MAX)
        self.assertEqual(unpacked(text), {**seen, "nft": None, "ipset": None, "cut": ["ipset", "nft"]})

    def test_a_change_is_told_once_it_stays(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        watcher, web, own = a.Watcher(folder), ("tcp", "*", 80, "", ""), ("tcp", "*", 22, "", "")
        def told():
            with open(os.path.join(folder, "seen"), encoding="ascii") as f:
                return [x[2] for x in unpacked(f.read())["listen"]]
        self.assertEqual((watcher.step({"listen": [own, web]}), told()), (60, [22, 80]))
        # A container that starts anew is gone for a moment
        self.assertEqual((watcher.step({"listen": [own]}), told()), (15, [22, 80]))
        self.assertEqual((watcher.step({"listen": [own, web]}), told()), (60, [22, 80]))
        self.assertEqual((watcher.step({"listen": [own]}), watcher.step({"listen": [own]}), told()), (15, 60, [22]))
        # One that never settles is told all the same
        for port in range(1000, 1004):
            self.assertEqual((watcher.step({"listen": [("tcp", "*", port, "", "")]}), told()), (15, [22]))
        self.assertEqual((watcher.step({"listen": [web]}), told()), (60, [80]))

    def test_a_port_picked_at_random_for_a_moment_is_not_a_door(self):
        watcher = a.Watcher(self.enterContext(tempfile.TemporaryDirectory()))
        high, own = [("udp", "0.0.0.0", watcher.random_from + i, "", "") for i in range(3)], ("tcp", "*", 22, "", "")
        self.assertEqual(watcher.steady([own, high[0]]), [own])
        self.assertEqual(watcher.steady([own, high[1]]), [own])
        self.assertEqual(watcher.steady([own, high[1], high[2]]), [own, high[1]])

    def test_the_reading_part_passes_it_on_without_looking_inside(self):
        state, other = (self.enterContext(tempfile.TemporaryDirectory()) for _ in range(2))
        os.mkdir(os.path.join(state, "outbox"))
        path = os.path.join(other, "seen")
        reader = a.Reader(state, path)
        def passed(data=None):
            if data is not None:
                with open(path, "wb") as f:
                    f.write(data)
            reader.pass_on()
            names = [n for n in os.listdir(os.path.join(state, "outbox")) if n.startswith("r-")]
            self.assertLessEqual(len(names), 1)
            return names and json.loads(a.read_text(os.path.join(state, "outbox", names[0])))["net"]
        self.assertEqual(passed(), [])  # nothing there yet
        for bad in (b'","logins":[{"id":"x"}],"x":"', b"QUJD\n", b"", b"A" * (a.RULES_SENT_MAX + 1)):
            self.assertEqual(passed(bad), [])
        self.assertEqual(passed(b"QUJD"), "QUJD")
        self.assertEqual(passed(b"QUJE"), "QUJE")
        # A link to a file only this part may read
        os.unlink(path)
        os.symlink(os.path.join(state, "state.json"), path)
        self.assertEqual(passed(), "QUJE")


class ReportsTest(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())

    def names(self, kind):
        return sorted(n for n in os.listdir(self.folder) if n[0] == kind)

    def test_names_only_go_up_also_when_the_clock_is_set_back(self):
        ahead = int((time.time() + 3600) * 1e6)
        open(os.path.join(self.folder, f"h-{ahead:017d}.json"), "w").close()
        reports = a.Reports(self.folder)
        reports.put("h", {}), reports.put("h", {})
        self.assertEqual([int(n[2:19]) - ahead for n in self.names("h")], [0, 1, 2])

    def test_old_ones_make_room(self):
        old = int((time.time() - 31 * 86400) * 1e6)
        for n in (f"l-{old:017d}.json", "notes.txt"):
            open(os.path.join(self.folder, n), "w").close()
        reports = a.Reports(self.folder)
        for _ in range(65):
            reports.put("h", {})
        reports.put("l", {"logins": []})
        self.assertEqual((len(self.names("h")), len(self.names("l")), len(self.names("n"))), (60, 1, 1))


def shape(x):
    """The names in a report and how they nest, without what they hold."""
    if isinstance(x, dict):
        return {k: shape(v) for k, v in x.items()}
    return [shape(x[0])] if isinstance(x, list) and x and isinstance(x[0], dict) else None


class VersionsTest(unittest.TestCase):
    """samples/ holds reports of every version there has been. Atlas has to take them all: versions.test.ts there."""
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())

    def written(self, kind, report):
        a.Reports(self.folder).put(kind, report)
        with open(os.path.join(self.folder, max(n for n in os.listdir(self.folder) if n[0] == kind))) as f:
            return json.load(f)

    def test_every_report_says_which_version_wrote_it(self):
        for kind, report in (("h", {"health": {}}), ("l", {"logins": []}), ("r", {"net": "eA=="})):
            self.assertEqual(self.written(kind, report)["agent"], a.VERSION)

    def test_the_samples_of_this_version_look_like_what_it_writes(self):
        with open(os.path.join(HERE, "samples", f"v{a.VERSION}.json")) as f:  # none yet? A new version needs one
            state, logins, ports = json.load(f)
        t = a.cpu_times()
        now = self.written("h", {"health": a.health(t, t)})
        for x in (state, now):
            x["health"].update(units=None, disks=[])  # what is in them depends on the server
        self.assertEqual(shape(now), shape(state))
        read = a.Logins()
        read.take(5 * HOUR, 1, f"Accepted publickey for anna from 198.51.100.4 port 1 ssh2: ED25519 {KEY}")
        read.take(5 * HOUR, 1, "pam_unix(sshd:session): session closed for user anna")
        read.take(5 * HOUR, 2, "Failed password for root from 198.51.100.7 port 2 ssh2")
        whole = {}
        for r in read.reports():
            whole.update(r)
        self.assertEqual(shape(self.written("l", whole)), shape(logins))
        self.assertEqual(shape(self.written("r", {"net": "eA=="})), shape(ports))

    def test_what_waited_through_an_update_still_says_who_wrote_it(self):
        with mock.patch.object(a, "VERSION", a.VERSION - 1):
            before = self.written("l", {"logins": []})
        self.assertEqual((before["agent"], self.written("l", {"logins": []})["agent"]), (a.VERSION - 1, a.VERSION))


class Plain:
    """In place of TLS: the attacks below come after it anyway."""
    def wrap_socket(self, raw, server_hostname):
        return raw.dup()


class Answers(http.server.BaseHTTPRequestHandler):
    """A stand-in for Atlas. `mode` is a number to answer with, or what a hacked one might do."""
    mode, got, sent, called = 204, [], 0, []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        cls = type(self)
        cls.got.append((self.path, self.headers["Host"], self.headers["Authorization"], json.loads(body)))
        with contextlib.suppress(OSError):
            if cls.mode == "redirect":
                self.send_response(307)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/admin")
                self.end_headers()
            elif cls.mode == "endless":
                self.send_response(200)
                self.end_headers()
                while cls.sent < 50 << 20:
                    self.wfile.write(b"x" * 65536)
                    cls.sent += 65536
            elif cls.mode == "drip":
                for c in b"HTTP/1.1 200 OK":
                    self.wfile.write(bytes([c]))
                    time.sleep(0.4)
            elif cls.mode == "nonsense":
                self.wfile.write(b"\x00" * 500)
            else:
                self.send_response(cls.mode)
                self.end_headers()

    def do_GET(self):
        type(self).called.append(self.path)

    def log_message(self, *args):
        pass


class SenderTest(unittest.TestCase):
    def setUp(self):
        self.outbox, self.own = (self.enterContext(tempfile.TemporaryDirectory()) for _ in range(2))
        Answers.mode, Answers.got, Answers.sent, Answers.called = 204, [], 0, []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answers)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.atlas = a.Atlas("atlas.test", "127.0.0.1", "k" * 43, self.server.server_port, Plain())
        self.reports = a.Reports(self.outbox)

    def sender(self):
        return a.Sender(self.outbox, self.own, self.atlas)

    def went(self, sender, times=20):
        out = []
        for _ in range(times):
            out.append(quietly(sender.step)[0])
            if not out[-1]:
                break
        return out

    def test_logins_go_first_and_nothing_goes_twice(self):
        self.reports.put("h", {"n": 1}), self.reports.put("l", {"n": 2}), self.reports.put("h", {"n": 3}), self.reports.put("l", {"n": 4})
        self.assertEqual(self.went(self.sender()), [True] * 4 + [False])
        self.assertEqual([g[3]["n"] for g in Answers.got], [2, 4, 1, 3])
        self.assertEqual(Answers.got[0][:3], (a.PATH, "atlas.test", "Bearer " + "k" * 43))
        self.assertEqual(self.went(self.sender()), [False])  # nor after a restart
        self.reports.put("l", {"n": 5})
        self.assertEqual(self.went(self.sender()), [True, False])

    def test_waits_out_a_silent_atlas_and_leaves_out_what_it_will_never_take(self):
        self.reports.put("l", {"n": 1}), self.reports.put("l", {"n": 2})
        sender = self.sender()
        for mode in (401, 403, 429, 500, 502, "nonsense"):
            Answers.mode = mode
            self.assertEqual(self.went(sender), [None], mode)
        self.assertEqual({g[3]["n"] for g in Answers.got}, {1})
        Answers.mode = 400
        self.assertEqual(self.went(sender), [True, True, False])
        self.server.shutdown(), self.server.server_close()
        self.reports.put("l", {"n": 3})
        self.assertEqual(self.went(sender), [None])

    def test_never_says_that_a_report_waits_when_it_was_left_out(self):
        for mode in (400, 413, 422):
            self.reports.put("l", {})
            Answers.mode = mode
            went, said = quietly(self.sender().step)
            self.assertTrue(went)
            self.assertNotIn("копятся", said)
        self.assertIn("не понял", said)

    def test_says_only_what_is_new(self):
        self.reports.put("l", {})
        sender = self.sender()
        Answers.mode = 401
        self.assertIn("не знает этот ключ", quietly(sender.step)[1])
        self.assertEqual(quietly(sender.step)[1], "")
        Answers.mode = 204
        self.assertIn("принимает отчёты", quietly(sender.step)[1])

    def test_a_link_in_place_of_a_report_is_not_followed(self):
        os.symlink("/etc/passwd", os.path.join(self.outbox, "l-00000000000000001.json"))
        with self.assertRaises(OSError):
            quietly(self.sender().step)
        self.assertEqual(Answers.got, [])

    def test_a_hacked_atlas_gets_nowhere(self):
        for mode, answer in (("redirect", 307), ("endless", 200)):
            Answers.mode = mode
            self.assertEqual(self.atlas.post(b"{}"), answer)
        time.sleep(0.2)
        self.assertEqual(Answers.called, [])
        self.assertLess(Answers.sent, 20 << 20)  # what the system had taken in before the line was cut; none of it was read
        Answers.mode, t = "drip", time.monotonic()
        with self.assertRaises(TimeoutError):
            self.atlas.post(b"{}", seconds=1)
        self.assertLess(time.monotonic() - t, 1.5)


class TryOutTest(unittest.TestCase):
    def test_without_a_sandbox_it_says_so(self):
        """Here, outside systemd, nothing holds: the check has to notice."""
        with tempfile.TemporaryDirectory() as reports:
            for who, sure in (("read", "выйти в сеть"), ("rules", "выйти в сеть или к другой программе; увидеть /var/lib; увидеть /etc/passwd"), ("send", "подключиться не к Атласу; подключиться другим способом; запустить другую программу; изменить чужие отчёты")):
                ok, said = quietly(a.try_out, who, reports)
                self.assertFalse(ok)
                self.assertIn(sure, said)
            self.assertEqual(os.listdir(reports), [])


class JournalTest(unittest.TestCase):
    def test_only_the_journal_of_this_machine_counts(self):
        with tempfile.TemporaryDirectory() as root:
            def put(path, text=""):
                os.makedirs(os.path.dirname(f"{root}/{path}"), exist_ok=True)
                with open(f"{root}/{path}", "w", encoding="ascii") as f:
                    f.write(text)
            self.assertFalse(a.journal_is_open(root))
            put("etc/machine-id", "aaaa\n")
            put("var/log/journal/bbbb/system.journal")  # of the server this one was copied from
            self.assertFalse(a.journal_is_open(root))
            put("run/log/journal/aaaa/system.journal")
            self.assertTrue(a.journal_is_open(root))
            if os.getuid():  # root may read everything
                os.chmod(f"{root}/run/log/journal/aaaa/system.journal", 0)
                self.assertFalse(a.journal_is_open(root))


class ServicesTest(unittest.TestCase):
    def text(self, name):
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            return f.read()

    def set_to(self, part, name):
        return re.findall(rf"^{name}=(.*)$", self.text(f"atlas-agent-{part}.service"), re.M)

    def test_the_only_address_allowed_is_that_of_atlas(self):
        text = self.text("atlas-agent-send.service")
        address = re.search(r"ATLAS_ADDRESS=(\S+)", text)[1]
        self.assertEqual(re.findall(r"^IPAddress\w+=.*", text, re.M), [f"IPAddressAllow={address}", "IPAddressDeny=any"])
        socket.inet_aton(address)

    def test_only_the_part_for_the_firewall_has_a_right_of_root_and_only_one(self):
        for part, right, talks in (("read", "", ["AF_UNIX"]), ("rules", "CAP_NET_ADMIN", ["AF_NETLINK"]), ("send", "", ["AF_INET"])):
            self.assertEqual((self.set_to(part, "CapabilityBoundingSet"), self.set_to(part, "AmbientCapabilities")), ([right], [right] if right else []), part)
            self.assertEqual((self.set_to(part, "NoNewPrivileges"), self.set_to(part, "User")), (["yes"], [f"atlas-agent-{part}"]))
            self.assertEqual(self.set_to(part, "RestrictAddressFamilies"), talks)

    def test_each_closed_part_has_an_empty_root_of_its_own(self):
        # systemd makes folders in it for one part, and the try-out of the other would take them for those of the server
        [rules], [send] = self.set_to("rules", "RootDirectory"), self.set_to("send", "RootDirectory")
        self.assertNotEqual(rules, send)
        made = re.search(r"^install -d -m 755 (.+)$", self.text("install.sh"), re.M)[1].replace("$PROGRAM", "/usr/local/lib/atlas-agent")
        self.assertEqual(set(re.findall(r'"([^"]+)"', made)), {"/usr/local/lib/atlas-agent", rules, send})


if __name__ == "__main__":
    unittest.main()
