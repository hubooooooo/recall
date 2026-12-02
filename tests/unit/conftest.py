import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="harness_unit_")
for _k in list(os.environ):
    if _k.endswith("_API_KEY"):
        os.environ.pop(_k, None)
