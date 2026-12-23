"""Keep bundled runtime settings out of programs supplied by the desktop."""
import os
from pathlib import Path
import ssl

CERTIFICATE_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ssl/cert.pem",
)


class CertificateError(RuntimeError):
    pass


def host_environment():
    env = dict(os.environ)
    if not env.get("APPDIR"):
        return env
    for name in ("APPDIR", "APPIMAGE", "APPIMAGE_EXTRACT_AND_RUN", "PYTHONHOME", "PYTHONPATH", "PYTHONNOUSERSITE",
                 "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "QML_IMPORT_PATH", "QML2_IMPORT_PATH",
                 "FONTCONFIG_FILE", "LD_LIBRARY_PATH"):
        env.pop(name, None)
    env["PATH"] = env.get("QUICKSHELL_CALENDAR_HOST_PATH", os.defpath)
    original_ld = env.get("QUICKSHELL_CALENDAR_HOST_LD_LIBRARY_PATH")
    if original_ld:
        env["LD_LIBRARY_PATH"] = original_ld
    return env


def certificate_bundle(candidates=CERTIFICATE_BUNDLES):
    """Return the host's certificate file; a bundled Python only knows Ubuntu's location."""
    for path in (os.environ.get("SSL_CERT_FILE"), *candidates):
        if path and Path(path).is_file():
            return path
    raise CertificateError("No certificate bundle was found. Install the ca-certificates package.")


def tls_context():
    return ssl.create_default_context(cafile=certificate_bundle())
