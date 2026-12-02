#!/usr/bin/env python3
# -*- coding: utf-8 -*
# ---------------------------------------------------------------------------------------------------------------------
# Project : JD60801F - Spear Monitor v1
# Created By  : William Chen
# Created Date: 17/08/2022
# version = 1.0
# ---------------------------------------------------------------------------------------------------------------------
"""
    Class that controls the RTC DS1337 using I2C.
"""
# ---------------------------------------------------------------------------------------------------------------------
# Imports
# ---------------------------------------------------------------------------------------------------------------------
import time

# ---------------------------------------------------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------------------------------------------------

# RTC Date Time Registers
RTC_ADDR = 0x68
RTC_STATUS = 0x0F
RTC_SECONDS = 0x00
RTC_MINUTES = 0x01
RTC_HOURS = 0x02
RTC_DAY = 0x03
RTC_DATE = 0x04
RTC_MONTH = 0x05
RTC_YEAR = 0x06
RTC_CONTROL = 0x0E
# RTC Alarm Registers
ALM_SECONDS = 0x07
ALM_MINUTES = 0x08
ALM_HOURS = 0x09
ALM_DAY = 0x0A
SPECIAL_PURPOSE_REG = 0x0E

OK = 1
ERR = -1


# ---------------------------------------------------------------------------------------------------------------------
# Class
# ---------------------------------------------------------------------------------------------------------------------
class I2cRTC(object):
    """
    Class that uses controls the DS1337 RTC through I2C.
    """
    def __init__(self, i2c):
        self.i2c = i2c

    def initialise_registers(self):
        """
        Initialises RTC by setting the time based on the local time received by the tower
        :return: 1 if successful, -1 otherwise
        """
        try:
            # print("SETTING RTC")
            if time.localtime()[0] == 2000:
                return -1
            current_time = time.localtime()
            print("[RTC] ", current_time)
            current_year = current_time[0] - 2000
            current_month = current_time[1]
            current_date = current_time[2]
            current_hour = current_time[3]
            current_minute = current_time[4]
            current_second = current_time[5]

            self.i2c.writeto(RTC_ADDR, bytearray([ALM_SECONDS, 0]))
            self.i2c.writeto(RTC_ADDR, bytearray([ALM_MINUTES, 0]))
            self.i2c.writeto(RTC_ADDR, bytearray([ALM_HOURS, 0]))
            self.i2c.writeto(RTC_ADDR, bytearray([ALM_DAY, 0]))

            second_reg_val = ((current_second//10) << 4) | (current_second % 10)
            minute_reg_val = ((current_minute//10) << 4) | (current_minute % 10)
            hour_reg_val = ((current_hour//10) << 4) | (current_hour % 10)
            day_reg_val = current_time[6] + 1  # Xbee Monday is 0, need to add 1
            date_reg_val = ((current_date//10) << 4) | (current_date % 10)
            month_reg_val = ((current_month//10) << 4) | (current_month % 10)
            year_reg_val = ((current_year//10) << 4) | (current_year % 10)

            # print(secondRegVal, minuteRegVal, hourRegVal, dayRegVal, dateRegVal, monthRegVal, yearRegVal)

            self.i2c.writeto(RTC_ADDR, bytearray([RTC_SECONDS, second_reg_val, minute_reg_val, hour_reg_val,
                                                  day_reg_val, date_reg_val, month_reg_val, year_reg_val]))

            status = self.i2c.readfrom_mem(RTC_ADDR, RTC_STATUS, 1)
            control = self.i2c.readfrom_mem(RTC_ADDR, RTC_CONTROL, 1)
            print("[RTC] INIT... STATUS : ", status, "\tCONTROL: ", control, "\n\r[RTC] RESET")
            self.i2c.writeto(RTC_ADDR, bytearray([RTC_STATUS, 0x00]))
            self.i2c.writeto(RTC_ADDR, bytearray([RTC_CONTROL, 0x05]))

            # print(currentTime)

            return OK
        except Exception as e:
            print("[ERR] RTC initialising failed: ", e)
            return ERR

    def set_alarm(self, hours, minutes):
        """
        Sets alarm to activate in the given hours and minutes away from the current time
        :param hours: Hours before alarm
        :param minutes: Minutes before alarm
        :return: 1 if successful, -1 otherwise
        """
        try:
            if hours > 23 or minutes > 59:
                return -1

            status = self.i2c.readfrom_mem(RTC_ADDR, RTC_STATUS, 1)
            control = self.i2c.readfrom_mem(RTC_ADDR, RTC_CONTROL, 1)
            print("[RTC] SETTING... STATUS : ", status, "\tCONTROL: ", control, "\n\r")

            self.i2c.writeto(RTC_ADDR, bytearray([RTC_STATUS, 0x00]))
            self.i2c.writeto(RTC_ADDR, bytearray([RTC_CONTROL, 0x05]))

            rtc_time = self.i2c.readfrom_mem(RTC_ADDR, RTC_SECONDS, 4)
            # print(rtcTime[0], rtcTime)
            current_seconds = int(rtc_time[0] >> 4)*10 + int(rtc_time[0] & 0x0F)
            current_minutes = int(rtc_time[1] >> 4)*10 + int(rtc_time[1] & 0x0F)
            current_hours = int((rtc_time[2] & 0x30) >> 4)*10 + int(rtc_time[2] & 0x0F)

            # print("Current Time: ", currentHours, ':', currentMinutes,':',  current_seconds, '\n\rDAY:',currentDay)

            alarm_minutes = current_minutes + minutes
            additional_hour = 0
            # print(currentMinutes)
            if alarm_minutes >= 60:
                alarm_minutes = (current_minutes + minutes) % 60
                additional_hour = 1
            alarm_hours = current_hours + additional_hour + hours
            if alarm_hours > 23:
                alarm_hours = alarm_hours % 24

            # print("ALARM: ", currentDay, ",", alarmHours, ':', alarmMinutes)
            reg_day = (1 << 7)  # Don't need to match day
            reg_hours = (0 << 7) | ((alarm_hours//10) << 4) | (alarm_hours % 10)
            reg_minutes = (0 << 7) | ((alarm_minutes//10) << 4) | (alarm_minutes % 10)
            reg_seconds = (0 << 7) | ((current_seconds//10) << 4) | (current_seconds % 10)

            self.i2c.writeto(RTC_ADDR, bytearray([ALM_SECONDS, reg_seconds]))
            self.i2c.writeto(RTC_ADDR, bytearray([ALM_MINUTES, reg_minutes]))
            self.i2c.writeto(RTC_ADDR, bytearray([ALM_HOURS, reg_hours]))
            self.i2c.writeto(RTC_ADDR, bytearray([ALM_DAY, reg_day]))

            p_day = hex(reg_day)
            p_hours = hex(reg_hours)
            p_min = hex(reg_minutes)
            p_sec = hex(reg_seconds)
            print("[RTC] Alarm Set: %s, %s : %s : %s" % (p_day, p_hours, p_min, p_sec))

            return OK

        except Exception as e:
            print("[ERR] RTC set alarm: ", e)
            return ERR

    def alarm_reset(self):
        """
        Resets the status registers and therefore reverts the output pin of the alarm
        :return: 1 if successful, -1 otherwise
        """
        try:
            status = self.i2c.readfrom_mem(RTC_ADDR, RTC_STATUS, 1)
            print("STATUS : ", status, "\n\r")
            self.i2c.writeto(RTC_ADDR, bytearray([RTC_STATUS, 0x00]))
            return OK

        except Exception as e:
            print("[ERR] RTC resetting alarm failed: ", e)
            return ERR

    def read_time(self):
        """
        Reads the time registers of the alarm module (REG 0x00 to 0x06)
        :return: 1 if successful, -1 otherwise
        """
        try:
            rtc_time = self.i2c.readfrom_mem(RTC_ADDR, RTC_SECONDS, 4)
            # print(rtcTime[0], rtcTime)
            current_seconds = int(rtc_time[0] >> 4)*10 + int(rtc_time[0] & 0x0F)
            current_minutes = int(rtc_time[1] >> 4)*10 + int(rtc_time[1] & 0x0F)
            current_hours = int(rtc_time[2] >> 4)*10 + int(rtc_time[2] & 0x0F)
            current_day = int(rtc_time[3])

            print("[DEBUG] Current Time: ", current_hours, ':', current_minutes, ':',  current_seconds, '\n\rDAY:', current_day)
            return OK
        except Exception as e:
            print("[ERR] RTC reading current time failed: ", e)
            return ERR

    def convert_to_timestamp(self):
        """
        Attempt to convert rtc time to a timestamp
        :return: timestamp if successful, -1 otherwise
        """
        try:
            comp_variable = 2738862

            rtc_sec = int(self.i2c.readfrom_mem(RTC_ADDR, RTC_SECONDS, 1))
            rtc_min = int(self.i2c.readfrom_mem(RTC_ADDR, RTC_MINUTES, 1))
            rtc_hour = int(self.i2c.readfrom_mem(RTC_ADDR, RTC_HOURS, 1))
            rtc_date = int(self.i2c.readfrom_mem(RTC_ADDR, RTC_DATE, 1))
            rtc_month = int(self.i2c.readfrom_mem(RTC_ADDR, RTC_MONTH, 1))
            rtc_year = int(self.i2c.readfrom_mem(RTC_ADDR, RTC_YEAR, 1))

            year_to_stamp = (rtc_year + 30) * 31556926
            month_to_stamp = rtc_month * 2629743
            date_to_stamp = rtc_date * 86400
            time_of_daty_to_stamp = (rtc_hour * 60 * 60) + (rtc_min * 60) + rtc_sec

            full_timestamp = year_to_stamp + month_to_stamp + date_to_stamp + time_of_daty_to_stamp - comp_variable
            print("[DEBUG] Timestamp is : ", full_timestamp)
            return full_timestamp
        except Exception as e:
            print("[ERR] RTC Timestamp failed to convert: ", e)
            return ERR

    def read_alarm(self):
        """
        Reads the alarm registers of the alarm module (REG 0x07 to 0x0A)
        :return: 1 if successful, -1 otherwise
        """
        try:
            time_data = self.i2c.readfrom_mem(RTC_ADDR, ALM_SECONDS, 3)
            # print("TIME DATA:", timeData)
            current_seconds = int((time_data[0] & 0x70) >> 4)*10 + int(time_data[0] & 0x0F)
            current_minutes = int((time_data[1] & 0x70) >> 4)*10 + int(time_data[1] & 0x0F)
            current_hours = int((time_data[2] & 0x30) >> 4)*10 + int(time_data[2] & 0x0F)
            print("[DEBUG] AlarmTime: ", current_hours, ':', current_minutes, ':',  current_seconds)
            return OK
        except Exception as e:
            print("[ERR] RTC reading current alarm failed: ", e)
            return ERR


# ---------------------------------------------------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------------------------------------------------
I2C_SWITCHER_ADDR = 0x70
I2C_SWITCHER_CH0 = 0x01
I2C_SWITCHER_CH1 = 0x02
I2C_SWITCHER_CH2 = 0x04
I2C_SWITCHER_CH3 = 0x08
I2C_SWITCHER_CH4 = 0x10
I2C_SWITCHER_CH5 = 0x20
I2C_SWITCHER_CH6 = 0x40
I2C_SWITCHER_CH7 = 0x80


# ---------------------------------------------------------------------------------------------------------------------
# Class
# ---------------------------------------------------------------------------------------------------------------------
class I2cSwitcherModule(object):
    """
    Class that uses controls the I2C Switch IC.
    """
    def __init__(self, i2c):
        self.i2c = i2c

    def set_channel_0(self):
        """
        Sets channel 0 of the I2C Switch
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([I2C_SWITCHER_CH0]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set CH0: ", e)
            return ERR

    def set_channel_1(self):
        """
        Sets channel 1 of the I2C Switch
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([I2C_SWITCHER_CH1]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set CH1: ", e)
            return ERR

    def set_channel_2(self):
        """
        Sets channel 2 of the I2C Switch
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([I2C_SWITCHER_CH2]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set CH2: ", e)
            return ERR

    def set_channel_3(self):
        """
        Sets channel 1 of the I2C Switch
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([I2C_SWITCHER_CH3]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set CH3: ", e)
            return ERR

    def set_channel_4(self):
        """
        Sets channel 4 of the I2C Switch
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([I2C_SWITCHER_CH4]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set CH4: ", e)
            return ERR

    def set_channel_5(self):
        """
        Sets channel 1 of the I2C Switch
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([I2C_SWITCHER_CH5]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set CH5: ", e)
            return ERR

    def set_channel_6(self):
        """
        Sets channel 2 of the I2C Switch
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([I2C_SWITCHER_CH6]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set CH6: ", e)
            return ERR

    def set_channel_7(self):
        """
        Sets channel 1 of the I2C Switch
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([I2C_SWITCHER_CH7]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set CH7: ", e)
            return ERR

    def set_all_off(self):
        """
        Turns all channels off.
        """
        try:
            self.i2c.writeto(I2C_SWITCHER_ADDR, bytearray([0x00]))
            return OK
        except Exception as e:
            print("[ERR] I2C Switcher Module Failed to set all channels: ", e)
            return ERR


# ---------------------------------------------------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------------------------------------------------
# SH4XI: Humidity/temperature sensor
SHT4XI_ADDR = 0x45 # On-Board sensor Temp/Humidity
SHT4XI_MEASURE_HIGH = 0xFD
SHT4XI_MEASURE_MED = 0xF6
SHT4XI_MEASURE_LOW = 0xE0
SHT4XI_SERIAL_NO = 0x89
SHT4XI_MEASURE_WAIT_MS = 30  # High repeatability takes 8.3 ms max; 30 ms matches the Wi-Fi firmware

# PI7C9X760: I2C/UART bridge (for PH3 sensor)
PI7C9X_ADDR = 0x48
ZE03_PH3_RESOLUTION = 0.1
ZE03_PH3_GAS_NO = 0x45


# ---------------------------------------------------------------------------------------------------------------------
# Class
# ---------------------------------------------------------------------------------------------------------------------
class I2cSHT4xI(object):
    """
    Class that uses controls the SHT4xI humidity and temperature sensor using I2C.
    """
    def __init__(self, i2c):
        self.i2c = i2c
        self.crc8_polynomial = 0x31
        self.crc8_initial = 0xFF
        self.crc8_final_xor = 0x00

    def read_data_raw(self):
        """
        Reads the SHT4xI Sensor using the high precision (high repeatability).
        This is raw data including all CRC data and different bytes.
        :return: an array of 6 bytes read from the sensor if successful, -1 otherwise
        """
        try:
            self.i2c.writeto(SHT4XI_ADDR, bytearray([SHT4XI_MEASURE_HIGH]))
            time.sleep_ms(SHT4XI_MEASURE_WAIT_MS)
            raw_data = self.i2c.readfrom(SHT4XI_ADDR, 6)
            return raw_data
        except Exception as e:
            print("[ERR] I2cSHT4xI failed to read raw data: ", e)
            return ERR

    def read_temperature_humidity_raw(self):
        """
        Reads the SHT4xI Sensor and combines the raw byte to an unconverted sensors reading value.
        :return: an array of temperature and humidity if successful, -1 otherwise
        """
        try:
            self.i2c.writeto(SHT4XI_ADDR, bytearray([SHT4XI_MEASURE_HIGH]))
            time.sleep_ms(SHT4XI_MEASURE_WAIT_MS)
            raw_data = self.i2c.readfrom(SHT4XI_ADDR, 6)
            humidity_raw = raw_data[3] << 8 | raw_data[4]
            calculated_humidity_checksum = self.checksum_read(humidity_raw)
            checksum_humidity = raw_data[5]
            temperature_raw = raw_data[0] << 8 | raw_data[1]
            calculated_temperature_checksum = self.checksum_read(temperature_raw)
            checksum_temperature = raw_data[2]
            print("[DEBUG] Humidity crc: ", calculated_humidity_checksum, checksum_humidity,
                  "\n[DEBUG] Temperature crc: ", calculated_temperature_checksum, checksum_temperature)
            return [temperature_raw, humidity_raw]
        except Exception as e:
            print("[ERR] I2cSHT4xI failed to read unconverted data: ", e)
            return [ERR, ERR]

    def read_temperature_humidity_converted(self):
        """
        Reads the SHT4xI Sensor and converts the data to Celsius and %RH.
        Array Format: [Temperature, Humidity]
        :return: an array of converted temperature and humidity if successful, -1 otherwise
        """
        try:
            self.i2c.writeto(SHT4XI_ADDR, bytearray([SHT4XI_MEASURE_HIGH]))
            time.sleep_ms(SHT4XI_MEASURE_WAIT_MS)
            raw_data = self.i2c.readfrom(SHT4XI_ADDR, 6)
            humidity_raw = raw_data[3] << 8 | raw_data[4]
            temperature_raw = raw_data[0] << 8 | raw_data[1]
            humidity_converted = (-6 + 125*humidity_raw/65535)
            temperature_converted = (-45 + 175*temperature_raw/65535)
            return [temperature_converted, humidity_converted]
        except Exception as e:
            print("[ERR] I2cSHT4xI failed to read converted data: ", e)
            return [ERR, ERR]

    def read_scanned_temperature_humidity(self, scanned_address):
        """
        Attempt to read temperature and humidity data from given address.
        :param scanned_address: Input address to read temperature and humidity data
        :return: a dictionary containing sensor_id, converted temperature, and humidity if successful, -1 otherwise
        """
        try:
            self.i2c.writeto(scanned_address, bytearray([SHT4XI_MEASURE_HIGH]))
            time.sleep_ms(SHT4XI_MEASURE_WAIT_MS)
            raw_data = self.i2c.readfrom(scanned_address, 6)
            humidity_raw = raw_data[3] << 8 | raw_data[4]
            checksum_humidity = raw_data[5]
            temperature_raw = raw_data[0] << 8 | raw_data[1]
            checksum_temperature = raw_data[2]
            if ((checksum_humidity != self.checksum_read(humidity_raw)) or
                (checksum_temperature != self.checksum_read(temperature_raw))):
                print("[ERR] Checksum incorrect. Data ignored")
                return ERR
            else:
                humidity_converted = (-6 + 125*humidity_raw/65535)
                temperature_converted = (-45 + 175*temperature_raw/65535)
                # The conversion formula can give slightly below 0 or above 100 %RH; clipped as in the Wi-Fi firmware
                humidity_converted = min(100.0, max(0.0, humidity_converted))
                # Two decimal places, as in the Wi-Fi firmware; more is noise and costs cellular data
                output_dictionary = {'s_id': scanned_address, 'rh%': round(humidity_converted, 2),
                                     'temp_c': round(temperature_converted, 2)}
                return output_dictionary
        except Exception as e:
            print("[ERR] I2cSHT4xI failed to read converted data: ", e)
            return ERR

    def read_scanned_list(self, scanned_list):
        """

        :param scanned_list:
        :return:
        """
        try:
            new_list = []
            for address in scanned_list:
                if address == RTC_ADDR:
                    print("[DEBUG] RTC Address, ignored")
                else:
                    new_reading = self.read_scanned_temperature_humidity(address)
                    if new_reading != ERR:
                        new_list.append(new_reading)
                        print("[DEBUG] Valid reading added: ", new_reading)
            print("[DEBUG] New list of data read: ", new_list)
            return new_list
        except Exception as e:
            print("[ERR] I2cSHT4xI failed to read list of data ", e)
            return []

    def checksum_read(self, value):
        """
        Calculates the checksum to be confirmed with the checksum value from the received data.
        :param value: Data received from the sensor
        :return: Calculated checksum
        """
        try:
            crc = self.crc8_initial

            data = [(value >> 8) & 0xFF, value & 0xFF]

            for byte in data:
                crc ^= byte
                for _ in range(8):
                    if crc & 0x80:
                        crc = ((crc << 1) ^ self.crc8_polynomial) & 0xFF
                    else:
                        crc = (crc << 1) & 0xFF
            return crc ^ self.crc8_final_xor
        except Exception as e:
            print("[ERR] I2cSHT4xI failed to read checksum: ", e)

class I2cPI7C9X(object):
    """
    This class encapsulates the control of the PI7C9X760 I2C / UART bridge IC, which interfaces
    with the ZE03 PH3 sensor
    """
    def __init__(self, i2c):
        self.i2c = i2c

        # PI7C9X760 REGISTERS
        ################################################################################################################
        # Accessing registers need to be done by issuing an I2C sub-address access command with the following format:
        #
        #     Bit   ║ Function
        #     ══════╬═══════════════════════════════
        #     7     ║ -- Reserved --
        #     [6:3] ║ Register address offset
        #     [2:1] ║ '00' (other values reserved)
        #     0     ║ -- Reserved --
        #
        # Therefore, to access a register with a given offset, we need to bit shift the offset 3 places to the left
        #
        # REGISTER TABLE:                               #
        ################################################################################################################
        # Register {"name": (address, value, order)}    # Description
        ################################################################################################################
        self.registers = {                              #
            "REG_RHR"       : [0x00 << 3, 0, 1],        # Receiver Holding Register
            "REG_THR"       : [0x00 << 3, 0, 2],        # Transmitter Holding Register
            "REG_DLL"       : [0x00 << 3, 0, 3],        # Divisor Latch LSB
            "REG_IER"       : [0x01 << 3, 0, 4],        # Interrupt Enable Register
            "REG_DLH"       : [0x01 << 3, 0, 5],        # Divisor Latch MSB
            "REG_IIR"       : [0x02 << 3, 0, 6],        # Interrupt Identification Register
            "REG_FCR"       : [0x02 << 3, 0, 7],        # FIFO Control Register
            "REG_EFR"       : [0x02 << 3, 0, 8],        # Enhanced Feature Register
            "REG_LCR"       : [0x03 << 3, 0, 9],        # Line Control Register
            "REG_MCR"       : [0x04 << 3, 0, 10],       # Modem Control Register
            "REG_XON1"      : [0x04 << 3, 0, 11],       # XON1 character Register
            "REG_LSR"       : [0x05 << 3, 0, 12],       # Line Status Register
            "REG_XON2"      : [0x05 << 3, 0, 13],       # XON2 character Register
            "REG_MSR"       : [0x06 << 3, 0, 14],       # Modem Status Register
            "REG_TCR"       : [0x06 << 3, 0, 15],       # Transmission Control Register
            "REG_XOFF1"     : [0x06 << 3, 0, 16],       # XOFF1 character Register
            "REG_SPR"       : [0x07 << 3, 0, 17],       # Scratch Pad Register
            "REG_TLR"       : [0x07 << 3, 0, 18],       # Trigger Level Register
            "REG_XOFF2"     : [0x07 << 3, 0, 19],       # XOFF2 character Register
            "REG_TXLVL"     : [0x08 << 3, 0, 20],       # Transmit FIFO Level Register
            "REG_RXLVL"     : [0x09 << 3, 0, 21],       # Receiver FIFO Level Register
            "REG_IODir"     : [0x0A << 3, 0, 22],       # GPIO Direction Register
            "REG_IOState"   : [0x0B << 3, 0, 23],       # GPIO State Register
            "REG_IOIntEna"  : [0x0C << 3, 0, 24],       # GPIO Interrupt Enable Register
            "REG_IOControl" : [0x0E << 3, 0, 25],       # GPIO Control Register
            "REG_EFCR"      : [0x0F << 3, 0, 26],       # Extra Features Control Register
            "REG_SFREN"     : [0x0D << 3, 0, 27],       # Special Features Enable Control Register
            "REG_ASR"       : [0x02 << 3, 0, 28],       # Advance Status Register
            "REG_CPR"       : [0x04 << 3, 0, 29],       # Clock Prescale Register
            "REG_RFD"       : [0x05 << 3, 0, 30],       # Received FIFO Data counter Register
            "REG_RLS"       : [0x05 << 3, 0, 31],       # Received Line Error Status Counter Register
            "REG_TFD"       : [0x06 << 3, 0, 32],       # Transmitter FIFO Data counter Register
            "REG_SFR"       : [0x07 << 3, 0, 33],       # Special Function Register
            "REG_TIDLE"     : [0x08 << 3, 0, 34],       # Transmit Idle Time Count Register
            "REG_TRCTL"     : [0x09 << 3, 0, 35],       # TX/RX Control Register
            "REG_ISCR"      : [0x0F << 3, 0, 36]        # Interrupt Status and Clear Register
        }  # type: dict

    def hardware_init(self):
        """
        Initialise hardware for PI7C9X760, including register settings etc
        :return: None
        """

        # Set LCR[7] = 1
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_LCR"][0]]))
        lcr_reg = int.from_bytes(self.i2c.readfrom(PI7C9X_ADDR, 1), 'big')
        lcr_reg |= (1 << 7)
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_LCR"][0], lcr_reg]))

        # Write baud rate (9600) into DLL and DLH - corresponds to divisor of 12
        # DLL = 12, DLH = 0
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_DLL"][0], 12]))
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_DLH"][0], 0]))

        # Set LCR[7] = 0
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_LCR"][0]]))
        lcr_reg = int.from_bytes(self.i2c.readfrom(PI7C9X_ADDR, 1), 'big')

        # Clear MSB
        lcr_reg &= 0b01111111
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_LCR"][0], lcr_reg]))

        # Set RX FIFO
        # FCR[0] =  1 (enable TX/RX FIFO)
        # FCR[7:6] =  01 (16 character RX FIFO trigger level)
        fcr_value = 0b01000001
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_FCR"][0], fcr_value]))

        # SFR Accessible when LCR = 0xBF and SFREN = 0x5A
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_LCR"][0], 0xBF]))
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_SFREN"][0], 0x5A]))

        # Now we can set SFR to 0x00
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_SFR"][0], 0x00]))

        # And then finally set LCR = 0b00000011 (8 data bits, 1 stop bit, no parity bits)
        self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_LCR"][0], 0x03]))

    def _read_registers(self):
        """
        Reads all registers and stores them in class member list
        :return: None
        """
        for this_reg in self.registers:
            reg_addr = self.registers[this_reg][0]
            try:
                # Get reg value and put it on the end of string
                self.i2c.writeto(PI7C9X_ADDR, bytearray([reg_addr]))
                self.registers[this_reg][1] = int.from_bytes(self.i2c.readfrom(PI7C9X_ADDR, 1), "big")
            except OSError as ose:
                self.registers[this_reg][1] = None
                print("[ERR] OS Error when reading register: ", ose)
            except Exception as e:
                # Other exception
                self.registers[this_reg][1] = None
                print("[ERR] Failed to read register: ", e)

    def register_dump(self, rw):
        """
        Prints contents of all registers
        :param rw: 0 for read register unconditionally, 1 displays only registers that are read-accessible, 2 shows
                   only registers that are write-accessible.
        :return: None
        """
        self._read_registers()
        # Go through all registers, sort by their order (given in register dict value, 3rd item)
        for this_reg in sorted(self.registers.items(), key=lambda item: item[1][2]):
            reg_name = this_reg[0]
            reg_addr = this_reg[1][0]
            reg_val = this_reg[1][1]

            # String in format [0x00] REG_NAME   :
            regstring = "[0x" + ("%02x" % (reg_addr >> 3)) + "] " + str(reg_name)

            # Pad with spaces (so all colons are in a vertical line)
            regstring += ((20 - len(regstring)) * " ") + " : "

            display_enable = False
            if ((rw == 0) or (rw == 1 and self._is_register_accessible(reg_name, 0)) or
                    (rw == 2 and self._is_register_accessible(reg_name, 1))):
                display_enable = True

            if reg_val is not None and display_enable:
                print(regstring + "0x" + ("%02x" % reg_val))
            else:
                print(regstring + "---")

    def read_raw(self):
        """
        Reads the raw PH3 bytes from the sensor
        :return: bytearray with PH3 concentration word [high byte : low byte]. Returns None if error encountered.
        """
        num_bytes = 9
        raw_bytes = []
        try:
            if not self._is_register_accessible("REG_RHR", 0):
                # RHR register currently not read-accessible
                print("[ERR] PI7C9X attempted to read from inaccessible register")
                return None
            for this_byte in range(num_bytes):
                self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers["REG_RHR"][0]]))
                reading = self.i2c.readfrom(PI7C9X_ADDR, 1)
                raw_bytes.append(int.from_bytes(reading, "big"))

            # Now we have the raw data, but we need to circular shift elements until the start of the array is 0xFF86
            for shift_iteration in range(num_bytes):

                # For the required sequence we require:
                # [0]   = 0xFF (preamble)
                # [1]   = 0x86 (command)
                # [4]   = 0x45 (PH3 mode)
                # [6:7] = 0x0000
                if (raw_bytes[0] == 0xFF) and (raw_bytes[1] == 0x86) and (raw_bytes[4] == 0x45) and \
                        (raw_bytes[6:8] == [0, 0]):

                    # Found the sequence
                    return bytearray(raw_bytes[2:4])

                # Otherwise, it's not yet a match, we'll shift all elements to the left, with the leftmost element
                # added to the end of the bytearray
                raw_bytes.append(raw_bytes.pop(0))

            # If we reach here, it means we couldn't find the required pattern.
            # There's something wrong with the sequence read, or the read is for the wrong gas, or wrong reading format
            print("[ERR] PI7C9X: Invalid sequence read")
            return None

        except Exception as e:
            print("[ERR] PI7C9X760 failed to read raw data: ", e)
            return None

    def read_ph3_concentration(self):
        """
        Read concentration of PH3, in ppm
        :return: Concentration of PH3, in ppm. Returns None if error encountered
        """
        ph3_scaler = 0.1
        reading_raw = self.read_raw()
        if reading_raw is None:
            return None
        return int.from_bytes(reading_raw, "big") * ph3_scaler

    def read_bytes_raw(self, register, num):
        """
        Reads num bytes from register
        :param register: Register to read from (by name, e.g. "REG_RHR")
        :param num: Number of bytes to read
        :return: List of bytes read, or None if error encountered
        """
        out_list = []
        try:
            if register not in self.registers.keys():
                # No such register
                return None
            if not self._is_register_accessible(register, 0):
                # Register not read accessible
                return None
            for this_byte in range(0, num):
                self.i2c.writeto(PI7C9X_ADDR, bytearray([self.registers[register][0]]))
                out_list.append(self.i2c.readfrom(PI7C9X_ADDR, 1))
            return out_list
        except Exception as e:
            print("[ERR] PI7C9X760 failed to read bytes: ", e)
            return ERR

    def _is_register_accessible(self, register, write):
        """
        Check whether the given register is accessible given current register values
        :param register: Register to check
        :param write: 0 for read, 1 for write (some registers are read-only or write-only)
        :return: True if accessible, False if not
        """
        # Registers always accessible (for read and write)
        regs_always = ("REG_LCR", "REG_IODir", "REG_IOState", "REG_IOIntEna", "REG_IOControl")

        # Read-only registers
        ro_regs = ("REG_RHR", "REG_IIR", "REG_LSR", "REG_MSR", "REG_TXLVL", "REG_RXLVL", "REG_ASR", "REG_RFD",
                   "REG_RLS", "REG_TFD")

        # Write-only registers
        wo_regs = ("REG_THR", "REG_DLL", "REG_FCR")

        if register in regs_always:
            return True

        # If reading from a write-only register
        if write == 0:
            if register in wo_regs:
                return False
            else:
                # Otherwise, all other registers (that are not write-only) are accessible for reading
                return True

        # If writing to a read-only register
        if write == 1 and register in ro_regs:
            return False

        # Check LCR[7]
        if self.registers["REG_LCR"][1] & (1 << 7):
            # LCR[7] = 1
            # Eliminate MSR, LSR, MCR, FCR, IIR, IER, RHR, THR, SPR
            if register in ("REG_MSR", "REG_LSR", "REG_MCR", "REG_FCR", "REG_IIR", "REG_IER", "REG_RHR", "REG_THR",
                            "REG_SPR"):
                return False
            if self.registers["REG_LCR"][1] == 0xBF:
                # Eliminate DLL, DLH
                if register in ("REG_DLL", "REG_DLH"):
                    return False
                if self.registers["REG_SFR"][1] & (1 << 2):
                    # SFR[2] = 1
                    # Eliminate EFR, XON1, XON2, XOFF1
                    if register in ("REG_EFR", "REG_XON1", "REG_XON2", "REG_XOFF1"):
                        return False
                    if self.registers["REG_SFR"][1] & (1 << 6):
                        # SFR[6] = 1
                        # Eliminate RFD
                        if register in ("REG_RFD",):
                            return False
                    else:
                        # SFR[6] = 0
                        # Eliminate RLS
                        if register in ("REG_RLS",):
                            return False
                else:
                    # SFR[2] = 0
                    # Eliminate ISCR, TRCTL, TIDLE, TFD, RLS, RFD, CPR, ASR
                    if register in ("REG_ISCR", "REG_TRCTL", "REG_TIDLE", "REG_TFD", "REG_RLS", "REG_RFD", "REG_CPR",
                                    "REG_ASR"):
                        return False
                if self.registers["REG_SFREN"][1] == 0x5A:
                    if register in ("REG_XOFF2",):
                        return False
                else:
                    if register in ("REG_SFR",):
                        return False
            else:
                # Eliminate RLS, TFD, SFR, TIDLE, TRCTL, ISCR, XOFF1, XOFF2, XON1, XON2, EFR, SFREN, ASR, CPR, RFD
                if register in ("REG_RLS", "REG_TFD", "REG_SFR", "REG_TIDLE", "REG_TRCTL", "REG_ISCR", "REG_XOFF1",
                                "REG_XOFF2", "REG_XON1", "REG_XON2", "REG_EFR", "REG_SFREN", "REG_ASR", "REG_CPR",
                                "REG_RFD"):
                    return False
        else:
            # LCR[7] = 0
            # Eliminate XOFF1, DLH, DLL
            if register in ("REG_XOFF1", "REG_DLH", "REG_DLL"):
                return False
            # Check MCR
            if self.registers["REG_MCR"][1] & (1 << 2):
                # MCR[2] = 1
                # Eliminate SPR, MSR
                if register in ("REG_SPR", "REG_MSR"):
                    return False
            else:
                # MCR[2] = 0
                if self.registers["REG_SFR"][1] & (1 << 2):
                    # SFR[2] = 1
                    # Eliminate MSR
                    if register in ("REG_MSR",):
                        return False

        if not ((self.registers["REG_EFR"][1] & (1 << 4)) and (self.registers["REG_MCR"][1] & (1 << 2))):
            # If EFR[4] != 1 or MCR[2] != 1
            # Eliminate TCR, TLR
            if register in ("REG_TCR", "REG_TLR"):
                return False

        if not (self.registers["REG_SFR"][1] & (1 << 2)):
            # If SFR[2] != 0
            # Eliminate TCR, TXLVL, RXLVL, EFCR
            if register in ("REG_TCR", "REG_TXLVL", "REG_RXLVL", "REG_EFCR"):
                return False

        # Otherwise, we've made it through all the checks, so it must be accessible
        return True


# ---------------------------------------------------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------------------------------------------------
# I2cPH3Sensor: PH3 Sensor
PH3_ADDR = 0x14


# ---------------------------------------------------------------------------------------------------------------------
# Class
# ---------------------------------------------------------------------------------------------------------------------
class I2cPH3Sensor(object):
    """
    Class that uses controls the PH3 humidity and temperature sensor using I2C.
    """
    def __init__(self, i2c):
        self.i2c = i2c

    def read_sensor_values(self):
        """
        Reads the PH3 sensor
        :return: 1 if successful, -1 otherwise
        """
        try:
            ph3Data = self.i2c.readfrom_mem(PH3_ADDR, 0, 2)
            print("PH3 DATA:", ph3Data)
            return OK
        except Exception as e:
            print("[ERR] RTC reading current alarm failed: ", e)
            return ERR

    def read_all_values(self):
        """
        Reads all values from the Registers
        :return: 1 if successful, -1 otherwise
        """
        try:
            ph3Data = self.i2c.readfrom_mem(PH3_ADDR, 0, 8)
            print("PH3 DATA:", ph3Data)
            return OK
        except Exception as e:
            print("[ERR] RTC reading current alarm failed: ", e)
            return ERR
