# =========================
# google_auth.py
# =========================

import os
import pickle
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# ------------------------ Constants ------------------------
TOKEN_DIR = "tokens"            # Directory to store token files
CREDENTIALS_FILE = "credentials.json"  # OAuth2 client credentials
SCOPES = {
    "gmail": ["https://www.googleapis.com/auth/gmail.readonly"]
}

# Ensure token directory exists
os.makedirs(TOKEN_DIR, exist_ok=True)

# ------------------------ Function-Based Auth ------------------------

def get_google_service(api_name: str, force_auth=False):
    """
    Returns an authenticated Google API service instance.

    Args:
        api_name (str): 'gmail', etc.
        force_auth (bool): If True, forces re-authentication.
    
    Returns:
        googleapiclient.discovery.Resource: Authenticated service object.
    """
    if api_name not in SCOPES:
        raise ValueError(f"No scopes defined for API: {api_name}")

    token_path = os.path.join(TOKEN_DIR, f"token_{api_name}.pickle")
    creds = None

    # Load existing token if available
    if os.path.exists(token_path) and not force_auth:
        with open(token_path, "rb") as token_file:
            creds = pickle.load(token_file)

    ####if token expires but refreshable refresh it silently# If no valid credentials, start OAuth flow####
    if not creds or not creds.valid or (force_auth and creds):
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None  # Force re-auth
        if not creds:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES[api_name])
            creds = flow.run_local_server(port=0)

        # Save the credentials for future use
        with open(token_path, "wb") as token_file:
            pickle.dump(creds, token_file)

    # Build and return the service####also creates an authenticated service client
    service = build(api_name, "v1", credentials=creds)
    return service
