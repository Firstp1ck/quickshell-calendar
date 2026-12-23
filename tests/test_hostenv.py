import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "quickshell/calendar"))
from hostenv import CertificateError, certificate_bundle, host_environment


class HostEnvironmentTest(unittest.TestCase):
    def test_native_python_runs_outside_bundled_python(self):
        dirty = dict(APPDIR="/absent/bundle", PYTHONHOME="/absent/bundle/usr", PATH="/absent/bundle/usr/bin",
                     QUICKSHELL_CALENDAR_HOST_PATH=os.defpath, QUICKSHELL_CALENDAR_HOST_LD_LIBRARY_PATH="",
                     LD_LIBRARY_PATH="/absent/bundle/usr/lib", QT_PLUGIN_PATH="/absent/bundle/usr/plugins")
        with patch.dict(os.environ, dirty):
            clean = host_environment()
        result = subprocess.run([sys.executable, "-c", "import json, sys; print(json.dumps(sys.prefix))"],
                                env=clean, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("/absent/bundle", json.loads(result.stdout))
        self.assertEqual([name for name, value in clean.items() if "/absent/bundle" in value], [])

    def test_original_library_path_returns(self):
        with patch.dict(os.environ, APPDIR="/bundle", LD_LIBRARY_PATH="/bundle/lib",
                        QUICKSHELL_CALENDAR_HOST_LD_LIBRARY_PATH="/opt/lib"):
            self.assertEqual(host_environment()["LD_LIBRARY_PATH"], "/opt/lib")

    def test_first_existing_certificate_bundle_is_used(self):
        with tempfile.TemporaryDirectory() as folder:
            first, second = Path(folder) / "first.pem", Path(folder) / "second.pem"
            second.touch()
            with patch.dict(os.environ):
                os.environ.pop("SSL_CERT_FILE", None)
                self.assertEqual(certificate_bundle((str(first), str(second))), str(second))
                with self.assertRaisesRegex(CertificateError, "ca-certificates"):
                    certificate_bundle((str(first),))
            with patch.dict(os.environ, SSL_CERT_FILE=str(second)):
                self.assertEqual(certificate_bundle(()), str(second))


if __name__ == "__main__":
    unittest.main()
