import asyncio
import os
import logging
from telethon import TelegramClient

# --- Logging Configuration ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# --- Telethon Account Configuration ---
# !!! IMPORTANT: REPLACE THESE WITH YOUR REAL TELETHON CREDENTIALS !!!
# Ensure this list is consistent with main_bot.py's TELETHON_ACCOUNTS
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
]

async def authorize_account(api_id, api_hash, phone_number, session_name):
    """
    Connects to Telegram using the provided credentials and ensures the user is authorized.
    Prompts for phone, code, and 2FA password if necessary.
    """
    client = TelegramClient(session_name, api_id, api_hash)

    try:
        logger.info(f"Connecting to Telegram for account: {phone_number} (Session: {session_name})...")
        await client.connect()

        if not await client.is_user_authorized():
            logger.info(f"Account {phone_number} not authorized. Sending code...")
            await client.send_code_request(phone_number)
            
            while True:
                try:
                    code = input(f"Enter the code for {phone_number}: ")
                    await client.sign_in(phone_number, code)
                    break
                except Exception as e:
                    logger.error(f"Error signing in with code: {e}. Please try again.")
            
            if await client.is_user_authorized():
                logger.info(f"Successfully signed in account: {phone_number}.")
            else:
                logger.warning(f"Sign-in failed for account: {phone_number}. Checking for 2FA...")

        if await client.is_user_authorized():
            logger.info(f"Account {phone_number} is authorized.")
            # Verify basic connectivity by fetching self
            try:
                me = await client.get_me()
                logger.info(f"Verified user: {me.first_name} {me.last_name if me.last_name else ''} (@{me.username})")
            except Exception as e:
                logger.error(f"Could not fetch user info for {phone_number} after authorization: {e}")
        else:
            # This case implies 2FA is needed or some other issue
            try:
                # Attempt to get password for 2FA
                password = input(f"Enter 2FA password for {phone_number} (if applicable, otherwise press Enter): ")
                if password:
                    await client.sign_in(password=password)
                    logger.info(f"Successfully signed in with 2FA for account: {phone_number}.")
                else:
                    logger.warning(f"Account {phone_number} is not authorized and no 2FA password was provided or required.")
            except Exception as e:
                logger.error(f"Error with 2FA password for {phone_number}: {e}")

    except Exception as e:
        logger.error(f"An error occurred during authorization for {phone_number}: {e}")
    finally:
        if client.is_connected():
            await client.disconnect()
            logger.info(f"Client disconnected for {phone_number}.")

async def main():
    """Main function to iterate through accounts and authorize them."""
    print("\n--- Starting Telethon Account Authorization ---\n")
    for i, acc_config in enumerate(TELETHON_ACCOUNTS):
        print(f"\n--- Processing Account {i+1}/{len(TELETHON_ACCOUNTS)} ---")
        await authorize_account(
            acc_config['api_id'],
            acc_config['api_hash'],
            acc_config['phone_number'],
            acc_config['session_name']
        )
        await asyncio.sleep(1) # Small delay between accounts

    print("\n--- Telethon Account Authorization Complete ---")
    print("Please check the messages above for authorization status of each account.")
    print("If an account was not authorized, you might need to run this script again for that specific account or check its credentials.")
    print("You should now see '.session' files created in this directory for each authorized account.")

if __name__ == '__main__':
    # Check if a specific account is requested from command line
    # python auth_telethon.py +1234567890 (to auth only this phone)
    import sys
    if len(sys.argv) > 1:
        target_phone = sys.argv[1]
        found_account = None
        for acc_config in TELETHON_ACCOUNTS:
            if acc_config['phone_number'] == target_phone:
                found_account = acc_config
                break
        if found_account:
            print(f"\n--- Authorizing specific account: {target_phone} ---")
            asyncio.run(authorize_account(
                found_account['api_id'],
                found_account['api_hash'],
                found_account['phone_number'],
                found_account['session_name']
            ))
        else:
            print(f"Error: Account with phone number {target_phone} not found in TELETHON_ACCOUNTS.")
            print("Usage: python auth_telethon.py [phone_number_to_auth]")
    else:
        # Run authorization for all accounts if no specific phone is provided
        asyncio.run(main())
