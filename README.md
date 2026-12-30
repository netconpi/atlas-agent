# Atlas agent

A small program that runs on a server and tells Atlas how the server is doing, who has logged in, and who can get in: every open port and every rule of the firewall.

It only talks. Atlas has no way to give it commands, settings or updates: of every answer the agent reads one number, "taken" or "not taken", and nothing else. So whoever breaks into Atlas gets no further, see [If someone breaks in](#if-someone-breaks-in).

## Set it up

Atlas has to let the address of the server in first. Then open the server in Atlas and press «Подключить сбор»: the popup leads through these steps and gives out the key. On the server, run these one after another:

```bash
curl -fsSLO https://github.com/netconpi/atlas-agent/releases/latest/download/get.sh
```

```bash
sudo bash get.sh
```

The first downloads a small script. The second fetches the latest release, checks its signature and installs it.

- `sudo` means "as administrator" and asks for your password on that server. Installing takes such rights. The agent doesn't keep them.
- **The installer asks for the key.** Copy it in the popup, paste it with `Ctrl+Shift+V` and press Enter. Neither the password nor the key shows on the screen while you type.
- **It's done** when the installer says «Готово: Атлас принял первый отчёт». The popup says so too.

> These commands never change, and Atlas offers no button to copy them. If it ever shows you others, don't run them: someone has broken into it.

The server needs systemd 247, Python 3.8 and OpenSSH 8.2 or newer, which Ubuntu 22.04 and Debian 11 have, and a way out to github.com. To read the firewall it also needs the program `nft`. If that is missing, the installer names the command that adds it.

This agent reports to one Atlas only: its address is written in `atlas-agent-send.service`. For another one, change it there and make releases of your own.

## What it tells

| What | When |
|---|---|
| How busy the processor, the memory and the disks are, and how long programs wait for them | Every minute |
| Which services have failed or can't start, which ones run, how many containers there are | Every minute |
| The system and its version, when the server was started, whether it needs a restart or has run out of memory | Every minute |
| Logins over SSH and SFTP: the name, the address, by key or by password, which key, and when they left | At once |
| Failed tries to log in: how many in an hour | Every ten minutes |
| Open ports: the number, the address and which service waits there | After a change, usually within a minute and a half, and once an hour anyway |
| Every rule of the firewall, word for word, with the remarks beside it: «офис» | The same |

Out of the last two Atlas works out who can reach which port: it follows a visitor through the rules the way Linux does. Where that depends on something nobody can know beforehand, the time of day for example, it says so.

In Atlas only administrators see logins, addresses and rules. Everyone who can open the map sees the state, and how far each port is open.

If Atlas is away, reports wait on the server and go out later: logins for 30 days, the state for an hour, and of the ports and rules the latest.

**It never sends** passwords, contents of files, what people do after logging in, or the names used in failed tries. People type a password in place of the name by mistake, so those are only counted.

**It doesn't see:**

- remote desktop (RDP), the console at the hoster, `sudo`, `docker exec`, SSH inside a container, or visits to the sites;
- what stands in front of the server: a firewall or a router at the hoster. A port that is open here may still be closed there;
- whom a program turns away by itself. Traefik, for example, has a list of addresses of its own: the port is open to everyone, the sites behind it are not.

## Когда отчёты не доходят

Look at what the agent says about itself, on the server where it runs:

```bash
sudo journalctl -n 30 -u 'atlas-agent-*'
```

`journalctl` shows the journal of the server: what its programs have written down. `-n 30` is the last 30 lines, `-u` the name of a service. The star stands for all three parts of the agent.

| It says | What to do |
|---|---|
| «Атлас принимает отчёты» | All is well |
| «Атлас не узнал ключ», «Атлас не знает этот ключ» | A newer key has been given out, or someone pressed «Отключить». Take a new key in the server's card and run `sudo atlas-agent-update` |
| «Атлас не принимает отчёты с адреса этого сервера» | Either the address is not let in yet: the owner of Atlas adds it to its list. Or the server has moved to another address: then its card says «Ключом этого сервера пользуется кто-то ещё», and a new key helps. If nobody has moved it, find out who has the key |
| «Атлас пока не отвечает», «Атлас не берёт отчёт (…)» | Check that Atlas opens in a browser. If it does, the way to it is closed: see [the check below](#is-the-way-to-atlas-open). Nothing is lost meanwhile |
| «Атлас не берёт отчёт (… certificate …)» | The clock of the server is wrong (`date`), or its list of certificates is old: `sudo apt install ca-certificates` |
| «По этому адресу нет Атласа» | Atlas is stopped or has been deployed without the address for agents. |
| «Атлас не понял отчёт» | The agent is newer than Atlas, or one of them has a mistake. The server's card says which. Update Atlas. It has kept the reports with logins and reads them by itself after that |
| «Атлас не берёт такой отчёт, и он пропущен» | The report was damaged or too long. The next ones go on as usual |
| «Не скачалось» | The server can't reach github.com, or there is no such version. Nothing has changed |
| «Подпись не сошлась» | The release isn't signed by the owner of the agent. **Don't install it.** Nothing has changed |
| «Последний выпуск … старше того, что здесь стоит» | GitHub offers an old release as the latest. Find out why before you go on |
| «Это не ключ» | Copy it again with the button «Скопировать ключ». It has 43 characters |
| «Защита на этом сервере не держит … Удалось: …» | The server didn't stop the agent from doing what follows «Удалось», so the agent refuses to run there. **Don't get around it.** This happens on cheap virtual servers that share one kernel (OpenVZ, LXC). Such a server can't have the agent |
| «Журнал сервера закрыт для агента» | The server keeps no journal, so logins can't be seen. In `/etc/systemd/journald.conf` there must be no `Storage=none` |
| «Нужен systemd 247…», «Нужен Python 3.8…», «нет systemd» | The system is too old for the agent. Update the system first |
| Nothing at all | The agent isn't installed, or isn't running: `systemctl status atlas-agent-read atlas-agent-rules atlas-agent-send` |

When an installation fails, or you stop it with `Ctrl+C`, the installer puts everything back: the version before it, or nothing at all.

### When the card doesn't say who can get in

The state comes, but nothing about ports, or «Не видно, кто может зайти»:

| The card says | What to do |
|---|---|
| «Агент на сервере старой версии» | It is from before it could read the firewall. Press «Обновить агента» |
| «На сервере нет программы nft» | `sudo apt install nftables`. The agent notices it within a minute |
| «Правила firewall на этом сервере не прочитались» | Look for «Не прочиталось» in `sudo journalctl -n 30 -u atlas-agent-rules`. After it stands which program failed, and what it said |
| «О портах и правилах firewall агент пока не рассказал» | The part for the firewall has only just started, or is off. Switch it on: `sudo systemctl enable --now atlas-agent-rules` |
| «…старого вида (iptables-legacy)» | The server keeps its rules the way Linux did before `nft`. Reading those takes more rights than the agent has. Everything else works |
| «…внутри сетевого моста», «Правил firewall слишком много» | Atlas can't work out such rules. It still lists the open ports |

### Is the way to Atlas open?

On the server with the agent:

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://atlas-agent.ntc.ad/
```

`404` means that the way is open. That address answers only agents, so everything else is "not found". `000` means that nothing answers: a firewall on the way, or Atlas's server is off.

## Update or remove

**Update:** `sudo atlas-agent-update`, and Enter when it asks for the key: the old one stays. Nothing updates by itself. Atlas only shows that a newer version is out. If the new version doesn't start, the old one comes back. In between, the server is silent for a minute at the most, and no login is lost. Version 2 doesn't have this command yet: run the two from [Set it up](#set-it-up) once.

**Go back:** `sudo atlas-agent-update 3` installs that very version, counting from 3, the first one released here.

**Give it a new key:** `sudo atlas-agent-update`, and paste the key.

**Remove:** `sudo bash /usr/local/lib/atlas-agent/uninstall.sh`. It leaves nothing behind. Then press «Отключить» in the server's card, so that its key stops working. Logins that Atlas already has stay in its journal.

**Leave the firewall out:** `sudo systemctl disable --now atlas-agent-rules` switches off the part that reads it. State and logins go on as before. `sudo systemctl enable --now atlas-agent-rules` switches it on again, and so does an update.

## Versions

Every report says which version of the agent wrote it. The server's card shows the version, and administrators see there when a newer one is out. An update that can wait is no alarm. One that can't is: «Агента пора обновить».

| What meets what | What happens |
|---|---|
| An old agent, a new Atlas | Works from version 2 on. Version 1 is taken too, but says nothing of ports, and the card asks for an update |
| A new agent, an old Atlas | What is only added is ignored. A report in another format is refused, and the card says that Atlas has to be updated. Reports with logins are kept and read after that |
| Reports that waited through an update | They still say who wrote them, and don't put the version in the card back |
| An agent put back to the version before | The card shows that version with the next report |

An Atlas from before 2026-12-30 doesn't keep what it can't read: it loses such a report. So **Atlas is updated first, then the agents.**

## How it is built

```
┌─ the server ──────────────────────────────────────┐
│                                                   │
│   atlas-agent-rules                               │
│   sees ports and rules                            │
│   can't connect anywhere                          │
│          │                                        │
│          ▼ file                                   │
│   atlas-agent-read         atlas-agent-send       │        ┌───────┐
│   sees state, logins ───▶  sees only reports  ────┼──────▶ │ Atlas │
│   has no network    folder and the key            │ HTTPS  └───────┘
│                                                   │
└───────────────────────────────────────────────────┘
```

The three parts are services: programs that systemd, the part of Linux that starts everything, starts with the server and keeps running. None of them runs as an administrator, and only the first has [one right](#the-one-right) of theirs. What each may do is written in its `.service` file, and the system enforces that from the outside, whatever the program tries.

**Before every start each part tries to break out:** to write into the system, become an administrator, read the key or passwords, get to Docker, connect somewhere else. If a single try succeeds, it doesn't start. So the limits are proven on every server, not assumed.

### The one right

Linux shows the rules of its firewall only to those who may also change them: the right is called `CAP_NET_ADMIN`, and there is none just for looking. So `atlas-agent-rules` could, by its rights, open the firewall or cut the server off from the network. It never does: it only starts programs that list, `nft`, `iptables-save`, `ipset`, `ss` and `ip`. To keep it that way, everything else is taken from it:

- Nobody can send it anything. It can't connect to another machine or to a program on the server, and nobody can connect to it.
- It sees the installed programs and the lists they print, but no files, keys or logins.
- It leaves one file. The reading part passes that on without looking inside.

If that is still too much for some server, [leave the firewall out](#update-or-remove) there.

### If someone breaks in

| They have got into | They can | They can't |
|---|---|---|
| Atlas | Read what was reported, also which addresses your servers let in, and show you wrong numbers | Do anything on your servers: the agent takes nothing from there |
| The key of a server | Nothing, unless they are on that very server: another address is refused, and the card says that it was tried | Read anything in Atlas, or report about other servers |
| GitHub, or the account with this repository | Fool a server that gets its **first** agent: `get.sh` comes from there too | Change an agent that is there already: an update needs the signature, and the key for it isn't on GitHub |
| The key releases are signed with, and GitHub | Give out a false update to whoever runs one | Install it by themselves: somebody has to start every update |
| The server, as an ordinary user | Nothing new. The agent opens no port, and only an administrator can read the key and the reports | Make up a login: only lines of the server's own SSH count |
| The server, as administrator | Switch the agent off or make it lie about this one server. Atlas notices silence after 5 minutes | Take back logins already sent, or get into Atlas or another server this way |

### What each limit is for

All three parts:

| Lines in the `.service` file | What they prevent |
|---|---|
| `NoNewPrivileges`, `CapabilityBoundingSet=` (empty but for [the one right](#the-one-right)), `RestrictSUIDSGID` | Becoming an administrator, also by way of `sudo` |
| `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `UMask` | Changing anything on the server. Each part writes to a folder of its own and nowhere else |
| `PrivateDevices`, `ProtectKernel…`, `ProtectControlGroups`, `ProtectClock`, `ProtectHostname`, `ProtectProc` | Touching disks directly, the settings of the system and its clock, or looking at other people's programs |
| `SystemCallFilter`, `SystemCallArchitectures`, `RestrictNamespaces`, `RestrictRealtime`, `LockPersonality`, `MemoryDenyWriteExecute` | Asking the kernel for what the agent never needs, which is how most break-outs begin |
| `CPUQuota`, `MemoryMax`, `TasksMax`, `Nice` | Getting in the way: a quarter of one core and 96 MB at the most, 192 MB for the part with the firewall, even if it goes mad |
| `ExecStartPre=… try-out` | Running without all of the above |

Only the part for the firewall:

| Lines | Why |
|---|---|
| `AmbientCapabilities=CAP_NET_ADMIN` | [The one right](#the-one-right) |
| `RestrictAddressFamilies=AF_NETLINK`, `IPAddressDeny=any` | It stands in the network of the server, or it would see no rules. But it can only ask the kernel, the core of the system, and connect to nobody |
| `RootDirectory=`, `BindReadOnlyPaths=` | Its root folder is an empty one. Of the server it sees only the installed programs, and the list of what is built into the kernel. Without that list it would start a firewall on a server that has none, just by asking for its rules |
| `User=atlas-agent-rules`, `Group=atlas-agent-read`, `RuntimeDirectory=` | Nobody can log in as this user. The group lets the reading part fetch what was found, and nobody else |
| `OOMPolicy=continue` | When a list is too long for its memory, only the program that prints it is stopped |

Only the reading part:

| Lines | Why |
|---|---|
| `PrivateNetwork=yes`, `RestrictAddressFamilies=AF_UNIX` | It sees the most, so it has no network at all |
| `InaccessiblePaths=` | Docker, whose door leads to the rights of an administrator; the key; and `/run/user`. The `AF_UNIX` socket it needs to ask systemd what is running can also reach `systemd-logind`, which could otherwise be asked to start a helper for this user outside the sandbox — with its own network. With no way into `/run/user`, logind has nothing to hand over, and the try-out refuses to start the part if that way is ever open again |
| `User=atlas-agent-read`, `SupplementaryGroups=systemd-journal` | Nobody can log in as this user. The group lets it read the journal, where logins are |

Only the sending part:

| Lines | Why |
|---|---|
| `IPAddressDeny=any`, `IPAddressAllow=185.171.83.162` | It can connect to Atlas and to nobody else, not even within the server |
| `RootDirectory=`, `BindReadOnlyPaths=` | Its root folder is an empty one. It sees installed programs, certificates and finished reports. The rest of the server doesn't exist for it |
| `DynamicUser=yes`, `LoadCredential=token:…` | Its user exists only while it runs, and systemd hands it the key. The file with the key stays closed |
| `clone`, `fork`, `vfork` in `SystemCallFilter`, `TasksMax=2` | It can't start another program |

**One exception, only on the server Atlas runs on.** Docker replaces the address of Atlas there before `IPAddressAllow` looks at it, so a file in `atlas-agent-send.service.d/` lets through the internal network where Atlas stands. Its owner puts it there by hand, and updates leave it alone. The sending part could reach the other sites in it, and nothing beyond.

### What is where on a server

| Path | What it is |
|---|---|
| `/usr/local/lib/atlas-agent/` | The program, and two empty folders: the roots of the sending part and of the one for the firewall |
| `/usr/local/sbin/atlas-agent-update` | `get.sh`: downloads a release, checks it and installs it. Runs only when you start it |
| `/etc/atlas-agent/token` | The key. Only an administrator can read it |
| `/etc/systemd/system/atlas-agent-read.service`, `atlas-agent-rules.service`, `atlas-agent-send.service` | What each part is and what it may do |
| `/etc/systemd/system/atlas-agent-send.service.d/` | The exception above, only on the server with Atlas |
| `/run/atlas-agent-rules/seen` | Ports and rules as they were last seen, packed |
| `/var/lib/atlas-agent-read/` | Finished reports, readable text: look at them if you want to know what exactly is sent. Only the ports and rules are packed |
| `/var/lib/private/atlas-agent-send/` | What has been sent already |

## Changing the agent

- **It uses only Python's standard library**, so there is nothing to download and nobody else's code to trust.
- **Tests:** `python3 -B -m unittest`. Try the installer itself on a throwaway virtual machine, not on a server someone needs.
- **What a report may contain** is written twice and must agree: `health()` and `Logins` in `atlas_agent.py` with `ReportSchema` in Atlas, and `look()` with `SeenSchema` there. When you add something, make it optional in Atlas and deploy that first. Raise `v` only when an older Atlas would misread the report.
- **What the rules mean** is worked out in Atlas, not here. A better answer there needs no new agent.
- **Raise `VERSION` with every change,** and put reports of the new version into `samples/`. Atlas needs a copy of them, and `AGENT_NOW` raised. Deploy it first, and never change those of the old ones: the tests of both sides fail when an agent that is out there would no longer be understood.
- **Raise `AGENT_MIN`** there only when Atlas can no longer do without something older agents don't tell.
- **If Atlas moves,** change its name and address in `atlas-agent-send.service` (the address stands in two lines) and make a release.

## Releases

Releases are signed with a key that is on the owner's own computer only. Its open half is in the line `SIGNER=` of `get.sh`. Keep a copy of the key and its password somewhere safe: without them no installed agent takes an update any more, and `get.sh` has to be run anew on every server.

1. Raise `VERSION`, commit, and run `./release.sh`. It runs the tests, builds, and puts a draft on GitHub that nobody else sees.
2. On your own computer, download `atlas-agent.tar.gz` from the draft. In the folder where it is:

   ```bash
   ssh-keygen -Y sign -f ~/.ssh/atlas-agent-release -n atlas-agent-release atlas-agent.tar.gz
   ```

   This makes `atlas-agent.tar.gz.sig`. Press the pencil on the draft, add that file and save. Don't publish there.
3. Run `./release.sh --publish`. It checks the signature the way every server will, and only then publishes.
