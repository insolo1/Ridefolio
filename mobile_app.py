"""Entry point for the mobile APK build (flet build apk).

Flet executes the app as `python -m mobile_app`, and the entry module must
live at the root of the packaged app directory — hence this shim instead of
`--module-name mobile.main` (which the build tool cannot resolve).
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mobile.main import start  # noqa: E402

if __name__ == "__main__":
    start()
