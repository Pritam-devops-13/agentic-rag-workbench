"""Create missing local secrets in .env without printing or replacing existing values.

Run from the repository root with Python 3.11+, or in the documented Python container.
WorkOS credentials must be supplied separately by the developer.
"""

import base64
import os
import re
import secrets
from pathlib import Path


def main() -> None:
    path = Path(".env")
    body = (
        path.read_text(encoding="utf-8")
        if path.exists()
        else Path(".env.example").read_text(encoding="utf-8")
    )
    generators = {
        "POSTGRES_PASSWORD": lambda: secrets.token_hex(24),
        "MLFLOW_CRYPTO_KEK_PASSPHRASE": lambda: secrets.token_hex(32),
        "WORKOS_COOKIE_PASSWORD": lambda: base64.urlsafe_b64encode(
            secrets.token_bytes(32)
        ).decode(),
    }
    changed = []
    for key, generate in generators.items():
        pattern = rf"^{key}=[ \t]*$"
        if re.search(pattern, body, re.MULTILINE):
            body = re.sub(pattern, f"{key}={generate()}", body, flags=re.MULTILINE)
            changed.append(key)
    path.write_text(body, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)
    print("Local configuration ready. Generated missing values for: " + ", ".join(changed))
    print(
        "Set WORKOS_API_KEY and WORKOS_CLIENT_ID in .env, and configure your WorkOS organization."
    )


if __name__ == "__main__":
    main()
