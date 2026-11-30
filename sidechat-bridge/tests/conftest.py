"""Bridge tests: put the bridge dir on sys.path so test modules can
`import ctl`, `import reconcile`, etc. (the bridge scripts do the same
insert themselves at runtime)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
