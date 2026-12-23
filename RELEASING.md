# Releases

A release has the version in `quickshell/calendar/version.py`, a matching tag `vX.Y.Z`
and notes in `releases/vX.Y.Z.md`. Publishing a release does not change who can see the
repository.

1. Update the version, the documentation and the release notes. Update the file names in
   the README and the notes, and name what was not tested on a real desktop.
2. Run the tests and a local build with its smoke test, as described in
   [DEVELOPMENT.md](DEVELOPMENT.md). Review `ubuntu-packages.json` and the notices in the
   AppImage, and `packaging/THIRD_PARTY.md` when something new is bundled.
3. Merge the candidate into `main` and push it.
4. From a clean checkout of that commit, run:

   ```sh
   bash scripts/release.sh vX.Y.Z
   ```

   The script checks the version, the notes and that the checkout is the current
   `origin/main`. It then pushes an annotated tag and starts the workflow `appimage.yml`
   on `main`.
5. Follow the workflow to its end. It checks that the tag points to the commit, builds the
   AppImage, runs the tests and both smoke tests, uploads a draft and then publishes it.
6. Download `Quickshell_Calendar-X.Y.Z-x86_64.AppImage` and its `.sha256` file from the
   release and check them. The release also has the sources of the bundled software in
   `Quickshell_Calendar-corresponding-sources.tar`, with a checksum too.

Pushes, pull requests and tags never start a build. The only trigger is
`workflow_dispatch` on `main` with the input `release_tag`.

## When a release fails

Read the log of the failed job and fix the cause.

- If `main` did not change, start the workflow again with the same tag. A draft that
  exists is filled again.
- If the fix is a new commit on `main`, run
  `bash scripts/release.sh vX.Y.Z --replace-unpublished-tag`. This moves the tag and
  starts the workflow. It refuses when the release was published.
- A published release is never replaced. Publish a new version instead.
