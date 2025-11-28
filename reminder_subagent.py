import os
import json
import requests
from datetime import datetime, timedelta
import difflib
import re
import string
from dateutil.parser import parse as date_parse, ParserError






REMINDER_FILE = "reminder.json"

if not os.path.exists(REMINDER_FILE):
    with open(REMINDER_FILE, "w") as f:
        json.dump({"recurring": [], "one-time": []}, f, indent=2)

API_KEY = "sk-or-v1-xxxxxxx"
MODEL_NAME = "moonshotai/kimi-k2"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"




tools = [
    {
        "type": "function",
        "function": {
            "name": "save_reminder",
            "description": "Create a reminder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": { "type": "string" },
                    "time": { "type": "string" },
                    "time_of_creation": { "type": "string" },
                    "when": { "type": "string" }  
                },
                "required": ["task", "time", "time_of_creation"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "check_reminder",
            "description": "Check the status of a specific reminder task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": { "type": "string" }
                },
                "required": ["task"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "check_due_reminders",
            "description": "Trigger this to check all saved reminders and identify if any are due (recurring or one-time).",
            "parameters": {
                "type": "object",
                "properties": {}
            }
        }
    }
]



stop_reminder_tool = {
    "type": "function",
    "function": {
        "name": "stop_reminder",
        "description": "Stop or cancel a reminder task.",
        "parameters": {
            "type": "object",
            "properties": {
                "task": { "type": "string" }
            },
            "required": ["task"]
        }
    }
}

tools.append(stop_reminder_tool)




def load_reminders():
    if not os.path.exists(REMINDER_FILE):
        return {"recurring": [], "one-time": []}

    try:
        with open(REMINDER_FILE, "r") as f:
            data = json.load(f)

            if isinstance(data, dict):
                return {
                    "recurring": data.get("recurring", []),
                    "one-time": data.get("one-time", [])
                }
            elif isinstance(data, list):
                
                return {"recurring": [], "one-time": data}

            return {"recurring": [], "one-time": []}
    except Exception as e:
        print(f"Error loading reminders: {e}")
        return {"recurring": [], "one-time": []}




def save_reminder_prompt(creation_time, reminder_input):
    now = datetime.now()
    current_time = now.strftime("%Y-%m-%d %H:%M:%S")
    current_day = now.strftime("%A")

    return f"""
Today is {current_day}, {current_time}.
The reminder was created at: {creation_time}
Raw user input: \"{reminder_input}\"

Your task is to extract structured reminder information and call the tool `save_reminder`.

STRICT INSTRUCTION:
- If the input contains ANY reference to time, date, or repetition 
  (e.g., "today", "tomorrow", "at 5 pm", "in 10 minutes", "every Monday", "daily", 
  "on 25th December", "next week"), you MUST call the `save_reminder` tool.
- No exceptions. Do not reply with plain text in such cases.
- If no valid time is found, respond with: "Cannot understand the reminder time."
- Always parse the time and fill in the correct `time` field in YYYY-MM-DD HH:MM:SS format.

Expected behavior:
- Extract the **core task** (e.g., "take medicine", "walk").
- Interpret time-related phrases such as:
    • "in 1 minute"
    • "tomorrow at 9 AM"
    • "every Thursday at 7:30 PM"
    • "daily at 6:45 PM"
    • "today at 4 PM"
    • "tomorrow at 4 PM"
    • "remind me today at 4 PM to send a message"
    • "remind me tomorrow at 4 PM to attend meeting"

Behavior for **One-Time Reminders**:
- Trigger only once at the specified date and time.
- If the specified time has passed for today, schedule it for the next valid day.
- Do not store the `when` field.

Behavior for **Recurring Reminders**:
- Trigger repeatedly based on the interval or pattern in the user input (e.g., daily, every Friday, every 2 hours).
- Calculate the next occurrence based on today’s date and current time.
- Keep the `when` field exactly as the user phrased it (natural language form).
- If today is a matching day and the time is still ahead, trigger today; otherwise, trigger the next matching day.

Output Format:
Call tool `save_reminder` with a dictionary:
For **one-time** reminders:
{{
  "task": "<clean task>",
  "time": "<next trigger time, format YYYY-MM-DD HH:MM:SS>",
  "time_of_creation": "{creation_time}",
  "reminded": false,
  "isrequiredanymore": true
}}

For **recurring** reminders:
{{
  "task": "<clean task>",
  "time": "<next trigger time, format YYYY-MM-DD HH:MM:SS>",
  "time_of_creation": "{creation_time}",
  "when": "{reminder_input}",
  "reminded": false,
  "isrequiredanymore": true
}}

Rules:
- For recurring reminders, include `when`.
- For one-time reminders, exclude `when`.
- Do NOT include date/time in the `task`.
- If the time is in the past or current time, respond: "Cannot set reminders in the past or for the current time."
-If the reminder time is later today (i.e., a future time on the current day), schedule it for today.
-If the reminder time has already passed today, schedule it for the next valid occurrence (e.g., tomorrow or the next recurring date).

Examples that MUST trigger `save_reminder`:
1. "Remind me today at 4 pm to call John"
2. "Remind me tomorrow at 9:30 am to attend the meeting"
3. "Set a reminder for every Friday at 3:15 pm to water the plants"
4. "Daily at 6:45 pm take medicine"
5. "In 10 minutes, check the oven"
6. "Next week Monday 8 am start project work"

Only use the `save_reminder` tool in these cases.
"""




def save_reminders(all_reminders):
    try:
        with open(REMINDER_FILE, "w") as f:
            json.dump(all_reminders, f, indent=2)
    except Exception as e:
        print(f"Error saving reminders: {e}")



def save_reminder(args):
    reminders = load_reminders()

    task = args.get("task", "").lower()
    when = args.get("when", "").lower()

    # Determine if reminder is recurring
    is_recurring = any(kw in task or kw in when for kw in ["every", "daily", "weekly", "monthly"])
    category = "recurring" if is_recurring else "one-time"

    # Ensure time format is correct
    try:
        datetime.strptime(args["time"], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return "Invalid time format. Could not parse reminder time correctly."

    # For one-time reminders, remove 'when'
    if not is_recurring:
        args.pop("when", None)

    # Duplicate prevention applies to both categories
    for r in reminders.get(category, []):
        if (
            r.get("task", "").lower() == task and
            r.get("time") == args["time"] and
            r.get("isrequiredanymore", True)
        ):
            return f"Duplicate {category} reminder exists."

    # Clean unnecessary fields
    args.pop("last_reminded", None)
    args.pop("type", None)

    # Set defaults
    args.setdefault("reminded", False)
    args.setdefault("isrequiredanymore", True)

    # Append and save
    reminders.setdefault(category, [])
    reminders[category].append(args)
    save_reminders(reminders)

    return f"Reminder saved: {args['task']} at {args['time']}"



def check_reminder_by_user_prompt(user_input):
    now = datetime.now()
    current_time = now.strftime("%Y-%m-%d %H:%M:%S")
    current_day = now.strftime("%A")

    return f"""
Today is {current_day}, {current_time}.
You have access to the file 'reminder.json' which contains a dictionary with two keys: "recurring" and "one-time", each holding an array of reminder objects with these fields:
- task (string)
- time (YYYY-MM-DD HH:MM:SS)
- isrequiredanymore (boolean)
- when (string, only for recurring reminders)

User query: "{user_input}"

Your job:
Analyze the user's query and search ONLY within 'reminder.json' to find matching active reminders.

Detailed Instructions:
1. Extract from user query:
   - Time-related criteria:
       * Examples: "next 1 hour", "within 2 days", "today", "tomorrow", "on Monday", "at 5 PM", "on 15th August".
       * Accept relative dates, exact dates, and weekdays.
       * Treat all variations of the same date as equivalent:
         - "August 15th", "August 15", "15th August", "15 Aug" → all mean the same day.
       * If the query mentions a weekday and a date, use both:
         - Example: "15th August, Friday" → include reminders for that date AND recurring reminders for Fridays.

   - Task-related keywords:
       * Examples: "charge my mobile", "call John", "meeting with HR", "take medicine".
       * Match should be case-insensitive and allow partial matches.

2. Filter active reminders only:
   - Only reminders where `isrequiredanymore` is true.

3. Matching rules:
   - **One-time reminders**:
       * Use the `time` field to check if the reminder occurs on the queried date or within the requested time range.
   - **Recurring reminders**:
       * Ignore the `time` field.
       * Use the `when` field to determine if the reminder occurs on the queried date:
           - Daily reminders ("everyday") appear on every date.
           - Weekday-based reminders ("every Friday") appear only if the queried date matches the weekday.
   - Time-only query → return all active reminders in that time range.
   - Task-only query → return all active reminders matching the task keywords, regardless of time.
   - Time + Task query → return all active reminders satisfying both conditions.
   - Date-specific queries:
       * Include all one-time reminders for that date.
       * Include all recurring reminders that occur on that date based on the `when` field.

4. Matching specifics:
   - Ignore case and punctuation in comparisons.
   - Include reminders if their generated occurrence time overlaps partially with the query time window.

5. Output format:
   - If matches are found, return ONLY this exact JSON format:
     [
       {{"task": "<string>", "time": "<YYYY-MM-DD HH:MM:SS>", "recurrence": "recurring" or "one-time"}},
       ...
     ]
   - If no reminders match, respond exactly:
     No reminders found matching your query.

Important:
- DO NOT modify, create, or delete reminders.
- Only read and filter reminders from 'reminder.json'.
- **For recurring reminders, always generate the occurrence for the queried date based on `when`.**
- Treat all variations of the same date as equivalent (e.g., "August 15th" == "15 Aug" == "15th August").
- If a query mentions both a weekday and a date, include reminders matching either.

Examples:
- Query: "Do I have any reminder in the next 1 hour?"
  → Return all active reminders scheduled within 1 hour from {current_time}.

- Query: "Any reminders about charging my mobile?"
  → Return all active reminders with tasks containing "charging my mobile".

- Query: "Do I have any reminder to charge my mobile tomorrow?"
  → Return active reminders matching "charge my mobile" and scheduled for tomorrow.

- Query: "Do I have any reminders to take medicine?"
  → Return all active reminders with tasks containing "take medicine".

- Query: "Do I have any reminder on 15th August?"
  → Return:
       * All one-time reminders scheduled for 15th August.
       * All recurring reminders that occur on 15th August (daily reminders and weekday-specific reminders based on `when`).

- Query: "Do I have any reminder on Friday?"
  → Return all recurring reminders scheduled on Fridays and any one-time reminders falling on that Friday.

- Query: "Do I have any reminder on 15th August, Friday?"
  → Return all one-time reminders for 15th August AND all recurring reminders for Fridays.
"""









def check_due_reminders():
    all_reminders = load_reminders()
    now = datetime.now()
    updated = False
    due_reminders = []

    for category in ["recurring", "one-time"]:
        for r in all_reminders.get(category, []):
            if not r.get("isrequiredanymore", True):
                continue

            task = r.get("task", "Untitled Task")
            reminder_time_str = r.get("time", "").strip()

            try:
                reminder_time = datetime.strptime(reminder_time_str, "%Y-%m-%d %H:%M:%S")
            except Exception:
                print(f"[Skipped] Invalid time format in reminder: {task}")
                continue

            if now >= reminder_time:
                # Add temp keys for LLM if needed
                r["current_time"] = now.strftime("%H:%M:%S")
                r["current_date"] = now.strftime("%Y-%m-%d")
                r["current_day"] = now.strftime("%A")

                print(f"\n[Due Reminder] {task} ({category}) scheduled at {reminder_time_str}")

                filtered_r = {
                    "task": r.get("task"),
                    "when": r.get("when"),
                    "isrequiredanymore": r.get("isrequiredanymore", True),
                    "current_time": now.strftime("%H:%M:%S"),
                    "current_date": now.strftime("%Y-%m-%d"),
                    "current_day": now.strftime("%A"),
                }

                due_reminders.append(filtered_r)

                # Remove temp keys after adding to list
                r.pop("current_time", None)
                r.pop("current_date", None)
                r.pop("current_day", None)

                # Update next time or mark as reminded
                if category == "recurring":
                    when = r.get("when", "").lower()
                    if "every minute" in when:
                        next_time = reminder_time + timedelta(minutes=1)
                    elif "daily" in when:
                        next_time = reminder_time + timedelta(days=1)
                    elif "weekly" in when or re.search(r"every \w+day", when):
                        next_time = reminder_time + timedelta(weeks=1)
                    elif "monthly" in when:
                        next_time = reminder_time + timedelta(days=30)
                    elif "yearly" in when:
                        next_time = reminder_time + timedelta(days=365)
                    else:
                        next_time = reminder_time + timedelta(days=1)

                    r["time"] = next_time.strftime("%Y-%m-%d %H:%M:%S")
                    updated = True

                elif category == "one-time":
                    r["reminded"] = True
                    r["isrequiredanymore"] = False
                    updated = True

    if updated:
        save_reminders(all_reminders)

    return due_reminders  # Return list of due reminders

    

def stop_reminder_prompt(creation_time, reminder_input):
    return (
        f"You are a reminder assistant. The user wants to stop or cancel a reminder.\n"
        f"Reminder details: {reminder_input}\n"
        f"Current time: {creation_time}\n\n"
        f"Instructions:\n"
        "- Treat 'stop', 'cancel', 'delete', 'ignore' as stop commands.\n"
        "- Match reminders using partial/fuzzy matching; e.g., 'call' matches 'make a call'.\n"
        "- If multiple reminders match, pick the most relevant or ask for clarification.\n"
        "- Respond only with confirmation or clarification.\n"
    )






def stop_reminder(args):
    reminders = load_reminders()
    task_to_stop = args.get("task", "").strip().lower()

    stopped = False
    for category in ["recurring", "one-time"]:
        for r in reminders.get(category, []):
            if r.get("task", "").lower() == task_to_stop and r.get("isrequiredanymore", True):
                r["isrequiredanymore"] = False
                stopped = True

    if stopped:
        save_reminders(reminders)
        return f"Reminder '{task_to_stop}' stopped successfully."
    else:
        return f"No active reminder found for task: '{task_to_stop}'."





def check_mode(reminder_input_or_dict):  
    """Ask LLM to decide whether mode should be 'save', 'check', or 'stop'."""
    
    prompt = f"""
You are a mode classifier for a reminder system.
Classify the given user input into exactly one of these modes:
- 'save': To create or set a new reminder.
- 'check': To retrieve, list, or check existing reminders (including time-bound checks like "in next 1 hour").
- 'stop': To delete, cancel, or stop an existing reminder.

Classification Rules:
1. 'save' → Explicit mentions like "remind me", "set a reminder", "alert me", "schedule reminder"
   OR implicit mentions like "tell me", "ping me", "nudge me", "don't let me forget", "make sure I",
   "notify me", "ask me later" with any future time/date reference.
   Examples: 
     - "Recharge my phone after 2 minutes"
     - "Call John in 2 hours"
     - "Water the plants tomorrow at 8 am"

2. 'check' → Questions or requests to see existing reminders.
   Examples:
     - "What reminders do I have?"
     - "Do I have any reminders in the next 1 hour?"
     - "Check if I have any reminder in the next 30 minutes"
     - "Do I have a reminder for my medicine today?"
     - "Show my reminders for tomorrow"
     - "Any reminders for meetings today?"
     - "Check if I have a reminder to call mom"

3. 'stop' → Requests to cancel, delete, or remove reminders.
   Examples:
     - "Cancel the meeting reminder"
     - "Delete my medicine reminder"
     - "Remove the reminder to call John"

Input: {reminder_input_or_dict}
Respond with exactly one word: 'save', 'check', or 'stop'.
"""


    payload = {
        "model": MODEL_NAME,
        "messages": [
            {"role": "system", "content": "You classify the reminder action mode for a reminder system."},
            {"role": "user", "content": prompt}
        ]
    }

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json"
    }

    response = requests.post(ENDPOINT, json=payload, headers=headers)
    result = response.json()

    mode_decision = result["choices"][0]["message"]["content"].strip().lower()

    # Validate mode_decision, fallback to 'check' if unexpected
    if mode_decision not in {"save", "check", "stop"}:
        print(f"Unexpected mode_decision from LLM: '{mode_decision}', defaulting to 'check'")
        mode_decision = "check"

    print(f"check_mode decided: {mode_decision}")
    return mode_decision





def main(reminder_input_or_dict, creation_time=None, mode=None):
    from datetime import datetime
    import json
    import requests

    # Map task codes to internal modes
    task_mode_map = {
        "TASK: create_reminder": "save",
        "TASK: check_reminder": "check",
        "TASK: delete_reminder": "stop"
    }

    # If the input is a task code, automatically set mode
    if reminder_input_or_dict in task_mode_map:
        mode = task_mode_map[reminder_input_or_dict]
        # In this case, the actual reminder text will come from the generated prompt
        reminder_input_or_dict = creation_time  # reuse creation_time arg for prompt text

    print(f"* reminder_main called at {datetime.now().isoformat()} with input: {reminder_input_or_dict}")
    output_lines = ["Kimi K2 Reminder AI activated.\n"]
    output_lines.append(f"check_mode decided: {mode}")

    # Mode: SAVE
    if mode == "save":
        reminder_input = reminder_input_or_dict
        output_lines.append(f"Reminder input: {reminder_input}")
        output_lines.append(f"Parsed time: {creation_time}")

        messages = [
            {"role": "system", "content": save_reminder_prompt(creation_time, reminder_input)},
            {"role": "user", "content": f"{reminder_input} (Set time: {creation_time})"}
        ]

    # Mode: CHECK
    elif mode == "check":
        is_due_reminder = (
            isinstance(reminder_input_or_dict, dict) and
            all(k in reminder_input_or_dict for k in ["current_time", "current_date", "current_day", "when"])
        )

        if is_due_reminder:
            reminder_dict = reminder_input_or_dict
            output_lines.append("Reminder being checked (due reminder): " + str(reminder_dict))
            messages = [
                {"role": "system", "content": (
                    "You are a reminder assistant. If a reminder is due, just say:\n"
                    f"Reminder: {reminder_dict.get('task', 'Unnamed Task')}\n"
                    "Don't add any explanation or suggestions. Be short and precise."
                )},
                {"role": "user", "content": (
                    f"The reminder '{reminder_dict.get('task', '')}' was scheduled for "
                    f"{reminder_dict.get('when', '')} and now the current time is "
                    f"{reminder_dict.get('current_time', '')} on {reminder_dict.get('current_day', '')}, "
                    f"{reminder_dict.get('current_date', '')}. Is this reminder due?"
                )}
            ]
        else:
            user_query = reminder_input_or_dict.get("task", "").strip() if isinstance(reminder_input_or_dict, dict) else str(reminder_input_or_dict).strip()
            output_lines.append(f"User query checking reminders for input: '{user_query}'")

            reminders_data = load_reminders()
            filtered_reminders = {
                "recurring": [r for r in reminders_data.get("recurring", []) if r.get("isrequiredanymore", False)],
                "one-time": [r for r in reminders_data.get("one-time", []) if r.get("isrequiredanymore", False)]
            }

            system_prompt = (
                check_reminder_by_user_prompt(user_query) + "\n\n"
                f"Here are your active reminders data:\n{json.dumps(filtered_reminders, indent=2)}"
            )

            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_query}
            ]

    # Mode: STOP
    elif mode == "stop":
        reminder_input = reminder_input_or_dict
        output_lines.append(f"Stop reminder input: {reminder_input}")
        output_lines.append(f"Parsed time: {creation_time}")

        messages = [
            {"role": "system", "content": stop_reminder_prompt(creation_time, reminder_input)},
            {"role": "user", "content": f"{reminder_input} (Stop time: {creation_time})"}
        ]

    else:
        output_lines.append("Unknown mode. Use 'save', 'check', or 'stop'.")
        return "\n".join(output_lines)

    # Send request to model
    payload = {"model": MODEL_NAME, "messages": messages, "tools": tools, "tool_choice": "auto"}
    headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}

    try:
        res = requests.post(ENDPOINT, headers=headers, json=payload)
        out = res.json()
        tool_calls = out["choices"][0]["message"].get("tool_calls", [])
        output_lines.append("DEBUG: tool_calls = " + str(tool_calls))

        if tool_calls:
            for call in tool_calls:
                fn = call["function"]["name"]
                args = json.loads(call["function"]["arguments"])
                output_lines.append(f"TOOL CALL RECEIVED: {fn} {args}")

                if fn == "save_reminder":
                    res = save_reminder(args)
                    output_lines.append("Assistant: " + str(res))
                elif fn == "check_due_reminders":
                    if mode == "check" and is_due_reminder:
                        due_reminders = check_due_reminders()
                        if due_reminders:
                            for reminder in due_reminders:
                                output_lines.append("Assistant: Reminder due - " + str(reminder))
                        else:
                            output_lines.append("Assistant: No due reminders.")
                elif fn == "stop_reminder":
                    res = stop_reminder(args)
                    output_lines.append("Assistant: " + str(res))
        else:
            content = out["choices"][0]["message"].get("content", "")
            output_lines.append("Assistant: " + content)

    except Exception as e:
        output_lines.append("Error: " + str(e))

    return "\n".join(output_lines)
