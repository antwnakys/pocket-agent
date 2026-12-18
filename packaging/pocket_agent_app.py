"""Entry script for the packaged (double-click) app, built with PyInstaller.

It only starts pocket_agent_ai.desktop. See packaging/build.py and
.github/workflows/app.yml for how the app is built.
"""

import multiprocessing
import sys

from pocket_agent_ai.desktop import main

if __name__ == "__main__":
    multiprocessing.freeze_support()  # needed by packaged apps that use multiprocessing
    sys.exit(main())
