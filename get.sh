#!/usr/bin/env bash
# Puts the Atlas agent on this server or brings a newer one:   sudo bash get.sh
# Once installed it stays there as a command:                  sudo atlas-agent-update
# A certain version, also an older one:                        sudo atlas-agent-update 3
#
# Downloads a release from GitHub, checks who has signed it, and only then runs the installer inside. Nothing starts this
# by itself, and Atlas has no part in it.
set -euo pipefail

RELEASES=https://github.com/netconpi/atlas-agent/releases
# Whoever holds the other half of this key can make a release. It is not on GitHub: getting in there is not enough
SIGNER='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAc2QIZgZuRxL1qDmeOWeTRWf+TNIAK6s2UhA1qut4cI'

stop() { printf '\n%s\n' "$@" >&2; exit 1; }

main() {
  local want=${1:-} installed=/usr/local/lib/atlas-agent/agent.py now= from new f
  [[ $# -le 1 && $want =~ ^([1-9][0-9]{0,3})?$ ]] || stop "Можно указать только номер версии, например: sudo atlas-agent-update 3"
  [[ $EUID -eq 0 ]] || stop "Нужны права администратора. Запустите так: sudo bash $0"
  [[ -n $SIGNER ]] || stop "В этом файле нет ключа, которым подписаны выпуски. Возьмите его со страницы $RELEASES"
  for f in curl tar ssh-keygen; do command -v "$f" >/dev/null || stop "Не хватает программы $f. Её ставит команда:  sudo apt install curl tar openssh-client"; done
  [[ -e $installed ]] && now=$(version_in "$installed")

  tmp=$(mktemp -d) # not local: the trap needs it after main() is over
  trap 'rm -rf "$tmp"' EXIT
  from=$RELEASES/latest/download
  [[ -n $want ]] && from=$RELEASES/download/v$want
  echo "Скачиваю агента с GitHub…"
  for f in atlas-agent.tar.gz atlas-agent.tar.gz.sig; do
    curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --connect-timeout 15 --max-time 180 --max-filesize 5000000 -o "$tmp/$f" "$from/$f" ||
      stop "Не скачалось: $from/$f" "На сервере ничего не изменилось. Проверьте, что с него открывается github.com${want:+ и что версия $want есть}."
  done

  printf 'atlas-agent %s\n' "$SIGNER" > "$tmp/signers"
  ssh-keygen -Y verify -f "$tmp/signers" -I atlas-agent -n atlas-agent-release -s "$tmp/atlas-agent.tar.gz.sig" < "$tmp/atlas-agent.tar.gz" >/dev/null 2>&1 ||
    stop "Подпись не сошлась: этот выпуск сделал не владелец агента, или файл повреждён." "На сервере ничего не изменилось. Не ставьте его в обход этой проверки."
  mkdir "$tmp/new"
  tar -xzf "$tmp/atlas-agent.tar.gz" -C "$tmp/new" --no-same-owner --strip-components=1
  new=$(version_in "$tmp/new/atlas_agent.py")
  [[ -n $new ]] || stop "В выпуске нет номера версии. На сервере ничего не изменилось."
  # An old release is signed too. Offered in place of a new one, it could bring a mistake back
  [[ -z $want || $new == "$want" ]] || stop "Вместо версии $want скачалась версия $new. На сервере ничего не изменилось."
  [[ -n $want || $new -ge ${now:-0} ]] || stop "Последний выпуск, версия $new, старше того, что здесь стоит, версии $now. Так быть не должно, и на сервере ничего не изменилось." "Если вы хотите вернуть именно её:  sudo atlas-agent-update $new"

  if [[ -z $now ]]; then echo "Подпись верна. Ставлю версию $new."
  elif [[ $new == "$now" ]]; then echo "Подпись верна. Версия $new здесь уже стоит, ставлю её заново."
  else echo "Подпись верна. Была версия $now, ставлю версию $new."; fi
  bash "$tmp/new/install.sh"
}

version_in() { sed -n 's/^VERSION = \([0-9]\{1,4\}\)\b.*/\1/p' "$1"; }

main "$@"
