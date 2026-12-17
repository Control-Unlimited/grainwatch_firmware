#!/usr/bin/env python3
# -*- coding: utf-8 -*
# ---------------------------------------------------------------------------------------------------------------------
# Project : JD60801F - Control Unlimited Spear Monitor
# Created By  : William Chen
# Created Date: 12/10/2022
# version = 1.1 (24/09/2026)
# ---------------------------------------------------------------------------------------------------------------------
"""
    Main code section for the Control Unlimited Monitoring Spear.
"""
# ---------------------------------------------------------------------------------------------------------------------
# Imports
# ---------------------------------------------------------------------------------------------------------------------
import network
import time
import xbee
from machine import I2C
from machine import Pin
from DataTransmitter import DataTransmitter
from Indicators import Indicators
from I2CModules import I2cRTC
from I2CModules import I2cSHT4xI
from machine import ADC

# ---------------------------------------------------------------------------------------------------------------------
# Global Variables
# ---------------------------------------------------------------------------------------------------------------------
# ADC reference voltage
AV_VALUES = {0: 1.25, 1: 2.5, 2: 3.3, None: 2.5}
x = xbee.XBee()

TIME_OFFSET = 946648800
# 5 s each, so 20 minutes: a new modem's first attach can take several minutes (Digi 90002258)
FIRST_CONNECT_ATTEMPTS = 240

x.atcmd('AM', 0)  # Deactivate airplane mode
sleep_time_hours = 1  # 4 Hours of sleep (Combine with sleep_time_minutes for full sleep time)
sleep_time_minutes = 0  # 0 Minutes of Sleep (Combine with sleep_time_hours for full sleep time)
sleep_time_ms = ((sleep_time_hours * 60 * 60) + (sleep_time_minutes * 60)) * 1000  # Hours to Millisecond converter
rtc_wdt_hours = 6  # 6 Hours
rtc_wdt_minutes = 15  # 15 Minutes

ON = 1
OFF = 0

CONN = network.Cellular()
DEVICE_ID = "GW 1 0124 0000"  # Replaced by DEVICE_NAME from cert/certfile.json
CLIENT_ID = "57d4bfc9-d3f7-4d0f-afc3-f951ce9771c3"  # Replaced by CLIENT_ID from cert/certfile.json
MSG_FAIL_COUNT = 0

OK = 1
ERR = -1

TRUE = 1
FALSE = 0

SDA_PIN = Pin("D11", Pin.OUT)
SCL_PIN = Pin("D1", Pin.OUT)
RTS_PIN = Pin("D6", Pin.IN)
WIFI = Pin("D9", Pin.IN)
CTS_PIN = Pin("D7", Pin.IN)
DTR_PIN = Pin("D8", Pin.IN)
# LED pins per the I/O board schematic (JD60801A Rev E, sheet 4): XBee pin 18/DIO2 = RED, pin 17/DIO3 = GREEN,
# pin 4/DIO12 = BLUE. Confirmed on hardware 28/09/2026: the Wi-Fi firmware has red and blue the other way round.
RGB_GREEN = Pin("D3", Pin.OUT)
RGB_RED = Pin("D2", Pin.OUT)
RGB_BLUE = Pin("D12", Pin.OUT)
BUZZER = Pin("D4", Pin.OUT)
IO_3V3 = Pin("D5", Pin.OUT)
PWM_PIN = Pin("D10", Pin.IN)  # PWM0 (XBee pin 6) is not connected on the I/O board (JD60801A Rev E); left high-Z as on Wi-Fi

# Read the module's Analog Digital Reference
try:
    av = xbee.atcmd("AV")
except KeyError:
    # Reference is set to 2.5 V on XBee 3 Cellular
    av = None
reference = AV_VALUES[av]
print("Configured Analog Digital Reference: AV:{}, {} V".format(av, reference))

# Sensor bus: 50 kHz, the same as the Wi-Fi firmware on this I/O board. Slower is also more tolerant of long sensor chains.
I2C_FREQ = 50000
I2C_DRIVER = I2C(1, freq=I2C_FREQ)

# How long an error colour stays on before sleeping, the same as the Wi-Fi firmware's TIME_TO_STAY_ACTIVE_AFTER_ERROR_SECONDS
ERROR_DISPLAY_SECONDS = 60
ADC_PIN = ADC("D0")

indicator = Indicators(RGB_RED, RGB_GREEN, RGB_BLUE, BUZZER)
IO_3V3.value(1)
indicator.beep()  # Power-up beep, straight away so an installer hears the spear start
indicator.set_led('white')

# ---------------------------------------------------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------------------------------------------------
def show_error(colour):
    """
    Holds an error colour long enough for an installer to see it, as the Wi-Fi firmware does. The modem goes into
    airplane mode first so the wait costs as little battery as possible.
    :param colour: 'red' for no cellular network, 'yellow' for a broker failure
    :return: void
    """
    x.atcmd('AM', 1)  # Activate airplane mode
    indicator.set_led(colour)
    time.sleep(ERROR_DISPLAY_SECONDS)

def sleep_until_power_cycled(reason):
    """
    Sleeps indefinitely with everything off. Only a power cycle restarts the spear.
    :param reason: printed to the console
    :return: never returns
    """
    x.atcmd('AM', 1)  # Activate airplane mode
    IO_3V3.value(OFF)
    indicator.low_power_mode()  # LEDs off, so a failed spear does not drain its battery through the LED
    print("[ERR]", reason, "Entering low-power now. Power Cycle required")
    while 1:
        x.sleep_now(1000000, False)

def initialise_network():
    """
    Connects Xbee to network
    :return: Cellular class and milliseconds taken to connect if successful, resets device otherwise
    """
    try:
        global CONN
        CONN = network.Cellular()
        print("[NETWORK] Deactivating airplane mode...", end="")
        link_start = time.ticks_ms()
        CONN.active(True)
        print("OK")
        x.atcmd('AM', 0)  # Deactivate airplane mode
        print("[NETWORK] Waiting for the module to be connected to the cellular network... ",
              end="")
        attempt_counter = 0
        while not CONN.isconnected():
            if attempt_counter > FIRST_CONNECT_ATTEMPTS:
                show_error('red')
                sleep_until_power_cycled("Initial connection failed.")
            indicator.set_led('red')
            time.sleep(1)
            indicator.set_led('white')
            time.sleep(4)
            attempt_counter += 1
        print("[OK]")
        return CONN, time.ticks_diff(time.ticks_ms(), link_start)
    except Exception as e:
        print(e, "\n\rInitialisation failed... Rebooting")
        x.atcmd('FR')

def reconnect_network(number_of_attempts):
    """
    Attempts to reconnect xbee to network, will retry for specified attempts with each attempt taking
    about 5 seconds.
    :param number_of_attempts: Number of 5 second waits to attempt before returning ERR
    :return: 1 if successful, -1 otherwise
    """
    global MSG_FAIL_COUNT, CONN
    try:
        if CONN.isconnected():
            return OK
        print("[NETWORK] Deactivating airplane mode...", end="")
        CONN.active(True)
        x.atcmd('AM', 0)  # Deactivate airplane mode
        # noinspection PyArgumentList
        print(CONN.active(), x.atcmd('AM'))  # active() with no argument reads the state; Digi's type hint omits that
        CONN = network.Cellular()
        print("[NETWORK] Waiting for the module to be reconnected to the cellular network... ",
              end="")
        attempt_counter = 0
        while not CONN.isconnected():
            if attempt_counter > 12:
                print("[DEBUG] Failed to reconnect")
                return ERR
            indicator.set_led('red')
            time.sleep(1)
            indicator.set_led('white')
            time.sleep(4)
            attempt_counter += 1
        print("[OK]")
        MSG_FAIL_COUNT = 0
        return OK
    except Exception as exception:
        MSG_FAIL_COUNT += 1
        print("[ERR] Reconnecting Failed: ", exception, "\tFailure Count: ", MSG_FAIL_COUNT)
        time.sleep(3)
        x.atcmd('FR')
        return ERR

def check_localtime(maximum_retries):
    """
    Checks that the local time is not the default 1st of Jan 2000.
    If it is then XBee will attempt reconnects to tower. This will be attempted up to the value specified by input.
    :param maximum_retries: Maximum attempts to reconnect to tower for a valid timestamp
    :return: 1 if successful, -1 otherwise
    """
    try:
        retry_count = 0
        while time.localtime()[0] == 2000:
            retry_count += 1
            x.atcmd('AM', 1)  # Activate airplane mode
            print("[ERR] Time is incorrect double check connection, Retried: ", retry_count)
            time.sleep(1)
            x.atcmd('AM', 0)  # Deactivate airplane mode
            time.sleep(1)
            reconnect_network(2)  # Retry for 10 seconds
            if retry_count > maximum_retries:
                indicator.set_led('red')
                time.sleep(5)
                print("[ERR] Time accepted, continue")
                return ERR
        return OK
    except Exception as error:
        print("[ERR] Failed to check local time: ", error)
        return ERR

def read_battery_voltage():
    """
    Reads the battery voltage through the divider on ADC pin D0.
    :return: battery voltage in volts
    """
    battery_voltage_raw = ADC_PIN.read()
    return (battery_voltage_raw * reference/4095) * 2

def read_sensors():
    """
    Reads every sensor on the I2C bus and the battery, and stores the results for the next packet.
    :return: list of sensor readings (empty if none were read)
    """
    scan_list = I2C_DRIVER.scan()
    print("[I2C] ", scan_list)
    sensor_list = sht4xi_sensor.read_scanned_list(scan_list)
    data_transmitter.update_daisy_chain_data(sensor_list)
    data_transmitter.update_battery_volt(read_battery_voltage())
    return sensor_list

# ---------------------------------------------------------------------------------------------------------------------
# Main Code
# ---------------------------------------------------------------------------------------------------------------------
CONN, initial_link_ms = initialise_network()

IO_3V3.value(1)
indicator.set_led('green')
time.sleep(1)

listAddress = I2C_DRIVER.scan()
print("[I2C] ", listAddress)

# Initialising
MAX_TIME_ATTEMPTS = 10
check_localtime(MAX_TIME_ATTEMPTS)

rtc_control = I2cRTC(I2C_DRIVER)
sht4xi_sensor = I2cSHT4xI(I2C_DRIVER)
data_transmitter = DataTransmitter(sleep_time_ms/60000, DEVICE_ID, CLIENT_ID)
data_transmitter.update_link_time(initial_link_ms)

if data_transmitter.write_new_certfiles() is ERR:
    print("[ERR] No usable cert/certfile.json - the device cannot reach the broker until one is loaded")

if DTR_PIN.value() == 0:
    print("DEBUG MODE")
    IO_3V3.value(1)
    time.sleep(1)
    while True:
        command_input = input("Enter Command: ")
        if command_input == "buzzer":
            indicator.buzzer_on(1)
        elif command_input == "red":
            indicator.set_led('red')
        elif command_input == "green":
            indicator.set_led('green')
        elif command_input == "blue":
            indicator.set_led('blue')
        elif command_input == "off":
            indicator.set_led('off')
        elif command_input == "cert":
            data_transmitter.write_new_certfiles()
        elif command_input == "htraw":
            print("[DEBUG] Raw Humidity/Temperature data: ", sht4xi_sensor.read_data_raw())
            sht4xi_sensor.read_temperature_humidity_raw()
        elif command_input == "scan_read":
            read_sensors()
        elif command_input == "htcon":
            converted_data = sht4xi_sensor.read_temperature_humidity_converted()
            print("[DEBUG] Converted Humidity/Temperature data: ", converted_data)
        elif command_input == "signal":
            data_transmitter.update_signal(CONN)
            data_transmitter.update_sim_info()
        elif command_input == "senddata":
            data_transmitter.update_packet_time(time.time() + TIME_OFFSET)
            read_sensors()
            data_transmitter.update_signal(CONN)
            data_transmitter.update_sim_info()
            data_transmitter.run_session()
        elif command_input == "rtcinit":
            rtc_control.initialise_registers()
        elif command_input == "rtctest":
            rtc_control.set_alarm(0, 2)
            print("[DEBUG] Setting 2min RTC Alarm")
        elif command_input == "rtcreada":
            rtc_control.read_alarm()
        elif command_input == "rtcreadc":
            rtc_control.read_time()
        elif command_input == "backlog":
            for stored_packet in data_transmitter.read_backlog():
                print(stored_packet)
        elif command_input == "add":
            data_transmitter.store_packet(data_transmitter.build_packet())
        elif command_input == "iotoggle":
            IO_3V3.toggle()
        elif command_input == "i2cscan":
            listAddress = I2C_DRIVER.scan()
            print(listAddress)
        elif command_input == "sleep":  # Sleep
            IO_3V3.value(OFF)
            indicator.low_power_mode()
            PWM_PIN.mode(Pin.IN)
            SDA_PIN.pull(None)
            SCL_PIN.pull(None)
            SDA_PIN.mode(Pin.IN)
            SCL_PIN.mode(Pin.IN)
            x.atcmd('AM', 1)  # Activate airplane mode
            x.sleep_now(2*60*1000, False)
            # Wake up
            SDA_PIN.mode(Pin.OUT)
            SDA_PIN.value(0)
            SCL_PIN.mode(Pin.OUT)
            SCL_PIN.value(0)
            indicator.normal_mode()
            i2c = I2C(1, freq=I2C_FREQ)       # create I2C peripheral
            time.sleep(10)
            x.atcmd('AM', 0)  # Deactivate airplane mode
            reconnect_network(6)  # Retry for 30 seconds
        elif command_input == "battery":
            data_transmitter.update_battery_volt(read_battery_voltage())
            print("[DEBUG] Battery: ", data_transmitter.status["batt_v"], "V")
        elif command_input == "print_message":
            data_transmitter.print_message()
        elif command_input == "break":
            break
        elif command_input == "help":
            print("[DEBUG] Commands List:\n\r"
                  "\thtraw: Shows raw humidity/temperature data of onboard sensor\n\r"
                  "\thtcon: Shows converted humidity/temperature data of onboard sensor\n\r"
                  "\tscan_read: Scans all ICs on I2C bus and attempts to read as temp/humidiy\n\r"
                  "\tsignal: Reads cellular signal (RSSI, RSRP, RSRQ, EARFCN) and SIM ICCID/IMSI/IMEI\n\r"
                  "\tsenddata: Reads sensors and signal, sends to cloud and listens for a downlink\n\r"
                  "\tbacklog: Prints packets stored for a later wake\n\r"
                  "\tadd: Stores the current packet in the backlog\n\r"
                  "\trtctest: Sets 2 minute alarm for RTC\n\r"
                  "\trtcreada: Reads RTC alarm data\n\r"
                  "\trtcreadc: Reads RTC clock data\n\r"
                  "\tbattery: Reads and update current battery value\n\r"
                  "\tprint_message: Prints full JSON format message\n\r"
                  "\tbreak: Exits debug mode and starts normal operation")
        else:
            print("[DEBUG] Unrecognised Command\n\r[DEBUG] Type help for list of commands")

check_localtime(MAX_TIME_ATTEMPTS)
first_transmission_success = 0  # The spear will go to sleep indefinitely if this fails
network_ok = True  # initialise_network() only returns once connected
current_timestamp = time.time() + TIME_OFFSET

# Main Loop
while True:
    # Power on
    IO_3V3.value(1)
    time.sleep(2)   # Delay to allow for ICs to power up

    # Read daisy chain temperature and humidity, and battery voltage
    if not read_sensors():
        indicator.set_led('blue')
    time.sleep(1)
    data_transmitter.update_packet_time(current_timestamp)

    # Sample the link while still registered, then send this reading and any backlog and listen for a downlink
    data_transmitter.update_signal(CONN)
    data_transmitter.update_sim_info()  # Reads the modem only while a value is still missing
    send_status = data_transmitter.run_session()
    if send_status is OK:
        first_transmission_success = 1
        if not data_transmitter.received_downlink():
            # As on Wi-Fi: yellow but not held, since the reading got through and the current sleep time is kept
            indicator.set_led('yellow')
    else:
        # As on Wi-Fi: red when the network itself was down, yellow when the network was up but the broker failed
        show_error('yellow' if network_ok else 'red')

    # Check if an initial message has been sent after a failed transmission. If not the spear will go to low-power mode.
    if send_status is ERR and first_transmission_success is FALSE:
        sleep_until_power_cycled("Initial transmission to cloud failed.")

    # Update the RTC time based on new data
    sleep_in_minutes = data_transmitter.status["sleep_min"] + 10  # Give 10 minutes for reconnect before reset
    rtc_wdt_hours = sleep_in_minutes // 60  # Calculate hours from minutes
    rtc_wdt_minutes = sleep_in_minutes % 60  # Calculate remainder of minutes
    print("[DEBUG] RTC Sleeping for: ", rtc_wdt_hours, "Hours, ", rtc_wdt_minutes, "Minutes")

    # Set RTC Watchdog Timer
    rtc_control.set_alarm(int(rtc_wdt_hours), int(rtc_wdt_minutes))

    # Sleep
    IO_3V3.value(OFF)
    indicator.low_power_mode()
    SDA_PIN.pull(None)
    SCL_PIN.pull(None)
    SDA_PIN.mode(Pin.IN)
    SCL_PIN.mode(Pin.IN)
    x.atcmd('AM', 1)  # Activate airplane mode

    sleep_time_ms = data_transmitter.status["sleep_min"] * 60 * 1000
    # Subtract 40 seconds from sleep time to allow for reconnecting, gathering data and transmitting data
    x.sleep_now(sleep_time_ms - 40000, False)

    # Wake up
    SDA_PIN.mode(Pin.OUT)
    SDA_PIN.value(0)
    SCL_PIN.mode(Pin.OUT)
    SCL_PIN.value(0)
    i2c = I2C(1, freq=I2C_FREQ)       # create I2C peripheral
    indicator.normal_mode()
    IO_3V3.value(ON)
    indicator.beep()  # One short beep per wake, as on Wi-Fi
    time.sleep(9)

    link_start = time.ticks_ms()
    x.atcmd('AM', 0)  # Deactivate airplane mode
    network_ok = reconnect_network(12) is OK  # Retry for 1 minute
    if network_ok:
        data_transmitter.update_link_time(time.ticks_diff(time.ticks_ms(), link_start))
    else:
        data_transmitter.update_link_time(None)
    time.sleep(10)

    time_check_retries = 1
    if check_localtime(time_check_retries) is ERR:
        indicator.set_led('red')
        current_timestamp = current_timestamp + (data_transmitter.status["sleep_min"] * 60)
        print("[DEBUG] Time Failed add sleep time to timestamp:", current_timestamp)
    else:
        indicator.set_led('green')
        current_timestamp = time.time() + TIME_OFFSET
        rtc_control.initialise_registers()
        print("[DEBUG] Time OK, updating time ")
