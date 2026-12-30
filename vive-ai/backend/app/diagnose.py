import json

from .main import diagnostics

if __name__ == "__main__":
    print(json.dumps(diagnostics(("operator", "local")), indent=2))
