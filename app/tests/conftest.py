"""Configure imports for tests run from the repository root."""

import sys
from pathlib import Path


# Application modules currently use imports such as `from manifest import ...`.
# Add app/ to the module search path so those imports also work during pytest
# collection launched from the repository root.
APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))