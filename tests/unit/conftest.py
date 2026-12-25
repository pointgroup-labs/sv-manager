import pathlib
import sys

ROOT = pathlib.Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "plugins/module_utils"))
sys.path.insert(0, str(ROOT / "plugins/modules"))
sys.path.insert(0, str(ROOT / "plugins/callback"))
sys.path.insert(0, str(ROOT / "tools"))
