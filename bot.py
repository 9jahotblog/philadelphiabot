import os
import json
import logging
import base64
import requests
from io import BytesIO
from datetime import datetime
from dotenv import load_dotenv

# Telegram Imports
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    ContextTypes,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters
)

# Load environment variables
load_dotenv()

# --- CONFIGURATION ---
USERS_DB = "users.json"
STATS_DB = "stats.json"
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
MEMORY_LIMIT = 30  
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ELVION_API_KEY = os.getenv("ELVION_API_KEY") # Use your Elvion Key
ELVION_BASE_URL = "https://web-production-9a18.up.railway.app/api/developer"

# Default Memory (System Prompt for Bobby)
DEFAULT_SYSTEM_PROMPT = (
    "You are Bobby, a friendly, creative, and code-savvy AI assistant. "
    "You help users with their questions, code, and ideas efficiently."
)

# --- LOGGING ---
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# --- DATABASE UTILS ---
def load_json(filename, default):
    if not os.path.exists(filename):
        with open(filename, 'w') as f:
            json.dump(default, f)
        return default
    try:
        with open(filename, 'r') as f:
            return json.load(f)
    except json.JSONDecodeError:
        return default

def save_json(filename, data):
    with open(filename, 'w') as f:
        json.dump(data, f, indent=4)

def update_stats(msg_type="text"):
    stats = load_json(STATS_DB, {"total_messages": 0, "total_images": 0, "total_users": 0})
    if msg_type == "text":
        stats["total_messages"] += 1
    elif msg_type == "image":
        stats["total_images"] += 1
    elif msg_type == "user":
        stats["total_users"] += 1
    save_json(STATS_DB, stats)

def get_user(user_id):
    users = load_json(USERS_DB, {})
    return users.get(str(user_id))

def save_user(user_id, user_data):
    users = load_json(USERS_DB, {})
    users[str(user_id)] = user_data
    save_json(USERS_DB, users)

# --- ELVION API CALLS ---

def call_bobby_chat(prompt, system_prompt=DEFAULT_SYSTEM_PROMPT):
    """
    Interacts with the Bobby Chat endpoint.
    """
    url = f"{ELVION_BASE_URL}/bobby/chat"
    headers = {
        "Authorization": f"Bearer {ELVION_API_KEY}",
        "Content-Type": "application/json"
    }
    
    # Bobby Endpoint Structure based on docs:
    # { "prompt": "...", "systemPrompt": "..." }
    payload = {
        "prompt": prompt,
        "systemPrompt": system_prompt
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        # Extract the text response. 
        # Note: Adjust 'response' key if API returns differently (e.g. 'content')
        return data.get("response", str(data))
    except Exception as e:
        logger.error(f"Bobby API Error: {e}")
        return "I encountered an error connecting to my brain. Please try again."

def generate_image_api(prompt, style_model):
    """
    Interacts with the Image Generation endpoint.
    """
    url = f"{ELVION_BASE_URL}/generate-image"
    headers = {
        "Authorization": f"Bearer {ELVION_API_KEY}",
        "Content-Type": "application/json"
    }
    
    # Using 1024x1024 as default resolution
    payload = {
        "prompt": prompt,
        "model": style_model,
        "width": 1024,
        "height": 1024
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        return data.get("image_b64")
    except Exception as e:
        logger.error(f"Image API Error: {e}")
        return None

# --- TELEGRAM HANDLERS ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = str(user.id)
    
    users = load_json(USERS_DB, {})
    if user_id not in users:
        users[user_id] = {
            "username": user.username,
            "first_name": user.first_name,
            "joined_at": datetime.now().isoformat(),
            "history": []
        }
        save_json(USERS_DB, users)
        update_stats("user")
        
    await update.message.reply_text(
        f"Hi {user.first_name}! I'm Bobby. 🤖\n\n"
        "💬 Just type to chat with me.\n"
        "🎨 Use `/image <description>` to generate art."
    )

async def chat_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Handles text messages by sending them to Bobby.
    """
    if not update.message or not update.message.text:
        return

    user_id = str(update.effective_user.id)
    user_input = update.message.text
    
    # Ensure user exists
    user_data = get_user(user_id)
    if not user_data:
        await start(update, context)
        user_data = get_user(user_id)

    history = user_data.get("history", [])
    
    # Send typing action
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")

    # Construct the prompt with history context
    # Since Bobby is stateless, we feed previous turns into the 'prompt' string
    conversation_str = ""
    for turn in history:
        conversation_str += f"User: {turn['user']}\nBobby: {turn['bot']}\n"
    
    full_prompt = f"{conversation_str}User: {user_input}\nBobby:"

    # Call API
    response_text = call_bobby_chat(full_prompt)

    # Save to history
    history.append({"user": user_input, "bot": response_text})
    if len(history) > MEMORY_LIMIT:
        history = history[-MEMORY_LIMIT:]
    
    user_data["history"] = history
    save_user(user_id, user_data)
    update_stats("text")

    await update.message.reply_text(response_text)

async def image_command_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Step 1: User types /image <prompt>. We ask for the style via buttons.
    """
    prompt = " ".join(context.args)
    if not prompt:
        await update.message.reply_text("Usage: `/image <description>`\nExample: `/image a cyberpunk cat`")
        return

    # Store the prompt in user_data temporarily context is tricky in async, 
    # so we pass it in the callback_data or use context.user_data
    context.user_data['image_prompt'] = prompt

    # Create Inline Keyboard for styles
    keyboard = [
        [
            InlineKeyboardButton("Photoreal", callback_data="style_photoreal"),
            InlineKeyboardButton("Anime", callback_data="style_anime_core"),
        ],
        [
            InlineKeyboardButton("Dreamcore", callback_data="style_dreamcore"),
            InlineKeyboardButton("3D Render", callback_data="style_3d_render"),
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    await update.message.reply_text(
        f"Select a style for: \"{prompt}\"",
        reply_markup=reply_markup
    )

async def button_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Step 2: User clicks a style button. We generate the image.
    """
    query = update.callback_query
    await query.answer() # Acknowledge the click

    data = query.data
    if not data.startswith("style_"):
        return

    # Extract style and prompt
    style = data.replace("style_", "")
    prompt = context.user_data.get('image_prompt', '')

    if not prompt:
        await query.edit_message_text("Error: Prompt expired. Please type /image again.")
        return

    await query.edit_message_text(f"🎨 Generating *{style}* image for: \"{prompt}\"...\nPlease wait.", parse_mode="Markdown")
    
    # Generate
    image_b64 = generate_image_api(prompt, style)

    if image_b64:
        try:
            image_data = base64.b64decode(image_b64)
            photo_file = BytesIO(image_data)
            photo_file.name = "generated_image.png"
            
            # Send photo
            await context.bot.send_photo(
                chat_id=update.effective_chat.id,
                photo=photo_file,
                caption=f"✨ {prompt} ({style})"
            )
            update_stats("image")
            
            # Delete the "Generating..." message to clean up (optional)
            # await query.message.delete() 
        except Exception as e:
            logger.error(f"Image processing error: {e}")
            await query.message.edit_text("Error processing the image file.")
    else:
        await query.message.edit_text("❌ Generation failed. Check your credits or try again.")

# --- MAIN ---

if __name__ == '__main__':
    if not TELEGRAM_BOT_TOKEN:
        print("Error: TELEGRAM_BOT_TOKEN missing.")
        exit(1)

    application = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    # Commands
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("image", image_command_handler))
    
    # Callback for Inline Buttons
    application.add_handler(CallbackQueryHandler(button_callback_handler))

    # Text Handler (Bobby Chat)
    application.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), chat_handler))

    print("Bobby Bot is running...")
    application.run_polling()
