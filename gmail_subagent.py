import os
import csv
import time
import threading
import requests
import base64
from datetime import datetime
from bs4 import BeautifulSoup
from googleapiclient.errors import HttpError

from google_auth import get_google_service

# ------------------------ Config ------------------------
GMAIL_CSV = "gmails.csv"
GMAIL_FIELDS = ["ID", "gmailId", "Subject", "Body", "Timestamp", "gmailTS", "Sender"]

API_KEY = "sk-or-v1-xxxxxx"
MODEL_NAME = "moonshotai/kimi-k2"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"

# ------------------------ CSV Utilities ------------------------
def load_csv(filepath):
    """Load CSV into a list of dictionaries."""
    if not os.path.exists(filepath):
        return []
    with open(filepath, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)

def save_csv(filepath, rows, fieldnames):
    """Overwrite CSV with rows."""
    with open(filepath, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

def append_to_csv(filepath, new_rows, fieldnames):
    """Append new rows if they don't already exist based on gmailTS."""
    existing = load_csv(filepath)
    existing_ts = {row["gmailTS"] for row in existing}
    filtered = [row for row in new_rows if row["gmailTS"] not in existing_ts]

    if not filtered:
        return

    last_id = int(existing[-1]["ID"]) if existing else 0
    for i, row in enumerate(filtered, start=1):
        row["ID"] = str(last_id + i)

    with open(filepath, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if f.tell() == 0:
            writer.writeheader()
        writer.writerows(filtered)

# ------------------------ Gmail Helpers ------------------------
def get_full_body(payload):
    """Recursively extract and decode full email body."""
    body = ""

    if "body" in payload and "data" in payload["body"]:
        try:
            body_bytes = base64.urlsafe_b64decode(payload["body"]["data"].encode("UTF-8"))
            html_content = body_bytes.decode("utf-8", errors="ignore")
            soup = BeautifulSoup(html_content, "html.parser")
            body += soup.get_text(separator="\n").strip()
        except Exception:
            pass

    if "parts" in payload:
        for part in payload["parts"]:
            body += "\n" + get_full_body(part)

    return body.strip()

# ------------------------ Gmail API Fetch ------------------------
def fetch_gmail_messages(service):
    """Fetch latest Gmail messages and append to CSV."""
    try:
        results = service.users().messages().list(userId="me", maxResults=50).execute()
        messages = results.get("messages", [])
        new_rows = []

        for msg in messages:
            msg_id = msg["id"]
            msg_detail = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
            headers = {h["name"]: h["value"] for h in msg_detail["payload"].get("headers", [])}

            subject = headers.get("Subject", "")
            sender = headers.get("From", "")
            timestamp = datetime.fromtimestamp(int(msg_detail["internalDate"]) / 1000).strftime("%Y-%m-%d %H:%M:%S")
            body = get_full_body(msg_detail.get("payload", {}))

            new_rows.append({
                "ID": "",
                "gmailId": msg_id,
                "Subject": subject,
                "Body": body,
                "Timestamp": timestamp,
                "gmailTS": msg_detail["internalDate"],  # Unique and used for ordering
                "Sender": sender
            })

        append_to_csv(GMAIL_CSV, new_rows, GMAIL_FIELDS)

    except HttpError as e:
        print(f"[GMAIL_FETCH] API error: {e}")
    except Exception as e:
        print(f"[GMAIL_FETCH] Unexpected error: {e}")

# ------------------------ Background Fetch ------------------------
def start_gmail_background_fetch(interval_minutes=15):
    """Continuously fetch new emails in the background."""
    def loop():
        while True:
            print("[GMAIL_FETCH] Running background Gmail fetch...")
            service = get_google_service("gmail")
            fetch_gmail_messages(service)
            time.sleep(interval_minutes * 60)

    t = threading.Thread(target=loop, daemon=True)
    t.start()

# ------------------------ LLM Query ------------------------
def run_gmail_llm(prompt: str) -> str:
    """Send prompt + emails to Kimi K2 via OpenRouter and return response."""
    print(f"[DEBUG] Sending prompt to LLM: {prompt[:200]}...")
    try:
        headers = {
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": MODEL_NAME,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 500
        }

        response = requests.post(ENDPOINT, headers=headers, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()

        # OpenRouter response format
        return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print(f"[ERROR] LLM call failed: {e}")
        return f"Error: LLM call failed: {e}"

# ------------------------ Main Handler ------------------------
def gmail_query_handler(user_input):
    """Retrieve emails from CSV and query LLM."""
    print(f"[GMAIL_HANDLER] Handling user input: {user_input}")
    _ = get_google_service("gmail")  # Ensure valid token

    # Load latest emails and sort by gmailTS descending (latest first)
    emails = sorted(load_csv(GMAIL_CSV), key=lambda x: int(x["gmailTS"]), reverse=True)

    # Use last 50 emails for context
    context = ""
    for mail in emails[:50]:
        context += (
            f"\nSubject: {mail['Subject']}, "
            f"Body: {mail['Body']}, "
            f"Time: {mail['Timestamp']}, "
            f"Sender: {mail['Sender']}"
        )

    combined_prompt = f"""
You are the Gmail Subagent.
Answer queries ONLY using the email context below.

User query: {user_input}

Email Context (latest 50 emails):
{context}
"""
    return run_gmail_llm(combined_prompt)
