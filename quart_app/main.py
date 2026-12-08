import os
import asyncio
import json
import logging
import asyncpg
from quart import Quart, jsonify
from aiomqtt import Client

# Register blueprint import (must be after other imports)
from blueprints.temperature_plot import bp as temperature_bp

from blueprints.presence_plot import bp as presence_bp

from blueprints.home import bp as home_bp

from blueprints.api import bp as api_bp

from blueprints.xmaslights import bp as xmaslights_bp
from blueprints.temperature_plot import get_pool
from xmaslights.config import load_config
from xmaslights.manager import LightManager
from xmaslights import store as xmas_store

# Setup logging
logging.basicConfig(
    level=logging.INFO,  # Or DEBUG for more verbosity
    format="%(asctime)s [%(levelname)s] %(message)s"
)

app = Quart(__name__,template_folder="templates")

app.register_blueprint(temperature_bp)
app.register_blueprint(presence_bp)
app.register_blueprint(home_bp)
app.register_blueprint(api_bp)
app.register_blueprint(xmaslights_bp)

# DB Connection
DB_HOST = os.environ.get("POSTGRES_HOST", "localhost")
DB_USER = os.environ.get("POSTGRES_USER", "mqttuser")
DB_PASS = os.environ.get("POSTGRES_PASSWORD", "mqttpassword")
DB_NAME = os.environ.get("POSTGRES_DB", "data")

# MQTT Config
MQTT_BROKER = os.environ.get("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", 1883))
MQTT_TOPIC = os.environ.get("MQTT_TOPIC", "#")

async def init_db():
    logging.info("Initializing database...")
    try:
        # Step 1: connect to default 'postgres' db to check/create the 'data' database
        sys_conn = await asyncpg.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASS,
            database="postgres"
        )
        exists = await sys_conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = 'data'"
        )
        if not exists:
            logging.info("Database 'data' not found, creating...")
            await sys_conn.execute("CREATE DATABASE data;")
        await sys_conn.close()

        # Step 2: connect to 'data' db to check/create schema, set timezone, create table
        conn = await asyncpg.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASS,
            database="data"
        )

        await conn.execute("CREATE SCHEMA IF NOT EXISTS data;")

        await conn.execute("""
        CREATE TABLE IF NOT EXISTS data.mqtt_messages (
            id SERIAL PRIMARY KEY,
            topic TEXT NOT NULL,
            qos SMALLINT,
            retain BOOLEAN,
            payload JSONB,
            received_at TIMESTAMPTZ DEFAULT NOW()
        );
        """)

        await conn.execute("ALTER DATABASE data SET timezone TO 'Europe/London';")

        await conn.close()
        logging.info("Database initialized.")
    except Exception as e:
        logging.error(f"Error initializing database: {e}")

async def write_message(topic, qos, retain, payload):
    logging.info(f"Writing message to DB: topic={topic}, qos={qos}, retain={retain}, payload={payload}")
    try:
        conn = await asyncpg.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASS,
            database="data"
        )
        await conn.execute("""
            INSERT INTO data.mqtt_messages (topic, qos, retain, payload)
            VALUES ($1, $2, $3, $4)
        """, topic, qos, retain, json.dumps(payload))
        await conn.close()
        logging.info("Message written to database.")
    except Exception as e:
        logging.error(f"Error writing message to DB: {e}")

async def mqtt_listener():
    logging.info(f"Connecting to MQTT broker {MQTT_BROKER}:{MQTT_PORT}...")
    async with Client(MQTT_BROKER, port=MQTT_PORT) as client:
        logging.info(f"Connected to MQTT broker. Subscribing to topic '{MQTT_TOPIC}'...")
        await client.subscribe(MQTT_TOPIC)
        logging.info("Subscribed, waiting for messages...")
        async for message in client.messages:
            logging.info(f"Received message on topic {message.topic}")
            try:
                payload = json.loads(message.payload.decode())
                logging.debug(f"Decoded JSON payload: {payload}")
            except Exception:
                payload = {"raw": message.payload.decode(errors="replace")}
                logging.warning(f"Failed to decode JSON; storing raw payload.")
            await write_message(
                topic=str(message.topic),
                qos=message.qos,
                retain=getattr(message, "retain", None),
                payload=payload
            )

@app.before_serving
async def startup():
    await init_db()
    app.mqtt_task = asyncio.create_task(mqtt_listener())
    # create a single aiohttp session to be reused by blueprints/helpers
    import aiohttp
    app.http_session = aiohttp.ClientSession()
    logging.info("MQTT listener started and HTTP session created.")
    await start_xmaslights()


async def start_xmaslights():
    """Seed the starter patterns and start the Christmas light players
    (issue #4). Never stops the app starting: errors are logged and the
    lights page shows them."""
    lights = LightManager(load_config())
    app.config["XMASLIGHTS"] = lights
    try:
        pool = await get_pool()
        seeded = await xmas_store.seed_patterns(pool)
        logging.info("xmaslights: seeded %d starter patterns", seeded)
    except Exception:
        logging.exception("xmaslights: database error; starting with lights stopped")
        pool = None
    if not lights.devices:
        logging.info("xmaslights: no WLED_HOST or GOVEE_HOST set; lights off")
        return
    await lights.start(pool)
    logging.info("xmaslights: started %s", ", ".join(lights.devices))

@app.after_serving
async def cleanup():
    lights = app.config.get("XMASLIGHTS")
    if lights is not None:
        await lights.close()
    app.mqtt_task.cancel()
    try:
        await app.mqtt_task
    except asyncio.CancelledError:
        logging.info("MQTT listener cancelled.")
    if getattr(app, "http_session", None):
        await app.http_session.close()
        app.http_session = None
        logging.info("HTTP session closed.")

@app.route("/status")
async def status():
    return jsonify({"status": "MQTT listener running"})

if __name__ == "__main__":
    # QUART_HOST=0.0.0.0 (set in compose) opens the charts to the LAN.
    app.run(host=os.environ.get("QUART_HOST", "127.0.0.1"), port=5000)

