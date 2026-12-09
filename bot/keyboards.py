from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from bot.state import PAIR_SELECTIONS, SelectionState

def cancel_keyboard(scan_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛑 Cancel Scan", callback_data=f"cancel:{scan_id}")]
    ])

def selection_keyboard(selection: SelectionState):
    keyboard = []
    row = []
    for pair in selection.available_pairs:
        selected = pair in selection.selected_pairs
        label = f"✅ {pair}" if selected else pair
        row.append(InlineKeyboardButton(label, callback_data=f"sp:{selection.selection_id}:{pair}"))
        if len(row) == 3:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
        
    # Selection controls
    keyboard.append([
        InlineKeyboardButton("☑️ Select All", callback_data=f"spall:{selection.selection_id}"),
        InlineKeyboardButton("🧹 Clear All", callback_data=f"spclear:{selection.selection_id}")
    ])
    
    # Confirmation controls
    keyboard.append([
        InlineKeyboardButton("✅ OK — CONFIRM", callback_data=f"spok:{selection.selection_id}")
    ])
    keyboard.append([
        InlineKeyboardButton("❌ CANCEL", callback_data=f"spcancel:{selection.selection_id}")
    ])
    return InlineKeyboardMarkup(keyboard)

def selection_text(selection: SelectionState):
    selected_count = len(selection.selected_pairs)
    total_count = len(selection.available_pairs)
    return (
        "📋 *SELECT ASSETS TO SCAN*\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"☑️ Selected: {selected_count}/{total_count}\n\n"
        "Tap an asset to select or deselect it.\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Press *OK* when you're ready to scan."
    )