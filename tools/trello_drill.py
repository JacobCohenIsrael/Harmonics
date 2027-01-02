"""The earlier name of board_drill.py, kept so that existing commands still work."""
import sys

from board_connections import ReadError
from board_drill import main

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        sys.exit(str(error) if isinstance(error, ReadError) else "Drill stopped (" + type(error).__name__ + ")")
