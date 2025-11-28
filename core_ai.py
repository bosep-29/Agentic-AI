import os
import json
import requests


import csv
import time
import threading
from datetime import datetime, timedelta, timezone



import concurrent.futures

from reminder_ai import main as reminder_main
from reminder_ai import check_due_reminders
from slack_subagent import slack_query_handler
from gmail_subagent import gmail_query_handler
from gmail_subagent import start_gmail_background_fetch

from concurrent.futures import ThreadPoolExecutor, as_completed
from slack_subagent import slack_query_handler, start_slack_background_fetch


def background_reminder_checker():
    """
    Continuously checks for due reminders every few seconds in a background thread.
    """
    print("[REMINDER_CHECKER] Starting background reminder checker thread...")
    while True:
        try:
            check_due_reminders()
        except Exception as e:
            print(f"[REMINDER_CHECKER] Error during reminder check: {e}")
        time.sleep(3) 


# ---------------- Config ----------------
API_KEY = "sk-or-v1-xxxxxx"
MODEL_NAME = "moonshotai/kimi-k2"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"

ROLLING_BUFFER_FILE = "rolling_buffer.txt"
LONG_TERM_MEMORY_FILE = "long_term_memory.jsonl"

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
}


# ---------------- Core Logic ----------------
def ask_llm(prompt: str) -> str:
    """
    Generic helper to send a prompt to the LLM and return the response text.
    """
    payload = {
        "model": MODEL_NAME,
        "messages": [{"role": "system", "content": prompt}],
    }

    try:
        response = requests.post(ENDPOINT, headers=HEADERS, json=payload)
        data = response.json()
        return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print("Error in ask_llm:", e, response.text if 'response' in locals() else "")
        return ""



def save_to_buffer(message: str, role: str = "user"):
    """
    Append a message to the rolling buffer file with role prefix.
    role should be either 'user' or 'system'.
    """
    prefix = f"{role}: "
    with open(ROLLING_BUFFER_FILE, "a", encoding="utf-8") as f:
        f.write(prefix + message.strip() + "\n")



def get_current_timestamp():
    """Return current local time (IST) in ISO 8601 format with timezone offset."""
    IST = timezone(timedelta(hours=5, minutes=30))  # UTC+5:30
    now = datetime.now(IST)
    return now.isoformat()  # e.g., "2025-08-22T11:31:04.693280+05:30"



def process_for_long_term_memory(user_input: str):
    """Send user_input to LLM with memory prompt and save JSON if valid."""

    # ------------------ Add current timestamp at the start ------------------
    current_timestamp = get_current_timestamp()  # IST timestamp

    prompt = f"""
When the user provides a message, decide if it contains information worth storing in long-term memory.

If yes:
- From the user’s message, extract the most valuable atomic fact, event, or insight that should persist in long-term memory. 
- Summarize faithfully in 1–2 sentences. 
- Remove filler, questions, or meta-discussion unless those themselves are the fact to preserve. 
- Keep concrete details (who, what, when, where). 
- If the user pasted external content, either store it verbatim if short, or chunk it into separate entries if long. 
- Output as a clean natural-language string suitable for a "content" field in a JSON line.
- Create one JSON object per atomic fact, event, or insight.
- Always include:
  - "timestamp": the exact date/time (ISO 8601 format, with timezone).
  - "tag": the category or domain (e.g., "meeting", "health", "food", "principle", "slack").
  - "content": a faithful 1–2 sentence summary of the fact/event/insight.
  - "source": "user"
- Include optional fields when relevant:
  - "person": if a named individual is involved.
  - "device": if the message is about hardware.
  - "channel": if the content is from Slack, YouTube, email, etc.
- If user pasted long external content:
  - If small, include verbatim in "content".
  - If large, chunk into multiple JSON objects with the same tag and different timestamps.

If no (ephemeral confirmations like “yes”, “do it”, “ok”), do not store anything.

User message:
{user_input}
"""

    result = ask_llm(prompt)

    if result:
        try:
            # If LLM returns JSON, inject current timestamp
            lines_to_save = []
            for line in result.splitlines():
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    obj = json.loads(line)
                    obj["timestamp"] = current_timestamp  # overwrite with correct IST timestamp
                    lines_to_save.append(json.dumps(obj))

            if lines_to_save:
                with open(LONG_TERM_MEMORY_FILE, "a", encoding="utf-8") as f:
                    f.write("\n".join(lines_to_save) + "\n")

        except Exception as e:
            print("Error saving long-term memory:", e)






# ---------------- gmails.csv to long_term_memory.json----------------------------------------- ----------------
file_lock = threading.Lock()######  one input at a time will be processed


def process_gmail_for_long_term_memory(email_text: str, gmail_id: str = None):
    """Special Gmail version: saves emails into long-term memory with source=gmail."""

    # ------------------ Fallback timestamp ------------------
    current_timestamp = datetime.now(timezone.utc).isoformat()
    csv_timestamp = None

    # If gmail_id is provided, look up the exact "Timestamp" from gmails.csv
    if gmail_id:
        try:
            with open("gmails.csv", newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    if row.get("gmailId") == gmail_id or row.get("ID") == gmail_id:
                        csv_timestamp = row.get("Timestamp") 
                        break
        except FileNotFoundError:
            pass

    prompt = f"""
You are a memory extraction system.#### user name is Priyanka Bose

The SYSTEM will provide an email message and its metadata (from gmails.csv). Your task:
- Decide if the email contains information worth storing in long-term memory.
- If yes, extract the most important atomic facts, events, or insights.
- Summarize faithfully in 1–3 sentences each.
- Always return valid **newline-delimited JSON objects**, nothing else.

Each JSON object must have:
- "timestamp": copy exactly from gmails.csv ("Timestamp" column). If missing, use the current system time.
- "tag": a relevant category (e.g., "gmail", "meeting", "reminder", "invoice", "notification", "personal").
- "content": a concise 1–3 sentence summary of the fact/event/insight.
- "source": always "gmail"
- "subject": copy exactly from gmails.csv ("Subject" column).
- "gmailId": copy exactly from gmails.csv ("gmailId" column).
- "Sender": copy exactly from gmails.csv ("Sender" column).

Optional fields (include when applicable):
- "person": if an individual is mentioned.
- "device": if about hardware.
- "channel": if it refers to another platform/service.

STRICT RULES:
- Do not assume, rewrite, or modify "Sender", "gmailId", or "subject". Copy them exactly as provided below.
- If the email is trivial (spam, filler, "ok", "thanks"), output nothing.
- Ignore promotional/advertisement emails (ads, marketing, newsletters).
- Always include personal info related emails (finance, health, personal matters).
- If multiple insights exist, output multiple JSON lines (not a JSON array).

Metadata from gmails.csv:
- Timestamp: {row['Timestamp']}
- Sender: {row['Sender']}
- Subject: {row['Subject']}
- gmailId: {row['gmailId']}

Email message body:
{email_text}
"""

    result = ask_llm(prompt)
    if not result:
        return

    try:
        # Extract only JSON lines
        json_lines = [
            line.strip()
            for line in result.splitlines()
            if line.strip().startswith("{") and line.strip().endswith("}")
        ]
        if not json_lines:
            print(" No valid Gmail memories extracted.")
            return

        with file_lock, open(LONG_TERM_MEMORY_FILE, "a", encoding="utf-8") as f:
            for jl in json_lines:
                obj = json.loads(jl)

                #  Inject Timestamp from gmails.csv if available, else fallback
                obj["timestamp"] = csv_timestamp or current_timestamp

                if gmail_id:
                    obj["gmailId"] = gmail_id  # persist ID for deduplication
                f.write(json.dumps(obj) + "\n")

        print(f" Saved {len(json_lines)} Gmail memories.")
    except Exception as e:
        print(" Error saving Gmail memory:", e)



def load_seen_gmail_ids():
    """Load already stored Gmail IDs from long_term_memory.jsonl."""
    seen = set()
    if os.path.exists(LONG_TERM_MEMORY_FILE):
        with open(LONG_TERM_MEMORY_FILE, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                    if obj.get("source") == "gmail" and "gmailId" in obj:
                        seen.add(obj["gmailId"])
                except Exception:
                    continue
    return seen



def watch_gmail_csv():
    """Continuously watch gmails.csv and process new emails into long-term memory."""
    seen_ids = load_seen_gmail_ids()
    print(f" Gmail watcher initialized. Already seen {len(seen_ids)} Gmail IDs.")

    while True:
        try:
            with open("gmails.csv", newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    gmail_id = row.get("gmailId") or row.get("ID")
                    if gmail_id and gmail_id not in seen_ids:
                        seen_ids.add(gmail_id)
                        email_text = (
                            f"Subject: {row.get('Subject','')}\n"
                            f"Timestamp: {row.get('gmailTS','')}\n\n"
                            f"{row.get('Body','')}"
                        )
                        process_gmail_for_long_term_memory(email_text, gmail_id=gmail_id)
        except FileNotFoundError:
            pass
        time.sleep(30)


######----------gmails.csv to long_term_memory.json------------------------------------------------------------------


def handle_user_input(user_inputs):
    """
    Main entrypoint when user provides input(s).
    Can handle a single string or a list of strings (multiple messages).
    """
    if isinstance(user_inputs, str):
        messages = [user_inputs.strip()]
    elif isinstance(user_inputs, list):
        messages = [str(msg).strip() for msg in user_inputs if str(msg).strip()]
    else:
        raise ValueError("user_inputs must be a string or list of strings")

    for msg in messages:
        save_to_buffer(msg, role="user")   # save user input
        process_for_long_term_memory(msg)

# ---------------- Subagent Detection ----------------
def general_prompt():
    """
    System prompt for Kimi K2 core AI assistant.
    This defines the classification logic for reminder, Slack, and Gmail tasks.
    """
    return """
You are Kimi K2, the Core General AI assistant.
Keep responses concise. Output ONLY task codes, nothing else.

You control specialized agents:
- reminder_ai → create, check, or delete reminders
- slack_subagent → handle Slack-related queries
- gmail_subagent → handle Gmail-related queries

--- Reminder Detection Rules ---
- Explicit reminder words: “remind me”, “set a reminder”, “alert me”, “schedule reminder”
- Implicit reminder words: “tell me”, “ping me”, “don’t let me forget”, “make sure I…”, “notify me”, “ask me later”
- Action + future time: “Call John in 2 hours”, “Recharge phone at 6 pm”, “Water plants tomorrow at 8 am”
- Only future time allowed
→ Output: TASK: create_reminder

- To check reminders: “show reminders”, “list reminders”, “what’s scheduled”, “upcoming alerts”
→ Output: TASK: check_reminder

- To delete reminders: “cancel reminder”, “delete task”, “stop alert”
→ Output: TASK: delete_reminder

--- Slack Detection Rules ---
Trigger if user mentions:
- Slack explicitly (“send message on Slack”, “post in Slack”, “list Slack channels”)
- Or any channel prefixed with # (e.g. “check #general”, “post to #team”)
- Or Slack status/notifications/messages
→ Output: TASK: slack_query

--- Gmail Detection Rules ---
Trigger if user mentions:
- Gmail explicitly (“get emails”, “send email”, “show unread emails”)
- Or a sender email address (e.g. john@example.com)
- Or retrieving/sending/filtering messages
→ Output: TASK: gmail_query

--- IMPORTANT ---
- If the input involves MULTIPLE agents, output ALL relevant tasks, separated by commas.
- Example: “At 7 pm remind me to check #general on Slack” → TASK: create_reminder, TASK: slack_query
- Example: “Remind me at 8 pm to check john@example.com’s email” → TASK: create_reminder, TASK: gmail_query
- Example: “Set a reminder for 6 pm and also fetch Slack #dev updates” → TASK: create_reminder, TASK: slack_query

--- Example Classifications ---
- “Tell me to recharge my mobile after 2 minutes” → TASK: create_reminder
- “Ping me when it’s time for lunch” → TASK: create_reminder
- “What reminders do I have?” → TASK: check_reminder
- “List all upcoming alerts for today” → TASK: check_reminder
- “Show my reminders for tomorrow” → TASK: check_reminder
- “Cancel the meeting reminder” → TASK: delete_reminder
- “Delete the reminder for tomorrow morning” → TASK: delete_reminder
- “Stop the alert I set for 5 pm” → TASK: delete_reminder
- “Send a message on Slack to #general” → TASK: slack_query
- “List all Slack channels” → TASK: slack_query
- “Give me the latest mail from john@example.com” → TASK: gmail_query
- “Show my unread emails” → TASK: gmail_query
- “Remind me to call at 6 pm and also check #projectX on Slack” → TASK: create_reminder, TASK: slack_query
- “At 7 pm remind me to check john@example.com’s latest email” → TASK: create_reminder, TASK: gmail_query
- “Set a reminder to check #general on Slack at 6 pm” → TASK: create_reminder, TASK: slack_query
- “Remind me at 5 pm to fetch unread Gmail” → TASK: create_reminder, TASK: gmail_query
"""




import threading
from datetime import datetime

# -------------------- Subagent Detection --------------------

def detect_subagent_prompt(user_input: str) -> str:
    """Detect which subagent should handle the user_input and generate subagent-specific prompts."""

    # Load rolling buffer
    try:
        with open(ROLLING_BUFFER_FILE, "r", encoding="utf-8") as f:
            rolling_buffer = f.read().strip()
    except FileNotFoundError:
        rolling_buffer = ""

    # Load long-term memory
    try:
        with open(LONG_TERM_MEMORY_FILE, "r", encoding="utf-8") as f:
            long_term_memory = "\n".join(f.readlines())
    except FileNotFoundError:
        long_term_memory = ""

    # Build LLM prompt with STRICT format
    prompt = f"""
{general_prompt()}

The user's name is **Priyanka Bose**. Keep this context in mind.

Context:
Rolling Buffer:
{rolling_buffer}

Long-Term Memory:
{long_term_memory}

User Input:
{user_input}

Your job:

STEP 1 — Retrieval First:
- *Try to answer the user query/perform the task given by user**directly** from the Rolling Buffer and/or Long-Term Memory except in the case of gmail related user query/task/input.
- *If you can produce a complete and accurate answer using these sources, output only that answer.
- *In this case, do **NOT** assign any task or generate any subagent prompt.
- It very well might be possible that user input might contain one or more than one queries or tasks etc. that the user might want an answer to / might want your help with.
- To answer any gmail related query you will find reference data in long term memory as each email has some content in the long term memory along with the Sender, Subject.
  Each email has **Sender, Subject, Content, and GmailID** stored there.  Collect all relevant GmailIDs that match the query that you feel are required to answer the user query/complete the task given by user.

STEP 2 — Subagent Decision (only if the info in rolling buffer or long term memory is not sufficient or you feel that latest data is required to answer the user query or perform the task given by user but 
for Gmail related tasks compulsorily generate a Gmail subagent task, even if partial information is already in memory, to ensure accuracy.):
- If the query cannot be fully satisfied from memory, then decide which subagent(s) should handle it.
- Respond with one or more tasks or 'TASK: none' if none apply. 


STEP 3 — Prompt Generation (mandatory when subagents are needed):
- Make sure that for **each detected subagent/task**, you **mandatorily** also give the **corresponding prompt** 
    that tells the subagent exactly what to do or what info you require to answer the user query. Do not skip this step under any circumstances.
- If the user has asked you to perform some task like saving a reminder for something or fetch some message from any #channel, try that the prompt you give to the subagent is as similar as the user request meaning 
   there should be as minimal context loss as possible.
- for gmail send the corresponding gmailid also from the related long term memory reference data you found in long term memory. 
  It might be possible that to answer an user query you might find multiple matching references in long term memory so output all the corresponding gmailIDs

- For each detected task, output in the **exact strict format below**:

TASK: <task_name>
Prompt for <task_name>: "<exactly what that subagent must do>"

-- Rules to avoid mixing:
- Each TASK must be followed immediately by its own Prompt.
- Prompts must only describe the responsibility of that subagent.
- Do NOT merge multiple subagent instructions into one prompt.
- If multiple tasks exist, repeat the format separately for each.

Example (for a reminder + Slack task):
TASK: create_reminder
Prompt for create_reminder: "Set a reminder for Priyanka Bose to call John at 7 pm."

TASK: slack_query
Prompt for slack_query: "Retrieve the latest message from #general."

Gmail example:
TASK: gmail_query
Prompt for gmail_query: "Retrieve emails related to meeting with Rahul."
GmailIDs: <related_gmail_ids>
"""
    try:
        return ask_llm(prompt)
    except Exception as e:
        print(f"[Error] LLM failed to generate prompt: {e}")
        return "TASK: none"



# -------------------- Run Subagents --------------------

def run_subagents(user_input: str):
    """Detect tasks and run corresponding subagents, returning outputs."""
    response = detect_subagent_prompt(user_input)
    lines = response.splitlines()

    tasks_prompts = {}
    current_tasks = []

    for line in lines:
        line = line.strip()
        if line.startswith("TASK:"):
            # Handle multiple tasks separated by commas
            task_parts = [t.strip() for t in line.split(",") if t.strip()]
            current_tasks = task_parts
            for task in current_tasks:
                tasks_prompts[task] = ""
        elif current_tasks and line.startswith("Prompt for"):
            start = line.find('"')
            end = line.rfind('"')
            if start != -1 and end != -1 and end > start:
                prompt_text = line[start + 1:end]
                for task in current_tasks:
                    tasks_prompts[task] = prompt_text

    if not tasks_prompts:
        print("No subagents detected for this input.")
        return {}

    # Display detected tasks
    print("\n[Subagent Detection Results]")
    for task, prompt in tasks_prompts.items():
        print(f"{task} -> {prompt}")
    print("---------------------------------------------------\n")

    # Map tasks to functions
    agent_dispatch = {
        "TASK: create_reminder": lambda prompt: reminder_main(prompt, creation_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), mode="save"),
        "TASK: check_reminder":  lambda prompt: reminder_main(prompt, creation_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), mode="check"),
        "TASK: delete_reminder": lambda prompt: reminder_main(prompt, creation_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), mode="stop"),
        "TASK: slack_query":     lambda prompt: slack_query_handler(prompt),
        "TASK: gmail_query":     lambda prompt: gmail_query_handler(prompt)
    }

    outputs = {}

    def call_agent(task, prompt):
        agent_func = agent_dispatch.get(task)
        if not agent_func:
            outputs[task] = {"error": "Unknown task"}
            return
        try:
            outputs[task] = agent_func(prompt)
        except Exception as e:
            outputs[task] = {"error": str(e)}

    # Run tasks (parallel if multiple)
    if len(tasks_prompts) > 1:
        threads = []
        for task, prompt in tasks_prompts.items():
            t = threading.Thread(target=call_agent, args=(task, prompt))
            t.start()
            threads.append(t)
        for t in threads:
            t.join()
    else:
        task, prompt = next(iter(tasks_prompts.items()))
        call_agent(task, prompt)

    return outputs


# -------------------- Main Loop --------------------

if __name__ == "__main__":
    print("AI Memory System Running... (type 'exit' to quit)")

    # Start background services
    start_gmail_background_fetch(interval_minutes=5)   # Changed from 15 to 5 mins
    threading.Thread(target=background_reminder_checker, daemon=True).start()
    start_slack_background_fetch(interval_minutes=5)    # 1-hour interval

    # === NEW: Start Gmail CSV watcher to push into long-term memory ===
    threading.Thread(target=watch_gmail_csv, daemon=True).start()

    while True:
        user_input = input("You: ")
        if user_input.lower() in ["exit", "quit"]:
            print("Exiting AI Memory System.")
            break

        # Save user input
        save_to_buffer(user_input, role="user")
        process_for_long_term_memory(user_input)

        # -----------------------------
        # Detect which subagent(s) should handle this input
        detected_prompt = detect_subagent_prompt(user_input)
        print(f"[Debug] Detected Subagent Prompt:\n{detected_prompt}")
        # -----------------------------

        # Run subagents based on the detected prompt
        outputs = run_subagents(user_input)
        if outputs:
            print("Subagent Outputs:")
            for task, output in outputs.items():
                print(f"{task} -> {output}")

                # === Save subagent output to long-term memory ===
                process_for_long_term_memory({
                    "timestamp": datetime.now().isoformat(),
                    "source": task,       # reminder / gmail / slack
                    "content": output
                })

                # === Save also into rolling buffer as SYSTEM ===
                save_to_buffer(f"[{task}] {output}", role="system")

        else:
            print("No actions performed by subagents.")





