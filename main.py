# Updates:
# - Added support for round-trip and one-way flights
# - Implemented flight type handling (round_trip/one_way)
# - Added separate date handling for each flight type
# - Enhanced flight sorting by price (lowest first)
# - Added alternative date suggestions when no flights found
# - Improved response formatting with trip type indication
# - Replaced Dialogflow NLU with Claude API (/chat endpoint)
# - Added early bargain ticket filtering (4h before departure)
#   - Retained previous features:
#     - Structured flight data response
#     - Email sending capability
#     - Flight details context storage
#     - Error handling and logging
#     - IATA code mapping
#     - Best 3 flight options display
#     - Booking URL inclusion

import os
import json
import logging
import google.auth
from flask import Flask, request, jsonify
from google.cloud import secretmanager
import requests
import functions_framework
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime, timezone
import anthropic

# Initialize Flask app
app = Flask(__name__)

# Function to get secret — checks env vars first for local development
def get_secret(secret_name):
    env_key = secret_name.upper().replace("-", "_")
    if os.environ.get(env_key):
        return os.environ[env_key]
    try:
        _, project = google.auth.default()
        client = secretmanager.SecretManagerServiceClient()
        secret_path = f"projects/{project}/secrets/{secret_name}/versions/latest"
        response = client.access_secret_version(request={"name": secret_path})
        return response.payload.data.decode("UTF-8")
    except Exception as e:
        logging.error(f"Error getting secret: {e}")
        return None

# API keys
SERPAPI_KEY = get_secret("SERPAPI_KEY")
ANTHROPIC_API_KEY = get_secret("ANTHROPIC_API_KEY")

# Minimum hours before departure for a ticket to qualify as a bargain
BARGAIN_MIN_HOURS_BEFORE_DEPARTURE = 4

# Stable system prompt for flight parameter extraction (no timestamps — injected per-message)
FLIGHT_EXTRACTION_SYSTEM = """You are a flight booking assistant that extracts structured flight search parameters from natural language.

Valid city names (use EXACTLY as shown): Miami, Dubai, New York, Los Angeles, London, Paris, Tokyo, Toronto, Chicago, San Francisco, Boston, Dallas, Atlanta, Washington, Seattle, Houston, Mexico City, Madrid, Barcelona, Berlin, Rome, Amsterdam, Singapore, Hong Kong, Bangkok, Sydney.

Extraction rules:
- flight_type: "one-way" or "round_trip"; default to "one-way" if unclear
- departure_city / destination_city: must match a valid city exactly, or null if not mentioned
- outbound_date: YYYY-MM-DD; resolve relative terms (tomorrow, next Monday) using the date provided; null if not specified
- return_date: YYYY-MM-DD for round trips; null otherwise
- budget: USD number only (strip $ signs); null if not mentioned"""

# Manually mapped IATA codes for major cities
IATA_CODES = {
    "Miami": "MIA", "Dubai": "DXB", "New York": "JFK", "Los Angeles": "LAX",
    "London": "LHR", "Paris": "CDG", "Tokyo": "HND", "Toronto": "YYZ",
    "Chicago": "ORD", "San Francisco": "SFO", "Boston": "BOS", "Dallas": "DFW",
    "Atlanta": "ATL", "Washington": "DCA", "Seattle": "SEA", "Houston": "IAH",
    "Mexico City": "MEX", "Madrid": "MAD", "Barcelona": "BCN", "Berlin": "BER",
    "Rome": "FCO", "Amsterdam": "AMS", "Singapore": "SIN", "Hong Kong": "HKG",
    "Bangkok": "BKK", "Sydney": "SYD"
}

def get_iata_code(city_name):
    """Retrieve the IATA code from a predefined dictionary."""
    return IATA_CODES.get(city_name, None)

def is_same_day_search(outbound_date):
    today = datetime.now(timezone.utc).date()
    try:
        return datetime.strptime(outbound_date, "%Y-%m-%d").date() == today
    except ValueError:
        return False

def is_bargain_eligible(departure_time_str):
    """Return True if the flight departs at least BARGAIN_MIN_HOURS_BEFORE_DEPARTURE hours from now."""
    if not departure_time_str:
        return False
    try:
        # SerpAPI returns local departure time as "YYYY-MM-DD HH:MM"
        departure_dt = datetime.strptime(departure_time_str, "%Y-%m-%d %H:%M")
        now = datetime.now()
        hours_until = (departure_dt - now).total_seconds() / 3600
        return hours_until >= BARGAIN_MIN_HOURS_BEFORE_DEPARTURE
    except ValueError:
        return False

def parse_flight_intent(user_message):
    """Use Claude to extract flight parameters from natural language."""
    if not ANTHROPIC_API_KEY:
        raise ValueError("ANTHROPIC_API_KEY is not set. Set it as an environment variable for local testing.")

    today = datetime.now().strftime("%Y-%m-%d")
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    response = client.messages.create(
        model="claude-haiku-4-5",
        max_tokens=256,
        system=FLIGHT_EXTRACTION_SYSTEM,
        output_config={"format": {
            "type": "json_schema",
            "schema": {
                "type": "object",
                "properties": {
                    "flight_type": {"type": "string", "enum": ["one-way", "round_trip"]},
                    "departure_city": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "destination_city": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "outbound_date": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "return_date": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "budget": {"anyOf": [{"type": "number"}, {"type": "null"}]}
                },
                "required": ["flight_type", "departure_city", "destination_city",
                             "outbound_date", "return_date", "budget"],
                "additionalProperties": False
            }
        }},
        # Inject today's date in the user message so system prompt stays stable
        messages=[{"role": "user", "content": f"Today is {today}. {user_message}"}]
    )

    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)

def search_flights(departure_id, arrival_id, outbound_date, return_date=None, flight_type=1):
    """Fetches flight data from SerpAPI."""
    try:
        url = "https://serpapi.com/search"
        params = {
            "engine": "google_flights",
            "departure_id": departure_id,
            "arrival_id": arrival_id,
            "outbound_date": outbound_date,
            "currency": "USD",
            "hl": "en",
            "api_key": SERPAPI_KEY
        }

        # Add type and return_date only for round trips
        if flight_type == 1:  # round trip
            params["type"] = 1
            if return_date:
                params["return_date"] = return_date
            else:
                return {"error": "Return date is required for round-trip flights"}
        else:  # one way
            params["type"] = 2

        logging.info(f"SerpAPI request params: {params}")

        response = requests.get(url, params=params)
        response.raise_for_status()
        data = response.json()

        logging.info(f"SerpAPI raw response: {data}")

        flights = []
        if "best_flights" in data:
            flight_list = data["best_flights"]
        elif "other_flights" in data:
            flight_list = data["other_flights"]
        else:
            return {
                "best_options": [],
                "error": "No flights found in the response"
            }

        for flight_option in flight_list:
            segments = flight_option.get("flights", [])
            departure_time = ""
            if segments:
                departure_time = segments[0].get("departure_airport", {}).get("time", "")
            flight_info = {
                "airline": flight_option.get("airline", "Unknown"),
                "price": flight_option.get("price", "N/A"),
                "duration": flight_option.get("total_duration", ""),
                "booking_url": flight_option.get("booking_token", ""),
                "departure_time": departure_time,
            }
            flights.append(flight_info)

        # Sort by price
        flights.sort(key=lambda x: float(x["price"]) if isinstance(x["price"], (int, float, str)) else float('inf'))

        return {
            "best_options": flights[:3],
            "search_params": params
        }

    except requests.exceptions.RequestException as e:
        logging.error(f"SerpAPI request error: {e}")
        return {"error": f"API request failed: {str(e)}"}
    except Exception as e:
        logging.error(f"Unexpected error in search_flights: {e}")
        return {"error": f"Unexpected error: {str(e)}"}

def _search_and_format_flights(flight_type, departure_city, destination_city,
                                outbound_date, return_date, budget):
    """Core flight search + bargain filtering + response formatting."""
    departure_code = get_iata_code(departure_city)
    destination_code = get_iata_code(destination_city)

    if not departure_code or not destination_code:
        return f"Sorry, I couldn't find airport codes for {departure_city} or {destination_city}."

    if not outbound_date:
        return "Please specify a departure date."

    if flight_type == "round_trip" and not return_date:
        return "For round-trip flights, I need to know your return date. When would you like to return?"

    flight_type_num = 2 if flight_type == "one-way" else 1
    flights = search_flights(
        departure_code,
        destination_code,
        outbound_date,
        return_date if flight_type == "round_trip" else None,
        flight_type_num
    )

    logging.info(f"Flight search results: {json.dumps(flights, indent=2)}")

    if "error" in flights:
        return f"Sorry, I encountered an error: {flights['error']}"

    if not flights.get("best_options"):
        return (f"I couldn't find any flights from {departure_city} to {destination_city} "
                f"for {outbound_date}. Try different dates or cities.")

    # For same-day searches keep only flights departing >= BARGAIN_MIN_HOURS_BEFORE_DEPARTURE hours from now
    same_day = is_same_day_search(outbound_date)
    available_flights = flights["best_options"]
    if same_day:
        available_flights = [f for f in available_flights if is_bargain_eligible(f.get("departure_time", ""))]

    if not available_flights:
        return (
            f"No same-day bargain flights from {departure_city} to {destination_city} "
            f"depart at least {BARGAIN_MIN_HOURS_BEFORE_DEPARTURE} hours from now. "
            f"Try searching for a future date."
        )

    bargain_header = "🏷️ Same-day bargain flights" if same_day else "flights"
    response_text = f"I found these {bargain_header} from {departure_city} to {destination_city}:\n\n"

    for i, flight in enumerate(available_flights, 1):
        price = float(flight['price']) if isinstance(flight['price'], (int, float, str)) else 0.0
        duration_mins = int(flight['duration']) if flight['duration'] else 0
        hours = duration_mins // 60
        mins = duration_mins % 60
        duration_str = f"{hours}h {mins}m" if hours > 0 else f"{mins}m"

        google_flights_url = (
            f"https://www.google.com/travel/flights?"
            f"q=Flights%20to%20{destination_code}%20from%20{departure_code}"
            f"%20on%20{outbound_date}"
        )
        if flight_type == "round_trip":
            google_flights_url += f"%20return%20{return_date}"

        bargain_label = "🏷️ Bargain!\n" if same_day else ""
        departure_display = f"🕐 Departure: {flight['departure_time']}\n" if flight.get("departure_time") else ""
        option_text = (
            f"Option {i}:\n"
            f"{bargain_label}"
            f"💰 Price: ${price:.2f}\n"
            f"✈️ Airline: {flight['airline']}\n"
            f"⏱️ Duration: {duration_str}\n"
            f"{departure_display}"
        )

        if flight_type == "round_trip":
            option_text += (
                f"📅 Outbound: {outbound_date}\n"
                f"📅 Return: {return_date}\n"
            )
        else:
            option_text += f"📅 Date: {outbound_date}\n"

        option_text += f"🔗 Book here: {google_flights_url}\n\n"
        response_text += option_text

    if budget and budget > 0:
        cheapest_price = float(available_flights[0]["price"]) if available_flights else 0
        if cheapest_price <= budget:
            response_text += f"✅ Good news! I found flights within your budget of ${budget}."
        else:
            response_text += f"⚠️ Note: The cheapest flight (${cheapest_price:.2f}) is above your budget of ${budget}."

    return response_text

# Initialize Secret Manager client
secret_client = secretmanager.SecretManagerServiceClient()

def get_email_credentials():
    project_id = "ai-travel-assistant-451501"
    email_secret_name = f"projects/{project_id}/secrets/email-credentials/versions/latest"
    response = secret_client.access_secret_version(name=email_secret_name)
    return json.loads(response.payload.data.decode('UTF-8'))

def send_email(to_email, flight_details):
    try:
        logging.info(f"Starting email send process to: {to_email}")
        credentials = get_email_credentials()

        if not credentials:
            logging.error("❌ Failed to get email credentials from Secret Manager")
            raise Exception("Email credentials not found")

        logging.info("Got credentials, preparing email...")

        msg = MIMEMultipart()
        msg['From'] = f"AI Travel Assistant <{credentials['email']}>"
        msg['To'] = to_email
        msg['Subject'] = "Your Flight Search Results ✈️"

        body = f"""
Hello!

Here are your flight search results from AI Travel Assistant:

{flight_details['text']}

You can book your flight directly here:
{flight_details['bookingUrl']}

Need help? Just reply to this email and our team will assist you.

Safe travels! ✈️
AI Travel Assistant
        """

        msg.attach(MIMEText(body, 'plain'))

        logging.info("Connecting to SMTP server...")

        try:
            with smtplib.SMTP('smtp.gmail.com', 587) as server:
                logging.info("Connected to SMTP server")
                server.starttls()
                logging.info("TLS enabled")
                logging.info(f"Attempting login with email: {credentials['email']}")
                server.login(credentials['email'], credentials['password'])
                logging.info("Login successful")
                logging.info("Sending email...")
                server.send_message(msg)
                logging.info(f"✅ Email sent successfully to {to_email}")
        except smtplib.SMTPAuthenticationError as auth_error:
            logging.error(f"❌ SMTP Authentication failed: {auth_error}")
            raise
        except smtplib.SMTPException as smtp_error:
            logging.error(f"❌ SMTP error occurred: {smtp_error}")
            raise
        except Exception as e:
            logging.error(f"❌ Unexpected error during SMTP operation: {e}")
            raise

    except Exception as e:
        logging.error(f"❌ Email sending error: {str(e)}")
        raise e

# ── Dialogflow webhook (kept for backward compatibility) ──────────────────────

@functions_framework.http
def dialogflowwebhook(request):
    try:
        req = request.get_json()
        parameters = req.get("queryResult", {}).get("parameters", {})

        logging.info(f"Webhook request: {json.dumps(req, indent=2)}")

        flight_type = parameters.get("flight_type", "")
        departure_city = parameters.get("departure_city", "")
        destination_city = parameters.get("destination_city", "")
        outbound_date = parameters.get("outbound_date", "")
        return_date = parameters.get("return_date", "")
        budget = parameters.get("budget", {}).get("amount", 0)

        if not get_iata_code(departure_city) or not get_iata_code(destination_city):
            return jsonify({
                "fulfillmentText": f"Sorry, I couldn't find airport codes for {departure_city} or {destination_city}."
            })

        outbound_date = outbound_date.split('T')[0]
        if return_date:
            return_date = return_date.split('T')[0]

        if flight_type == "round_trip" and not return_date:
            return jsonify({
                "fulfillmentText": "For round-trip flights, I need to know your return date. When would you like to return?"
            })

        response_text = _search_and_format_flights(
            flight_type or "one-way", departure_city, destination_city,
            outbound_date, return_date, budget
        )

        return jsonify({"fulfillmentText": response_text})

    except Exception as e:
        logging.error(f"Webhook error: {str(e)}")
        return jsonify({"fulfillmentText": "Sorry, I encountered an error processing your request."})

# ── Claude-powered chat endpoint (replaces Dialogflow) ───────────────────────

def _cors_headers():
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }

@functions_framework.http
def chatwebhook(request):
    """Accepts plain text, uses Claude to extract parameters, returns flight results."""
    if request.method == "OPTIONS":
        return ("", 204, _cors_headers())

    try:
        data = request.get_json(silent=True) or {}
        user_message = data.get("message", "").strip()

        if not user_message:
            return jsonify({"error": "No message provided"}), 400

        params = parse_flight_intent(user_message)
        logging.info(f"Parsed parameters: {params}")

        flight_type = params.get("flight_type") or "one-way"
        departure_city = params.get("departure_city")
        destination_city = params.get("destination_city")
        outbound_date = params.get("outbound_date")
        return_date = params.get("return_date")
        budget = params.get("budget") or 0

        if not departure_city:
            return jsonify({"text": "Which city are you flying from?", "parameters": params})
        if not destination_city:
            return jsonify({"text": "Which city are you flying to?", "parameters": params})
        if not outbound_date:
            return jsonify({"text": "What date would you like to fly?", "parameters": params})

        response_text = _search_and_format_flights(
            flight_type, departure_city, destination_city,
            outbound_date, return_date, budget
        )

        return jsonify({"text": response_text, "parameters": params}, 200, _cors_headers())

    except Exception as e:
        logging.error(f"Chat webhook error: {e}")
        return jsonify({
            "text": "Sorry, I encountered an error processing your request.",
            "error": str(e)
        }), 500

# Flask routes for local development / testing

@app.route('/chat', methods=['POST', 'OPTIONS'])
def chat():
    if request.method == "OPTIONS":
        resp = app.make_response("")
        resp.headers.update(_cors_headers())
        resp.status_code = 204
        return resp

    try:
        data = request.get_json(silent=True) or {}
        user_message = data.get("message", "").strip()

        if not user_message:
            return jsonify({"error": "No message provided"}), 400

        params = parse_flight_intent(user_message)
        logging.info(f"Parsed parameters: {params}")

        flight_type = params.get("flight_type") or "one-way"
        departure_city = params.get("departure_city")
        destination_city = params.get("destination_city")
        outbound_date = params.get("outbound_date")
        return_date = params.get("return_date")
        budget = params.get("budget") or 0

        if not departure_city:
            return jsonify({"text": "Which city are you flying from?", "parameters": params})
        if not destination_city:
            return jsonify({"text": "Which city are you flying to?", "parameters": params})
        if not outbound_date:
            return jsonify({"text": "What date would you like to fly?", "parameters": params})

        response_text = _search_and_format_flights(
            flight_type, departure_city, destination_city,
            outbound_date, return_date, budget
        )

        return jsonify({"text": response_text, "parameters": params})

    except Exception as e:
        logging.error(f"Chat route error: {e}")
        return jsonify({
            "text": "Sorry, I encountered an error processing your request.",
            "error": str(e)
        }), 500

# Run Flask app (for local testing)
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    app.run(debug=True)
