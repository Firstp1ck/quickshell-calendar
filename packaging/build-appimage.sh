#!/usr/bin/env bash
# Run inside Ubuntu 24.04 as root; output is the only required writable mount.
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
output=${1:?Pass an output directory}
mkdir -p "$output"
work="$output/../work"
cache="$output/../cache"
mkdir -p "$work" "$cache"
export DEBIAN_FRONTEND=noninteractive
export LANG=C.UTF-8
build_jobs=${BUILD_JOBS:-4}
[[ $build_jobs =~ ^[1-4]$ ]] || { echo 'BUILD_JOBS must be between 1 and 4' >&2; exit 1; }
sed -i 's/Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/ubuntu.sources
apt-get update
apt-get install -y --no-install-recommends build-essential cmake ninja-build git curl ca-certificates \
    python3 python3-venv tzdata patchelf file desktop-file-utils squashfs-tools \
    libwayland-dev wayland-protocols libgl1-mesa-dev libegl1-mesa-dev libxkbcommon-dev \
    libcli11-dev libdrm-dev libfontconfig1-dev libdbus-1-3 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 \
    libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 libxkbcommon-x11-0 libxcb-image0 \
    libxcb-render-util0 libxcb-randr0 libxcb-util1 libxcb-sync1 libxcb-xfixes0
python3 -m venv "$work/venv"
"$work/venv/bin/pip" install 'aqtinstall==3.3.0'
qt_version=6.8.3
qs_commit=4f508be500dea6e5732cc3d50382a0048b17e7b1
qt="$cache/Qt/$qt_version/gcc_64"
if [[ ! -f "$qt/bin/qmake" ]]; then
    "$work/venv/bin/aqt" install-qt linux desktop "$qt_version" linux_gcc_64 -O "$cache/Qt" -m qtshadertools
fi
if [[ ${RUN_TESTS:-0} == 1 ]]; then
    python3 -m unittest discover -s "$repo/tests" -v
fi
export PATH="$qt/bin:$PATH" LD_LIBRARY_PATH="$qt/lib"
if [[ ! -d "$work/quickshell/.git" ]]; then
    git clone --filter=blob:none https://github.com/quickshell-mirror/quickshell.git "$work/quickshell"
fi
git -C "$work/quickshell" checkout --detach "$qs_commit"
git -C "$work/quickshell" submodule update --init --recursive
flags=()
for feature in USE_JEMALLOC CRASH_HANDLER X11 I3 HYPRLAND SCREENCOPY BLUETOOTH NETWORK \
    WAYLAND_WLR_LAYERSHELL WAYLAND_SESSION_LOCK WAYLAND_TOPLEVEL_MANAGEMENT \
    SERVICE_STATUS_NOTIFIER SERVICE_PIPEWIRE SERVICE_MPRIS SERVICE_PAM SERVICE_POLKIT SERVICE_GREETD \
    SERVICE_UPOWER SERVICE_NOTIFICATIONS; do
    flags+=("-D$feature=OFF")
done
cmake -S "$work/quickshell" -B "$work/qs-build" -GNinja -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_PREFIX_PATH="$qt" -DCMAKE_INSTALL_PREFIX=/usr -DDISTRIBUTOR=QuickshellCalendar \
    -DINSTALL_QML_PREFIX=lib/qt6/qml "${flags[@]}"
cmake --build "$work/qs-build" --parallel "$build_jobs"
app="$work/Quickshell_Calendar.AppDir"
share="$app/usr/share/quickshell-calendar"
rm -rf "$app"
mkdir -p "$app/usr/bin" "$app/usr/lib" "$app/usr/qml" "$app/usr/plugins/platforms" "$app/usr/share/fonts" \
    "$app/usr/etc/fonts" "$share" "$app/usr/share/licenses/quickshell-calendar"
fetch() {
    curl --fail --location --retry 3 --max-time 300 "$1" -o "$2"
    printf '%s  %s\n' "$3" "$2" | sha256sum --check
}
install -m755 "$work/qs-build/src/quickshell" "$app/usr/bin/qs"
cp -L "$(command -v python3.12)" "$app/usr/bin/python3.12"
ln -s python3.12 "$app/usr/bin/python3"
cp -a /usr/lib/python3.12 "$app/usr/lib/"
python="$app/usr/lib/python3.12"
rm -rf "$python"/{test,idlelib,ensurepip,lib2to3,pydoc_data,tkinter,turtledemo,sitecustomize.py} "$python"/config-3.12-*
find "$python" -type d -name __pycache__ -prune -exec rm -rf {} +
# zoneinfo falls back to this package on a system without zone data.
fetch https://files.pythonhosted.org/packages/0a/66/9a06c2227fedfd4919f0eaaa8b94377d9730882a7e4f95823c9a331ab5e1/tzdata-2026.6-py2.py3-none-any.whl \
    "$work/tzdata.whl" 0a10eec6e13ef16b627fabed9a5f2ba61a62b1c67f327305f4e7e412a70b4aec
python3 -m zipfile -e "$work/tzdata.whl" "$python"
# linuxdeploy adds the Qt libraries that these modules and plugins need.
cp -a "$qt"/qml/{QML,QtCore,QtQml,QtQuick,builtins.qmltypes,jsroot.qmltypes} "$app/usr/qml/"
rm -rf "$app"/usr/qml/QtQuick/{Dialogs,LocalStorage,NativeStyle,Particles,VectorImage,tooling} \
    "$app"/usr/qml/QtQuick/Controls/{FluentWinUI3,Fusion,Imagine,Material,Universal,designer}
cp -a "$qt"/plugins/{iconengines,imageformats,platforminputcontexts,wayland-decoration-client,wayland-graphics-integration-client,wayland-shell-integration,xcbglintegrations} \
    "$app/usr/plugins/"
cp -a "$qt"/plugins/platforms/{libqoffscreen,libqwayland-egl,libqwayland-generic,libqxcb}.so "$app/usr/plugins/platforms/"
find "$app/usr/qml" "$app/usr/plugins" -type f \( -name '*.o' -o -name '*.a' -o -name '*.prl' -o -name '*.cmake' \) -delete
# linuxdeploy leaves these to the host. The others that it leaves out have to come from there, because
# the graphics drivers use them too: Mesa on Arch does not load with Ubuntu's older libwayland-client.
for library in fontconfig freetype; do
    original=$(ldconfig -p | awk -v name="lib$library.so" '!found && $1 ~ "^"name"\\." {print $NF; found=1}')
    cp -L "$original" "$app/usr/lib/$(basename "$original")"
done
cp "$repo"/quickshell/calendar/*.{py,qml,js,svg} "$share/"
cp "$repo/packaging/fonts.conf" "$app/usr/etc/fonts/fonts.conf"
cp "$repo/packaging/quickshell-calendar.desktop" "$app/quickshell-calendar.desktop"
cp "$repo/quickshell/calendar/icon.svg" "$app/quickshell-calendar.svg"
printf '[Paths]\nPrefix=..\nLibraries=lib\nPlugins=plugins\nQmlImports=qml\n' > "$app/usr/bin/qt.conf"
fonts=https://raw.githubusercontent.com/ryanoasis/nerd-fonts/v3.3.0/patched-fonts/JetBrainsMono/Ligatures
fetch "$fonts/Regular/JetBrainsMonoNerdFont-Regular.ttf" "$app/usr/share/fonts/JetBrainsMonoNerdFont-Regular.ttf" \
    c8af9dfd91f01293a7e0fa6f3481c2827042c853d2d5a71dbf5f012fdee6925f
fetch "$fonts/Bold/JetBrainsMonoNerdFont-Bold.ttf" "$app/usr/share/fonts/JetBrainsMonoNerdFont-Bold.ttf" \
    546d7f5e93b51397a84d019a56cf557b6b9631e94d29bda92815a5d65170b8da
if [[ ${RUN_TESTS:-0} == 1 ]]; then
    # With the bundled font, because the tests measure texts.
    FONTCONFIG_FILE="$app/usr/etc/fonts/fonts.conf" QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software QML_XHR_ALLOW_FILE_READ=1 \
        "$qt/bin/qmltestrunner" -input "$repo/tests"
fi
fetch https://github.com/linuxdeploy/linuxdeploy/releases/download/continuous/linuxdeploy-x86_64.AppImage \
    "$work/linuxdeploy.AppImage" 36afdc02a991409fc418c110ecc23b1d0e89b792b437551d64a165c585efb0a1
fetch https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64 \
    "$work/runtime-x86_64" 617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46
# Keep the embedded runtime matched to the source revision in collect-notices.py.
export LDAI_RUNTIME_FILE="$work/runtime-x86_64"
chmod +x "$work/linuxdeploy.AppImage"
cd "$work"
rm -rf squashfs-root
"$work/linuxdeploy.AppImage" --appimage-extract >/dev/null
deploy="$work/squashfs-root/usr/bin/linuxdeploy"
# Deploy every ELF plugin and Python extension too, because nothing links to them.
args=()
while IFS= read -r -d '' elf; do
    info=$(file -b "$elf")
    if [[ $info == ELF* && $info != *relocatable* ]]; then args+=(--library "$elf"); fi
done < <(find "$app/usr/lib" "$app/usr/qml" "$app/usr/plugins" -type f -print0)
"$deploy" --appdir "$app" --executable "$app/usr/bin/qs" --executable "$app/usr/bin/python3.12" "${args[@]}" \
    --desktop-file "$app/quickshell-calendar.desktop" --icon-file "$app/quickshell-calendar.svg" \
    --custom-apprun "$repo/packaging/AppRun"
[[ -z $(find "$app/usr" -name 'libwayland-client.so*') ]] || { echo 'libwayland-client has to come from the host' >&2; exit 1; }
python3 "$repo/packaging/collect-notices.py" "$app" "$output" "$work/quickshell" "$qt_version" "$qt"
version=$(PYTHONPATH="$repo/quickshell/calendar" python3 -c 'from version import __version__; print(__version__)')
export OUTPUT="$output/Quickshell_Calendar-$version-x86_64.AppImage" ARCH=x86_64
export APPIMAGE_EXTRACT_AND_RUN=1
"$deploy" --appdir "$app" --output appimage
(cd "$output"
    sha256sum "$(basename "$OUTPUT")" > "$(basename "$OUTPUT").sha256"
    sha256sum Quickshell_Calendar-corresponding-sources.tar > Quickshell_Calendar-corresponding-sources.tar.sha256)
python3 "$repo/packaging/smoke.py" "$OUTPUT"
