"""One-time Gmail OAuth helper. Run this once after dropping `data/gmail_credentials.json`
into place (see README 'Gmail setup' for how to get that file).

What it does:
  1. Detects `data/gmail_credentials.json` (the OAuth client secrets file).
  2. Opens your default browser to Google's consent screen.
  3. You sign in + grant the `gmail.readonly` scope.
  4. Saves the access+refresh token to `data/gmail_token.json` (gitignored).

After this, `responses_cmd` and any other Gmail-reading code can read your inbox
without further interaction — the refresh token auto-renews access.

Run: `uv run python scripts/setup_gmail_oauth.py`
"""

from __future__ import annotations

import sys
from pathlib import Path

# Add src/ to path so this script can import workflowai when run directly
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from workflowai.notifications.gmail_client import _load_or_create_credentials, _resolve_credentials_path, _resolve_token_path


def main() -> int:
    creds_path = _resolve_credentials_path()
    token_path = _resolve_token_path()

    if not creds_path.exists():
        print(f"ERROR: OAuth credentials.json not found at {creds_path}")
        print("")
        print("Steps to get it:")
        print("  1. Go to https://console.cloud.google.com")
        print("  2. Create a new project (or pick existing).")
        print("  3. APIs & Services > Library > search 'Gmail API' > Enable.")
        print("  4. APIs & Services > Credentials > Create Credentials > OAuth client ID.")
        print("     Application type: 'Desktop app'. Name it 'workflowAI'.")
        print("  5. Download the JSON. Rename it to 'gmail_credentials.json'.")
        print(f"  6. Place it at: {creds_path}")
        print("  7. Re-run this script.")
        return 1

    if token_path.exists():
        print(f"Token already exists at {token_path}")
        print("If you want to re-authorize (e.g. revoked access), delete that file and re-run this script.")
        # Still verify the existing token works
        try:
            creds = _load_or_create_credentials(interactive=False)
            print(f"Existing token is valid (scopes: {creds.scopes}).")
            return 0
        except Exception as e:
            print(f"Existing token invalid: {e}")
            print("Running OAuth flow again...")

    try:
        creds = _load_or_create_credentials(interactive=True)
    except Exception as e:
        print(f"ERROR: OAuth flow failed: {e}")
        return 2

    print("")
    print(f"Success. Token saved to {token_path}")
    print(f"  scopes:  {creds.scopes}")
    print(f"  expires: {creds.expiry}")
    print("")
    print("You can now run:")
    print("  uv run python -m workflowai.pipelines.responses_cmd")
    return 0


if __name__ == "__main__":
    sys.exit(main())
