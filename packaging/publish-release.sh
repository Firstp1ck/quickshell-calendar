#!/usr/bin/env bash
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
tag=${1:?Pass vX.Y.Z}
dist=$(realpath "${2:?Pass the build artifact directory}")
version=$(PYTHONPATH="$repo/quickshell/calendar" python3 -c 'from version import __version__; print(__version__)')
[[ $tag == "v$version" ]]
notes="$repo/releases/$tag.md"
test -s "$notes"
image="Quickshell_Calendar-$version-x86_64.AppImage"
sources=Quickshell_Calendar-corresponding-sources.tar
bundle="Quickshell_Calendar-$version-x86_64.tar"
cd "$dist"
sha256sum --check "$image.sha256" "$sources.sha256"
tar -cf "$bundle" "$image" "$image.sha256" "$sources" "$sources.sha256"
sha256sum "$bundle" > "$bundle.sha256"
# Fail before uploading rather than exceed GitHub's per-asset limit.
[[ $(stat -c %s "$bundle") -lt 2147483648 ]]
existing=$(gh api --paginate 'repos/{owner}/{repo}/releases' --jq ".[] | select(.tag_name == \"$tag\") | .draft")
if [[ -n $existing ]]; then
    [[ $existing == true ]] || { echo 'Refusing to replace a published release' >&2; exit 1; }
    gh release upload "$tag" "$bundle" "$bundle.sha256" --clobber
else
    gh release create "$tag" "$bundle" "$bundle.sha256" --verify-tag --draft \
        --title "Quickshell Calendar $version" --notes-file "$notes"
fi
gh release view "$tag" --json assets --jq '.assets[].name' > release-assets.txt
for expected in "$bundle" "$bundle.sha256"; do
    grep -Fx -- "$expected" release-assets.txt > /dev/null
done
rm release-assets.txt
gh release edit "$tag" --draft=false --notes-file "$notes"
gh release view "$tag" --json url,isDraft,assets
