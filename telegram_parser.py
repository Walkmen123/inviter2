import asyncio
import logging
from telethon import TelegramClient
from telethon.tl.types import Channel, Chat, User
from telethon.tl.functions.messages import GetHistoryRequest
from telethon.errors import SessionPasswordNeededError
import os
import json

# --- Logging Configuration ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# --- Configuration for Telethon Accounts ---
# This should mirror the TELETHON_ACCOUNTS in main_bot.py to ensure we use the same sessions
TELETHON_ACCOUNTS = [
    {
        'api_id': 31547236, # Your API ID for the first account
        'api_hash': 'b88643fc033294b8e7ffc047a059952a', # Your API Hash for the first account
        'phone_number': '+447887775384', # Your phone number for the first account
        'session_name': 'user_session_main' # Unique session name for the first account
    },
    {
        'api_id': 33804410, # Your API ID for the second account
        'api_hash': '95cf2aacaa378f8fed70dcdb49be5040', # Your API Hash for the second account
        'phone_number': '+447436105248', # Your phone number for the second account
        'session_name': 'user_session_secondary' # Unique session name for the second account
    }
    # Add more accounts here following the same structure
]

# --- Helper function to get an authorized client ---
async def get_authorized_client(session_name, api_id, api_hash, phone_number=None):
    """
    Connects to a Telethon client and ensures it's authorized.
    Returns the client if authorized, None otherwise.
    """
    client = TelegramClient(session_name, api_id, api_hash)
    try:
        logger.info(f"Connecting client for session: {session_name}...")
        await client.connect()
        if not await client.is_user_authorized():
            logger.warning(f"Client for session {session_name} is not authorized.")
            return None
        logger.info(f"Client for session {session_name} is authorized.")
        return client
    except SessionPasswordNeededError:
        logger.error(f"Two-factor authentication needed for {session_name}. Please run auth_telethon.py.")
        await client.disconnect()
        return None
    except Exception as e:
        logger.error(f"Error connecting or authorizing client {session_name}: {e}")
        return None

# --- Parsing Functions ---

async def get_dialogs_for_parser(client: TelegramClient):
    """
    Retrieves all dialogs (groups, channels) for a given client.
    Returns a list of dicts: [{'title': 'Group Name', 'id': 12345, 'type': 'group'}]
    """
    dialogs_list = []
    try:
        logger.info(f"Getting dialogs for client {client.session.filename}...")
        async for dialog in client.iter_dialogs():
            if isinstance(dialog.entity, (Channel, Chat)):
                dialog_type = 'channel' if isinstance(dialog.entity, Channel) else 'group'
                dialogs_list.append({
                    'title': dialog.title,
                    'id': dialog.id,
                    'type': dialog_type
                })
        logger.info(f"Found {len(dialogs_list)} dialogs for client {client.session.filename}.")
    except Exception as e:
        logger.error(f"Error getting dialogs for client {client.session.filename}: {e}")
    return dialogs_list

async def parse_users_from_group_messages(client: TelegramClient, group_identifier, limit=1000, min_messages=1, output_file=None):
    """
    Parses users who have left messages in a specific group/channel, excluding bots.
    
    Args:
        client (TelegramClient): The Telethon client to use for parsing.
        group_identifier (str or int): The title or ID of the group/channel.
        limit (int): Maximum number of messages to fetch (approximate).
        min_messages (int): Minimum number of messages a user must have sent to be included.
        output_file (str, optional): Path to save the usernames. If None, returns the list.

    Returns:
        list: A list of unique usernames (e.g., ['@username1', '@username2'])
              if output_file is None, otherwise None.
    """
    found_group = None
    try:
        # Try to get entity by ID first, then by title
        try:
            group_entity = await client.get_entity(int(group_identifier))
            found_group = group_entity
        except ValueError: # Not an int, try as title
            async for dialog in client.iter_dialogs():
                if dialog.title == group_identifier and isinstance(dialog.entity, (Channel, Chat)):
                    found_group = dialog.entity
                    break
        
        if not found_group:
            logger.error(f"Group/Channel '{group_identifier}' not found for client {client.session.filename}.")
            return []

        logger.info(f"Parsing messages from '{found_group.title}' (ID: {found_group.id}) using client {client.session.filename}...")
        
        messages_sent_by_user = {} # {user_id: count}
        users_map = {} # {user_id: UserObject}

        async for message in client.iter_messages(found_group, limit=limit):
            if message.sender_id:
                # Get sender info only if we haven't seen this sender ID before
                if message.sender_id not in users_map:
                    try:
                        sender = await message.get_sender()
                        # --- MODIFICATION START ---
                        # Check if sender is a User and NOT a bot
                        if isinstance(sender, User) and not sender.bot:
                            users_map[sender.id] = sender
                        # --- MODIFICATION END ---
                    except Exception as e:
                        logger.warning(f"Could not get sender info for message ID {message.id}: {e}")
                        continue
                
                # Only count messages if the sender was identified as a non-bot user
                if message.sender_id in users_map:
                    messages_sent_by_user[message.sender_id] = messages_sent_by_user.get(message.sender_id, 0) + 1
        
        parsed_usernames = []
        for user_id, count in messages_sent_by_user.items():
            if count >= min_messages:
                user = users_map.get(user_id)
                # Ensure user exists and has a username (not all users have one)
                if user and user.username:
                    parsed_usernames.append(f"@{user.username}")
        
        # Ensure final list of usernames is unique (though users_map handles it by ID, this is a safety check for usernames themselves)
        unique_parsed_usernames = list(set(parsed_usernames))

        logger.info(f"Finished parsing '{found_group.title}'. Found {len(unique_parsed_usernames)} unique non-bot users who sent at least {min_messages} message(s).")

        if output_file:
            with open(output_file, 'w', encoding='utf-8') as f:
                for username in unique_parsed_usernames:
                    f.write(f"{username}\n")
            logger.info(f"Usernames saved to {output_file}")
            return None
        else:
            return unique_parsed_usernames

    except Exception as e:
        logger.error(f"An error occurred during parsing for client {client.session.filename}: {e}")
        return []

# The main_parser_cli and __name__ == '__main__' block remains the same
# as it's for standalone CLI use, and the bot imports these functions.
# No changes needed here for bot integration.
async def main_parser_cli():
    """
    Main function for the parser, designed to be run from CLI.
    Allows user to select an account and a group/channel to parse.
    """
    authorized_clients = []
    
    # 1. Initialize all clients and find authorized ones
    logger.info("Initializing Telethon clients for parsing...")
    for acc_config in TELETHON_ACCOUNTS:
        client = await get_authorized_client(
            acc_config['session_name'],
            acc_config['api_id'],
            acc_config['api_hash'],
            acc_config['phone_number']
        )
        if client:
            authorized_clients.append(client)
    
    if not authorized_clients:
        logger.error("No authorized Telethon accounts found. Please run auth_telethon.py for at least one account.")
        return

    print("\n--- Available Authorized Accounts ---")
    for i, client in enumerate(authorized_clients):
        # Get phone number from client_manager's mapping, or direct from config if client_manager isn't used
        phone_number = next((acc['phone_number'] for acc in TELETHON_ACCOUNTS if acc['session_name'] == client.session.filename.split('.')[0]), "Unknown")
        print(f"{i+1}. {phone_number} (Session: {client.session.filename.split('.')[0]})")
    
    selected_client = None
    while selected_client is None:
        try:
            choice = int(input("Select an account to use for parsing (enter number): "))
            if 1 <= choice <= len(authorized_clients):
                selected_client = authorized_clients[choice - 1]
            else:
                print("Invalid choice. Please enter a number from the list.")
        except ValueError:
            print("Invalid input. Please enter a number.")

    print(f"\nSelected account: {selected_client.session.filename.split('.')[0]}")

    # 2. Get dialogs for the selected client
    dialogs = await get_dialogs_for_parser(selected_client)
    if not dialogs:
        print("No groups/channels found for this account.")
        await selected_client.disconnect()
        return

    print("\n--- Available Groups/Channels ---")
    for i, d in enumerate(dialogs):
        print(f"{i+1}. {d['title']} (ID: {d['id']}, Type: {d['type']})")
    
    selected_group_identifier = None
    while selected_group_identifier is None:
        group_input = input("Enter the number of the group/channel to parse, or its title/ID: ")
        try:
            choice_num = int(group_input)
            if 1 <= choice_num <= len(dialogs):
                selected_group_identifier = dialogs[choice_num - 1]['id'] # Use ID for reliability
            else:
                print("Invalid choice. Please enter a number from the list or a valid title/ID.")
        except ValueError: # User entered text (title or ID string)
            selected_group_identifier = group_input
            # Basic check if it looks like an ID but isn't in dialogs by number
            if selected_group_identifier.isdigit() and not any(d['id'] == int(selected_group_identifier) for d in dialogs):
                print(f"Group with ID '{selected_group_identifier}' not found in your dialogs. Please ensure it's correct.")
                selected_group_identifier = None
            elif not any(d['title'] == selected_group_identifier for d in dialogs) and not any(d['id'] == int(selected_group_identifier) if str(d['id']) == selected_group_identifier else False for d in dialogs):
                print(f"Group with title '{selected_group_identifier}' not found in your dialogs. Please ensure it's correct.")
                selected_group_identifier = None


    # 3. Get parsing parameters
    limit_str = input(f"Enter maximum number of messages to fetch (default: 1000): ")
    limit = int(limit_str) if limit_str.strip().isdigit() else 1000

    min_messages_str = input(f"Enter minimum messages a user must send to be included (default: 1): ")
    min_messages = int(min_messages_str) if min_messages_str.strip().isdigit() else 1
    
    output_filename = input(f"Enter output filename (e.g., users.txt) or leave blank to print to console: ")

    # 4. Perform parsing
    print(f"\nStarting parsing from '{selected_group_identifier}'...")
    parsed_users = await parse_users_from_group_messages(
        selected_client,
        selected_group_identifier,
        limit=limit,
        min_messages=min_messages,
        output_file=output_filename if output_filename else None
    )

    if not output_filename and parsed_users:
        print("\n--- Parsed Usernames ---")
        for username in parsed_users:
            print(username)
    elif not parsed_users:
        print("\nNo users found matching criteria or an error occurred.")

    # Disconnect all clients at the end
    for client in authorized_clients:
        if client.is_connected():
            await client.disconnect()
            logger.info(f"Client {client.session.filename.split('.')[0]} disconnected.")
    logger.info("Parsing finished. All clients disconnected.")

if __name__ == '__main__':
    # Ensure all session files exist. If not, inform the user to run auth_telethon.py
    for acc_config in TELETHON_ACCOUNTS:
        session_file = f"{acc_config['session_name']}.session"
        if not os.path.exists(session_file):
            logger.warning(f"Session file '{session_file}' not found for account {acc_config['phone_number']}. "
                           "Please run 'auth_telethon.py' for this account before using the parser.")
    
    asyncio.run(main_parser_cli())
