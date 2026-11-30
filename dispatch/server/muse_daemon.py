# -*- coding: utf-8 -*-
"""muse_daemon compatibility shim redirecting to web_daemon."""
import sys
from .web_daemon import *  # noqa: F401, F403

# Re-export module reference if available
if "dispatch.server.web_daemon" in sys.modules:
    sys.modules[__name__] = sys.modules["dispatch.server.web_daemon"]
