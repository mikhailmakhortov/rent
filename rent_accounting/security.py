import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path


class DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _blob(data):
    buffer = ctypes.create_string_buffer(data)
    return DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))), buffer


def _protect(data):
    input_blob, _input_buffer = _blob(data)
    output_blob = DataBlob()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(input_blob), "Rent accounting", None, None, None, 0, ctypes.byref(output_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.pbData)


def _unprotect(data):
    input_blob, _input_buffer = _blob(data)
    output_blob = DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(input_blob), None, None, None, None, 0, ctypes.byref(output_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.pbData)


def save_credentials(path, username, password):
    if not username.strip() or not password:
        raise ValueError("Укажите логин и пароль")
    payload = json.dumps({"username": username.strip(), "password": password}).encode("utf-8")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_protect(payload))


def load_credentials(path):
    username = os.environ.get("RC_LOGIN")
    password = os.environ.get("RC_PASSWORD")
    if username and password:
        return username, password
    path = Path(path)
    if not path.exists():
        raise ValueError("Доступ к RealtyCalendar не настроен")
    payload = json.loads(_unprotect(path.read_bytes()).decode("utf-8"))
    return payload["username"], payload["password"]
