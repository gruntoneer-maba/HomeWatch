"""PyInstaller entry point for HomeWatch.exe."""
import sys

from homewatch.desktop import main

if __name__ == "__main__":
    sys.exit(main())
