#!/usr/bin/env bash
# A release in three steps. The key that signs it is on the owner's own computer and never comes here.
#   ./release.sh             builds the version in atlas_agent.py and puts it on GitHub as a draft, which nobody else sees
#   …the owner signs atlas-agent.tar.gz and adds the .sig to the draft: README.md, «Releases»
#   ./release.sh --publish   checks that signature the way get.sh will, and only then publishes
# Only builds it, into dist/:  ./release.sh --dry-run
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
FILES=(README.md atlas_agent.py atlas-agent-read.service atlas-agent-rules.service atlas-agent-send.service get.sh install.sh uninstall.sh)
stop() { printf '%s\n' "$@" >&2; exit 1; }

# Is this file signed with the key that is written in get.sh?   signed FOLDER
signed() {
  local signer; signer=$(sed -n "s/^SIGNER='\(.*\)'$/\1/p" get.sh)
  [[ -n $signer ]] && ssh-keygen -Y verify -f <(printf 'atlas-agent %s\n' "$signer") -I atlas-agent -n atlas-agent-release \
    -s "$1/atlas-agent.tar.gz.sig" < "$1/atlas-agent.tar.gz" >/dev/null 2>&1
}

build() {
  [[ -z $(git status --porcelain) ]] || stop "Есть несохранённые изменения: сначала git commit."
  [[ -f samples/v$version.json ]] || stop "Нет samples/v$version.json: образца отчётов этой версии."
  python3 -B -m unittest -q
  rm -rf dist && mkdir dist
  git archive --format=tar --prefix=atlas-agent/ HEAD "${FILES[@]}" | gzip -9n > dist/atlas-agent.tar.gz
  cp get.sh dist/
}

draft() {
  git fetch --quiet --tags origin
  ! git rev-parse -q --verify "refs/tags/v$version" >/dev/null || stop "Версия $version уже собрана или выпущена. Поднимите VERSION в atlas_agent.py."
  build
  git tag "v$version"
  git push --quiet --atomic origin HEAD "v$version"
  gh release create "v$version" --verify-tag --draft --title "Версия $version" --notes "" dist/atlas-agent.tar.gz dist/get.sh
  echo "Черновик версии $version готов. Теперь его нужно подписать: README.md, раздел «Releases»."
}

publish() {
  local tmp; tmp=$(mktemp -d)
  gh release download "v$version" --dir "$tmp" || stop "Черновика версии $version на GitHub нет."
  [[ -f $tmp/atlas-agent.tar.gz.sig ]] || stop "В черновике ещё нет подписи, файла atlas-agent.tar.gz.sig."
  signed "$tmp" || stop "Подпись не сошлась, выпуск не опубликован." "Подписан не тот файл или не тем ключом."
  git show "v$version:get.sh" | cmp -s - "$tmp/get.sh" || stop "get.sh в черновике не тот, что в версии $version. Выпуск не опубликован."
  rm -rf "$tmp"
  gh release edit "v$version" --draft=false --latest
  echo "Версия $version опубликована."
}

version=$(sed -n 's/^VERSION = \([0-9]*\).*/\1/p' atlas_agent.py)
case ${1:-} in
  "") draft ;;
  --publish) publish ;;
  --dry-run) build; echo "Собрано в dist/, не опубликовано." ;;
  *) stop "./release.sh, ./release.sh --publish или ./release.sh --dry-run" ;;
esac
