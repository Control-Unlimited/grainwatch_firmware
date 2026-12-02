#!/usr/bin/env python3
# -*- coding: utf-8 -*
# ---------------------------------------------------------------------------------------------------------------------
# Project : JD60801F - Spear Monitor v1
# Created By  : William Chen
# Created Date: 24/02/2026
# version = 1.0
# ---------------------------------------------------------------------------------------------------------------------
"""
    Class that LED and BUZZER for indicating status of spear.
"""
# ---------------------------------------------------------------------------------------------------------------------
# Imports
# ---------------------------------------------------------------------------------------------------------------------
import time
from machine import Pin
# ---------------------------------------------------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------------------------------------------------
OK = 1
ERR = -1
ON = 1
OFF = 0

# ---------------------------------------------------------------------------------------------------------------------
# Class
# ---------------------------------------------------------------------------------------------------------------------
class Indicators(object):
    """
    Class that controls the LED and BUZZER for indicating status of spear.
    """
    def __init__(self, red, green, blue, buzzer):
        """
        Constructor.
        :param red: Red pin
        :param green: Green pin
        :param blue: Blue pin
        :param buzzer: Buzzer pin
        """
        self.red = red
        self.green = green
        self.blue = blue
        self.buzzer = buzzer

        self.red.value(OFF)
        self.green.value(OFF)
        self.blue.value(OFF)
        self.buzzer.value(OFF)

    def set_led(self, colour):
        """
        Sets LED to given colour based on error code.
        Same colours and meanings as the Wi-Fi firmware (StatusDisplay.hpp):
        White: Starting up
        Red: Connection Failure to cellular tower (flashes red/white while registering)
        Yellow: MQTT Transmission failure
        Blue: I2C Bus failure
        Green: Cellular connection active
        :param colour: String of colour i.e., 'red', 'yellow', 'blue' etc
        :return: OK if successful, ERR otherwise
        """
        try:
            if colour == 'red':
                self.red.value(ON)
                self.blue.value(OFF)
                self.green.value(OFF)
            elif colour == 'yellow':
                self.red.value(ON)
                self.green.value(ON)
                self.blue.value(OFF)
            elif colour == 'blue':
                self.red.value(OFF)
                self.green.value(OFF)
                self.blue.value(ON)
            elif colour == 'green':
                self.red.value(OFF)
                self.green.value(ON)
                self.blue.value(OFF)
            elif colour == 'white':
                self.red.value(ON)
                self.green.value(ON)
                self.blue.value(ON)
            else:
                self.red.value(OFF)
                self.green.value(OFF)
                self.blue.value(OFF)
            return OK
        except Exception as e:
            print("[ERR] Failed to set LED: ", e)
            return ERR

    def beep(self):
        """
        Single 100 ms beep, the same length as the Wi-Fi firmware's buzz_buzzer().
        :return: OK if successful, ERR otherwise
        """
        try:
            self.buzzer.value(ON)
            time.sleep_ms(100)
            self.buzzer.value(OFF)
            return OK
        except Exception as e:
            print("[ERR] Failed to use buzzer: ", e)
            return ERR

    def buzzer_on(self, seconds):
        """
        Blocking method for setting buzzer on for specified number of seconds.
        :param seconds: Seconds buzzer will be on
        :return: OK if successful, ERR otherwise
        """
        try:
            self.buzzer.value(ON)
            time.sleep(seconds)
            self.buzzer.value(OFF)
            return OK
        except Exception as e:
            print("[ERR] Failed to use buzzer: ", e)
            return ERR

    def low_power_mode(self):
        """
        Sets all pins to lower power mode.
        :return: OK if successful, ERR otherwise
        """
        try:
            self.red.value(OFF)
            self.green.value(OFF)
            self.blue.value(OFF)
            self.buzzer.value(OFF)
            self.red.mode(Pin.IN)
            self.green.mode(Pin.IN)
            self.blue.mode(Pin.IN)
            self.buzzer.mode(Pin.IN)
            return OK
        except Exception as e:
            print("[ERR] Failed to go to low power mode: ", e)
            return ERR

    def normal_mode(self):
        """
        Sets all pins to normal mode.
        :return: OK if successful, ERR otherwise
        """
        try:
            self.red.mode(Pin.OUT)
            self.green.mode(Pin.OUT)
            self.blue.mode(Pin.OUT)
            self.buzzer.mode(Pin.OUT)
            return OK
        except Exception as e:
            print("[ERR] Failed to go to normal mode: ", e)
            return ERR
