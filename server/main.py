"""PCC v2 entrypoint (old v1 logic retired; see pcc2/)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pcc2.cli import main
if __name__ == "__main__":
    sys.exit(main())
