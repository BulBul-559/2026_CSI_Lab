"""Compatibility imports for the original lab station."""

from csi_lab.hardware.transport import (
    ETH,
    LOCAL,
    KEY,
    Ethernet,
    Burst,
    wire_row,
    unpack_frame,
)

__all__ = ["ETH", "LOCAL", "KEY", "Ethernet", "Burst", "wire_row", "unpack_frame"]
