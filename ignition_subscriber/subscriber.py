"""MQTT ignition subscriber for automatic traffic monitoring.

This module monitors MQTT messages for vehicle ignition events and triggers
traffic condition checks when the vehicle is started.
"""

import os
import sys
import json
import time
import logging
import asyncio
import threading
from typing import Optional

import paho.mqtt.client as mqtt
from discord_bot.discord_notify import post_traffic_alerts_async

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("/app/data/ignition.log") if os.path.exists("/app/data") else logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

print("Ignition Monitor starting...")
logger.info("Ignition Monitor module loaded")

RC_TEXT = {0: "connected", 1: "refused: protocol version", 2: "refused: client id",
           3: "broker unavailable", 4: "bad username or password",
           5: "not authorised (check MQTT_USERNAME/MQTT_PASSWORD)"}


def describe_rc(rc: int) -> str:
    return RC_TEXT.get(rc, f"error code {rc}")


def mqtt_settings(env) -> dict:
    """Connection settings from the environment. TLS is on unless MQTT_TLS=0."""
    s = {"broker": env.get("MQTT_BROKER"), "port": int(env.get("MQTT_PORT") or 0), "topic": env.get("MQTT_TOPIC"),
         "username": env.get("MQTT_USERNAME") or None, "password": env.get("MQTT_PASSWORD") or None,
         "tls": env.get("MQTT_TLS", "1") != "0"}
    if not (s["broker"] and s["port"] and s["topic"]):
        raise ValueError("Missing MQTT configuration (MQTT_BROKER, MQTT_PORT, MQTT_TOPIC)")
    return s


def configure_client(client, s: dict) -> None:
    if s["username"]:
        client.username_pw_set(s["username"], s["password"])
    if s["tls"]:
        client.tls_set()  # system CA bundle: the broker has a public (Let's Encrypt) certificate
    client.reconnect_delay_set(min_delay=1, max_delay=60)


class IgnitionMonitor:
    """MQTT-based vehicle ignition monitor for automatic traffic alerts.

    Monitors MQTT messages for ignition state changes and triggers traffic
    condition checks when the vehicle is started. Uses timeout detection
    to determine when ignition goes off (no messages for specified timeout).
    """

    def __init__(self) -> None:
        """Initialize MQTT client and connection parameters from environment."""
        self.settings = mqtt_settings(os.environ)
        self.mqtt_broker = self.settings["broker"]
        self.mqtt_port = self.settings["port"]
        self.mqtt_topic = self.settings["topic"]
        self.ignition_state = False
        self.last_msg_time: Optional[float] = None
        self.ignition_on_time: Optional[float] = None
        self.timeout = int(os.getenv("IGNITION_TIMEOUT", 300))

        self.client = mqtt.Client()
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message

        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)

    def on_connect(self, client, userdata, flags, rc) -> None:  # pylint: disable=unused-argument
        """MQTT connection callback handler.

        Args:
            client: MQTT client instance
            userdata: User data (unused)
            flags: Connection flags (unused)
            rc: Result code from connection attempt
        """
        if rc == 0:
            logger.info(f"MQTT: Connected to {self.mqtt_broker}:{self.mqtt_port}")
            client.subscribe(self.mqtt_topic)
            logger.info(f"MQTT: Subscribed to {self.mqtt_topic}")
        else:
            logger.error(f"MQTT: Connection failed: {describe_rc(rc)}")

    def on_message(self, client, userdata, msg) -> None:  # pylint: disable=unused-argument
        """MQTT message callback handler.

        Processes incoming ignition state messages and triggers traffic alerts
        when ignition is turned on. Updates last message timestamp for timeout detection.

        Args:
            client: MQTT client instance (unused)
            userdata: User data (unused)
            msg: MQTT message containing ignition state data
        """
        try:
            payload = json.loads(msg.payload.decode())
            ignition_on = payload.get("Ignition On", False)
            now = time.time()

            if ignition_on:
                self.last_msg_time = now
                if not self.ignition_state:
                    self.ignition_state = True
                    self.ignition_on_time = now
                    logger.info(f"IGNITION: ON at {time.strftime('%Y-%m-%d %H:%M:%S')}")

                    asyncio.run_coroutine_threadsafe(
                        post_traffic_alerts_async(), self.loop
                    )

        except json.JSONDecodeError as exc:
            logger.error(f"Failed to decode JSON message: {msg.payload} - {exc}")
        except Exception as exc:
            logger.error(f"Processing message failed: {exc}")

    async def _monitor_ignition(self) -> None:
        """Monitor ignition timeout in background.

        Checks if ignition should be considered OFF based on lack of
        recent messages exceeding the configured timeout.
        """
        while True:
            if self.ignition_state and self.last_msg_time:
                if time.time() - self.last_msg_time > self.timeout:
                    self.ignition_state = False
                    self.ignition_on_time = None
                    self.last_msg_time = None
                    logger.info(f"IGNITION: OFF at {time.strftime('%Y-%m-%d %H:%M:%S')} (timeout)")
            await asyncio.sleep(1)

    def start(self) -> None:
        """Start the MQTT client and begin monitoring for ignition messages.

        Raises:
            ValueError: If required MQTT configuration is missing
        """
        configure_client(self.client, self.settings)
        logger.info(f"Starting MQTT connection to {self.mqtt_broker}:{self.mqtt_port} "
                    f"(tls={'on' if self.settings['tls'] else 'off'}, user={self.settings['username'] or 'none'})")
        logger.info(f"Monitoring topic: {self.mqtt_topic}")
        logger.info(f"Ignition timeout: {self.timeout}s")

        # Start timeout monitor as async task
        threading.Thread(
            target=lambda: self.loop.run_until_complete(self._monitor_ignition()),
            daemon=True
        ).start()

        # Start MQTT loop (blocking). connect_async + retry: a broker outage at start does not crash the container.
        self.client.connect_async(self.mqtt_broker, self.mqtt_port, 60)
        logger.info("Starting MQTT loop...")
        self.client.loop_forever(retry_first_connection=True)


# ----------------------------
# Entry point
# ----------------------------
def main():
    try:
        logger.info("Initializing Ignition Monitor...")
        monitor = IgnitionMonitor()
        monitor.start()
    except KeyboardInterrupt:
        logger.info("Ignition Monitor stopped by user")
    except Exception as exc:
        logger.error(f"Ignition Monitor crashed: {exc}")
        raise


if __name__ == "__main__":
    main()