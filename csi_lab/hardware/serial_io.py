"""Open an explicitly selected serial port. Do not toggle board reset lines."""

import serial


def open_port(name, speed):
    port = serial.Serial(baudrate=speed, timeout=0.045, write_timeout=1)
    port.dtr = port.rts = False
    port.port = name
    port.open()
    port.reset_input_buffer()
    return port
