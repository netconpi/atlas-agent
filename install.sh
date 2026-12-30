#!/usr/bin/env bash
# Puts the Atlas agent that lies beside this file on the server, in place of the one that is there. get.sh downloads it, checks
# it and runs this. Takes no options, downloads nothing and asks for one thing: the key from Atlas. What it puts where: README.md
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

PROGRAM=/usr/local/lib/atlas-agent
CONFIG=/etc/atlas-agent
UNITS=/etc/systemd/system
UPDATE=/usr/local/sbin/atlas-agent-update
SENT=/var/lib/private/atlas-agent-send/sent.json
# In the order they start: a later one needs what an earlier one leaves it
PARTS=(atlas-agent-read atlas-agent-rules atlas-agent-send)
FILES=("$PROGRAM" "$CONFIG" "$UPDATE")
for p in "${PARTS[@]}"; do FILES+=("$UNITS/$p.service"); done

stop() { printf '\n%s\n' "$@" >&2; exit 1; }
step() { printf '\n%s\n' "$1"; }

# ---------- does it fit this server ----------

[[ $# -eq 0 ]] || stop "У установщика нет настроек. Запустите его без них: sudo $0"
[[ $EUID -eq 0 ]] || stop "Нужны права администратора. Запустите так: sudo $0"
exec 9< install.sh && flock -n 9 || stop "Установщик уже работает в другом окне. Дождитесь, пока он закончит."
[[ -d /run/systemd/system ]] || stop "На этом сервере нет systemd, а агент работает только с ним."
version=$(systemctl --version | sed -n '1s/^systemd \([0-9]*\).*/\1/p')
[[ ${version:-0} -ge 247 ]] || stop "Нужен systemd 247 или новее, здесь ${version:-неизвестный}. Подойдут Ubuntu 22.04, Debian 11 и новее."
/usr/bin/python3 -I -c 'import ssl, sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null || stop "Нужен Python 3.8 или новее в /usr/bin/python3."
getent group systemd-journal >/dev/null || stop "На этом сервере нет группы systemd-journal: агент не сможет читать журнал входов."

# ---------- the key ----------

ask="Вставьте ключ из Атласа и нажмите Enter. Сам ключ на экране не появится, так и должно быть: "
if [[ -s $CONFIG/token ]]; then
  echo "Агент здесь уже стоит, обновляю его."
  ask="Если Атлас выдал новый ключ, вставьте его. Если нет, просто нажмите Enter: "
fi
for try in 1 2 3; do
  read -rsp "$ask" key || key=
  echo
  key=$(printf '%s' "$key" | tr -d '[:space:]')
  [[ -z $key && -s $CONFIG/token ]] && break
  [[ $key =~ ^[A-Za-z0-9_-]{43}$ ]] && break
  [[ $try -lt 3 ]] || stop "Ключ так и не подошёл, ничего не установлено."
  echo "Это не ключ: в нём 43 латинских буквы, цифры, знаки «-» и «_». Скопируйте его кнопкой в Атласе."
done

# ---------- put everything in place; if anything goes wrong, as it was before ----------

saved=$(mktemp -d)
for f in "${FILES[@]}"; do if [[ -e $f ]]; then cp -a --parents "$f" "$saved"; fi; done
undo() {
  trap - EXIT
  for p in "${PARTS[@]}"; do systemctl disable --now --quiet "$p" 2>/dev/null || true; done
  if [[ -e $saved$PROGRAM ]]; then
    # One by one, and only what is ours: copying all of $saved onto / would give / the permissions of $saved
    for f in "${FILES[@]}"; do
      rm -rf "$f"
      if [[ -e $saved$f ]]; then cp -a "$saved$f" "$f"; fi
    done
    systemctl daemon-reload
    for p in "${PARTS[@]}"; do if [[ -e $UNITS/$p.service ]]; then systemctl enable --now --quiet "$p" || true; fi; done
    # A version from before there was a part for the firewall has no use for its user and its reports
    if [[ ! -e $UNITS/atlas-agent-rules.service ]]; then userdel atlas-agent-rules 2>/dev/null || true; rm -f /var/lib/atlas-agent-read/outbox/r-*.json; fi
    echo "Прежняя версия агента возвращена на место." >&2
  else
    bash ./uninstall.sh >/dev/null
    echo "Агент убран, на сервере ничего не осталось." >&2
  fi
  rm -rf "$saved"
}
trap undo EXIT

step "Ставлю агента…"
# First the old one has to fall silent: a refusal of its old key would pass below for an answer to the new one
for p in "${PARTS[@]}"; do systemctl stop "$p" 2>/dev/null || true; done
sleep 1
for u in atlas-agent-read atlas-agent-rules; do
  getent passwd "$u" >/dev/null || useradd --system --no-create-home --home-dir / --shell /usr/sbin/nologin "$u"
done
install -d -m 700 "$CONFIG"
if [[ -n $key ]]; then (umask 077 && printf '%s\n' "$key" > "$CONFIG/token.new") && mv "$CONFIG/token.new" "$CONFIG/token"; fi
# The empty folders two of the parts take for their root. What systemd has made in them to hang things on is begun anew
if [[ -d $PROGRAM ]]; then find "$PROGRAM" -mindepth 1 -xdev -type d -empty -delete; fi
install -d -m 755 "$PROGRAM" "$PROGRAM/root-rules" "$PROGRAM/root-send"
install -m 644 atlas_agent.py "$PROGRAM/agent.py"
install -m 644 uninstall.sh "$PROGRAM/uninstall.sh"
install -m 755 get.sh "$UPDATE"
install -m 644 "${PARTS[@]/%/.service}" "$UNITS/"
systemctl daemon-reload
systemctl reset-failed "${PARTS[@]}" 2>/dev/null || true
systemctl enable --quiet "${PARTS[@]}"

step "Проверяю защиту: агент пробует выйти за отведённые ему пределы…"
since=$(date +%s)
said() { journalctl --quiet --output=cat --since="@$since" "${PARTS[@]/#/--unit=}" | grep -E "$1" || true; }
for p in "${PARTS[@]}"; do
  systemctl restart "$p" 2>/dev/null || {
    sleep 1
    stop "Агент не запустился:" "$(said 'Защита|Журнал|Удалось' | sort -u | grep . || systemctl status --no-pager --lines=15 "$p" 2>&1)" ""
  }
done
sleep 1
said 'Проверка защиты' | sort -u
trap - EXIT
rm -rf "$saved"

# ---------- has Atlas taken the first report ----------

step "Жду, пока Атлас примет первый отчёт…"
answer=
for _ in $(seq 30); do
  answer=$(/usr/bin/python3 -I -c 'import json, sys; s = json.load(open(sys.argv[1])); print(s["answer"] if s["at"] >= int(sys.argv[2]) else "")' "$SENT" "$since" 2>/dev/null || true)
  [[ $answer == 204 || $answer == 401 || $answer == 403 || $answer == 422 ]] && break
  sleep 2
done
case $answer in
  204) step "Готово: Атлас принял первый отчёт. Состояние, порты и входы видны в карточке сервера в Атласе." ;;
  401) stop "Атлас не узнал ключ. Агент стоит, но отчёты не принимаются." "Получите новый ключ в карточке сервера и запустите установщик ещё раз." ;;
  403) stop "Атлас не принимает отчёты с адреса этого сервера. Агент стоит и будет пробовать дальше." "Что проверить, написано на https://github.com/netconpi/atlas-agent, раздел «Когда отчёты не доходят»." ;;
  422) stop "Атлас не понял отчёт этого агента. Скорее всего, агент новее Атласа." "Обновите Атлас. Отчёты о входах он уже сохраняет и прочитает потом." ;;
  *) stop "Атлас пока не отвечает. Агент стоит, отчёты копятся и уйдут, когда он ответит." "Что проверить, написано на https://github.com/netconpi/atlas-agent, раздел «Когда отчёты не доходят»." ;;
esac
if ! command -v nft >/dev/null; then
  step "Одного здесь не хватает: программы nft, которая показывает правила firewall. Без неё Атлас не скажет, кто может зайти."
  echo "Её ставит команда:  sudo apt install nftables"
fi
echo
echo "Что делает агент:   journalctl -u 'atlas-agent-*'"
echo "Обновить его:       sudo atlas-agent-update"
echo "Удалить его:        sudo bash $PROGRAM/uninstall.sh"
