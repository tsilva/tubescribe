"""Receive a single, already listening loopback socket from the macOS login agent."""

import ctypes
import os
import socket


def listener(port):
    libc = ctypes.CDLL(None)
    fds = ctypes.POINTER(ctypes.c_int)()
    count = ctypes.c_size_t()
    error = libc.launch_activate_socket(b"Dashboard", ctypes.byref(fds), ctypes.byref(count))
    if error:
        raise OSError(error, os.strerror(error))
    try:
        if count.value != 1:
            raise RuntimeError("Expected one launchd socket")
        sock = socket.socket(fileno=fds[0])
    finally:
        libc.free(fds)
    if sock.getsockname() != ("127.0.0.1", port) or sock.type != socket.SOCK_STREAM:
        sock.close()
        raise RuntimeError("Unexpected dashboard listener")
    return sock
