#!/usr/bin/env bash
# Run in an otherwise unmodified Ubuntu 24.04 container.
set -euo pipefail
image=$(realpath "${1:?Pass the AppImage path}")
packaging=$(cd -- "$(dirname -- "$0")" && pwd)
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends libgl1 libegl1 libopengl0 libdrm2 libgbm1 ca-certificates openssl > "$scratch/apt.log"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=DNS:localhost -keyout "$scratch/key.pem" -out "$scratch/certificate.pem" 2> /dev/null
cp "$scratch/certificate.pem" /usr/local/share/ca-certificates/smoke.crt
update-ca-certificates > /dev/null
# As on Arch: OpenSSL's folder of Ubuntu, which the bundled Python knows, does not exist.
rm -rf /usr/lib/ssl
unset SSL_CERT_FILE SSL_CERT_DIR
for program in python3 qs; do
    if command -v "$program"; then
        echo "Expected a clean container without $program" >&2
        exit 1
    fi
done
[[ ! -e /usr/share/zoneinfo ]] || { echo 'Expected a clean container without zone data' >&2; exit 1; }
cd "$scratch"
"$image" --appimage-extract > /dev/null
PYTHONHOME="$scratch/squashfs-root/usr" LD_LIBRARY_PATH="$scratch/squashfs-root/usr/lib" PYTHONDONTWRITEBYTECODE=1 \
    "$scratch/squashfs-root/usr/bin/python3" "$packaging/smoke.py" "$image" "$scratch/certificate.pem" "$scratch/key.pem"
