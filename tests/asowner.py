"""fleet.py as a child process, run by the owner at a terminal, for tests of what a verb does. The look at processes and
sessions is replaced here, in tests/, and nowhere else. Python 3.9+."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import caller

caller.look = lambda: caller.Look([caller.Process(2, 1, "-zsh")], True, list)

import fleet

sys.exit(fleet.main(sys.argv[1:]))
