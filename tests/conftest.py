"""What one test, or the PC it runs on, must not change for the next."""
import os

import pytest

# Never talk to an iPhone that happens to be connected: windows that a test opened look for one in the background,
# also while the next test is running.
for name in ("PYMOBILEDEVICE3_USBMUX", "USBMUXD_SOCKET_ADDRESS"):
    os.environ[name] = "127.0.0.1:1"  # nothing listens there


@pytest.fixture(autouse=True)
def english():
    """A window opened with new settings takes the language of Windows."""
    from iphone_mirror import lang

    lang.use("en")
