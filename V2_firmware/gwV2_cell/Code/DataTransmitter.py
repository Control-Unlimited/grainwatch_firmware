#!/usr/bin/env python3
# -*- coding: utf-8 -*
# ---------------------------------------------------------------------------------------------------------------------
# Project : JD60801F - Spear Monitor v1
# Created By  : William Chen
# Created Date: 18/08/2022
# version = 1.1 (24/09/2026)
# ---------------------------------------------------------------------------------------------------------------------
"""
    Class that contains data and transmits the data to the cloud.
    The class can potentially reset the full system if transmission fails.
"""
# ---------------------------------------------------------------------------------------------------------------------
# Imports
# ---------------------------------------------------------------------------------------------------------------------
from umqtt.simple import MQTTClient
import time
import json
import xbee

# ---------------------------------------------------------------------------------------------------------------------
# Global Variables
# ---------------------------------------------------------------------------------------------------------------------
# CA that signs the broker's certificate, written from cert/certfile.json by write_new_certfiles(). TLS verifies the
# broker only: the device logs in with a username and password (its Doover agent ID and API token), not a client
# certificate.
CA_FILE = "cert/root_ca.pem"
SSL_PARAMS = {'ca_certs': CA_FILE}
PEM_BEGIN = "-----BEGIN CERTIFICATE-----"
PEM_END = "-----END CERTIFICATE-----"

DEFAULT_BROKER_PORT = 8883  # MQTT over TLS. Used when the certfile has no BROKER_PORT

TIME_OFFSET = 946648800

# Packets that could not be delivered, one JSON packet per line, published unchanged on a later wake
BACKLOG_FILE = "failed_transmission_messages.txt"
MAX_BACKLOG_PACKETS = 25

# The cloud answers each uplink with a downlink that is not retained, so it only reaches the device if it is still
# connected and subscribed when the reply is sent. Idle listening costs battery but no cellular data.
DOWNLINK_WAIT_SECONDS = 30

# The RTC watchdog is armed for sleep + 10 minutes and I2cRTC.set_alarm() rejects anything over 23 h 59 min
MIN_SLEEP_MIN = 1
MAX_SLEEP_MIN = 1429

OK = 1
ERR = -1

"""
Payload structure (sent without spaces to save cellular data):
{
    'd_id': 'GW 1 0124 0000',       // Device ID
    'status': {
        'sleep_min': 360,           // Sleep time in minutes this cycle is running on
        'batt_v': 3.61              // Battery voltage in volts
    },
    'net': {                        // Cellular link. Same shape as the Wi-Fi firmware's 'net' object; any value
        'type': 'cell',             // the modem could not give is sent as null
        'rssi': -79,                // Received Signal Strength Indicator (dBm)
        'rsrp': -105,               // Reference Signal Received Power (dBm) - LTE signal strength
        'rsrq': -12,                // Reference Signal Received Quality (dB) - LTE signal quality
        'ch': 9410,                 // EARFCN (frequency channel) of the serving cell
        't_conn': 14250             // ms from leaving airplane mode to being connected to the cellular network
    },
    'sim': {                        // Identifiers for finding this spear's SIM in the carrier portal (M2M One).
        'iccid': '8961...',         // SIM serial number, printed on the card (AT S#)
        'imsi': '50501...',         // Subscriber identity the network sees (AT II)
        'imei': '35314...'          // Modem identity, stays with the XBee if the SIM is swapped (AT IM)
    },
    'timestamp': 1767914099,        // Timestamp
    'sensors': [
        {
            's_id': 69,             // Sensor Address on I2C Bus
            'rh%': 12.34,           // Relative Humidity in %
            'temp_c': 23.45,        // Temperature in Celsius
        },
    ]
}
"""


# ---------------------------------------------------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------------------------------------------------
def compact_dumps(obj):
    """
    Same as json.dumps but without the space after each ',' and ':', which the XBee json module always adds and has
    no option to remove. Every byte is sent over a metered cellular plan.
    :param obj: dictionary, list or JSON primitive
    :return: JSON string
    """
    if isinstance(obj, dict):
        return "{" + ",".join(json.dumps(str(key)) + ":" + compact_dumps(obj[key]) for key in obj) + "}"
    if isinstance(obj, (list, tuple)):
        return "[" + ",".join(compact_dumps(item) for item in obj) + "]"
    return json.dumps(obj)


# ---------------------------------------------------------------------------------------------------------------------
# Class
# ---------------------------------------------------------------------------------------------------------------------
class DataTransmitter(object):
    """
    This Class contains the data that will be transmitted to the cloud. It will also include methods to transmit data.
    """
    def __init__(self, sleep_time_min, device_id, client):
        self.client = client  # MQTT client ID (the Doover agent ID)
        self.username = None  # MQTT username (the Doover agent ID)
        self.password = None  # MQTT password (the device's Doover API token)
        self.endpoint = 0
        self.port = DEFAULT_BROKER_PORT
        self.mqtt_publish_topic = ''
        self.mqtt_subscribe_topic = ''
        self.packet_time = time.time() + TIME_OFFSET
        self.device_id = device_id
        self.sensors_list = []
        self.status = {"sleep_min": int(sleep_time_min), "batt_v": None}  # type: dict
        self.net = {"type": "cell", "rssi": None, "rsrp": None, "rsrq": None, "ch": None,
                    "t_conn": None}  # type: dict
        self.sim = {"iccid": None, "imsi": None, "imei": None}  # type: dict
        self.message_count = 0

    def write_new_certfiles(self):
        """
        Uses the certfile saved in memory to update the broker CA, login and MQTT topics.
        The certfile is downloaded from Doover with the device's details filled in, then format_certfile.py adds
        ROOT_CA.
        :return: OK if successful, ERR otherwise.
        """
        try:
            certificate_filestream = open("cert/certfile.json", 'r')
            dictionary_certificates = json.load(certificate_filestream)
            certificate_filestream.close()

            if self.write_ca_file(dictionary_certificates["ROOT_CA"]) == 0:
                print("[ERR] certfile.json ROOT_CA has no PEM certificate - the broker can't be verified")
                return ERR

            self.endpoint = dictionary_certificates["BROKER_ENDPOINT"]
            self.port = int(dictionary_certificates.get("BROKER_PORT", DEFAULT_BROKER_PORT))
            self.mqtt_publish_topic = dictionary_certificates["MQTT_TOPIC_TO_PUBLISH_TO"]
            self.mqtt_subscribe_topic = dictionary_certificates["MQTT_TOPIC_TO_SUBSCRIBE_TO"]
            self.client = dictionary_certificates["CLIENT_ID"]
            self.username = dictionary_certificates["USERNAME"]
            self.password = dictionary_certificates["PASSWORD"]
            self.device_id = dictionary_certificates["DEVICE_NAME"]

            if not self.client or not self.username or not self.password:
                print("[ERR] certfile.json has no CLIENT_ID, USERNAME or PASSWORD - the broker will refuse the connection")
                return ERR

            print("[DEBUG] ENDPOINT: ", self.endpoint, self.port)
            print("[DEBUG] MQTT_PUBLISH: ", self.mqtt_publish_topic)
            print("[DEBUG] MQTT_SUBSCRIBE: ", self.mqtt_subscribe_topic)
            print("[DEBUG] CLIENT_ID: ", self.client)
            print("[DEBUG] USERNAME: ", self.username)
            print("[DEBUG] DEVICE_NAME: ", self.device_id)
            return OK

        except KeyError as e:
            print("[ERR] certfile.json is missing", e, "- generate it with format_certfile.py before loading it")
            return ERR
        except Exception as e:
            print("[ERR] Error Occurred setting up certificate files: ", e)
            return ERR

    @staticmethod
    def write_ca_file(root_ca):
        """
        Writes only the certificate blocks of ROOT_CA to CA_FILE. Doover's CA bundle puts a '# ...' comment line
        before each certificate, which is valid PEM, but the XBee (firmware 1141A) fails the broker's certificate
        check with OSError 7005 EIO when the CA file holds any text outside the BEGIN/END lines. Tested 10/12/2026:
        the same certificates connect every time without the comments and never with them.
        Slices are written straight to the file to keep memory use low.
        :param root_ca: PEM text from the certfile
        :return: number of certificates written
        """
        count = 0
        ca_file = open(CA_FILE, "w")
        try:
            start = root_ca.find(PEM_BEGIN)
            while start >= 0:
                end = root_ca.find(PEM_END, start)
                if end < 0:
                    break
                end += len(PEM_END)
                ca_file.write(root_ca[start:end])
                ca_file.write("\n")
                count += 1
                start = root_ca.find(PEM_BEGIN, end)
        finally:
            ca_file.close()
        return count

    def update_battery_volt(self, battery_volt):
        """
        Updates the status battery voltage
        :param battery_volt: New battery voltage, read by battery monitor
        :return: 1 if successful, -1 otherwise
        """
        try:
            self.status["batt_v"] = round(battery_volt, 2)
            return OK
        except Exception as e:
            print("[ERR] Failed to update battery voltage: ", e)
            return ERR

    def update_daisy_chain_data(self, daisy_chain_data_list):
        """
        Update data of the daisy chain temperature humidity sensors.
        :param daisy_chain_data_list: List of dictionaries containing Temperature/humidity sensor data.
        :return: OK if successful, ERR otherwise
        """
        try:
            self.sensors_list = daisy_chain_data_list
            return OK
        except Exception as e:
            print("[ERR] Failed to update sensors: ", e)
            return ERR

    def update_packet_time(self, timestamp):
        """
        Updates packet timestamp based on input parameter.
        :param timestamp: New timestamp in seconds
        :return: OK if successful, ERR otherwise
        """
        try:
            self.packet_time = timestamp
            return OK
        except Exception as e:
            print("[ERR] Failed to update packet time: ", e)
            return ERR

    def update_link_time(self, link_ms):
        """
        Records how long the modem took to connect to the cellular network this wake.
        :param link_ms: milliseconds from leaving airplane mode to connected, or None if it never connected
        :return: void
        """
        self.net["t_conn"] = link_ms

    def update_sim_info(self):
        """
        Reads the SIM and modem identifiers sent in every packet. They come from the SIM and modem with no network
        traffic and do not change while running, so each is read once and only retried while it is still missing
        (the SIM is not readable until the cellular component has started).
        :return: void
        """
        for key, command in (("iccid", "S#"), ("imsi", "II"), ("imei", "IM")):
            if self.sim[key]:
                continue
            try:
                value = xbee.atcmd(command)
                if isinstance(value, bytes):
                    value = value.decode()
                value = str(value).strip() if value is not None else ""
                self.sim[key] = value if value else None
            except Exception as e:
                print("[ERR] Failed to read", command, ":", e)
        print("[DEBUG] SIM: ", self.sim)

    def update_signal(self, conn):
        """
        Samples the cellular link for the 'net' object. Call while connected to the network; anything the modem
        cannot report right now is sent as null.
        :param conn: network.Cellular() object
        :return: void
        """
        for key in ("rssi", "rsrp", "rsrq", "ch"):
            self.net[key] = None

        # DB, SQ and SW cannot be read with xbee.atcmd() in MicroPython; signal() is Digi's replacement for all three.
        # Raises ETIMEDOUT after 5 seconds if the modem does not answer.
        try:
            signal = conn.signal()
            for key in ("rssi", "rsrp", "rsrq"):
                value = signal.get(key)
                if isinstance(value, float):
                    value = round(value, 1)
                self.net[key] = value
        except Exception as e:
            print("[ERR] Failed to read signal quality: ", e)

        # ATFC needs XBee firmware 11417 or newer. Blank when not on a network.
        try:
            channel = xbee.atcmd('FC')
            if isinstance(channel, int):
                self.net["ch"] = channel
            elif channel:
                self.net["ch"] = int(channel, 16)
        except Exception as e:
            print("[ERR] Failed to read EARFCN: ", e)

        print("[DEBUG] Link: ", self.net)

    def build_packet(self):
        """
        Builds the JSON packet for the current readings.
        :return: JSON string
        """
        packet = {"d_id": self.device_id, "status": self.status, "net": self.net, "sim": self.sim,
                  "timestamp": self.packet_time, "sensors": self.sensors_list}
        return compact_dumps(packet)

    def check_and_update_message(self, msg_str):
        """
        Check if message is valid and updates the parameters accordingly. Only a well-formed value may change the
        sleep time; anything else keeps the current one.
        :param msg_str: message in string format
        :return: void
        """
        try:
            msg_json = json.loads(msg_str)
            print(msg_json)
            requested = msg_json["device_config"]["sleep_interval_mins"]

            # A string such as "135" would pass later arithmetic as string repetition and exhaust memory
            if isinstance(requested, bool) or not isinstance(requested, (int, float)):
                print("[ERR] sleep_interval_mins is not a number, keeping", self.status["sleep_min"], "min")
                return
            requested = int(requested)
            if requested < MIN_SLEEP_MIN or requested > MAX_SLEEP_MIN:
                print("[ERR] sleep_interval_mins", requested, "out of range, keeping", self.status["sleep_min"], "min")
                return

            if requested != self.status["sleep_min"]:
                self.status["sleep_min"] = requested
                print("[DEBUG] Sleep Time changed, updated to: ", requested)
        except Exception as e:
            print("[ERR] Failed to update message: ", e)

    def subscription_callback(self, topic, msg):
        """
        Callback executed when messages from subscriptions are received.
        Updates spear parameters if necessary.
        :return: void
        """
        try:
            self.message_count += 1
            print("- Message Received!")
            msg_str = msg.decode("utf-8")
            print(" * %s: %s" % (topic.decode("utf-8"), msg_str))

            self.check_and_update_message(msg_str)

        except Exception as e:
            print("[ERR] Error occurred in subscription callback: ", e)

    def run_session(self, downlink_wait_seconds=DOWNLINK_WAIT_SECONDS):
        """
        One MQTT connection per wake: connect, subscribe, publish this cycle's reading, send any backlog, then
        listen for the downlink. Subscribing before publishing on the same connection matches the Wi-Fi firmware.
        The cloud replies to each uplink straight away, so a device that disconnects after publishing and
        reconnects to subscribe misses the reply. It also needs one TLS handshake per wake instead of two, which
        saves several kB of cellular data every cycle.
        A reading that does not reach the broker is saved to the backlog and sent on a later wake.
        :param downlink_wait_seconds: maximum time to listen for the downlink after publishing
        :return: OK if this cycle's reading was acknowledged by the broker, ERR otherwise
        """
        mqtt_client = None
        try:
            # mqtt.doover.com is AWS IoT Core on a custom domain. It only offers the username/password login when
            # the client names the broker in the TLS handshake (SNI). Without it the broker answers as the generic
            # AWS endpoint, which wants a client certificate, and resets the connection: OSError 7005 EIO on the
            # XBee. The Wi-Fi firmware (ESP-IDF) sends SNI.
            # Tested 02/12/2026 on XBee firmware 1141A: ussl accepts server_hostname but does NOT send SNI (hosts
            # that refuse connections without SNI still fail with it set), so this alone does not get a spear
            # connected. Kept so a firmware that does send it works without a code change.
            ssl_params = dict(SSL_PARAMS, server_hostname=self.endpoint)
            mqtt_client = MQTTClient(client_id=self.client, server=self.endpoint, port=self.port,
                                     user=self.username, password=self.password, ssl=True, ssl_params=ssl_params)
            mqtt_client.set_callback(self.subscription_callback)
            self.message_count = 0

            print("[DEBUG] Connecting to %s as %s... " % (self.endpoint, self.client), end="")
            mqtt_client.connect()
            print("[OK]")

            print("[DEBUG] Subscribing to '%s'... " % self.mqtt_subscribe_topic, end="")
            mqtt_client.subscribe(self.mqtt_subscribe_topic, qos=1)
            print("[OK]")
        except Exception as e:
            print("\n[ERR] Failed to connect to broker: ", e)
            self._close(mqtt_client)
            self.store_packet(self.build_packet())
            return ERR

        packet = self.build_packet()
        try:
            print("[DEBUG] Publishing to '%s': %s" % (self.mqtt_publish_topic, packet))
            mqtt_client.publish(self.mqtt_publish_topic, packet, qos=1)  # Blocks until the broker's PUBACK
            print("[OK] Transmit Success!")
        except Exception as e:
            print("\n[ERR] Failed to publish: ", e)
            self._close(mqtt_client)
            # The broker may already hold this packet, so it is stored unchanged
            self.store_packet(packet)
            return ERR

        self.flush_backlog(mqtt_client)
        self.wait_for_downlink(mqtt_client, downlink_wait_seconds)
        self._close(mqtt_client)
        return OK

    def received_downlink(self):
        """
        :return: True if a downlink arrived during the last run_session()
        """
        return self.message_count > 0

    def wait_for_downlink(self, mqtt_client, wait_seconds):
        """
        Listens for the downlink until one arrives or the wait runs out. A downlink that arrived while publishing
        has already been handled by the callback.
        :param mqtt_client: connected and subscribed MQTTClient
        :param wait_seconds: maximum time to listen
        :return: void
        """
        try:
            wait_start = time.ticks_ms()
            while self.message_count == 0 and time.ticks_diff(time.ticks_ms(), wait_start) < wait_seconds * 1000:
                mqtt_client.check_msg()
                time.sleep_ms(200)
            if self.message_count == 0:
                print("[DEBUG] No downlink after", wait_seconds, "s, keeping", self.status["sleep_min"], "min")
        except Exception as e:
            print("[ERR] Failed to check message: ", e)

    def flush_backlog(self, mqtt_client):
        """
        Publishes stored packets unchanged, oldest first. Stops at the first failure and keeps that packet and
        everything after it for the next wake.
        :param mqtt_client: connected MQTTClient
        :return: number of packets sent
        """
        packets = self.read_backlog()
        if not packets:
            return 0

        print("[DEBUG] Sending", len(packets), "stored packets")
        sent = 0
        for packet in packets:
            try:
                mqtt_client.publish(self.mqtt_publish_topic, packet, qos=1)
                sent += 1
            except Exception as e:
                print("[ERR] Failed to send stored packet: ", e)
                break

        self.write_backlog(packets[sent:])
        print("[DEBUG] Sent", sent, "stored packets,", len(packets) - sent, "left")
        return sent

    def read_backlog(self):
        """
        :return: list of stored packets (JSON strings), empty if there are none
        """
        try:
            with open(BACKLOG_FILE, 'r') as backlog:
                return [line.strip() for line in backlog.readlines() if line.strip()]
        except OSError:
            return []  # No backlog file yet
        except Exception as e:
            print("[ERR] Failed to read backlog: ", e)
            return []

    def write_backlog(self, packets):
        """
        Replaces the backlog with the given packets.
        :param packets: list of JSON strings
        :return: OK if successful, ERR otherwise
        """
        try:
            with open(BACKLOG_FILE, 'w') as backlog:
                for packet in packets:
                    backlog.write(packet + "\n")
            return OK
        except Exception as e:
            print("[ERR] Failed to write backlog: ", e)
            return ERR

    def store_packet(self, packet):
        """
        Appends a packet to the backlog. Once the backlog is full, newer packets are dropped.
        :param packet: JSON string
        :return: OK if stored, ERR otherwise
        """
        try:
            if len(self.read_backlog()) >= MAX_BACKLOG_PACKETS:
                print("[DEBUG] Backlog full, packet not stored")
                return ERR
            with open(BACKLOG_FILE, 'a') as backlog:
                backlog.write(packet + "\n")
            print("[DEBUG] Packet stored for a later wake")
            return OK
        except Exception as e:
            print("[ERR] Failed to store packet: ", e)
            return ERR

    def _close(self, mqtt_client):
        """
        Disconnects from the broker, ignoring errors from a connection that has already dropped.
        :return: void
        """
        if mqtt_client is None:
            return
        try:
            mqtt_client.disconnect()
        except Exception:
            pass

    def print_message(self):
        """
        Prints current message. Used for debugging only
        :return: void
        """
        try:
            print(self.build_packet())
        except Exception as e:
            print("[ERR] Failed to print message! ", e)
