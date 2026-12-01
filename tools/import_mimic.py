#!/usr/bin/env python3
"""Write a Simple EMR study folder from a local MIMIC-IV extract.

Does not download data. See the README section "MIMIC-IV".
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from SEMRinterface.mimic_import import main


if __name__ == "__main__":
    raise SystemExit(main())
