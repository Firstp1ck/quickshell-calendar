#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
tag=${1:?Pass vX.Y.Z}
version=$(PYTHONPATH=quickshell/calendar python3 -c 'from version import __version__; print(__version__)')
[[ $tag == "v$version" ]]
test -f "releases/$tag.md"
[[ -z $(git status --porcelain) ]] || { echo 'Commit changes before releasing' >&2; exit 1; }
git fetch origin main --tags
[[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || { echo 'Release the current origin/main commit' >&2; exit 1; }
release_state=$(gh api --paginate "repos/{owner}/{repo}/releases" --jq ".[] | select(.tag_name == \"$tag\") | .draft")
case $release_state in
    ''|true) ;;
    *) echo 'Never replace a published release tag' >&2; exit 1 ;;
esac
if git show-ref --verify --quiet "refs/tags/$tag"; then
    [[ ${2:-} == --replace-unpublished-tag ]] || { echo 'Tag already exists; inspect its workflow instead of moving it' >&2; exit 1; }
    old_tag=$(git rev-parse "refs/tags/$tag")
    git tag -f -a "$tag" -m "Quickshell Calendar $version"
    git push --force-with-lease="refs/tags/$tag:$old_tag" origin "refs/tags/$tag"
else
    git tag -a "$tag" -m "Quickshell Calendar $version"
    git push origin "refs/tags/$tag"
fi
gh workflow run appimage.yml --ref main -f "release_tag=$tag"
