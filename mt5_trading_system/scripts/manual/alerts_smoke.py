import os
import sys
import yaml
import logging

# Add project base directory to python path
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core.event_bus import EventBus
from agents.alert_agent import AlertAgent

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("test_alerts")

def test_alerts():
    config_path = "config/credentials.yaml"
    if not os.path.exists(config_path):
        # Create a mock credentials file if it does not exist
        os.makedirs(os.path.dirname(config_path), exist_ok=True)
        mock_creds = {
            "telegram_bot_token": "",
            "telegram_chat_id": "",
            "discord_webhook_url": ""
        }
        with open(config_path, "w") as f:
            yaml.dump(mock_creds, f)
        logger.info(f"Created empty credentials template at {config_path}. Add your credentials to test alerts.")
        return

    with open(config_path, "r") as f:
        credentials = yaml.safe_load(f) or {}

    if not credentials.get("telegram_bot_token") and not credentials.get("discord_webhook_url"):
        logger.warning(f"No alert credentials configured in {config_path}. Skipping delivery test.")
        return

    logger.info("Initializing AlertAgent...")
    bus = EventBus()
    alert_agent = AlertAgent(bus, credentials)
    alert_agent.start()

    logger.info("Dispatching test notifications...")
    alert_agent.notify("Test Info Notification: Connection established.", severity="INFO")
    alert_agent.notify("Test Warning Notification: Latency spike detected.", severity="WARNING")
    alert_agent.notify("Test Critical Notification: System halted.", severity="CRITICAL")

    import time
    time.sleep(8)  # alerts are sent from a background thread
    alert_agent.stop()
    logger.info("Alert testing completed.")

if __name__ == "__main__":
    test_alerts()
