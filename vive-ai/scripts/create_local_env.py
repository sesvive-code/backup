from pathlib import Path
from secrets import token_urlsafe

destination = Path("backend/.env")
if not destination.exists():
    content = Path("backend/.env.example").read_text(encoding="utf-8")
    for key in ("READER_TOKEN", "OPERATOR_TOKEN", "APPROVER_TOKEN"):
        content = content.replace(f"{key}=\n", f"{key}={token_urlsafe(32)}\n")
    with destination.open("x", encoding="utf-8") as file:
        file.write(content)
