#!/usr/bin/env python3
"""
Who's at fault here: K6GTE, Mike Bridak
Where can you yell at me: michael.bridak@gmail.com
where can I get updates?: https://github.com/mbridak/PyWinKeyerSerial

This program talks to the WinKeyerUSB and WinKeyerSerial devices by K1EL.
It sends what you type to the keyer, and sends presaved messages when you press the
appropriate button.

The first time you run this program it creates a file '.pywinkeyer.json'
in the root of your home directory. This file is used to store the default serial
device and the presaved messages.

When you update the presaved message fields they are resaved automatically.

The speed is initially set by polling the speed pot.

The speed pot should work to change the code speed on the fly.

This is where I realized that not all K1EL keyers have a speedpot on them....

You really should have gotten the one with the speedpot.....
"""

# >>> a=12
# >>> bin(a)
# '0b1100'
# >>> f"{a:b}"
# '1100'
# >>> f"{a:08b}"
# '00001100'
# >>> c = '00001100'
# >>> c
# '00001100'
# >>> int(c,2)
# 12

# disable_paddle_watchdog
# paddle_echo_back
# key_mode 00=B 01=A 10=U 11=bug
# paddle_swap
# serial_echoback
# autospace
# ct_spacing

# pylint: disable=no-name-in-module, c-extension-no-member, global-statement, bare-except

import json
import logging
import os
import sys
import time
from pathlib import Path
from xmlrpc.server import SimpleXMLRPCRequestHandler, SimpleXMLRPCServer

import serial
from PyQt6 import QtWidgets, uic
from PyQt6.QtCore import QDir, QThread, QTimer

# from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import QWidget
from serial.tools.list_ports import comports

try:
    from settings import Settings
except ModuleNotFoundError:
    from winkeyerserial.settings import Settings

logging.basicConfig(level=logging.WARNING)

MESSAGE = ""

HEARTBEAT_INTERVAL_S = 60


class RequestHandler(SimpleXMLRPCRequestHandler):
    """Doc String"""

    rpc_paths = ("/RPC2",)


class RPCThread(QThread):
    """Doc String"""

    def __init__(self, parent=None):
        QThread.__init__(self, parent)
        self.server = None
        self._stop_requested = False

    def stop(self):
        """Signal the server loop to exit and return; safe to call before the server starts."""
        self._stop_requested = True
        if self.server is not None:
            # serve_forever() polls every 0.5 s, so this returns within that window.
            self.server.shutdown()

    def run(self):
        """Doc String"""
        # sleep a little bit to make sure QApplication is running.
        self.sleep(1)
        if self._stop_requested:
            return
        print("--- starting server…")
        with SimpleXMLRPCServer(("0.0.0.0", 8000), allow_none=True) as self.server:
            self.server.register_function(k1elsendstring)
            self.server.register_function(setspeed)
            self.server.register_function(sendblended)
            self.server.register_function(tuneon)
            self.server.register_function(tuneoff)
            self.server.register_function(clearbuffer)
            self.server.register_introspection_functions()
            self.server.serve_forever()


class RPCWidget(QWidget):
    """Doc String"""

    def __init__(self, parent=None):
        QWidget.__init__(self, parent)
        self.thread = RPCThread(self)
        self.thread.start()


def k1elsendstring(sss):
    """Doc String"""
    global MESSAGE
    MESSAGE += f"{sss}"


def load_fonts_from_dir(directory):
    """Load font families"""
    families_set = set()
    for thing in QDir(directory).entryInfoList(["*.ttf", "*.woff", "*.woff2"]):
        _id = QFontDatabase.addApplicationFont(thing.absoluteFilePath())
        families_set |= set(QFontDatabase.applicationFontFamilies(_id))
    return families_set


class WinKeyer(QtWidgets.QMainWindow):
    """
    The main class
    """

    version = 0
    device = ""
    oldtext = ""
    port = None
    initialpot = False
    settings_dict = {"device": "", "1": "", "2": "", "3": "", "4": "", "5": "", "6": ""}

    def __init__(self, *args, **kwargs):
        """
        connects the widgets to their callbacks.
        queries for existing serial ports.
        loads in saved defaults.
        """
        self.working_path = Path(os.path.dirname(os.path.abspath(__file__)))

        data_path = self.working_path / "main.ui"
        super().__init__(*args, **kwargs)
        uic.loadUi(data_path, self)
        self.device_is_busy = False
        self.sendmsg1_button.clicked.connect(self.sendmsg1)
        self.sendmsg2_button.clicked.connect(self.sendmsg2)
        self.sendmsg3_button.clicked.connect(self.sendmsg3)
        self.sendmsg4_button.clicked.connect(self.sendmsg4)
        self.sendmsg5_button.clicked.connect(self.sendmsg5)
        self.sendmsg6_button.clicked.connect(self.sendmsg6)
        self.settings_gear.clicked.connect(self.edit_configuration_settings)
        self.tune_button.toggled.connect(self.toggle_tune)
        self.inputbox.textChanged.connect(self.handle_text_change)
        self.spinBox_speed.valueChanged.connect(self.spinboxspeed)
        self.spinBox_speed.setValue(20)
        self._shutting_down = False
        self._write_timeout_logged = False
        self.last_tx_time = 0.0
        self.timer2 = QTimer()
        self.timer2.timeout.connect(self.getwaiting)
        for serialport in comports(include_links=True):
            self.comboBox_device.addItem(serialport.device)
            index = self.comboBox_device.findText(serialport.device)
            self.comboBox_device.setItemData(index, serialport.description)
            self.device = serialport.device
            self.settings_dict["device"] = self.device
        self.comboBox_device.setEditable(True)
        self.loadsaved()
        self.comboBox_device.currentIndexChanged.connect(self.change_serial)
        self.comboBox_device.lineEdit().editingFinished.connect(self.change_serial)

    def change_serial(self):
        """
        The serial device was changed via the onscreen widget.
        """
        self.settings_dict["device"] = self.comboBox_device.currentText()
        self.savestuff()
        self.device = self.settings_dict.get("device")
        self.host_init()
        if self.port:
            self.setmode()
            self.apply_keyer_extras()

    def loadsaved(self):
        """
        load saved default device and messages if they exist.
        otherwise write some sane defaults as a json text file in the users home directory.
        """
        home = os.path.expanduser("~")
        if os.path.exists(home + "/.pywinkeyer.json"):
            with open(
                home + "/.pywinkeyer.json", "rt", encoding="utf-8"
            ) as file_handle:
                self.settings_dict = json.loads(file_handle.read())
        else:
            with open(
                home + "/.pywinkeyer.json", "wt", encoding="utf-8"
            ) as file_handle:
                file_handle.write(json.dumps(self.settings_dict))
        self.device = self.settings_dict["device"]
        self.msg1.setText(self.settings_dict.get("1"))
        self.msg2.setText(self.settings_dict.get("2"))
        self.msg3.setText(self.settings_dict.get("3"))
        self.msg4.setText(self.settings_dict.get("4"))
        self.msg5.setText(self.settings_dict.get("5"))
        self.msg6.setText(self.settings_dict.get("6"))
        # connect the change events to resave messages
        self.msg1.textChanged.connect(self.savestuff)
        self.msg2.textChanged.connect(self.savestuff)
        self.msg3.textChanged.connect(self.savestuff)
        self.msg4.textChanged.connect(self.savestuff)
        self.msg5.textChanged.connect(self.savestuff)
        self.msg6.textChanged.connect(self.savestuff)

    def savestuff(self):
        """
        save state as a json file in the home directory
        """
        home = os.path.expanduser("~")
        self.settings_dict["1"] = self.msg1.text()
        self.settings_dict["2"] = self.msg2.text()
        self.settings_dict["3"] = self.msg3.text()
        self.settings_dict["4"] = self.msg4.text()
        self.settings_dict["5"] = self.msg5.text()
        self.settings_dict["6"] = self.msg6.text()
        with open(home + "/.pywinkeyer.json", "wt", encoding="utf-8") as file_handle:
            file_handle.write(json.dumps(self.settings_dict))
        self.setmode()
        self.apply_keyer_extras()

    def host_init(self):
        """
        Opens the serial port and sets its parameters
        """
        self.outputbox.clear()
        self.comboBox_device.blockSignals(True)
        index = self.comboBox_device.findText(self.device)
        if index >= 0:
            self.comboBox_device.setCurrentIndex(index)
        else:
            self.comboBox_device.setCurrentText(self.device)
        self.comboBox_device.blockSignals(False)
        try:
            if self.port:
                self.port.close()
            self.port = serial.Serial()
            self.port.port = self.device
            self.port.baudrate = 1200
            self.port.bytesize = serial.EIGHTBITS
            self.port.parity = serial.PARITY_NONE
            self.port.stopbits = serial.STOPBITS_TWO
            self.port.dsrdtr = True
            self.port.rtscts = False
            self.port.timeout = 0
            self.port.write_timeout = (
                1  # prevent writes from blocking forever if the device stops responding
            )
            self.port.open()
            if not self.port.is_open:
                self.outputbox.insertPlainText(
                    f"Unable to open serial port: {self.device}"
                )
                return
        except serial.serialutil.SerialException:
            self.outputbox.insertPlainText(f"Unable to open serial port: {self.device}")
            self.port = False
            return
        self.host_open()

    def host_open(self):
        """
        Sends the open command to winkeyer so it will start listening to us.
        """
        self.host_close()
        time.sleep(1)  # wait for the keyer to reset.
        command = b"\x00\x02"
        self._port_write(command)
        time.sleep(0.5)
        self.version = self.port.read(255)
        if self.version == b"":  # No version... Maybe the wrong serial port was chosen.
            self.outputbox.clear()
            self.outputbox.insertPlainText(
                f"{self.device} is open but WinKeyer is not responding"
            )
        self.timer2.start(100)

        # Send POTSET to configure speed pot range: min=5 WPM, range=50 WPM (5-55 WPM).
        # Without this, the keyer uses its own default MIN_WPM which may differ from
        # what this host assumes when decoding pot speed bytes (raw - 123 = raw - 0x80 + 5).
        command = b"\x05\x05\x32\x00"
        self._port_write(command)

        command = b"\x07"  # have the winkeyer return the pot speed setting
        self._port_write(command)

    def host_close(self):
        """
        Sends the close command to winkeyer
        """
        if hasattr(self.port, "write"):
            command = b"\x00\x03"
            self._port_write(command)

    def _port_write(self, data):
        try:
            self.port.write(data)
        except serial.SerialTimeoutException:
            # A timed-out write is expected when the device is gone (e.g. during shutdown).
            # Log only once per failure episode to avoid flooding the log.
            if not self._write_timeout_logged:
                logging.warning(
                    "_port_write: write timeout, device may be disconnected"
                )
                self._write_timeout_logged = True
            return
        if self._write_timeout_logged:
            logging.info("_port_write: device is responding again")
            self._write_timeout_logged = False
        self.last_tx_time = time.time()

    def setspeed(self, speed):
        """
        Sets winkeyer speed. I believe valid speeds are from 5 to brainmelt
        """
        if hasattr(self.port, "write"):
            command = chr(2) + chr(int(speed))
            self._port_write(command.encode())
            self.spinBox_speed.setValue(int(speed))

    def potspeed(self, speed):
        """
        The pot speed value is the 6 LSB of the returned byte.
        It has the 2 MSB of the byte set to 10
        """
        self.setspeed(speed - 123)

    def spinboxspeed(self):
        """
        User changed the speed value in the spinbox.
        """
        self.setspeed(self.spinBox_speed.value())

    def setmode(self):
        """
        Basically tells the device 'Hey, well be expecting you to
        transform letters into boop-ity boop stuff.'
        """
        bin_register = self.settings_dict.get("mode_register", "11001110")
        int_register = int(bin_register, 2)

        if hasattr(self.port, "write"):
            command = b"\x0e" + int_register.to_bytes()
            self._port_write(command)

    def apply_keyer_extras(self):
        """Send PinConfig (PTT enable), weighting, PTT lead/tail, Farnsworth, and sidetone."""
        if not (hasattr(self.port, "write") and self.port and self.port.is_open):
            return

        # Enable KeyOut 1 (bit 2) and PTT output (bit 0) -> 0x05
        self._port_write(b"\x09\x05")

        weight = int(self.settings_dict.get("weight", 50))
        if 10 <= weight <= 90:
            self._port_write(b"\x03" + bytes([weight]))

        # Convert ms (0-2500) to K1EL 10 ms units (0-250)
        ptt_lead = min(250, max(0, int(self.settings_dict.get("ptt_lead", 0)) // 10))
        ptt_tail = min(250, max(0, int(self.settings_dict.get("ptt_tail", 0)) // 10))
        self._port_write(b"\x04" + bytes([ptt_lead, ptt_tail]))

        farnsworth = int(self.settings_dict.get("farnsworth_wpm", 0))
        if farnsworth == 0 or 10 <= farnsworth <= 99:
            self._port_write(b"\x0d" + bytes([farnsworth]))

        sidetone = int(self.settings_dict.get("sidetone_freq", 6))
        if 0 <= sidetone <= 15:
            self._port_write(b"\x01" + bytes([sidetone]))

    def sendblended(self, msg):
        """
        a way to glue together two characters to send a prosign.
        """
        if hasattr(self.port, "write"):
            command = b"\x1b" + msg.upper().encode()
            self._port_write(command)

    def send(self, msg):
        """
        Basic string in, Morse out of the device.
        """
        if hasattr(self.port, "write"):
            command = msg.upper().encode()
            self._port_write(command)

    def send_backspace(self):
        """
        Erases a character from the end of the winkeyer buffer if it has not been sent already.
        """
        if hasattr(self.port, "write"):
            command = b"\x08"
            self._port_write(command)

    def toggle_tune(self, checked: bool):
        """Toggle WinKeyer tune state when tune_button is checked/unchecked."""
        if checked:
            self.tuneon()
        else:
            self.tuneoff()

    def tuneon(self):
        """
        Keydown and hold it.
        """
        if hasattr(self.port, "write"):
            command = b"\x0b\x01"
            self._port_write(command)

    def tuneoff(self):
        """
        Stop the keydown
        """
        if hasattr(self.port, "write"):
            command = b"\x0b\x00"
            self._port_write(command)

    def clearbuffer(self):
        """
        Stop the keydown
        """
        if hasattr(self, "tune_button") and self.tune_button.isChecked():
            self.tune_button.blockSignals(True)
            self.tune_button.setChecked(False)
            self.tune_button.blockSignals(False)
        if hasattr(self.port, "write"):
            command = b"\x0a"
            self._port_write(command)

    def sendmsg1(self):
        """
        This and the following just pull text from the fields next to the button and sends it.
        """
        if hasattr(self.port, "write"):
            local_message = self.msg1.text()
            self._port_write(local_message.upper().encode())

    def sendmsg2(self):
        """
        This and the following just pull text from the fields next to the button and sends it.
        """
        if hasattr(self.port, "write"):
            local_message = self.msg2.text()
            self._port_write(local_message.upper().encode())

    def sendmsg3(self):
        """
        This and the following just pull text from the fields next to the button and sends it.
        """
        if hasattr(self.port, "write"):
            local_message = self.msg3.text()
            self._port_write(local_message.upper().encode())

    def sendmsg4(self):
        """
        This and the following just pull text from the fields next to the button and sends it.
        """
        if hasattr(self.port, "write"):
            local_message = self.msg4.text()
            self._port_write(local_message.upper().encode())

    def sendmsg5(self):
        """
        This and the following just pull text from the fields next to the button and sends it.
        """
        if hasattr(self.port, "write"):
            local_message = self.msg5.text()
            self._port_write(local_message.upper().encode())

    def sendmsg6(self):
        """
        This and the following just pull text from the fields next to the button and sends it.
        """
        if hasattr(self.port, "write"):
            local_message = self.msg6.text()
            self._port_write(local_message.upper().encode())

    def handle_text_change(self):
        """
        This is a poorly handled function where it sends text you type in the big box to the keyer.
        But hey, you get what you pay for. If you can do better then have at it.
        Oh and send a pull request when your done.
        """
        newtext = self.inputbox.toPlainText()
        if len(newtext) < len(self.oldtext):
            self.send_backspace()
            self.oldtext = newtext
            return
        self.send(newtext[len(self.oldtext) :])
        self.oldtext = newtext

    def getwaiting(self):
        """
        Checks to see the keyer has data to send to us.
        Could be a status change.
        Could be the user has twisted that turney bit thingy with the knob on it.
        It could also be an echo of the last character it has sent or is sending.
        """
        if self._shutting_down:
            return
        try:
            if time.time() - self.last_tx_time >= HEARTBEAT_INTERVAL_S:
                if hasattr(self.port, "write") and self.port.is_open:
                    self._port_write(b"\x15")
            if self.port.in_waiting:
                byte = self.port.read(1)
                if (byte[0] & b"\xc0"[0]) == b"\xc0"[0]:  # Status Change
                    self.device_is_busy = bool(byte & 0x04)
                elif (byte[0] & b"\xc0"[0]) == b"\x80"[0]:  # speed pot change
                    self.potspeed(byte[0])
                else:  # process echoback character
                    if 0x20 <= byte[0] <= 0x7E:
                        # print(byte.decode(), end="", flush=True)
                        self.outputbox.insertPlainText(f"{byte.decode()}")
        except:
            if not self._shutting_down:
                self.host_init()  # Some one may have unplugged the keyer.

    def checkmessage(self):
        """
        This is so hackish, it's a bit embarassing.
        This should be handled with slots and signals.
        But.... It works.
        """
        global MESSAGE
        sss = MESSAGE
        MESSAGE = ""
        if sss and hasattr(self.port, "write"):
            self._port_write(sss.upper().encode())

    def edit_configuration_settings(self) -> None:
        """
        Configuration Settings was clicked

        Parameters
        ----------
        None

        Returns
        -------
        None
        """
        data_path = self.working_path / "settings.ui"
        self.configuration_dialog = Settings(data_path, self.settings_dict)
        self.configuration_dialog.show()
        self.configuration_dialog.accepted.connect(self.edit_configuration_return)

    def edit_configuration_return(self) -> None:
        """
        Returns here when configuration dialog closed with okay.

        Parameters
        ----------
        None

        Returns
        -------
        None
        """

        self.configuration_dialog.save_changes()
        self.savestuff()

    def _shutdown(self):
        """Stop serial I/O and close the port, then quit the application."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self.timer2.stop()
        try:
            self.host_close()
        except Exception:
            pass
        try:
            if self.port and hasattr(self.port, "close"):
                self.port.close()
        except Exception:
            pass
        try:
            # rpcwidget may not exist if shutdown fires before module-level setup completes.
            rpcwidget.thread.stop()
            rpcwidget.thread.wait(
                1000
            )  # wait at most 1 second for the RPC thread to exit
        except Exception:
            pass
        app.quit()

    def closeEvent(self, a0):
        """Send host close command to WinKeyer before exiting."""
        self._shutdown()
        if a0 is not None:
            a0.accept()


app = QtWidgets.QApplication(sys.argv)
app.setStyle("Adwaita-Dark")
PATH = os.path.dirname(os.path.abspath(__file__))
families = load_fonts_from_dir(PATH)
logging.info(families)
keyer = WinKeyer()
keyer.show()

import signal


def handle_sigint(_signum, _frame):
    keyer._shutdown()


# Register before host_init so Ctrl+C during startup is handled cleanly.
signal.signal(signal.SIGINT, handle_sigint)
signal.signal(signal.SIGTERM, handle_sigint)

keyer.host_init()
if keyer.port:
    keyer.setmode()
    keyer.apply_keyer_extras()
rpcwidget = RPCWidget()
timer = QTimer()
timer.timeout.connect(keyer.checkmessage)  # Do not do this.


def setspeed(speed) -> None:
    """doc"""
    keyer.setspeed(speed)


def tuneon() -> None:
    """doc"""
    keyer.tuneon()


def tuneoff() -> None:
    """doc"""
    keyer.tuneoff()


def clearbuffer() -> None:
    """doc"""
    keyer.clearbuffer()


def sendblended(msg) -> None:
    """doc"""
    keyer.sendblended(msg)


def is_busy() -> bool:
    """Return keyer busy state as a bool."""
    return keyer.device_is_busy


def main():
    """Main entry"""
    os.system(
        "xdg-icon-resource install --size 32 --context apps --mode user "
        f"{PATH}/k6gte-winkeyerserial-32.png k6gte-winkeyerserial"
    )
    os.system(
        "xdg-icon-resource install --size 64 --context apps --mode user "
        f"{PATH}/k6gte-winkeyerserial-64.png k6gte-winkeyerserial"
    )
    os.system(
        "xdg-icon-resource install --size 128 --context apps --mode user "
        f"{PATH}/k6gte-winkeyerserial-128.png k6gte-winkeyerserial"
    )
    os.system(f"xdg-desktop-menu install {PATH}/k6gte-winkeyerserial.desktop")
    timer.start(250)
    app.exec()


if __name__ == "__main__":
    main()
