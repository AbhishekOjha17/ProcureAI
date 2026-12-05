"""One-time local setup:  python -m scripts.gmail_auth
Opens a browser, you approve Gmail access, and the refresh token is written to api/.env."""
import sys

import httpx

from app.config import API_DIR

SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly"]
SECRETS = API_DIR / "secrets" / "gmail_client.json"
ENV = API_DIR / ".env"


def update_env(values: dict[str, str]) -> None:
    """Replace or append KEY=value lines; every other line stays as it was."""
    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    done = set()
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if key in values and not line.lstrip().startswith("#"):
            lines[i] = f"{key}={values[key]}"
            done.add(key)
    for key, val in values.items():
        if key not in done:
            lines.append(f"{key}={val}")
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    if not SECRETS.exists():
        print(f"Missing {SECRETS}\nDownload the OAuth 'Desktop app' client JSON from Google Cloud Console "
              f"(APIs & Services > Credentials) and save it at that path, then run this again.")
        return 1
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(SECRETS), scopes=SCOPES)
    creds = flow.run_local_server(port=0)
    if not creds.refresh_token:
        print("Google did not return a refresh token. Remove the app at myaccount.google.com/permissions and retry.")
        return 1
    r = httpx.get("https://gmail.googleapis.com/gmail/v1/users/me/profile",
                  headers={"Authorization": f"Bearer {creds.token}"}, timeout=30)
    r.raise_for_status()
    sender = r.json()["emailAddress"]
    update_env({"GMAIL_CLIENT_ID": creds.client_id, "GMAIL_CLIENT_SECRET": creds.client_secret,
                "GMAIL_REFRESH_TOKEN": creds.refresh_token, "GMAIL_SENDER": sender})
    print(f"Done. Gmail connected as {sender}. Credentials saved to {ENV} (not printed).")
    print("Next: set EMAIL_ALLOWED_TO in .env to the addresses the app may email (comma separated).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
