"""fleet.py, or bus.py when named first, as a child process run by the owner at a terminal, for tests of what a verb does. The look at processes and
sessions is replaced here, in tests/, and nowhere else. Python 3.9+."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import caller

caller.look = lambda: caller.Look([caller.Process(2, 1, "-zsh")], True, list)

import bus
import fleet

sys.exit(bus.main(sys.argv[2:]) if sys.argv[1:2] == ["bus.py"] else fleet.main(sys.argv[1:]))
