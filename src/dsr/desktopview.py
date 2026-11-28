# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Windows desktop Shell view helpers."""
from __future__ import annotations

import ctypes
import threading
import uuid
from ctypes import wintypes

from . import winapi

S_OK = 0
S_FALSE = 1
RPC_E_CHANGED_MODE = -2147417850
CLSCTX_ALL = 0x17
SWC_DESKTOP = 8
SWFO_NEEDDISPATCH = 0x1
ISHELL_WINDOWS_FIND_WINDOW_SW = 15

CLSID_SHELL_WINDOWS = "{9BA05972-F6A8-11CF-A442-00A0C90A8F39}"
IID_ISHELL_WINDOWS = "{85CB6900-4D95-11CF-960C-0080C7F4EE85}"
IID_ISERVICE_PROVIDER = "{6D5140C1-7436-11CE-8034-00AA006009FA}"
SID_STOP_LEVEL_BROWSER = "{4C96BE40-915C-11CF-99D3-00AA004AE837}"
IID_ISHELL_BROWSER = "{000214E2-0000-0000-C000-000000000046}"
IID_ISHELL_VIEW = "{000214E3-0000-0000-C000-000000000046}"
IID_IFOLDER_VIEW2 = "{1AF3A467-214F-4298-908E-06B03E0B39F9}"
PKEY_DATE_MODIFIED = "{F29F85E0-4FF9-1068-AB91-08002B27B3D9}"
# IFolderView2 inherits IFolderView. SetSortColumns is preceded by 17
# IFolderView methods and 7 additional IFolderView2 methods.
IFOLDER_VIEW2_SET_SORT_COLUMNS = 27
last_error = ""


class _VARIANT_UNION(ctypes.Union):
    _fields_ = [
        ("llVal", ctypes.c_longlong),
        ("lVal", ctypes.c_long),
        ("pointer", ctypes.c_void_p),
    ]


class VARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("wReserved1", ctypes.c_ushort),
        ("wReserved2", ctypes.c_ushort),
        ("wReserved3", ctypes.c_ushort),
        ("value", _VARIANT_UNION),
    ]


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", winapi.GUID), ("pid", wintypes.DWORD)]


class SORTCOLUMN(ctypes.Structure):
    _fields_ = [("propkey", PROPERTYKEY), ("nDirection", ctypes.c_int)]


def _guid(text):
    raw = uuid.UUID(text).bytes_le
    return winapi.GUID.from_buffer_copy(raw)


def _vcall(pointer, index, restype, *argtypes):
    if not pointer:
        raise OSError("COM 指针为空")
    vtable = ctypes.cast(
        pointer, ctypes.POINTER(ctypes.c_void_p)).contents.value
    address = ctypes.cast(
        vtable, ctypes.POINTER(ctypes.c_void_p))[index]
    function = ctypes.WINFUNCTYPE(
        restype, ctypes.c_void_p, *argtypes)(address)
    return function


def _release(pointer):
    if pointer:
        try:
            _vcall(pointer, 2, ctypes.c_ulong)(pointer)
        except Exception:
            pass


def _query_interface(pointer, iid_text):
    output = ctypes.c_void_p()
    iid = _guid(iid_text)
    hr = _vcall(
        pointer, 0, ctypes.c_long, ctypes.POINTER(winapi.GUID),
        ctypes.POINTER(ctypes.c_void_p)
    )(pointer, ctypes.byref(iid), ctypes.byref(output))
    return output.value if hr >= 0 else None


def _set_modified_sort(folder_view, ascending=True):
    """Set the active folder view's modified-date sort column."""
    column = SORTCOLUMN()
    column.propkey.fmtid = _guid(PKEY_DATE_MODIFIED)
    column.propkey.pid = 14
    column.nDirection = 1 if ascending else -1
    hr = _vcall(
        folder_view, IFOLDER_VIEW2_SET_SORT_COLUMNS, ctypes.c_long,
        ctypes.POINTER(SORTCOLUMN), ctypes.c_int
    )(folder_view, ctypes.byref(column), 1)
    if hr < 0:
        global last_error
        last_error = "SetSortColumns=0x%08x" % (hr & 0xffffffff)
    return hr >= 0


def sort_desktop_by_modified(ascending=True):
    """Sort the desktop view on a dedicated STA thread."""
    result = []

    def worker():
        result.append(_sort_desktop_sta(ascending))

    thread = threading.Thread(
        target=worker, name="desktop-view-sort", daemon=True)
    thread.start()
    thread.join(4.0)
    if thread.is_alive():
        global last_error
        last_error = "desktop view sort timed out"
        return False
    return bool(result and result[0])


def _sort_desktop_sta(ascending=True):
    """Sort the current desktop view by modified time using Shell COM."""
    global last_error
    last_error = ""
    initialized = False
    pointers = []
    try:
        hr_init = winapi.ole32.CoInitializeEx(None, 2)
        if hr_init in (S_OK, S_FALSE):
            initialized = True
        elif hr_init != RPC_E_CHANGED_MODE:
            last_error = "CoInitializeEx=0x%08x" % (hr_init & 0xffffffff)
            return False
        shell_windows = ctypes.c_void_p()
        hr = winapi.ole32.CoCreateInstance(
            ctypes.byref(_guid(CLSID_SHELL_WINDOWS)), None, CLSCTX_ALL,
            ctypes.byref(_guid(IID_ISHELL_WINDOWS)),
            ctypes.byref(shell_windows))
        if hr < 0 or not shell_windows.value:
            last_error = "CoCreateInstance=0x%08x" % (hr & 0xffffffff)
            return False
        pointers.append(shell_windows)

        location = VARIANT()
        location.vt = 3  # VT_I4
        location.value.lVal = 0  # CSIDL_DESKTOP
        location_root = VARIANT()  # VT_EMPTY; the COM stub rejects NULL here
        hwnd = ctypes.c_long()
        dispatch = ctypes.c_void_p()
        hr = _vcall(
            shell_windows, ISHELL_WINDOWS_FIND_WINDOW_SW, ctypes.c_long,
            ctypes.POINTER(VARIANT), ctypes.POINTER(VARIANT),
            ctypes.c_int, ctypes.POINTER(ctypes.c_long),
            ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
        )(shell_windows, ctypes.byref(location),
          ctypes.byref(location_root), SWC_DESKTOP,
          ctypes.byref(hwnd), SWFO_NEEDDISPATCH,
          ctypes.byref(dispatch))
        if hr < 0 or not dispatch.value:
            last_error = "FindWindowSW=0x%08x" % (hr & 0xffffffff)
            return False
        pointers.append(dispatch)

        service_provider = _query_interface(
            dispatch, IID_ISERVICE_PROVIDER)
        if not service_provider:
            last_error = "QueryInterface(IServiceProvider) failed"
            return False
        pointers.append(ctypes.c_void_p(service_provider))
        browser = ctypes.c_void_p()
        sid = _guid(SID_STOP_LEVEL_BROWSER)
        iid_browser = _guid(IID_ISHELL_BROWSER)
        hr = _vcall(
            service_provider, 3, ctypes.c_long,
            ctypes.POINTER(winapi.GUID), ctypes.POINTER(winapi.GUID),
            ctypes.POINTER(ctypes.c_void_p)
        )(service_provider, ctypes.byref(sid), ctypes.byref(iid_browser),
          ctypes.byref(browser))
        if hr < 0 or not browser.value:
            last_error = "QueryService(IShellBrowser)=0x%08x" % (
                hr & 0xffffffff)
            return False
        pointers.append(browser)

        shell_view = ctypes.c_void_p()
        hr = _vcall(
            browser, 15, ctypes.c_long,
            ctypes.POINTER(ctypes.c_void_p)
        )(browser, ctypes.byref(shell_view))
        if hr < 0 or not shell_view.value:
            last_error = "QueryActiveShellView=0x%08x" % (
                hr & 0xffffffff)
            return False
        pointers.append(shell_view)

        folder_view = _query_interface(shell_view.value, IID_IFOLDER_VIEW2)
        if not folder_view:
            last_error = "QueryInterface(IFolderView2) failed"
            return False
        pointers.append(ctypes.c_void_p(folder_view))
        return _set_modified_sort(folder_view, ascending)
    except Exception as exc:
        last_error = repr(exc)
        return False
    finally:
        for pointer in reversed(pointers):
            _release(pointer)
        if initialized:
            try:
                winapi.ole32.CoUninitialize()
            except Exception:
                pass
