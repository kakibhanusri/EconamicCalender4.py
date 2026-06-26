import os
import sys
import time
import requests
import telebot
import html
import pytz
import pandas as pd
from datetime import datetime, timedelta
from deep_translator import GoogleTranslator
from groq import Groq
from ecocal import Calendar
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask
from threading import Thread

# --- SYSTEM ENCODING ---
sys.stdout.reconfigure(encoding='utf-8')

# ==========================================================
# ⚙ CONFIGURATION & API KEYS (Render Environment Variables)
# ==========================================================
TOKEN = os.environ.get("TELEGRAM_TOKEN", "") 
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")     
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "") 

bot = telebot.TeleBot(TOKEN) if TOKEN else None
IST = pytz.timezone("Asia/Kolkata")

# డూప్లికేట్ అలర్ట్స్ రాకుండా ఉండటానికి లోకల్ మెమరీ సెట్ (ఫిక్స్ చేసాను సర్)
sent_live_events = set()
economic_calendar_cache = {}
last_reset_date = datetime.now(IST).date()

def log(msg):
    print(f"[{datetime.now(IST).strftime('%H:%M:%S')}] {msg}")

def translate_to_telugu(text):
    try: 
        return GoogleTranslator(source='auto', target='te').translate(text)
    except: 
        return text

groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

def get_groq_analysis(prompt_text):
    if not groq_client: 
        return "AI విశ్లేషణ ప్రస్తుతం అందుబాటులో లేదు."
    try:
        chat_completion = groq_client.chat.completions.create(
            messages=[{"role": "user", "content": f"మీరు ఒక stock market నిపుణుడు. ఈ డేటాను చదివి, చంటి గారికి అర్థమయ్యేలా 2-3 సులభమైన తెలుగు వాక్యాల్లో విశ్లేషణ ఇవ్వండి. మార్కెట్ పెరుగుతుందా లేదా తగ్గుతుందా అని చెప్పండి: {prompt_text}"}],
            model="llama-3.3-70b-versatile",
        )
        return chat_completion.choices[0].message.content
    except Exception as e:
        return "AI విశ్లేషణ లోడింగ్ లోపం."

# ==========================================================
# 📅 FREE ECONOMIC CALENDAR INTEGRATION (FREE ECOCAL)
# ==========================================================
def fetch_economic_calendar_data(start_date, end_date):
    global economic_calendar_cache
    cache_key = f"{start_date}_{end_date}"

    if cache_key in economic_calendar_cache:
        log("📅 Economic calendar data from cache")
        return economic_calendar_cache[cache_key]

    try:
        log(f"📅 Fetching economic calendar from {start_date} to {end_date}...")
        ec = Calendar(startHorizon=start_date, endHorizon=end_date, withDetails=True, nbThreads=1)
        df = ec.getCalendar()

        if df is None or df.empty:
            log("⚠ Economic calendar empty")
            return None

        # టైమ్ జోన్ కన్వర్షన్ ఇక్కడే ముందే చేసి పెట్టుకుంటున్నాం సర్
        df['DateTime'] = pd.to_datetime(df['Start'], format='%m/%d/%Y %H:%M:%S', errors='coerce', utc=True).dt.tz_convert(IST)

        economic_calendar_cache[cache_key] = df
        log(f"✅ Economic calendar loaded: {len(df)} events")
        return df

    except Exception as e:
        log(f"❌ Economic calendar fetch error: {e}")
        return None

def fetch_economic_calendar(days=1):
    try:
        now_ist = datetime.now(IST)
        start_datetime = now_ist
        end_datetime = now_ist + timedelta(hours=24)
        
        start_date = start_datetime.strftime('%Y-%m-%d')
        end_date = end_datetime.strftime('%Y-%m-%d')
        
        df = fetch_economic_calendar_data(start_date, end_date)
        
        if df is None or df.empty:
            return ["☀ <b>తదుపరి 24 గంటల్లో ఎటువంటి ఈవెంట్స్ లేవు చంటి గారు.</b>"]
        
        # టైమ్ రేంజ్ ఫిల్టర్
        df = df[(df['DateTime'] >= start_datetime) & (df['DateTime'] <= end_datetime)]
        
        if df.empty:
            return ["☀ <b>తదుపరి 24 గంటల్లో ఈవెంట్స్ ఏవీ లేవు చంటి గారు.</b>"]
            
        allowed_countries = ['IN', 'IND', 'US', 'USA', 'CN', 'CHN', 'JP', 'JPN', 'EU', 'EUR']
        df = df[df['countryCode'].notna()]
        df = df[df['countryCode'].str.upper().str.strip().isin(allowed_countries)]
        
        if df.empty:
            return ["☀ <b>ఎంచుకున్న దేశాల (IN, US, CN, JP, EU) ఈవెంట్స్ ఏవీ లేవు చంటి గారు.</b>"]
        
        impact_order = {'HIGH': 0, 'MEDIUM': 1, 'LOW': 2}
        df['ImpactOrder'] = df['Impact'].str.upper().map(impact_order).fillna(3)
        df = df.sort_values(by=['ImpactOrder', 'DateTime'])
        
        messages_list = []
        report = f"📅 <b>తదుపరి 24 గంటల ఆర్థిక క్యాలెండర్</b>\n"
        report += f"🕒 {start_datetime.strftime('%d-%b %I:%M %p')} నుండి {end_datetime.strftime('%d-%b %I:%M %p')} వరకు\n\n"
        
        country_names = {
            'US': 'United States 🇺🇸', 'USA': 'United States 🇺🇸',
            'IN': 'India 🇮🇳', 'IND': 'India 🇮🇳', 
            'JP': 'Japan 🇯🇵', 'JPN': 'Japan 🇯🇵', 
            'CN': 'China 🇨🇳', 'CHN': 'China 🇨🇳', 
            'EU': 'Euro Zone 🇪🇺', 'EUR': 'Euro Zone 🇪🇺', 
        }
        
        for _, row in df.iterrows():
            impact_val = str(row['Impact']).upper()
            if impact_val == 'HIGH': impact_icon = "🔴 High"
            elif impact_val == 'MEDIUM': impact_icon = "🟡 Medium"
            else: impact_icon = "⚪ Low"
                
            event_time = row['DateTime'].strftime('%d %b, %I:%M %p')
            c_code = str(row['countryCode']).upper().strip()
            country = html.escape(str(country_names.get(c_code, c_code)))
            
            event_name = html.escape(str(row['Name']))
            telugu_name = html.escape(str(translate_to_telugu(row['Name'])))
            
            actual_val = html.escape(str(row['actual'])) if pd.notna(row['actual']) else "Waiting... ⏳"
            forecast_val = html.escape(str(row['consensus'])) if pd.notna(row['consensus']) else "N/A"
            prev_val = html.escape(str(row['previous'])) if pd.notna(row['previous']) else "N/A"
            
            event_block = f"📅 <b>{event_time}</b>\n"
            event_block += f"🌍 {country} | {event_name}\n"
            event_block += f"📝 <b>వివరణ:</b> {telugu_name}\n"
            event_block += f"✅ Actual: <b>{actual_val}</b> | Est: {forecast_val} | Prev: {prev_val}\n"
            event_block += f"🔥 ఇంపాక్ట్: {impact_icon}\n"
            event_block += "──────────────────\n\n"
            
            if len(report) + len(event_block) > 3500:
                messages_list.append(report)
                report = f"📅 <b>తదుపరి 24 గంటల ఆర్థిక క్యాలెండర్ (Contd...)</b>\n\n" + event_block
            else:
                report += event_block
        
        if report:
            messages_list.append(report)
        return messages_list 
        
    except Exception as e:
        log(f"❌ Calendar report error: {e}")
        return [f"❌ సమస్య వచ్చింది: {html.escape(str(e)[:150])}"]
    
def check_for_live_updates():
    """Live economic calendar updates - `sent_live_events` బగ్ ఫిక్స్ చేశాను సర్"""
    global sent_live_events
    try:
        today = datetime.now(IST).strftime('%Y-%m-%d')
        df = fetch_economic_calendar_data(today, today)

        if df is None or df.empty:
            return

        allowed_countries = ['IN', 'IND', 'US', 'USA', 'CN', 'CHN', 'JP', 'JPN', 'EU', 'EUR']
        country_names = {
            'US': 'United States 🇺🇸', 'USA': 'United States 🇺🇸',
            'IN': 'India 🇮🇳', 'IND': 'India 🇮🇳', 
            'JP': 'Japan 🇯🇵', 'JPN': 'Japan 🇯🇵', 
            'CN': 'China 🇨🇳', 'CHN': 'China 🇨🇳', 
            'EU': 'Euro Zone 🇪🇺', 'EUR': 'Euro Zone 🇪🇺'
        }

        for _, row in df.iterrows():
            c_code = str(row['countryCode']).upper().strip() if pd.notna(row['countryCode']) else ""
            if c_code not in allowed_countries:
                continue

            impact_val = str(row['Impact']).upper()
            if c_code not in ['IN', 'IND'] and impact_val not in ['HIGH', 'MEDIUM']:
                continue

            event_name = row['Name']
            country = country_names.get(c_code, c_code)
            actual = str(row['actual']).strip() if pd.notna(row['actual']) else ""

            if not actual or actual in ['nan', 'None', 'Waiting... ⏳']:
                continue

            # యునిక్ ఐడీ బగ్ ఫిక్స్
            event_id = f"{event_name}_{c_code}_{today}"
            if event_id in sent_live_events:
                continue

            estimate = str(row['consensus']) if pd.notna(row['consensus']) else "N/A"
            prev = str(row['previous']) if pd.notna(row['previous']) else "N/A"
            display_time = row['DateTime'].strftime('%I:%M %p') if 'DateTime' in row else "Today"

            ai_analysis = get_groq_analysis(f"Event: {event_name}, Actual: {actual}, Expected: {estimate}, Country: {country}")
            telugu_event_name = translate_to_telugu(event_name)

            msg = (
                f"🔔 <b>లైవ్ రిజల్ట్ అప్డేట్! ({country})</b>\n"
                f"──────────────────────\n"
                f"📊 <b>ఈవెంట్:</b> {html.escape(str(event_name))}\n"
                f"📝 <b>వివరణ:</b> {html.escape(str(telugu_event_name))}\n"
                f"🕒 <b>సమయం:</b> {display_time}\n\n"
                f"✅ <b>Actual:</b> <code>{html.escape(str(actual))}</code>\n"
                f"📉 <b>Expected:</b> {html.escape(str(estimate))}\n"
                f"🔄 <b>Previous:</b> {html.escape(str(prev))}\n"
                f"──────────────────────\n"
                f"🤖 <b>AI విశ్లేషణ:</b>\n{ai_analysis}"
            )
            
            if bot:
                bot.send_message(CHAT_ID, msg, parse_mode='HTML')
            sent_live_events.add(event_id)
            log(f"🎯 Live Alert Sent for {event_name}.")
            time.sleep(1)

    except Exception as e:
        log(f"❌ Live Economic Update Error: {e}")

def daily_reset_job():
    global last_reset_date, sent_live_events, economic_calendar_cache
    current_date = datetime.now(IST).date()
    if current_date > last_reset_date:
        sent_live_events.clear()
        economic_calendar_cache.clear()
        last_reset_date = current_date
        log("🔄 Daily Local Memory Reset Success.")

def morning_master_job():
    daily_reset_job()
    if bot and CHAT_ID:
        for chunk in fetch_economic_calendar(1):
            if chunk and chunk.strip(): 
                bot.send_message(CHAT_ID, chunk, parse_mode='HTML', disable_web_page_preview=True)

# ==========================================================
# 🤖 BOT COMMANDS & SERVER
# ==========================================================
if bot:
    @bot.message_handler(commands=['start'])
    def cmd_start(message): 
        bot.reply_to(message, "🚀 <b>సింపుల్ ఎకనామిక్ క్యాలెండర్ బాట్ రెడీ చంటి గారు!</b>", parse_mode='HTML')

    @bot.message_handler(commands=['today', 'events'])
    def handle_calendar_commands(message):
        bot.reply_to(message, "⏳ Ecocal నుండి లైవ్ డేటా తెస్తున్నాను సార్...")
        for chunk in fetch_economic_calendar(days=1):
            bot.send_message(message.chat.id, chunk, parse_mode='HTML', disable_web_page_preview=True)

app = Flask('')
@app.route('/')
def home(): 
    return "Ecocal Only Bot is Running!"

if __name__ == "__main__":
    scheduler = BackgroundScheduler(timezone="Asia/Kolkata")
    scheduler.add_job(morning_master_job, 'cron', hour=5, minute=50)
    scheduler.add_job(check_for_live_updates, 'interval', minutes=2)
    scheduler.start()
    
    Thread(target=lambda: app.run(host='0.0.0.0', port=int(os.environ.get("PORT", 8080)))).start()
    log("🟢 Ecocal Bot Polling Started...")
    
    if bot and CHAT_ID:
        try:
            bot.send_message(
                CHAT_ID, 
                "🚀 <b>చంటి గారు, మీ ఎకనామిక్ క్యాలెండర్ బాట్ విజయవంతంగా స్టార్ట్ అయింది సార్!</b>\n\n"
                "• ఉదయం 05:50 కి క్యాలెండర్ రిపోర్ట్ పంపుతుంది.\n"
                "• ప్రతి 2 నిమిషాలకు లైవ్ రిజల్ట్స్ కోసం చెక్ చేస్తూ ఉంటుంది. 👍", 
                parse_mode='HTML'
            )
            log("📬 Startup message sent to Telegram.")
        except Exception as e:
            log(f"⚠️ Startup message failed: {e}")

    if bot:
        bot.infinity_polling(skip_pending=True)