"""Offline IP -> country / US state lookup for visitor stats.

Data: ip_regions.bin.gz, built from the free DB-IP City Lite database
(https://db-ip.com, CC BY 4.0). No account, no outside calls: visitor IP
addresses are looked up on this server and are never stored.
"""
import array
import bisect
import gzip
import ipaddress
import itertools
import json
import os
import struct
import sys
import threading

_PATH = os.path.join(os.path.abspath(os.path.dirname(__file__)), "ip_regions.bin.gz")
_lock = threading.Lock()
_table = None  # None = not loaded yet, False = unavailable


def _load():
    with open(_PATH, "rb") as handle:
        blob = gzip.decompress(handle.read())
    size = struct.unpack_from("<I", blob)[0]
    head = json.loads(blob[4:4 + size])
    view = memoryview(blob)
    pos = 4 + size
    out = [head["codes"]]
    for count, kind in ((head["v4"], "I"), (head["v6"], "Q")):
        for typecode, is_start in ((kind, True), ("H", False)):
            part = array.array(typecode)
            length = count * part.itemsize
            part.frombytes(view[pos:pos + length])
            pos += length
            if sys.byteorder == "big":
                part.byteswap()
            if is_start:  # stored as differences between range starts
                part = array.array(typecode, itertools.accumulate(part))
            out.append(part)
    return out


def lookup(ip):
    """Return (country, us_state), e.g. ('US', 'PA'), ('CA', ''), ('', '').

    Never raises: stats must not break a page.
    """
    global _table
    try:
        address = ipaddress.ip_address((ip or "").strip())
        if address.version == 6 and address.ipv4_mapped:
            address = address.ipv4_mapped
        if not address.is_global:
            return "", ""
        if _table is None:
            with _lock:
                if _table is None:
                    try:
                        _table = _load()
                    except Exception as exc:
                        print("[geo-lookup] could not load: %s" % exc, file=sys.stderr, flush=True)
                        _table = False
        if not _table:
            return "", ""
        codes, v4_starts, v4_codes, v6_starts, v6_codes = _table
        if address.version == 4:
            starts, ids, number = v4_starts, v4_codes, int(address)
        else:
            starts, ids, number = v6_starts, v6_codes, int(address) >> 64
        index = bisect.bisect_right(starts, number) - 1
        if index < 0:
            return "", ""
        country, _, state = codes[ids[index]].partition("-")
        return country, state
    except Exception:
        return "", ""
