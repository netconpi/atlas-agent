#!/usr/bin/env bash
# Makes a release of the version that is in atlas_agent.py:   ./release.sh
# Only builds and signs it, into dist/, without publishing:   ./release.sh --dry-run
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
KEY=${RELEASE_KEY:-$HOME/.ssh/atlas-agent-release}
FILES=(README.md atlas_agent.py atlas-agent-read.service atlas-agent-rules.service atlas-agent-send.service get.sh install.sh uninstall.sh)
stop() { printf '%s\n' "$@" >&2; exit 1; }

dry=; [[ ${1:-} == --dry-run ]] && dry=1
version=$(sed -n 's/^VERSION = \([0-9]*\).*/\1/p' atlas_agent.py)
[[ -z $(git status --porcelain) ]] || stop "Есть несохранённые изменения: сначала git commit."
[[ -f $KEY ]] || stop "Нет ключа подписи $KEY. Как его создать, написано в README.md, раздел «Releases»."
grep -qF "SIGNER='$(cut -d' ' -f1,2 "$KEY.pub")'" get.sh || stop "В get.sh записан не этот ключ подписи: проверьте строку SIGNER."
[[ -f samples/v$version.json ]] || stop "Нет samples/v$version.json: образца отчётов этой версии."
if [[ -z $dry ]]; then
  git fetch --quiet --tags origin
  ! git rev-parse -q --verify "refs/tags/v$version" >/dev/null || stop "Версия $version уже выпущена. Поднимите VERSION в atlas_agent.py."
fi
python3 -B -m unittest -q

rm -rf dist && mkdir dist
git archive --format=tar --prefix=atlas-agent/ HEAD "${FILES[@]}" | gzip -9n > dist/atlas-agent.tar.gz
cp get.sh dist/
echo "Подписываю версию $version."
ssh-keygen -q -Y sign -f "$KEY" -n atlas-agent-release dist/atlas-agent.tar.gz
ssh-keygen -Y verify -f <(printf 'atlas-agent %s\n' "$(cut -d' ' -f1,2 "$KEY.pub")") -I atlas-agent -n atlas-agent-release -s dist/atlas-agent.tar.gz.sig < dist/atlas-agent.tar.gz >/dev/null
if [[ -n $dry ]]; then echo "Готово, лежит в dist/. Не опубликовано."; exit; fi

read -rp "Опубликовать версию $version на GitHub? Напишите «да»: " yes
[[ $yes == да ]] || stop "Не опубликовано."
git tag "v$version"
git push --atomic origin HEAD "v$version"
gh release create "v$version" --verify-tag --title "Версия $version" --generate-notes dist/atlas-agent.tar.gz dist/atlas-agent.tar.gz.sig dist/get.sh
