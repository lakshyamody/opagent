"""Run the reddit-leads commands from anywhere: python3 <app>/pigeon/leads/run.py <command> ..."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pigeon.leads.cli import main  # noqa: E402

if __name__ == "__main__":
    main(sys.argv[1:])
