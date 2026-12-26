"""Import the real package when Home Assistant is installed.

The other test modules register bare stubs for it only if it is not loaded yet,
so they also run without Home Assistant.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    import homeassistant  # noqa: F401
except ImportError:
    collect_ignore = ["test_integration.py", "test_tcp_client.py"]
else:
    import custom_components.heiko_heatpump  # noqa: F401
