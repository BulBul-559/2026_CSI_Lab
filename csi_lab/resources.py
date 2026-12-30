"""Files shipped next to the PC-A package, independent of the working directory."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLOT_PAGE = ROOT / "multi.html"
S31_TEMPLATE = ROOT / "he20_com13.csv"
C5_TEMPLATE = ROOT / "he20_c5_pair.csv"
