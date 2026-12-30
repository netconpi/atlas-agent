#!/usr/bin/env bash
# Takes the Atlas agent off this server, with its key and everything it kept:   sudo bash /usr/local/lib/atlas-agent/uninstall.sh
set -euo pipefail
main() { # read whole before it starts: this file goes too
  [[ $EUID -eq 0 ]] || { echo "Нужны права администратора. Запустите так: sudo bash $0" >&2; exit 1; }
  for p in atlas-agent-{send,rules,read}; do systemctl disable --now --quiet "$p" 2>/dev/null || true; done
  rm -rf /etc/systemd/system/atlas-agent-{read,rules,send}.service /etc/systemd/system/atlas-agent-send.service.d \
    /usr/local/lib/atlas-agent /usr/local/sbin/atlas-agent-update /etc/atlas-agent /var/lib/{,private/}atlas-agent-{read,send}
  for u in atlas-agent-{rules,read}; do userdel "$u" 2>/dev/null || true; done
  systemctl daemon-reload
  systemctl reset-failed atlas-agent-{read,rules,send} 2>/dev/null || true
  echo "Агент удалён. Чтобы его ключ больше не принимался, нажмите «Отключить» в карточке сервера в Атласе."
  exit
}
main
