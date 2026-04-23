#!/usr/bin/env python3
"""
Local test script for the AI Travel Assistant.

Setup (one-time):
    pip install -r requirements.txt

Run the Flask server in one terminal:
    ANTHROPIC_API_KEY=sk-ant-... SERPAPI_KEY=your-key python main.py

Then run this script in another terminal:
    python test_local.py

The script tests:
  - Claude NLU parameter extraction
  - Same-day bargain ticket filtering (4h window)
  - Future-date searches (no filter)
  - Round-trip searches
  - Missing-parameter handling
"""

import requests
import json
from datetime import datetime, timedelta

BASE_URL = "http://localhost:5000"

def chat(message, label=""):
    tag = f"[{label}] " if label else ""
    print(f"\n{'='*60}")
    print(f"{tag}User: {message}")
    print("─" * 60)

    try:
        resp = requests.post(
            f"{BASE_URL}/chat",
            json={"message": message},
            timeout=30
        )
        data = resp.json()
    except requests.exceptions.ConnectionError:
        print("ERROR: Could not connect to http://localhost:5000")
        print("Make sure the Flask server is running: python main.py")
        return
    except Exception as e:
        print(f"ERROR: {e}")
        return

    if "parameters" in data:
        print(f"Extracted params: {json.dumps(data['parameters'], indent=2)}")
    print()
    print(data.get("text") or data.get("error") or "(empty response)")

def main():
    today     = datetime.now().strftime("%Y-%m-%d")
    tomorrow  = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    next_week = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")

    print("AI Travel Assistant — Local Test Suite")
    print(f"Server: {BASE_URL}  |  Today: {today}")

    # 1. Same-day search → bargain filter kicks in (flights < 4h away are hidden)
    chat(
        f"I want to fly one-way from Toronto to New York today",
        label="Same-day bargain"
    )

    # 2. Tomorrow's search → no bargain filter, shows all results
    chat(
        f"Find me the cheapest one-way flight from London to Paris on {tomorrow}",
        label="Future date"
    )

    # 3. Round trip with budget
    chat(
        f"Round trip from Miami to Dubai, departing {tomorrow}, returning {next_week}, budget $1500",
        label="Round trip + budget"
    )

    # 4. Natural language relative dates
    chat(
        "I need to get from Los Angeles to Tokyo tomorrow, one way, under $800",
        label="Relative date + budget"
    )

    # 5. Missing destination → Claude should ask for it
    chat(
        "I want to fly from Toronto next Friday",
        label="Missing destination"
    )

    # 6. Missing date → Claude should ask for it
    chat(
        "One-way flight from New York to London",
        label="Missing date"
    )

if __name__ == "__main__":
    main()
