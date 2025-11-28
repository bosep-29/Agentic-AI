import csv
import os
import re
import threading
import time
from datetime import datetime
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
import requests

# ------------------------ keys --------------------
SLACK_BOT_TOKEN = "xoxp-xxxxxxx"
API_KEY = "sk-or-v1-xxxxxxxx"

client = WebClient(token=SLACK_BOT_TOKEN)

# ------------------------ LLM Config --------------------
MODEL_NAME = "moonshotai/kimi-k2"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"

ROLLING_BUFFER_FILE = "rolling_buffer.txt"
LONG_TERM_MEMORY_FILE = "long_term_memory.jsonl"

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
}

# ----------------------- csv files ---------------------------
MESSAGES_CSV = "messages.csv"
CHANNELS_CSV = "channels.csv"
SENDERS_CSV = "senders.csv"

# ---------------- csv utilities -----------------------------
def load_csv(file_path):
    if not os.path.exists(file_path):
        return []
    with open(file_path, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)

def save_csv(file_path, data, fieldnames):
    with open(file_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(data)

def append_to_csv(file_path, new_rows, fieldnames, unique_key=None):
    existing_rows = load_csv(file_path)
    if unique_key:
        existing_keys = {row[unique_key] for row in existing_rows}
        new_rows = [row for row in new_rows if row[unique_key] not in existing_keys]
    if new_rows:
        with open(file_path, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            if os.stat(file_path).st_size == 0:
                writer.writeheader()
            writer.writerows(new_rows)

# ------------------------ Slack utilities -----------------
def get_channels():
    try:
        response = client.conversations_list(limit=1000, types="public_channel,private_channel")
        channels = response.get("channels", [])
        channel_list = []
        for ch in channels:
            channel_list.append({
                "channel_id": ch["id"],
                "channel_name": f"#{ch['name']}",
                "type": "private" if ch.get("is_private") else "public"
            })
        save_csv(CHANNELS_CSV, channel_list, ["channel_id", "channel_name", "type"])
        return channel_list
    except SlackApiError as e:
        print(f"[Slack channels_list error] {e.response['error']}")
        return []

def get_user_map():
    """
    Fetches Slack users and returns a dictionary mapping user_id -> sender_name.
    Caches the results in SENDERS_CSV to avoid repeated API calls.
    """
    # Try loading cached CSV first
    if os.path.exists(SENDERS_CSV):
        try:
            cached_users = load_csv(SENDERS_CSV)
            if cached_users:
                return {u["sender_id"]: u["sender_name"] for u in cached_users}
        except Exception as e:
            print(f"[CSV load error] {e}, fetching fresh from Slack.")

    # Fetch from Slack if CSV not available or failed
    try:
        result = client.users_list()
        users = result.get("members", [])
        senders = []
        for u in users:
            # Prefer real_name, then name, then fallback to ID
            real_name = u.get("real_name") or u.get("name") or u.get("id")
            senders.append({"sender_id": u["id"], "sender_name": real_name})

        # Save to CSV for caching
        save_csv(SENDERS_CSV, senders, ["sender_id", "sender_name"])

        return {u["sender_id"]: u["sender_name"] for u in senders}

    except SlackApiError as e:
        print(f"[Slack users_list error] {e.response['error']}")
        return {}

def fetch_messages_from_slack(channel_id, sender_filter=None):
    """
    Fetch messages from a Slack channel.
    Returns a list of dicts with sender_name, timestamp, SlackTS, content, etc.
    Applies optional sender filter.
    """
    messages = []
    try:
        response = client.conversations_history(channel=channel_id)
        user_map = get_user_map()  # Maps user_id -> sender_name

        for msg in response.get("messages", []):
            ts_value = str(msg.get("ts", ""))  # Keep as string for uniqueness
            if not ts_value:
                continue

            # Convert ts to ISO format for readability
            try:
                timestamp = datetime.fromtimestamp(float(ts_value)).isoformat()
            except Exception:
                timestamp = ts_value

            sender_id = msg.get("user", "unknown")
            sender_name = user_map.get(sender_id, sender_id)  # Use cached name or fallback

            # Apply sender filter if provided
            if sender_filter and sender_name.lower() != sender_filter.lower():
                continue

            messages.append({
                "Sender": sender_name,        # Show name, not ID
                "Timestamp": timestamp,
                "SlackTS": ts_value,          # Unique key for duplicates
                "Content": msg.get("text", ""),
                "Source": "slack",
                "Summary": ""
            })

        return messages

    except SlackApiError as e:
        print(f"[Slack API Error] {e.response['error']}")
        return []


# -------------------- LLM ---------------------
def run_llm(prompt: str) -> str:
    """
    Generic helper to send a prompt to the LLM and return the response text.
    """
    payload = {
        "model": MODEL_NAME,
        "messages": [{"role": "system", "content": prompt}],
    }

    try:
        response = requests.post(ENDPOINT, headers=HEADERS, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()

        # Debug full JSON (optional)
        print("[DEBUG] Raw LLM JSON:", data)

        return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print("Error in run_llm:", e, response.text if 'response' in locals() else "")
        return "Error: LLM call failed"



# ---------------- CSV addition -------------------
def add_new_messages_to_csv(channel_name, channel_type, new_messages):
    existing = load_csv(MESSAGES_CSV) or []

    # Build keys using SlackTS (preferred) otherwise Timestamp + Content
    existing_keys = {
        (msg.get("Channel"), msg.get("Sender"), msg.get("SlackTS", msg.get("Timestamp")), msg.get("Content"))
        for msg in existing
    }

    # Find latest SlackTS in existing CSV for this channel
    latest_ts = None
    for msg in existing:
        if msg.get("Channel") == channel_name and msg.get("SlackTS"):
            try:
                ts_float = float(msg["SlackTS"])
                if latest_ts is None or ts_float > latest_ts:
                    latest_ts = ts_float
            except:
                continue

    fieldnames = ["ID", "Channel", "Sender", "Timestamp", "SlackTS", "Content", "Type", "Summary"]
    current_id = max([int(msg["ID"]) for msg in existing], default=0)
    new_added = []

    for msg in new_messages:
        ts_value = msg.get("SlackTS", msg.get("Timestamp"))

        # Skip messages older than latest_ts
        try:
            if latest_ts and float(ts_value) <= latest_ts:
                continue
        except:
            pass

        # Check if this exact message already exists
        key = (channel_name, msg["Sender"], ts_value, msg["Content"])
        if key in existing_keys:
            continue  # skip duplicates

        # Otherwise add to CSV
        current_id += 1
        record = {
            "ID": str(current_id),
            "Channel": channel_name,
            "Sender": msg["Sender"],
            "Timestamp": msg.get("Timestamp"),
            "SlackTS": msg.get("SlackTS", ""),
            "Content": msg["Content"],
            "Type": channel_type,
            "Summary": msg.get("Summary", "")
        }
        existing.append(record)
        existing_keys.add(key)
        new_added.append(record)

    if new_added:
        save_csv(MESSAGES_CSV, existing, fieldnames)

    return new_added



# ---------------- Background fetch -----------------
def start_slack_background_fetch(interval_minutes=5):
    def fetch_loop():
        while True:
            print("[SLACK_FETCH] Running background Slack fetch...")
            user_map = get_user_map()
            channels = load_csv(CHANNELS_CSV) or get_channels()
            for ch in channels:
                try:
                    new_messages = fetch_messages_from_slack(ch["channel_id"])
                    add_new_messages_to_csv(ch["channel_name"], ch.get("type", "public"), new_messages)
                except Exception as e:
                    print(f"[ERROR] Failed fetching messages for channel {ch['channel_name']}: {e}")
            time.sleep(interval_minutes * 60)  # sleep for 5 minutes
    thread = threading.Thread(target=fetch_loop, daemon=True)
    thread.start()
    print(f"[INFO] Slack background fetch started with interval {interval_minutes} minute(s).")

# ---------------- Sender match -----------------
def get_correct_sender_name(user_input, csv_path=SENDERS_CSV):
    try:
        with open(csv_path, mode="r", encoding="utf-8") as file:
            reader = csv.DictReader(file)
            sender_names = [row["sender_name"] for row in reader if "sender_name" in row]

        user_input_lower = user_input.lower()

        # First try full match (case-insensitive)
        for sender in sender_names:
            if sender.lower() in user_input_lower:
                return sender

        # Optionally: fuzzy / partial match (if only first name given)
        for sender in sender_names:
            sender_parts = sender.lower().split()
            if any(part in user_input_lower for part in sender_parts):
                return sender

        return None
    except Exception as e:
        print(f"[ERROR] Sender match failed: {e}")
        return None


# ---------------- Prompt generator -----------------
def prompt_to_fetch_answer(messages, user_input):
    combined_messages = ""
    for msg in messages:
        combined_messages += f"[{msg.get('Timestamp')}] {msg.get('Sender')}: {msg.get('Content')}\n"
    prompt = f"User query: {user_input}\n\nRelevant Slack messages:\n{combined_messages}\nAnswer based on the above messages."
    return prompt

# ---------------- Main Handler -----------------
def slack_query_handler(user_input: str):
    print(f"[INFO] User input: {user_input}")
    channel_input = None
    channel_id = None

    # ---------------- Channel extraction ----------------
    match = re.search(r"#(\S+)", user_input)
    if match:
        channel_input = match.group(1)
        print(f"[INFO] Channel extracted: #{channel_input}")

    # ---------------- Channel ID lookup ----------------
    if channel_input:
        try:
            for row in load_csv(CHANNELS_CSV):
                if row.get("channel_name", "").lower() == f"#{channel_input.lower()}":
                    channel_id = row.get("channel_id")
                    print(f"[INFO] Found channel ID in CSV: {channel_id}")
                    break
        except Exception as e:
            print(f"[WARNING] Reading channels.csv failed: {e}")

    # Fallback: fetch channel list from Slack
    if not channel_id and channel_input:
        try:
            channels = get_channels()
            for ch in channels:
                if ch["channel_name"].lower() == f"#{channel_input.lower()}":
                    channel_id = ch["channel_id"]
                    print(f"[INFO] Channel ID fetched from Slack: {channel_id}")
                    break
        except Exception as e:
            print(f"[ERROR] Slack fetch for channel failed: {e}")

    # ---------------- Sender extraction ----------------
    sender_input = None
    possible_sender = get_correct_sender_name(user_input)
    if possible_sender and possible_sender.lower() in user_input.lower():
        sender_input = possible_sender
        print(f"[INFO] Sender matched: {sender_input}")
    else:
        print("[INFO] No explicit sender found in user input")

    # ---------------- Fetch messages from Slack ----------------
    slack_failed = False
    new_count = 0
    if channel_id:
        try:
            messages_from_slack = fetch_messages_from_slack(channel_id, sender_input)
            print(f"[INFO] {len(messages_from_slack)} messages fetched from Slack")

            if messages_from_slack:
                # Load current CSV for comparison
                existing = load_csv(MESSAGES_CSV) or []
                existing_keys = {m.get("SlackTS") for m in existing if m.get("SlackTS")}

                # Keep only new messages
                new_messages = []
                for m in messages_from_slack:
                    if m.get("SlackTS") in existing_keys:
                        print(f"[DEBUG] ALREADY IN CSV → [{m['Timestamp']}] {m['Sender']}: {m['Content']}")
                    else:
                        print(f"[DEBUG] NEW → [{m['Timestamp']}] {m['Sender']}: {m['Content']}")
                        new_messages.append(m)

                # Persist only new ones
                if new_messages:
                    add_new_messages_to_csv(f"#{channel_input}", "public", new_messages)
                    new_count = len(new_messages)

            if new_count > 0:
                print(f"[INFO] {new_count} new messages added to CSV")
            else:
                print("[INFO] No new messages to add, CSV already up to date")

        except Exception as e:
            print(f"[ERROR] Slack fetch failed: {e}")
            slack_failed = True
    else:
        slack_failed = True

    # ---------------- Always use CSV for answering ----------------
    messages_to_use = load_csv(MESSAGES_CSV) or []
    messages_to_use = [
        m for m in messages_to_use
        if (not channel_input or m.get("Channel", "").lower() == f"#{channel_input.lower()}")
        and (not sender_input or m.get("Sender", "").lower() == sender_input.lower())
    ]

    if slack_failed:
        print("[INFO] Using messages.csv due to Slack failure or no channel match")

    # ---------------- Debug: print messages ----------------
    if not messages_to_use:
        print("[DEBUG] No messages available for LLM.")
        return "No messages found matching the query."
    else:
        print("[DEBUG] Messages being sent to LLM:")
        for i, msg in enumerate(messages_to_use, start=1):
            print(f"   {i}. [{msg.get('Timestamp')}] {msg.get('Sender')}: {msg.get('Content')}")

    # ---------------- Build final LLM input ----------------
    messages_text = "\n".join(
        f"- [{msg.get('Timestamp')}] {msg.get('Sender')}: {msg.get('Content')}"
        for msg in messages_to_use
    )
    final_prompt = (
        "You are a helpful assistant analyzing Slack messages.\n\n"
        f"User request:\n{user_input}\n\n"
        f"Relevant messages:\n{messages_text}\n\n"
        "Provide one answer."
    )

    print("[DEBUG] Final Prompt to LLM:\n", final_prompt[:1000], "...")

    # ---------------- Call LLM ----------------
    print("[INFO] Sending to LLM...")
    try:
        llm_response = run_llm(final_prompt)
        print("[INFO] LLM response received")
        print("[DEBUG] LLM raw response:", repr(llm_response))
        return llm_response
    except Exception as e:
        print(f"[ERROR] run_llm failed: {e}")
        return "The assistant could not process your request at the moment. Please try again later."